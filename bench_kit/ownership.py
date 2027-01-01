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

from . import procfs

NOBODY = 65534  # how a container shows every owner from outside it, root too; on a machine of its own an account like any other
LINKS, SHARED = ("/", "/dev", "/var"), ("/tmp", "/var/tmp", "/dev/shm")  # the system's own places: which hold links, which are open to all
_DIR = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW  # a handle of a directory, no link, that need not be readable


def _alone(gid):
    """A group with no member but this user, or root's own: where every user has a group of its own, new directories are open to
    it. Members stand in two places, the group's list and each user's first group."""
    try:
        g = grp.getgrgid(gid)
        me = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:  # a group or a user without a name, as in some containers: nobody can say who else is in it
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


def _all_known():
    """Does this process see every account by its own number? In a container it does not."""
    try:
        return sum(int(line.split()[2]) for line in procfs.lines(procfs.text("/proc/self/uid_map"))) >= 0xffffffff
    except OSError:  # a kernel without user namespaces
        return True


def _one_of(st, places):
    """Is it one of these directories, under whatever name it was reached?"""
    for p in places:
        try:
            if os.path.samestat(st, os.stat(p)):
                return True
        except OSError:  # there is none here
            pass
    return False


def _on_proc(st):
    """Does it lie on /proc? Where none is mounted, `/proc` is a directory of the disk and holds no `self`."""
    try:
        return st.st_dev == os.stat("/proc/self/").st_dev
    except OSError:
        return False


def _stranger(st, at):
    """Is the directory `at`, or a link in it, of neither this user nor root? In a container NOBODY is everybody from outside, root and
    another user alike. That nobody but the owner can write to a directory says nothing there, since the owner may be the stranger. So a
    link of NOBODY counts as root's only in the system's own places, and so does a directory that others can write to (D-180). Below a
    directory that others can write to, whichever it is, anybody can have made one and closed it since, so there it is a stranger's in
    any case (D-181, D-184)."""
    if st.st_uid in (0, os.getuid()):
        return False
    if st.st_uid != NOBODY or _all_known():
        return True
    if stat.S_ISLNK(st.st_mode):
        holder = os.stat(at)
        return not (_on_proc(holder) or _one_of(holder, LINKS)) or _open(at, holder)
    return not _one_of(st, SHARED) and (_open(at, st) or any(_open(p, os.stat(p)) for p in at.parents))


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
    """The first place on the way to `path` that another user could swap, or None: a directory or a link that belongs to neither
    this user nor root, or a directory that others can write to and that is not sticky. The way is walked as the kernel walks it, one
    name after the other and through every link, so a link that leads to a link is seen in between. What is not there yet ends it."""
    names, at, links = list(reversed(Path(os.getcwd(), path).parts[1:])), Path("/"), 0
    while names:
        st, name = os.lstat(at), names.pop()
        if _stranger(st, at) or name != ".." and not st.st_mode & stat.S_ISVTX and _open(at, st):
            return at
        if name == "..":  # no name to swap in there
            at = at.parent
            continue
        entry = at / name
        try:
            st = os.lstat(entry)
        except FileNotFoundError:
            return None
        if not stat.S_ISLNK(st.st_mode):
            at = entry
            continue
        if _stranger(st, at):
            return entry
        links += 1
        if links > 40:  # the kernel's own limit
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
        to = Path(os.readlink(entry))
        at = Path("/") if to.is_absolute() else at
        names += reversed(to.parts[1:] if to.is_absolute() else to.parts)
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


def made(path, mode=0o777, link=True):
    """`refusal` for a directory the kit works in, made first when it is missing. The way there is asked about before each directory is
    made, so nothing is left where somebody else's link leads. `link`: this user's own link may stand in its place."""
    if os.path.islink(path) and os.lstat(path).st_uid != os.getuid():
        return f"{path} is another user's link"
    real = Path(os.path.realpath(path) if link else os.path.abspath(path))
    for p in (path, *reversed([p for p in (real, *real.parents) if not os.path.lexists(p)])):
        if above := way_in(p):
            return f"{path} lies under {above}, which another user can change"
        if p is not path:
            try:
                os.mkdir(p, mode if p == real else 0o777)
            except FileExistsError:  # somebody was faster: the next look says who
                pass
    return refusal(path, link=link)


def closed(path, flags):
    """An `opener` for `open`: a file that only its owner can read, also when it stood there open to others. Somebody else's file
    or link is refused, before a byte of it is changed, and so is a pipe that nobody reads: it would be waited for."""
    return _asked(path, flags, 0o600)


