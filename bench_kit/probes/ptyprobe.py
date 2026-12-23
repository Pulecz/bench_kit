# SPDX-License-Identifier: GPL-3.0-or-later
"""The terminal probe (from unda (music_player) bench/probes/ptyprobe.py, its journal 0158): run a TUI in a pty of a fixed size and stamp
when text appears on its screen.

  p = PtyProbe(argv, env, rows=50, cols=160)
  t = p.wait_text("Track 01 of Album 01", timeout=10)   # CLOCK_MONOTONIC ns of the arrival
  p.send("n"); t2 = p.wait_text("Track 02 of Album 01", timeout=5, after=sent)
  t = p.resize(40, 120); t3 = p.wait_text("120x40", timeout=2, after=t)   # a new size: (t3 - t) is the redraw
  p.close()

Two threads: the reader stamps every chunk the moment it arrives (time.monotonic_ns, the clock
sinktap prints) and answers the terminal queries a TUI sends at start; the renderer feeds the
chunks into pyte, a real VT emulator (D-016) - diff renderers (ratatui, ncurses) rewrite only the
changed cells, so the text is looked for on the rendered screen, never in the byte stream. A
match carries the stamp of the chunk that completed it, so a slow renderer delays the answer,
not the number. The contender runs on the bench CCD (`child_cpus`), the probe's threads on the
other one (`cpus`), so the probe never takes CPU from what it measures.

A parser error ends the renderer visibly: every wait then raises `RenderError` naming it, never a timeout that reads
as "not on screen" (unda's handoff 2026-11-17, D-104). The child dies with the probe's process (`PR_SET_PDEATHSIG`,
D-105) and its exit is waited on a pidfd (`wait_exit`, `close`; pittacium's handoff 2026-11-19, D-106). A DCS
string (kew's sixel cover) is dropped before pyte, never drawn as text; `dcs_strings` counts them (D-107). A check
reads a per-row cache rebuilt only for the rows pyte changed, so it never holds the GIL long enough to delay the
reader's stamps (D-108, spike S19). The child's `TERM` is `TERM` whatever the caller's environment holds (D-111).
Keys and answers leave in one order, and nobody waits for the program to read them (journal 0244): the reader hands over what the
terminal did not take at once. A program that leaves its answers unread ends the screen with an error, and a wait that runs out
while keys lie unread says so. The screen scrolls on `CSI Pn S` / `CSI Pn T` inside its margins (D-117). Every escape code is brought into the form pyte reads
before pyte sees it, and one that pyte does not know is dropped whole, as a terminal without it does: pyte would draw its
tail as text (bubbletea v2's kitty keyboard, D-117; a colour with colons, an image in `ESC _`, journal 0242) or stop on it.
"""
import ctypes
import fcntl
import functools
import inspect
import os
import pty
import queue
import re
import select
import signal
import struct
import termios
import threading
import time
import unicodedata

import pyte
from pyte.screens import wcwidth  # pyte's own cached wcwidth, the one `display` uses

from .. import clean

# Terminal queries a TUI may send at start, and the replies of a plain xterm with no graphics.
# Unda's start waits for the DSR reply (`ESC[0n`); ratatui-image asks for the cell size.
# Emacs's terminal init (xterm.el, Emacs 31.1) asks DA2 and XTVERSION and waits 2 s for each it misses, then
# OSC 11 and OSC 10, each read only behind its own prefix (2026-10-20, D-083). One entry
# per prefix: `_read` sorts the matches, and two entries matching one span would compare their lambdas.
XTERM_VERSION = 377  # the probe answers as this plain xterm
# The child's TERM (D-111, unda's handoff 2026-11-28): one value whatever the caller's (`dumb` under fleet, the desktop
# terminal's on the workstation), so a run on any box measures the same terminal. It names what the probe is: pyte, answering
# as a plain xterm (REPLIES), reading 256-colour SGR (`38;5;n`). Its terminfo entry comes with ncurses, on every box.
TERM = "xterm-256color"
REPLIES = [
    (re.compile(rb"\x1b\[5n"), lambda m, s: b"\x1b[0n"),
    (re.compile(rb"\x1b\[6n"), lambda m, s: b"\x1b[%d;%dR" % (s.cursor.y + 1, s.cursor.x + 1)),
    (re.compile(rb"\x1b\[0?c"), lambda m, s: b"\x1b[?62;22c"),
    (re.compile(rb"\x1b\[14t"), lambda m, s: b"\x1b[4;%d;%dt" % (s.lines * 20, s.columns * 10)),
    (re.compile(rb"\x1b\[16t"), lambda m, s: b"\x1b[6;20;10t"),
    (re.compile(rb"\x1b\[18t"), lambda m, s: b"\x1b[8;%d;%dt" % (s.lines, s.columns)),
    (re.compile(rb"\x1b\[>0?c"), lambda m, s: b"\x1b[>41;%d;0c" % XTERM_VERSION),
    (re.compile(rb"\x1b\[>0?q"), lambda m, s: b"\x1bP>|XTerm(%d)\x1b\\" % XTERM_VERSION),
    (re.compile(rb"\x1b\]10;\?(\x07|\x1b\\)"), lambda m, s: b"\x1b]10;rgb:ffff/ffff/ffff\x1b\\"),
    (re.compile(rb"\x1b\]11;\?(\x07|\x1b\\)"), lambda m, s: b"\x1b]11;rgb:0000/0000/0000\x1b\\"),
]


