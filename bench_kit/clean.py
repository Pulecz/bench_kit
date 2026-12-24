# SPDX-License-Identifier: GPL-3.0-or-later
"""What the kit stores carries no private path and no terminal escape (C-19, T-045, D-016, D-126).

- Paths: HOME reads `~`, and every path of a `redact` map ({path: label}) reads `<label>`, in every string.
- Escapes: a captured stream (a program's output, its stderr, a remote run's) loses its escape sequences before it is
  stored. Beyond colours they carry data: OSC 3008 holds the machine id, the boot id, the host and the user
  (0x0-moderation, 2026-10-13: sudo under `ssh -t` wrote one into a stored log).

`text` cleans a string, `doc` a whole record, `file` a finished log in place, `Escapes` a stream in chunks. `say` is the kit's
print: names of processes and windows, notes and labels from a file come from anywhere, and a terminal obeys what it is sent.
"""
import bisect
import argparse
import functools
import html
import html.entities
import json
import os
import re
import sys
import tempfile
import traceback
import unicodedata
from pathlib import Path

from . import ownership

# A string sequence (OSC ], DCS P, SOS X, PM ^, APC _) runs to ST (ESC \) or BEL; CAN and SUB cancel it, and another ESC
# cuts it short. No legal OSC holds a newline, so one ends it too: a broken one must not swallow the rest of a log.
STRING_END = {ord("]"): re.compile(rb"[\x07\x18\x1a\x1b\n]"), **{ord(c): re.compile(rb"[\x07\x18\x1a\x1b]") for c in "PX^_"}}
CSI = re.compile(rb"[0-?]*([ -/]?)[ -/]*")  # then one final byte @ to ~
OTHER = re.compile(rb"([ -/]?)[ -/]*")      # then one final byte 0 to ~
ODD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # a string with none of these needs no cleaning
C1 = re.compile(rb"\xc2([\x80-\x9f])")   # a C1 control in UTF-8: the same as ESC and the byte 0x40 lower
JOINED = re.compile(rb"\xc2+([\x80-\x9f]*)")  # after the removals: a C1 control that they pushed together
UPPER = bytes(range(0x80, 0xA0))
BREAK = re.compile("[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")  # what some program takes for the end of a line
TURN = re.compile("[\u202a-\u202e\u2066-\u2069]")  # turns the direction of the text around it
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


def line(text):
    """Somebody else's words as a part of one line: a file's name for a program must not print a line of its own under a table,
    "0 flagged -> PASS" say."""
    text = str(text)
    if not text.isprintable():
        text = TURN.sub("", escapes(text) if ODD.search(text) else text)
    return " ".join(text.splitlines()) if BREAK.search(text) else text


def lines(items):
    """A text made of lines: one for each item, whatever names stand in it."""
    return "\n".join(line(item) for item in items)


def tell(text, file=None, flush=False):
    """`say` for a message, which is one line whatever names stand in it."""
    say(line(text), file=file, flush=flush)


class Parser(argparse.ArgumentParser):
    """argparse's own, which repeats a wrong argument in its message as it was given."""

    def error(self, message):
        super().error(line(message))


DEEPEST = 100  # brackets in brackets; no record of the kit has ten


def parsed(text, read=json.loads):
    """A JSON text from outside, or a TOML one with `read=tomllib.loads`. One nested too deep is a ValueError, as a broken one is: the
    parser gives up on some, and what walks the record afterwards on the others."""
    try:
        got = read(text)
        level = [got]
        for _ in range(DEEPEST):
            level = [v for one in level if isinstance(one, (dict, list)) for v in (one.values() if isinstance(one, dict) else one)]
            if not level:
                return got
    except RecursionError:
        pass
    raise ValueError("it is nested too deep to be read")


def record(text, read=json.loads):
    """`parsed` for a file that has to hold names with values: a number or a list in its place is a ValueError as well."""
    got = parsed(text, read)
    if not isinstance(got, dict):
        raise ValueError(f"it holds no record but {type(got).__name__}")
    return got


def lined(obj):
    """A record read from a file, every string in it through `line`, keys too."""
    if isinstance(obj, dict):
        return {line(k): lined(v) for k, v in obj.items()}
    return [lined(v) for v in obj] if isinstance(obj, list) else line(obj) if isinstance(obj, str) else obj


