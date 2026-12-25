# SPDX-License-Identifier: GPL-3.0-or-later
"""Text from /proc, read in one place because it need not be UTF-8.

A process names itself with any bytes, and the kernel cuts a name at 15 bytes, in the middle of a letter too. Such a name
stands in `stat`, `status` and `comm`, of any user's process. `Path.read_text()` raises UnicodeDecodeError there, which is
a ValueError, so an `except OSError` around it lets one odd name end a run, or a kill half done. Every text read of /proc
goes through here (tests/test_procfs.py refuses another); each byte that is no UTF-8 reads U+FFFD."""
import os
from pathlib import Path


def text(path):
    """The file's text. OSError as from any read: the process is gone, or is not ours to read."""
    return Path(path).read_bytes().decode("utf-8", "replace")


def environ(proc):
    """What the process at `/proc/PID` was started with: its `NAME=value` entries, as bytes. OSError as from `text`. It is one read, with
    room for all that Linux takes, 6 MB: when the process starts another program between two reads, the second gives nothing and no error,
    and the text ends early. In the moment of such a start there may be none at all."""
    fd = os.open(f"{proc}/environ", os.O_RDONLY)
    try:
        return os.read(fd, 8 << 20).split(b"\0")
    finally:
        os.close(fd)


def lines(content):
    """The lines of a text from /proc. The kernel ends a line with a newline only, and `str.splitlines` ends it at ten more
    characters, which a process may put into its name or into a file's: "x\\x85VmRSS: 1 kB" would read as a line of its own.
    tests/test_procfs.py refuses the other way."""
    out = content.split("\n")
    return out if out[-1] else out[:-1]


def short(name):
    """A program's name as the kernel shows it in `comm`: its first 15 bytes."""
    return str(name).encode("utf-8", "surrogateescape")[:15].decode("utf-8", "replace")