SAVED_MAX = 32  # saved cursors kept
UNREAD_MAX = 1 << 16  # bytes of answers the program leaves unread, on top of the 14 to 21 KB the kernel holds (measured)
PR_SET_PDEATHSIG = 1  # <linux/prctl.h>
try:
    _PRCTL = ctypes.CDLL(None, use_errno=True).prctl  # resolved here, never in the forked child (D-105)
except (OSError, AttributeError):
    _PRCTL = None


class RenderError(RuntimeError):
    """The renderer stopped on an error from pyte: the screen no longer follows the program (D-104)."""


class _Screen(pyte.Screen):
    def set_margins(self, top=None, bottom=None, private=False):
        """pyte 0.8.2 hands a private `CSI ? Pm r` (XTerm's restore of DEC private modes, sent by kew's library view
        and ncmpcpp's search screen) to `set_margins(..., private=True)`, which takes no `private` and raised
        `TypeError` (unda's handoff 2026-11-17). A restore of private modes sets no margins, so it is dropped."""
        if not private:
            super().set_margins(top, bottom)

    def scroll_up(self, count=None, *rest, private=False):
        """`CSI Pn S` (SU, ECMA-48 8.3.147), which pyte 0.8.2 lacks (D-117): the lines
        inside the scrolling margins (the whole screen without margins) move up Pn lines, Pn absent or 0 meaning 1;
        blank lines enter at the bottom margin; the cursor stays. bubbletea v2 scrolls its region this way and redraws
        only the new rows. A private `CSI ? Pi ; Pa ; Pv S` is XTerm's graphics query, not a scroll: dropped."""
        if not private:
            self._scroll(count or 1)

    def scroll_down(self, count=None, *rest, private=False):
        """`CSI Pn T` (SD, ECMA-48 8.3.113): the same downward, blank lines entering at the top margin. With more than
        one parameter it is XTerm's `CSI Ps ; Ps ; Ps ; Ps ; Ps T` (start mouse highlight tracking), not a scroll."""
        if not private and not rest:
            self._scroll(-(count or 1))

    def _scroll(self, n):
        top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
        n = max(-(bottom - top + 1), min(n, bottom - top + 1))
        self.dirty.update(range(top, bottom + 1))
        ys = range(top, bottom + 1) if n > 0 else range(bottom, top - 1, -1)
        for y in ys:
            src = y + n
            if top <= src <= bottom:
                self.buffer[y] = self.buffer[src]
            else:
                self.buffer.pop(y, None)  # a blank line, as pyte's own index() leaves one

    # The cursor moves bubbletea v2's renderer sends when they are shorter (charmbracelet/x/ansi), none in pyte 0.8.2
    # (D-118). Tab stops are pyte's own `tabstops` (0-based columns; HTS `ESC H`,
    # TBC `CSI g`). pyte passes a missing parameter as 0.

    def reset(self):
        super().reset()
        self.last_char = ""  # the last graphic character drawn, for REP

    def save_cursor(self):
        """`ESC 7`: pyte keeps every saved cursor until it is restored, XTerm the last one. A program that only saves filled the memory."""
        super().save_cursor()
        del self.savepoints[:-SAVED_MAX]

    def draw(self, data):
        start = 0
        if not data.isascii():
            for i, char in enumerate(data):
                if pyte.screens.wcwidth(char) < 1:
                    super().draw(data[start:i])
                    self._attach(char)
                    start = i + 1
        super().draw(data[start:])
        for char in reversed(data):
            if pyte.screens.wcwidth(char) > 0:
                self.last_char = char
                break

    def _attach(self, char):
        """A character without a width of its own (an accent, an emoji's variation mark, a joiner) goes to the cell before it, so
        a row reads as it was sent. pyte does that for accents only and leaves out the text after any other."""
        x, y = (self.cursor.x - 1, self.cursor.y) if self.cursor.x else (self.columns - 1, self.cursor.y - 1)
        if y >= 0 and x and not self.buffer[y][x].data:  # the second cell of a wide character
            x -= 1
        if y >= 0 and len((cell := self.buffer[y][x]).data) < CELL_MAX:
            self.buffer[y][x] = cell._replace(data=unicodedata.normalize("NFC", cell.data + char))
            self.dirty.add(y)

    def forward_tab(self, count=None, *rest, private=False):
        """`CSI Pn I` (CHT, ECMA-48 8.3.10): Pn tab stops forward, Pn absent or 0 meaning 1; past the last stop the
        cursor stops at the last column, as pyte's own `tab()` does."""
        if not private:
            ahead = sorted(stop for stop in self.tabstops if stop > self.cursor.x)
            count = min(count or 1, self.columns)
            self.cursor.x = ahead[count - 1] if count <= len(ahead) else self.columns - 1

    def backward_tab(self, count=None, *rest, private=False):
        """`CSI Pn Z` (CBT, ECMA-48 8.3.7): Pn tab stops back, Pn absent or 0 meaning 1; with no stop to the left the
        cursor goes to the first column (xterm's `TabToPrevStop`). bubbletea v2 sent `\\n\\n\\x1b[Z` to reach
        column 33 from 37 on its status row, and pyte drew the name after the old text (`selected filbnfo-viewer`)."""
        if private:
            return
        behind = sorted((stop for stop in self.tabstops if stop < self.cursor.x), reverse=True)
        count = min(count or 1, self.columns)
        self.cursor.x = behind[count - 1] if count <= len(behind) else 0

    def repeat_char(self, count=None, *rest, private=False):
        """`CSI Pn b` (REP, ECMA-48 8.3.103): the last graphic character drawn is drawn Pn more times, Pn absent or 0
        meaning 1, wrapping as any drawn text does (xterm; libvterm stops at the row's end instead). Nothing before
        the first character."""
        if not private and self.last_char:
            self.draw(self.last_char * min(count or 1, self.columns * self.lines))

    def column_absolute(self, column=None, *rest, private=False):
        """``CSI Pn ` `` (HPA, ECMA-48 8.3.57): the cursor to column Pn of its row, as `CSI Pn G`."""
        if not private:
            self.cursor_to_column(column)

    def set_tab_every_8_columns(self, *params, private=False):
        """`CSI ? 5 W` (DECST8C, VT510): tab stops every 8 columns, as at reset. bubbletea v2 sends it when it turns
        its tab moves on. The non-private `CSI Ps W` (CTC) is left unhandled, as before."""
        if private and params == (5,):
            self.tabstops = set(range(8, self.columns, 8))