def own(path, flags):
    """`closed` for a result, which others may read: the same is refused, and the mode is the usual one, or stays. A file of root's that
    this user may write to is no stranger's: a mounted disk can show every file as root's."""
    return _asked(path, flags, 0o666)


def _names(text):
    """The names of a path, the last one first. One that ends in a slash, or has no name at all, is a directory: `.` in it."""
    names = [n for n in text.split("/") if n]
    return ["."] * (not names or text.endswith("/")) + names[::-1]


def _walked(path, flags, mode):
    """`path` opened as the kernel opens it, one name after the other, but each link on the way, in the middle too, is held by a handle, asked
    for its owner and followed by that handle: a name that is given to something else meanwhile changes nothing (D-176)."""
    names, links, at = _names(path), 0, os.open("/" if path.startswith("/") else ".", _DIR)
    try:
        while True:
            name = names.pop()
            how = _DIR if names else flags | os.O_NOFOLLOW
            try:
                fd = os.open(name, how, mode, dir_fd=at)
            except OSError as e:
                if e.errno not in (errno.ELOOP, errno.ENOTDIR):  # what a link says to a file's flags, and to a directory's
                    raise
                link = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=at)
                try:
                    st, links = os.fstat(link), links + 1
                    if not stat.S_ISLNK(st.st_mode):
                        raise
                    if _stranger(st, f"/proc/self/fd/{at}"):
                        raise PermissionError(errno.EPERM, "another user's link") from None
                    if links > 40:  # the kernel's own limit
                        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP)) from None
                    if _on_proc(st):  # /dev/fd/63: a link of the kernel's, whose text is no path
                        fd = os.open(name, how & ~os.O_NOFOLLOW, mode, dir_fd=at)
                    else:
                        to = os.readlink("", dir_fd=link)
                        names += _names(to)
                        if not to.startswith("/"):
                            continue
                        fd = os.open("/", _DIR)
                finally:
                    os.close(link)
            if not names:
                return fd
            os.close(at)
            at = fd
    except OSError as e:
        e.filename = path  # the whole of it, not the one name
        raise
    finally:
        os.close(at)


def _asked(path, flags, mode):
    keep, ours = (flags & ~os.O_TRUNC) | os.O_NONBLOCK, (os.getuid(),) if mode == 0o600 else (0, os.getuid())
    fd = _walked(os.fsdecode(path), keep, mode)
    try:
        os.set_blocking(fd, True)
        st = os.fstat(fd)
        if st.st_uid not in ours and not stat.S_ISCHR(st.st_mode):  # a terminal or /dev/null can be root's
            raise PermissionError(errno.EPERM, "another user's file", str(path))
        if stat.S_ISREG(st.st_mode):
            if mode == 0o600 and st.st_mode & 0o077:
                os.fchmod(fd, 0o600)
            if flags & os.O_TRUNC:
                os.ftruncate(fd, 0)
    except BaseException:
        os.close(fd)
        raise
    return fd


def close(path):
    """The directory `path` closed to everybody but its owner, this user, by a handle: a name put in its place meanwhile is not changed.
    Nothing in it is touched. False when it stays open, as on a disk that keeps no modes."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid == os.getuid() and os.fstat(fd).st_mode & 0o077:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    return mine(path, closed=True)


def planted(path):
    """Why nothing in the directory `path` is to be trusted although it is this user's and closed: a name in it that another user put
    there while it was open to others, a link above all, or a directory that others can write to still: what lies deeper came by one
    of these names. None when there is none."""
    for name in os.listdir(path):
        entry = os.path.join(path, name)
        try:
            st = os.lstat(entry)
            if st.st_uid not in (0, os.getuid()):
                return f"{path} holds {name!r}, which another user put there"
            if stat.S_ISDIR(st.st_mode) and _open(entry, st):
                return f"{path} holds {name!r}, a directory that others can write to: look what lies there, then `chmod go-w` it"
        except FileNotFoundError:  # gone since
            pass
    return None


def write_own(path, text):
    """`path` with this text, through `own`."""
    with open(path, "w", opener=own) as fh:
        fh.write(text)


def write_new(path, text, opener=None):
    """`path` with this text as a new file, in place of whatever stood there: a link is replaced, not followed. `opener=closed`
    keeps it to its owner."""
    path = Path(path)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    with open(new, "x", opener=opener) as fh:
        fh.write(text)
    new.replace(path)
