# SPDX-License-Identifier: GPL-3.0-or-later
"""What the kit stores carries no private path and no terminal escape (C-19, T-045, D-016, D-126).

- Paths: HOME reads `~`, and every path of a `redact` map ({path: label}) reads `<label>`, in every string.
- Escapes: a captured stream (a program's output, its stderr, a remote run's) loses its escape sequences before it is
  stored. Beyond colours they carry data: OSC 3008 holds the machine id, the boot id, the host and the user
  (0x0-moderation, 2026-10-13: sudo under `ssh -t` wrote one into a stored log).

`text` cleans a string, `doc` a whole record, `file` a finished log in place, `Escapes` a stream in chunks. `say` is the kit's
print: names of processes and windows, notes and labels from a file come from anywhere, and a terminal obeys what it is sent.
"""
import os
import re
import tempfile
from pathlib import Path

# A string sequence (OSC ], DCS P, SOS X, PM ^, APC _) runs to ST (ESC \) or BEL; CAN and SUB cancel it, and another ESC
# cuts it short. No legal OSC holds a newline, so one ends it too: a broken one must not swallow the rest of a log.
STRING_END = {ord("]"): re.compile(rb"[\x07\x18\x1a\x1b\n]"), **{ord(c): re.compile(rb"[\x07\x18\x1a\x1b]") for c in "PX^_"}}
CSI = re.compile(rb"[0-?]*([ -/]?)[ -/]*")  # then one final byte @ to ~
OTHER = re.compile(rb"([ -/]?)[ -/]*")      # then one final byte 0 to ~
ODD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # a string with none of these needs no cleaning
C1 = re.compile(rb"\xc2([\x80-\x9f])")   # a C1 control in UTF-8: the same as ESC and the byte 0x40 lower
JOINED = re.compile(rb"\xc2+([\x80-\x9f]*)")  # after the removals: a C1 control that they pushed together
UPPER = bytes(range(0x80, 0xA0))
CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # the other C0 controls; tab, newline and return stay


class Escapes:
    """A stream's filter: `feed(chunk)` returns the chunk without escape sequences and control characters. A sequence
    still open at the chunk's end is carried over by its first bytes only, so one that never ends costs nothing. `half` is
    held back at the end of what was let through: a 0xC2, which the next chunk can make a C1 control, or one that is a
    C1 control already and may go on."""

    def __init__(self):
        self.open = self.half = b""

    def feed(self, data):
        data, self.open = self.open + data, b""
        tail = b"\xc2" if data.endswith(b"\xc2") else b""  # half of a C1 control, or of a letter
        data = C1.sub(lambda m: bytes((0x1B, m[1][0] - 0x40)), data[:len(data) - len(tail)])
        out, at = [], 0
        while (i := data.find(b"\x1b", at)) >= 0:
            out.append(data[at:i])
            at = self._after(data, i)
            if at is None:
                break
        else:
            out.append(data[at:])
        self.open += tail
        kept = self.half + CONTROL.sub(b"", b"".join(out))
        body = kept.rstrip(UPPER)
        text = body.rstrip(b"\xc2")
        self.half = b"" if len(text) == len(body) else b"\xc2" if len(body) == len(kept) else b"\xc2\x80"
        # of several 0xC2 in a row one stays: no letter has two
        return JOINED.sub(lambda m: b"" if m[1] else b"\xc2", text if self.half else kept)

    def _after(self, data, i):
        """Where the text goes on after the sequence at `i`, or None when it is not finished (kept in `self.open`)."""
        kind = data[i + 1] if i + 1 < len(data) else None
        if kind in STRING_END:
            end = STRING_END[kind].search(data, i + 2)
            if end is None:
                self.open = data[i:i + 2]
            elif end[0] != b"\x1b":
                return end.start() if end[0] == b"\n" else end.end()
            elif end.end() == len(data):
                self.open = data[i:i + 2] + b"\x1b"
            else:
                return end.end() + 1 if data[end.end()] == 0x5C else end.start()
            return None
        body = CSI.match(data, i + 2) if kind == 0x5B else OTHER.match(data, i + 1)
        if body.end() == len(data):
            self.open = data[i:i + 1] + (b"[" if kind == 0x5B else b"") + body[1]  # enough to know the end by
            return None
        lowest = 0x40 if kind == 0x5B else 0x30
        return body.end() + (lowest <= data[body.end()] <= 0x7E)  # a byte that fits nothing is text again