# What a program sends is brought into the few forms pyte 0.8.2 knows before pyte sees it (`_Stream._plain`), by the states of a
# VT500's own parser. pyte draws the rest of any other form as text (`CSI 4:3 m`, `CSI ! p`, an image in `ESC _`), loses the text
# after a stray control character, and raises an error at a parameter too many or a private form it does not take.
_TEXT = re.compile("[^\x00-\x06\x10-\x1f\x7f-\x9f]+")  # drawn, or a control that pyte carries out
_WHOLE_CSI = re.compile("\x1b\\[([\x20-\x3f]*)([\x40-\x7e])")  # the usual case, in one step
_IN_CSI = re.compile("[\x00-\x17\x19\x1c-\x3f\x7f]+")  # before a CSI's final byte: parameters, intermediates, and controls
_IN_ESCAPE = re.compile("[\x00-\x17\x19\x1c-\x2f\x7f]+")  # the same after an ESC
_NO_CONTROL = re.compile("[^\x07-\x0d]+")  # controls inside a sequence are carried out at once, before it
_NO_PARAMETER = re.compile("[^\x20-\x3f]+")
_BODY = re.compile("([<=>?]?)([0-9:;]*)")  # a CSI pyte can read: no intermediate, a private mark in front only
# A string (DCS `ESC P`, OSC `ESC ]`, SOS, PM, APC, and their C1 forms) ends at ST (`ESC \\` or U+009C), at BEL (unda's handoff),
# at CAN or SUB, or at an ESC that starts something else.
_STRING_END = re.compile("[\x1b\x9c\x07\x18\x1a]")