def _told(e):
    """An error and those that led to it, as Python prints them, but each message on one line: a name in it can hold anything."""
    chain = []
    while e is not None and e not in chain:
        chain.append(e)
        e = e.__cause__ or (None if e.__suppress_context__ else e.__context__)
    for one in reversed(chain):
        say("Traceback (most recent call last):", file=sys.stderr)
        say("".join(traceback.format_tb(one.__traceback__)), file=sys.stderr, end="")
        for each in (one, *(one.exceptions if isinstance(one, BaseExceptionGroup) else ())):
            tell(f"{type(each).__name__}: {each}", file=sys.stderr)
            for note in getattr(each, "__notes__", ()):
                tell(note, file=sys.stderr)


def program(main):
    """For every command-line tool: what it ends with is printed as `tell` prints. Python itself would write the words of a
    SystemExit or of an error as they are."""
    @functools.wraps(main)
    def run(*args, **kw):
        try:
            return main(*args, **kw)
        except SystemExit as e:
            raise SystemExit(e.code if e.code is None or isinstance(e.code, int) else line(e.code)) from None
        except Exception as e:  # noqa: BLE001 - printed whole
            _told(e)
            return 1
    return run


def verdict(main):
    """`program` for one whose exit code is its verdict: an error is none. Python's own code for an error, and for words it ends with,
    is 1, which reads FAIL; it is 2 here, as for a wrong command."""
    @functools.wraps(main)
    def run(*args, **kw):
        try:
            return main(*args, **kw)
        except SystemExit as e:
            if e.code is None or isinstance(e.code, int):
                raise
            tell(e.code, file=sys.stderr)
        except Exception as e:  # noqa: BLE001 - whatever it was, it judged nothing
            _told(e)
        say("no verdict: it stopped on the error above", file=sys.stderr)
        return 2
    return run


def cell(text):
    """A value as one cell of a Markdown table: a `|` or a newline in it opens no new cell or row."""
    return line(text).replace("|", "\\|")


def pairs(mapping=None):
    """[(form, replacement)], longest form first: every mapped path as given and resolved -> `<label>`, and
    HOME (as given and resolved) -> `~`, always."""
    out = []
    for path, label in (mapping or {}).items():
        for form in {str(path), str(Path(path).resolve())}:
            out.append((form, f"<{label}>"))
    home = os.environ.get("HOME") or os.path.expanduser("~")  # `~` itself for a user without a name
    for form in {home, str(Path(home).resolve())}:
        out.append((form, "~"))
    out.sort(key=lambda kv: -len(kv[0]))
    return out