def escapes(data):
    """bytes or str without escape sequences and control characters; tab, newline and return stay."""
    if isinstance(data, str):
        try:
            raw = data.encode("utf-8", "surrogateescape")
        except UnicodeEncodeError:  # half of a pair, as JSON can spell one: no file and no terminal takes it
            raw = data.encode("utf-8", "replace")
        return escapes(raw).decode("utf-8", "surrogateescape")
    f = Escapes()
    out = f.feed(data)
    return out + (b"\xc2" if b"\xc2" in (f.half, f.open) else b"")


def say(text="", file=None, end="\n", flush=False):
    """`print` for a line that may hold somebody else's text: no escape, no control character, no return that writes over
    the line. Every module prints with it (tests/test_strangers.py)."""
    text = str(text)
    if not text.isascii():
        text = text.encode("utf-8", "replace").decode()  # a file name that is no UTF-8 would end the program here
    print(escapes(text).replace("\r", "") if ODD.search(text) else text, file=file, end=end, flush=flush)


def cell(text):
    """A value as one cell of a Markdown table: a `|` or a newline in it opens no new cell or row."""
    text = str(text)
    text = escapes(text) if ODD.search(text) else text
    return " ".join(text.split("\n")).replace("|", "\\|") if "\n" in text or "|" in text else text


def pairs(mapping=None):
    """[(form, replacement)], longest form first: every mapped path as given and resolved -> `<label>`, and
    HOME (as given and resolved) -> `~`, always."""
    out = []
    for path, label in (mapping or {}).items():
        for form in {str(path), str(Path(path).resolve())}:
            out.append((form, f"<{label}>"))
    home = os.environ.get("HOME") or str(Path.home())
    for form in {home, str(Path(home).resolve())}:
        out.append((form, "~"))
    out.sort(key=lambda kv: -len(kv[0]))
    return out


def paths(s, pp):
    """`s` (str or bytes) with every form of `pp`, from `pairs`, replaced."""
    for form, label in pp:
        s = s.replace(form, label) if isinstance(s, str) else s.replace(os.fsencode(form), label.encode())
    return s


def text(s, pp=None):
    """A string for a stored record: no escapes, no private path. `pp` from `pairs`; None: HOME only."""
    return paths(escapes(s), pairs() if pp is None else pp)


def doc(obj, pp=None):
    """A whole record walked: strings, dict keys and values, list items (D-016)."""
    pp = pairs() if pp is None else pp
    if isinstance(obj, str):
        return text(obj, pp)
    if isinstance(obj, dict):
        return {text(k, pp) if isinstance(k, str) else k: doc(v, pp) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [doc(v, pp) for v in obj]
    return obj


def file(path, pp=None):
    """A finished text log cleaned in place, line by line; its inode, mode and mtime stay. -> True when it changed."""
    pp, f, changed = pairs() if pp is None else pp, Escapes(), False
    path = Path(path)
    with open(path, "rb") as src, tempfile.TemporaryFile() as tmp:
        was = os.fstat(src.fileno())
        for line in src:
            new = paths(f.feed(line), pp)
            changed = changed or new != line
            tmp.write(new)
        if not changed:
            return False
        tmp.seek(0)
        with open(path, "r+b") as dst:
            while block := tmp.read(1 << 20):
                dst.write(block)
            dst.truncate()
    os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
    return True