# Limits against a program that floods the terminal (T-185); no program measured so far came near one.
SEQUENCE_MAX = 4096  # characters of one CSI or OSC: a longer CSI is dropped, of a longer OSC (a title) the start is kept
CHUNK_CPU_S = 1.0  # processor time one chunk may take to draw, its lock held: 64 KiB of text or colours take 0.02 to 0.07 s,
#                    of full-screen repeats 41 s, and of alignment patterns 82 s
CELL_MAX = 32  # characters of one cell: a letter with its accents, no more of them
PIECE = 256  # characters drawn between two looks at that clock
QUEUE_MAX = 16 << 20  # bytes read and not drawn yet: then the reader waits, and the program with it, as at a slow terminal


def _number(text):
    """A parameter as pyte takes it, at most 9999; "" stays, the default."""
    digits = text.lstrip("0")
    return str(min(int(digits[:5]), 9999)) if digits else text[:1]


def _sgr(text):
    """The attributes of `CSI ... m` without the forms pyte would read as several others: `38:2::r:g:b` with colons, a curly
    underline `4:3`, an underline's colour (58), which it has not."""
    out, items = [], text.split(";")
    while items:
        first, *parts = items.pop(0).split(":")
        code = _number(first)
        if code == "58" and not parts:
            del items[:{"5": 2, "2": 4}.get(items[0] if items else "", 0)]
        elif code == "4" and parts:
            out.append("24" if _number(parts[0]) == "0" else "4")
        elif code in ("38", "48") and parts:
            rgb = parts[2:5] if len(parts) > 4 else parts[1:4]  # with the colour space's place, or without
            if parts[0] == "5" and len(parts) > 1:
                out += [code, "5", _number(parts[1])]
            elif parts[0] == "2" and len(rgb) == 3:
                out += [code, "2", *map(_number, rgb)]
        elif not parts:
            out.append(code)
    return out


@functools.lru_cache(1024)
def _csi(body, final):
    """A CSI as pyte takes it, or "" for one that a terminal without that extension ignores: any with an intermediate byte, a
    mark `<`, `=` or `>` (kitty's keyboard, modifyOtherKeys, XTerm's own), a private form of a command that has none."""
    known = _BODY.fullmatch(body)
    if not known or len(body) > SEQUENCE_MAX or known[1] not in ("", "?") or final not in _Stream.csi:
        return ""
    takes, private = _takes(final)
    if known[1] and not private or final != "m" and ":" in known[2]:
        return ""
    params = _sgr(known[2]) if final == "m" else [_number(x) for x in known[2].split(";")][:takes]
    if final in "JK" and params[0] not in ("", "0", "1", "2", *("3" if final == "J" else "")):
        return ""
    if final in "hl" and known[1]:  # 132 columns: the window has the size it has, as XTerm without `allowColumns`
        params = [x for x in params if x != "3"]
    return f"\x1b[{known[1]}{';'.join(params)}{final}" if params else ""


@functools.lru_cache(None)
def _takes(final):
    """(how many parameters the screen's method for this final byte takes, None for any; whether it takes a private form)"""
    params = list(inspect.signature(getattr(_Screen, _Stream.csi[final])).parameters.values())[1:]
    many = any(x.kind is x.VAR_POSITIONAL for x in params)
    return (None if many else sum(x.kind is x.POSITIONAL_OR_KEYWORD and x.name != "private" for x in params),
            any(x.kind is x.VAR_KEYWORD or x.name == "private" for x in params))


