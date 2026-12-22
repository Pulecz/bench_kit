# SPDX-License-Identifier: GPL-3.0-or-later
"""Write `<log>.screens.json` for each bubbletea byte log here: the screens libvterm (neovim's terminal library, a
second emulator) shows for it at 120x30, the expected values of the probe's libvterm tests (D-117, D-118).
- `bubbletea_s4.log`: a terminal build tool (Go, bubbletea v2.0.8) scrolling a build log by `CSI Pn S`.
- `bubbletea_s4_cbt.log`: the same tool with Down and Up pressed between frames (2026-12-01, 31,821 bytes as recorded).
  In both, the home directory, the project's name and every package's name are replaced by others of the same length, and
  commit hashes in versions by zeros. The second has its last
  37 bytes cut (the exit: `CSI > 4 m`, `CSI = 0;1 u`, CR LF LF, `CSI ? 1049 l`, `CSI ? 25 h`, `CSI ? 2004 l`), as
  bubbletea_s4.log ends before the exit: pyte has no alternate screen, so the probe keeps the last frame where
  libvterm returns to the main screen. Its status row moves by `CSI Z` (CBT) at byte 28445, after `CSI ? 5 W`
  (DECST8C) at byte 44.
Checkpoints: just before each `CSI Pn S` and each tab move, REP, HPA or DECST8C; just before the first ESC at or after
every 1024th byte; at every ESC where the last row changed since the ESC before it (each status-line change); and
the end. Each stores the sha256 of the 30 rows (right-stripped, joined by newlines); the end stores the rows.
Needs libvterm.so.0 (Arch's libvterm, 0.3.3 on 2026-12-01); the tests do not.
    python -I bubbletea_s4_screens.py [LOG ...]   (default: both logs)"""
import ctypes
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROWS, COLS = 30, 120
LOGS = ("bubbletea_s4.log", "bubbletea_s4_cbt.log")


class Rect(ctypes.Structure):
    _fields_ = [("start_row", ctypes.c_int), ("end_row", ctypes.c_int), ("start_col", ctypes.c_int),
                ("end_col", ctypes.c_int)]


def fixed(data):
    """The checkpoints that do not depend on the screen."""
    return ({m.start() for m in re.finditer(rb"\x1b\[\d*S|\x1b\[\d*[IZb`]|\x1b\[\?5W", data)}
            | {data.index(b"\x1b", k) for k in range(1024, len(data), 1024) if b"\x1b" in data[k:]}
            | {len(data)})


def digest(rows):
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def libvterm():
    v = ctypes.CDLL("libvterm.so.0")
    v.vterm_new.restype = ctypes.c_void_p
    v.vterm_new.argtypes = [ctypes.c_int, ctypes.c_int]
    v.vterm_set_utf8.argtypes = [ctypes.c_void_p, ctypes.c_int]
    v.vterm_input_write.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    v.vterm_obtain_screen.restype = ctypes.c_void_p
    v.vterm_obtain_screen.argtypes = [ctypes.c_void_p]
    v.vterm_screen_reset.argtypes = [ctypes.c_void_p, ctypes.c_int]
    v.vterm_screen_enable_altscreen.argtypes = [ctypes.c_void_p, ctypes.c_int]
    v.vterm_screen_get_text.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, Rect]
    v.vterm_screen_get_text.restype = ctypes.c_size_t
    v.vterm_output_read.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    v.vterm_free.argtypes = [ctypes.c_void_p]
    return v


def screens(v, data):
    vt = v.vterm_new(ROWS, COLS)
    v.vterm_set_utf8(vt, 1)
    screen = v.vterm_obtain_screen(vt)
    v.vterm_screen_enable_altscreen(screen, 1)
    v.vterm_screen_reset(screen, 1)
    drain = ctypes.create_string_buffer(65536)  # the replies to the program's queries, read and dropped
    text = ctypes.create_string_buffer(4 * COLS + 8)

    def row(r):
        n = v.vterm_screen_get_text(screen, text, len(text), Rect(r, r + 1, 0, COLS))
        return text.raw[:n].decode().rstrip()

    keep = fixed(data)
    out, at, last, rows = [], 0, row(ROWS - 1), []
    for cp in sorted(keep | {m.start() for m in re.finditer(rb"\x1b", data)}):
        v.vterm_input_write(vt, data[at:cp], cp - at)
        v.vterm_output_read(vt, drain, len(drain))
        at = cp
        status = row(ROWS - 1)
        if cp in keep or status != last:
            rows = [row(r) for r in range(ROWS)]
            out.append([cp, digest(rows)])
        last = status
    v.vterm_free(vt)
    return out, rows


def main(logs):
    v = libvterm()
    for log in logs:
        data = (HERE / log).read_bytes()
        out, rows = screens(v, data)
        doc = {"log": log, "bytes": len(data), "rows": ROWS, "cols": COLS, "oracle": "libvterm 0.3.3",
               "checkpoints": out, "end": rows}
        (HERE / log.replace(".log", ".screens.json")).write_text(json.dumps(doc, indent=1) + "\n")
        print(f"{log}: {len(out)} checkpoints over {len(data)} bytes")


if __name__ == "__main__":
    main(sys.argv[1:] or LOGS)
