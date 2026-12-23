# SPDX-License-Identifier: GPL-3.0-or-later
"""Is a place this user's own, and a file made there closed to others?

A path under /tmp can be guessed, and whoever makes it first decides what lies there. So the kit asks before it lists,
writes or removes by such a path (the rig's runtime dir, the marks, a corpus), and a log that is not cleaned yet is made
for its owner's eyes only."""
import grp
import os
import pwd
import stat
from pathlib import Path

NOBODY = 65534  # how a container shows the owner of a directory from outside it


def _mine_alone(gid):
    """A group with no member but this user: where every user has a group of its own, new directories are open to it."""
    try:
        g = grp.getgrgid(gid)
        return g.gr_name == pwd.getpwuid(os.getuid()).pw_name and not set(g.gr_mem) - {g.gr_name}
    except KeyError:
        return False


def mine(path, closed=False):
    """True for a real directory of this user, no link, that nobody else can write to; `closed`: nor read or enter."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return False
    mode = stat.S_IMODE(st.st_mode)
    if closed:
        return not mode & 0o077
    return not mode & 0o002 and (not mode & 0o020 or _mine_alone(st.st_gid))


def way_in(path):
    """The first directory above `path` that another user could swap, or None: one that belongs to neither this user nor
    root, or one that all can write to and that is not sticky. The path as given is walked, and the one its links lead to."""
    given = Path(os.path.abspath(path))
    for p in dict.fromkeys((*given.parents, *given.resolve().parents)):
        st = os.lstat(p)
        if st.st_uid not in (0, os.getuid(), NOBODY):
            return p
        if stat.S_ISDIR(st.st_mode) and st.st_mode & 0o002 and not st.st_mode & stat.S_ISVTX:
            return p
    return None


def closed(path, flags):
    """An `opener` for `open`: a new file that only its owner can read."""
    return os.open(path, flags, 0o600)


def write_new(path, text):
    """`path` with this text as a new file, in place of whatever stood there: a link is replaced, not followed."""
    path = Path(path)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    with open(new, "x") as fh:
        fh.write(text)
    new.replace(path)