class _Stream(pyte.ByteStream):
    """pyte's stream behind a parser of its own that knows every kind of sequence (`_plain`). So a string's payload is never drawn
    (kew's sixel cover: about 40 rows of `?`..`~` that `wait_text` could match; unda's handoff 2026-11-19; `dcs_strings` counts the
    DCS ones, D-107), nor the end of a CSI that pyte does not know (D-117). `S` / `T` reach the screen's scroll, and the tab
    moves, REP, HPA and DECST8C the screen's own handlers (D-118). Done on the decoded text: a raw byte 0x90 is a UTF-8
    continuation byte, U+0090 is the C1 control. Its whole state between two chunks is `mode`, `held` and `osc`, so where a chunk
    is cut changes nothing. An OSC string (a title, a link) goes to pyte whole once it ended, cut at SEQUENCE_MAX: pyte would
    keep one that never ends, and would take the text after an empty one for its own."""

    csi = {**pyte.ByteStream.csi, "S": "scroll_up", "T": "scroll_down", "I": "forward_tab", "Z": "backward_tab",
           "b": "repeat_char", "`": "column_absolute", "W": "set_tab_every_8_columns"}
    events = pyte.ByteStream.events | {"scroll_up", "scroll_down", "forward_tab", "backward_tab", "repeat_char",
                                       "column_absolute", "set_tab_every_8_columns"}

    def __init__(self, screen):
        super().__init__(screen)
        self.mode = "text"  # or "escape", "csi", "string": what the next character belongs to
        self.held = ""  # the parameters and intermediates of an open escape or CSI so far, one over the limit at most
        self.osc = None  # the text of an open OSC string so far
        self.dcs_strings = 0

    def feed(self, data):
        text = self._plain(self.utf8_decoder.decode(data) if self.use_utf8 else "".join(map(chr, data)))
        start = time.thread_time()
        for i in range(0, len(text), PIECE):  # pyte keeps its place between two feeds
            pyte.Stream.feed(self, text[i:i + PIECE])
            if time.thread_time() - start > CHUNK_CPU_S:
                raise RuntimeError(f"the program floods the terminal: a chunk of {len(data)} bytes took over {CHUNK_CPU_S:g} s to draw")

    def _plain(self, text):
        out, i, n = [], 0, len(text)
        while i < n:
            if self.mode == "text":
                if found := _TEXT.match(text, i):
                    out.append(found[0])
                    i = found.end()
                    continue
                if found := _WHOLE_CSI.match(text, i):
                    out.append(_csi(found[1], found[2]))
                    i = found.end()
                    continue
                if text[i] == "\x1b":
                    self.mode = "escape"
                elif text[i] > "\x7f":  # a C1 control is an ESC and a letter in one
                    self._escape("", chr(ord(text[i]) - 0x40), out)
                i += 1
            elif self.mode == "string":
                found = _STRING_END.search(text, i)
                end = found.start() if found else n
                if self.osc is not None:
                    self.osc += text[i:min(end, i + SEQUENCE_MAX - len(self.osc))]
                if not found:
                    break
                if self.osc and self.osc[0] not in "RP":  # those two are the Linux console's palette: pyte draws their digits
                    out.append(f"\x1b]{self.osc}\x07")
                self.osc, self.mode, i = None, "escape" if found[0] == "\x1b" else "text", end + 1
            else:
                if found := (_IN_CSI if self.mode == "csi" else _IN_ESCAPE).match(text, i):
                    out.append(_NO_CONTROL.sub("", found[0]))
                    self.held = (self.held + _NO_PARAMETER.sub("", found[0]))[:SEQUENCE_MAX + 1]
                    i = found.end()
                    continue
                mode, held, final = self.mode, self.held, text[i]
                self.mode, self.held = "text", ""
                if final == "\x1b" or final > "\x7f":  # it ends here, unfinished, and this character is its own
                    continue
                i += 1
                if final not in "\x18\x1a":  # those two cancel it
                    if mode == "csi":
                        out.append(_csi(held, final))
                    else:
                        self._escape(held, final, out)
        return "".join(out)

    def _escape(self, between, final, out):
        """An ESC with its final byte: a sequence or a string begins, or pyte knows it, or nothing is shown of it."""
        if not between and final == "E":  # NEL: the next line's first column; pyte stays in the column
            out.append("\r\x1bD")
        elif between in ("#", "(", ")") or not between and final in self.escape:
            out.append(f"\x1b{between}{final}")
        elif not between and final == "[":
            self.mode = "csi"
        elif not between and final in "]PX^_":
            self.mode, self.osc = "string", "" if final == "]" else None
            self.dcs_strings += final == "P"


def _row_text(screen, y):
    """Row `y` as pyte 0.8.2's `Screen.display` builds it (screens.py:231-244): a wide character's stub cell is
    skipped. A stub left without its wide character (a delete-character at the wide one) is a blank, as a terminal
    shows it; pyte's `display` raises IndexError there (`char[0]` of "", spike S19)."""
    row, out, stub = screen.buffer[y], [], False
    for x in range(screen.columns):
        if stub:
            stub = False
            continue
        data = row[x].data
        if not data:
            out.append(" ")
            continue
        stub = wcwidth(data[0]) == 2
        out.append(data)
    return "".join(out)


