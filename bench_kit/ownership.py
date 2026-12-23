# SPDX-License-Identifier: GPL-3.0-or-later
"""Is a place this user's own, and a file made there closed to others?

A path under /tmp can be guessed, and whoever makes it first decides what lies there. So the kit asks before it lists,
writes or removes by such a path (the rig's runtime dir, the marks, a corpus), and a log that is not cleaned yet is made
for its owner's eyes only."""
import errno
import grp
import os
import pwd
import stat
from pathlib import Path

NOBODY = 65534  # how a container shows the owner of a directory from outside it


def _alone(gid):
    """A group with no member but this user, or root's own: where every user has a group of its own, new directories are open to
    it. Members stand in two places, the group's list and each user's first group."""
    me = pwd.getpwuid(os.getuid()).pw_name
    try:
        g = grp.getgrgid(gid)
    except KeyError:
        return False
    owner = "root" if gid == 0 else me
    return g.gr_name == owner and not set(g.gr_mem) - {owner, me} and not any(u.pw_gid == gid and u.pw_uid != 0 and u.pw_name != me
                                                                             for u in pwd.getpwall())


def _open(path, st):
    """Can somebody else than its owner write to this directory? An access list shows in the group's bits, and can name anybody."""
    if st.st_mode & 0o002:
        return True
    if not st.st_mode & 0o020:
        return False
    try:
        return bool(os.getxattr(path, "system.posix_acl_access"))
    except OSError:  # none, or a filesystem without them
        return not _alone(st.st_gid)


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
    return not _open(path, st)


def way_in(path):
    """The first directory above `path` that another user could swap, or None: one that belongs to neither this user nor
    root, or one that others can write to and that is not sticky. The path as given is walked, and the one its links lead to."""
    given = Path(os.path.abspath(path))
    for p in dict.fromkeys((*given.parents, *given.resolve().parents)):
        st = os.lstat(p)
        if st.st_uid not in (0, os.getuid(), NOBODY):
            return p
        if stat.S_ISDIR(st.st_mode) and not st.st_mode & stat.S_ISVTX and _open(p, st):
            return p
    return None


def refusal(path, link=False):
    """Why the kit does not write into the directory `path`, which is there; None when it may. `link`: a link of this user's own is
    followed."""
    real = path
    if link and os.path.islink(path) and os.lstat(path).st_uid == os.getuid():
        real = os.path.realpath(path)
    if not mine(real):
        return f"{path} must be a directory of yours{'' if link else ', no link,'} that nobody else can write to"
    above = way_in(path)
    return f"{path} lies under {above}, which another user can change" if above else None


def made(path, mode=0o777):
    """`refusal` for a directory the kit works in, made first when it is missing. This user's own link may lead to it; somebody
    else's is refused before anything is made where it leads."""
    if os.path.islink(path) and os.lstat(path).st_uid != os.getuid():
        return f"{path} is another user's link"
    Path(os.path.realpath(path)).mkdir(mode=mode, parents=True, exist_ok=True)
    return refusal(path, link=True)


def closed(path, flags):
    """An `opener` for `open`: a file that only its owner can read, also when it stood there open to others. Somebody else's file
    or link is refused, before a byte of it is changed, and so is a pipe that nobody reads: it would be waited for."""
    keep = (flags & ~os.O_TRUNC) | os.O_NONBLOCK
    try:
        fd = os.open(path, keep | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        if e.errno != errno.ELOOP or os.lstat(path).st_uid not in (0, os.getuid()):
            raise
        fd = os.open(path, keep, 0o600)
    try:
        os.set_blocking(fd, True)
        st = os.fstat(fd)
        if st.st_uid != os.getuid() and not stat.S_ISCHR(st.st_mode):  # a terminal or /dev/null can be root's
            raise PermissionError(errno.EPERM, "another user's file", str(path))
        if stat.S_ISREG(st.st_mode):
            if st.st_mode & 0o077:
                os.fchmod(fd, 0o600)
            if flags & os.O_TRUNC:
                os.ftruncate(fd, 0)
    except BaseException:
        os.close(fd)
        raise
    return fd


def write_new(path, text, opener=None):
    """`path` with this text as a new file, in place of whatever stood there: a link is replaced, not followed. `opener=closed`
    keeps it to its owner."""
    path = Path(path)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    with open(new, "x", opener=opener) as fh:
        fh.write(text)
    new.replace(path)