class Spelled:
    """Words to find in a text however they are written there: as they are, in capitals, as percent codes (once or twice), HTML's
    `&eacute;`, `&#233;` and `&#233`, JSON's `\\u00e9`, JavaScript's `%u00e9`, Rust's `\\u{e9}` and Perl's `\\x{e9}`, a shell's or a program's
    `\\ `, `\\xc3\\xa9`, `\\303\\251`, a mail's `=C3=A9`, `//` or `/./` for `/`, with a separate accent, or as UTF-8 read as Latin-1. CSS's `\\e9 ` is none: it can
    be an e and a 9. Words and text are brought into one plain form, and what is found there is replaced in the text itself."""

    _WIN = bytes(b for b in range(0x80, 0xA0) if b not in (0x81, 0x8D, 0x8F, 0x90, 0x9D)).decode("cp1252")
    _HEX = "[0-9a-fA-F]"  # and never `re.I`: under it the capital I with a dot counts as an ASCII letter
    _BYTE = rf"%(?:25){{0,4}}{_HEX}{{2}}|\\{{1,8}}x{_HEX}{{2}}|\\{{1,8}}[0-3][0-7]{{2}}|[\x80-\xff{_WIN}]"
    _UNIT = rf"\\{{1,8}}(?:u{_HEX}{{4}}|U{_HEX}{{8}}|[ux]\{{{_HEX}{{1,8}}\}})|%(?:25){{0,4}}u{_HEX}{{4}}"
    _MAIL = "=[C-F][0-9A-F](?:=[89AB][0-9A-F]){1,3}|=3D"  # letters and its own sign only: `k=20` is a value, no space
    _CODE = re.compile(rf"(?:{_UNIT})+|(?:{_BYTE})+|&\w{{1,32}};|&#(?:\d{{1,7}}|[xX]{_HEX}{{1,6}});?|{_MAIL}|\\{{1,8}}[^\w\\]|\\\\|(?<!:)/(?:\.?/)+|[^\x00-\x7f]")
    _BYTE, _UNIT = re.compile(rf"{_BYTE}|={_HEX}{{2}}"), re.compile(_UNIT)
    _LAST = re.compile(rf"({_HEX}+)\}}?$")

    def __init__(self, words):
        self.words = sorted({self._plain(w)[0] for w in words} - {""})

    @classmethod
    def _decoded(cls, code):
        """[(the characters meant, how much of the text says so)] for one match of `_CODE`; none for one that means nothing."""
        if code[0] == "&":
            return [(html.unescape(code), len(code))] if code[1] == "#" or code[1:] in html.entities.html5 else []
        if units := cls._UNIT.findall(code):
            chars = "".join(chr(min(int(cls._LAST.search(u)[1], 16), 0x10FFFF)) for u in units)
            return [(chars.encode("utf-16", "surrogatepass").decode("utf-16", "replace"), len(code))]
        parts = cls._BYTE.findall(code)
        if not parts:  # a character of its own, or one behind a backslash
            return [(code[-1], len(code))]
        raw, out, i = bytes(map(cls._value, parts)), [], 0
        while i < len(raw):
            n = 1 if raw[i] < 0xC2 else 2 if raw[i] < 0xE0 else 3 if raw[i] < 0xF0 else 4
            try:
                char = raw[i:i + n].decode()
            except UnicodeDecodeError:
                n, char = 1, parts[i] if len(parts[i]) == 1 else chr(raw[i])
            out.append((char, sum(map(len, parts[i:i + n]))))
            i += n
        return out

    @staticmethod
    def _value(part):
        """The byte that a `%c3`, `=C3`, `\\xc3` or `\\303` means, or that this character is in Latin-1 or Windows' form of it."""
        if len(part) == 1:
            return part.encode("latin-1" if part <= "\xff" else "cp1252")[0]
        return int(part[-2:], 16) if part[0] in "%=" or part[-3] == "x" else int(part[-3:], 8)

    @classmethod
    def _plain(cls, text):
        """(the plain form, [(where a code's characters begin there, where they end, where it ends in `text`)])"""
        out, at, done, size = [], [], 0, 0
        for m in cls._CODE.finditer(text):
            if not (means := cls._decoded(m[0])):
                continue
            out.append(text[done:m.start()].lower())
            size, done = size + len(out[-1]), m.start()
            for chars, length in means:
                out.append(unicodedata.normalize("NFD", unicodedata.normalize("NFD", chars).casefold()))
                size, done = size + len(out[-1]), done + length
                at.append((size - len(out[-1]), size, done, length))
        out.append(text[done:].lower())
        return "".join(out).replace("+", " "), at

    def sub(self, label, text):
        plain, at = self._plain(text)
        found = []
        for word in self.words:
            i = plain.find(word)
            while i >= 0:
                found.append((i, i + len(word)))
                i = plain.find(word, i + 1)
        starts, out, done = [a[0] for a in at], [], 0

        def place(i, end):  # of a place in the plain form, in the text; inside a code it is that code's edge
            k = bisect.bisect_right(starts, i - end) - 1
            if k < 0:
                return i
            a, b, stop, length = at[k]
            return (stop if end else stop - length) if i - end < b else stop + i - b

        for i, j in sorted(found):
            a, b = place(i, 0), place(j, 1)
            if a >= done:
                out += [text[done:a], label]
            done = max(done, b)
        return "".join(out) + text[done:]


def paths(s, pp):
    """`s` (str or bytes) with every form of `pp`, from `pairs`, replaced. A form can be a `Spelled` too."""
    for form, label in pp:
        if isinstance(form, Spelled):
            s = form.sub(label, s) if isinstance(s, str) else os.fsencode(form.sub(label, os.fsdecode(s)))
            continue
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
    """A finished text log cleaned in place, line by line; its inode, mode and mtime stay. -> True when it changed. It is opened once,
    through `ownership.own`: another user's file or link in its place is refused, so what was asked about is what is written."""
    pp, f, changed = pairs() if pp is None else pp, Escapes(), False
    with open(path, "r+b", opener=ownership.own) as log, tempfile.TemporaryFile() as tmp:
        was = os.fstat(log.fileno())
        for line in log:
            new = paths(f.feed(line), pp)
            changed = changed or new != line
            tmp.write(new)
        if not changed:
            return False
        tmp.seek(0)
        log.seek(0)
        while block := tmp.read(1 << 20):
            log.write(block)
        log.truncate()
        log.flush()
        os.utime(log.fileno(), ns=(was.st_atime_ns, was.st_mtime_ns))
    return True