class _Rows:
    """The screen's rows kept between checks (D-108): a check reads cached strings, and only the rows pyte marked in
    `Screen.dirty` are rebuilt (every row after a change of size). A whole-screen rebuild held the GIL 3.9 ms at 263x47
    and delayed the reader's stamps by as much (unda's handoff 2026-11-19, spike S19). pyte never clears `dirty`
    itself; this does. Call with the probe's lock held."""

    def __init__(self, screen):
        self.screen, self.size, self.text, self.attrs = screen, None, [], []

    def refresh(self):
        s = self.screen
        if self.size != (s.lines, s.columns):
            self.size = (s.lines, s.columns)
            self.text, self.attrs = [""] * s.lines, [None] * s.lines
            changed = range(s.lines)
        else:
            changed = [y for y in s.dirty if y < s.lines]
        for y in changed:
            self.text[y], self.attrs[y] = _row_text(s, y), None
        s.dirty.clear()
        return self.text

    def attrs_of(self, y):
        """Each cell's (fg, bg, bold, reverse, italics) in row `y`, built once per change of the row."""
        if self.attrs[y] is None:
            row = self.screen.buffer[y]
            self.attrs[y] = tuple((c.fg, c.bg, c.bold, c.reverse, c.italics)
                                  for c in (row[x] for x in range(self.screen.columns)))
        return self.attrs[y]


class PtyProbe:
    def __init__(self, argv, env, rows=50, cols=160, cpus=None, child_cpus=None, log=None, die_with_parent=True,
                 raw_log=None):
        """`die_with_parent`: the child gets SIGKILL when the thread that made this probe ends (a harness stopped
        by `timeout` never reaches `close`; D-105). Make the probe on a thread that outlives it, or pass False.
        The child gets `env` with TERM set to `TERM` (D-111); the caller's `env` is not changed.
        `log` (a binary file) gets what the program wrote without its escape sequences (C-19: they carry the host, the user
        and the machine id); `raw_log` gets every byte, for a renderer's bug or an escape under test: keep it in memory or
        delete it, never store it with results."""
        env = {**env, "TERM": TERM}
        self.term = TERM
        if die_with_parent and _PRCTL is None:
            raise RuntimeError("ptyprobe: prctl not found in libc; pass die_with_parent=False to run without it")
        self.rows, self.cols = rows, cols
        self.screen = _Screen(cols, rows)
        self.stream = _Stream(self.screen)
        self.row_cache = _Rows(self.screen)
        self.chunks, self.queued, self.room = queue.Queue(), 0, threading.Condition()  # `queued`: the bytes in `chunks`
        self.unsent, self.answers, self.sending = bytearray(), 0, threading.Lock()  # what the terminal did not take yet
        self.wake = os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)  # tells the reader that there is something to hand over
        self.done = False  # `close` gives the terminal back: the reader takes nothing more from it
        self.lock = threading.RLock()  # reentrant: a caller may hold it around has() or lines_with(), which take it
        self.changed = threading.Condition(self.lock)
        self.last_stamp = 0
        self.bytes_in = 0
        self.log, self.raw_log, self._plain = log, raw_log, clean.Escapes()
        self.error = None  # the renderer's error, "<type>: <message>", once it stopped on one (D-104)
        self.exited, self.status = False, None  # set by wait_exit (or by a caller that reaped the pid itself)
        parent = os.getpid()
        pid, fd = pty.fork()
        if pid == 0:
            try:
                if die_with_parent and (_PRCTL(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0
                                        or os.getppid() != parent):  # the parent ended before the prctl
                    os._exit(127)
                if child_cpus:
                    os.sched_setaffinity(0, child_cpus)
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * 10, rows * 20))
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        os.set_blocking(fd, False)  # a full terminal is no reason to stop reading it
        self.pidfd = os.pidfd_open(pid)  # readable once the child exits: wait_exit and close wait on it
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * 10, rows * 20))
        self.alive = True
        self.reader = threading.Thread(target=self._read, args=(cpus,), daemon=True)
        self.renderer = threading.Thread(target=self._render, daemon=True)
        self.reader.start()
        self.renderer.start()
        if child_cpus:
            # read back (unda handoff 2026-10-09; blik:D-116): the child pins itself after the fork
            from ..rig import check_pinned
            try:
                check_pinned(pid, child_cpus, wait=1.0)
            except RuntimeError:
                self.close()
                raise

    def _read(self, cpus):
        if cpus:
            os.sched_setaffinity(0, cpus)
        tail = b""
        while not self.done:  # once `close` cleared `alive`: what is there already is still read, then the thread ends
            if self.queued > QUEUE_MAX:
                with self.room:
                    self.room.wait_for(lambda: self.queued <= QUEUE_MAX or self.error, 0.2)
                continue
            r, w, _ = select.select([self.fd, self.wake], [self.fd] if self.unsent else [], [], 0.2 if self.alive else 0)
            if self.wake in r:
                os.eventfd_read(self.wake)
            if w:
                self._hand_over()
            if self.fd not in r:
                if self.alive or r or w:
                    continue
                break
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                continue
            except OSError:  # EIO: the child closed the pty
                break
            if not data:
                break
            at = time.monotonic_ns()
            if self.raw_log:
                self.raw_log.write(data)
            if self.log:
                self.log.write(self._plain.feed(data))
            # Reply in the order the queries were sent: a TUI that sends OSC 11 and then DA1 as a
            # sentinel (Unda) takes the DA1 reply as "no answer to OSC 11", and a later OSC 11
            # reply then arrives as keystrokes (seen: `filter: 0000/0000\` in Unda's queue).
            # Only queries that end in the new data are answered (none twice across chunks).
            scan = tail + data
            found = sorted((m.start(), m.end(), reply, m) for rx, reply in REPLIES
                           for m in rx.finditer(scan) if m.end() > len(tail))
            for _start, _end, reply, m in found if not self.error else ():
                try:
                    self._put(reply(m, self.screen), answer=True)
                except OSError:
                    pass
            tail = scan[-16:]
            if self.error:  # nothing is drawn any more, so nothing is kept
                continue
            with self.room:
                self.queued += len(data)
            self.chunks.put((at, data))
        self.chunks.put(None)

    def _put(self, data, answer=False):
        """Bytes for the program: into the terminal at once, or behind those that wait already."""
        with self.sending:
            n = 0
            if not self.unsent:
                try:
                    n = os.write(self.fd, data)
                except BlockingIOError:
                    pass
            if n == len(data):
                return
            self.unsent += data[n:]
            self.answers += (len(data) - n) * answer
            deaf = self.answers > UNREAD_MAX
        if deaf:
            with self.changed:
                self.error = self.error or f"the program does not read its input: {self.answers} bytes of answers wait (at byte {self.bytes_in})"
                self.changed.notify_all()
        elif threading.current_thread() is not self.reader:
            os.eventfd_write(self.wake, 1)

    def _hand_over(self):
        """The reader's part: as much of what waits as the terminal takes now."""
        with self.sending:
            try:
                del self.unsent[:os.write(self.fd, self.unsent[:4096])]
            except BlockingIOError:
                return
            except OSError:  # the program is gone
                self.unsent.clear()
            self.answers = min(self.answers, len(self.unsent))

    def _render(self):
        while True:
            item = self.chunks.get()
            if item is None:
                with self.changed:
                    self.alive = False
                    self.changed.notify_all()
                return
            at, data = item
            with self.room:
                self.queued -= len(data)
                self.room.notify()
            with self.changed:
                try:
                    self.stream.feed(data)
                except Exception as e:  # noqa: BLE001 - any pyte gap ends the screen; it is raised to every waiter
                    self.error = f"{type(e).__name__}: {e} (at byte {self.bytes_in})"
                    self.alive = False
                    self.changed.notify_all()
                    break
                self.bytes_in += len(data)
                self.last_stamp = at
                self.changed.notify_all()
        with self.room:  # after an error: what waits to be drawn is let go of
            self.chunks, self.queued = queue.Queue(), 0
            self.room.notify()

    @property
    def dcs_strings(self):
        """How many DCS strings (a sixel image, a DECRQSS reply) the program sent; their payload is never drawn
        (D-107). A caller that wants to know a cover appeared reads this."""
        return self.stream.dcs_strings

    def text(self):
        with self.lock:
            return "\n".join(self.row_cache.refresh())

    def has(self, needle):
        """True while some row holds `needle`; reads the row cache, so a check costs the changed rows (D-108)."""
        with self.lock:
            return any(needle in line for line in self.row_cache.refresh())

    def _check(self):
        if self.error:
            raise RenderError(f"ptyprobe: the screen stopped rendering: {self.error}")

    def wait(self, pred, timeout, after=0):
        """The stamp of the first chunk (arriving after `after` ns) after which pred(screen) holds;
        None on timeout or when the program exits. Raises RenderError once the renderer stopped on an error, and for a timeout
        while more waits for the program than the terminal holds: what was typed never reached it."""
        end = time.monotonic() + timeout
        with self.changed:
            while True:
                self._check()
                if self.last_stamp >= after and pred(self):
                    return self.last_stamp
                left = end - time.monotonic()
                if left <= 0 and self.unsent:
                    raise RenderError(f"ptyprobe: nothing came within {timeout:g} s, and the program does not read its input: {len(self.unsent)} bytes wait")
                if left <= 0 or not self.alive:
                    return None
                self.changed.wait(left)

    def wait_text(self, needle, timeout, after=0):
        return self.wait(lambda p: p.has(needle), timeout, after)

    def lines_with(self, needle):
        """The rows holding `needle`, as (row, text, attributes): what a queue shows for one track,
        including its colours and the playing marker. From the row cache (D-108)."""
        with self.lock:
            rows = self.row_cache.refresh()
            return [(y, text, self.row_cache.attrs_of(y)) for y, text in enumerate(rows) if needle in text]

    def snapshot_lines(self, needle):
        with self.lock:
            return self.lines_with(needle)

    def wait_lines_change(self, needle, before, timeout, after=0):
        """M3: the stamp of the first chunk after which the rows holding `needle` differ from
        `before` (text or colours): the track becoming the playing one. A spectrum redraw or a
        clock tick elsewhere on screen does not count."""
        return self.wait(lambda p: p.lines_with(needle) != before, timeout, after)

    def wait_quiet(self, quiet_s, timeout):
        """Wait until no output arrived for quiet_s seconds (a settle window); True if it did, False once a window
        can no longer start before `timeout`. Each window waits on the render condition, so new output ends it at
        once and a quiet one ends quiet_s after it began, never on a poll tick (pittacium's handoff 2026-11-19)."""
        end = time.monotonic() + timeout
        with self.changed:
            while time.monotonic() < end:
                self._check()
                before, window = self.bytes_in, time.monotonic() + quiet_s
                while self.bytes_in == before and not self.error and (left := window - time.monotonic()) > 0:
                    self.changed.wait(left)
                self._check()
                if self.bytes_in == before and self.chunks.empty():
                    return True
        return False

    def wait_exit(self, timeout):
        """True once the program exited (reaped here; its wait status in `status`), False while it still runs after
        `timeout` s. Waits on a pidfd, never on a poll tick; `close` then signals nothing (pittacium's handoff, D-106)."""
        if self.exited:
            return True
        if not select.select([self.pidfd], [], [], max(0.0, timeout))[0]:
            return False
        try:
            _, self.status = os.waitpid(self.pid, 0)
        except ChildProcessError:  # the caller reaped it already (b8.py's burst did, before wait_exit existed)
            pass
        self.exited = True
        return True

    def send(self, keys):
        """Write keys, text or bytes; returns the stamp just before the write (the start of a key -> screen time). It does not wait
        for the program: what the terminal has no room for follows as the program reads."""
        at = time.monotonic_ns()
        self._put(keys.encode() if isinstance(keys, str) else bytes(keys))
        return at

    def resize(self, rows, cols):
        """The terminal becomes `rows` x `cols` (T-007): the screen first, then the pty, whose program gets SIGWINCH. Returns
        the stamp just before that, the start of a resize -> redraw time: `wait(..., after=stamp)`. The same size again sends
        no signal (the kernel's rule). The screen keeps its text until the program draws, cut at the new size."""
        with self.changed:
            self.screen.resize(rows, cols)
            self.rows, self.cols = rows, cols
        at = time.monotonic_ns()
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, cols * 10, rows * 20))
        return at

    def close(self, grace=2.0):
        """SIGTERM to the program's process group, SIGKILL after `grace` s, each waited on the pidfd; nothing is
        signalled once the program was reaped (`wait_exit`, or a caller that set `exited`). What the program wrote before
        it ended is read and rendered first (until 0.3.0 a `close` right after the exit lost it: 5 of 20 runs on
        a hybrid notebook, journal 0171)."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if self.exited:
                break
            try:
                os.killpg(self.pid, sig)
            except ProcessLookupError:
                break
            if self.wait_exit(grace):
                break
        with self.changed:
            self.alive = False
            self.changed.notify_all()
        for th in (self.reader, self.renderer):  # bounded: a process that outlived the program may still write to this terminal
            if th is not threading.current_thread():
                th.join(1.0)
        self.done = True
        for fd in (self.fd, self.pidfd, self.wake):
            try:
                os.close(fd)
            except OSError:
                pass
