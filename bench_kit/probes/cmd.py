# SPDX-License-Identifier: GPL-3.0-or-later
"""The command probe: run one argv to completion (from bag's bench/bench.py, its spike
S3; archive_tool handoff 2026-10-09). The CLI half of `procstat`: procstat samples a tree that keeps
running; a batch command ends, and its CPU is in the rusage that `wait4` hands back (user + system of
the child and every descendant it reaped: `tar` reaps `xz`).

    r = run(["xz", "-9", "f"], errfile=scratch / "err")
    r.wall_s, r.cpu_pct, max(r.peak_tree_kib, r.maxrss_kib), r.rc, r.err

- Wall time comes from a blocking `wait4`, never from a polling loop (bag's first draft polled with a
  half-second sleep, and every wall time came out as 0.51 s).
- `cpu_pct` is percent of ONE core over the wall time: 3200 = every thread of a 32-thread host busy.
- rusage misses a child that outlives its parent (a daemonizing tool). Such a child is found and named (T-064, D-058):
  the command's environment carries `BENCH_KIT_CMD_RUN=<token>`, which a child inherits through `setsid` and a double
  fork; after the command is reaped, any process of this user still holding the token is in `Result.escaped`
  (comm, pid). It is only reported, never stopped: its CPU and memory are not in the numbers.
- A child that no longer holds the token (it overwrote its environ, as OpenSSH's ControlPersist master does) is found
  too (T-140, D-116, spike S20): this process is a subreaper (`PR_SET_CHILD_SUBREAPER`) for the launch only, so an
  orphan of the command's tree is reparented here, not to `systemd --user`. A child of this process left after GNU
  time is reaped, and not there before, escaped: it joins `escaped` beside the token's finds. A live one is reaped by
  its own pid on a thread when it ends (`REAPERS`); one that already ended is reaped at once and not reported. Never
  `waitpid(-1)`. The bit is process-wide, so a second `run` while one runs in another thread is refused (RuntimeError).
  S20: the floor moved -0.0004 ms on the AMD desktop and +0.0021 ms on the hybrid notebook.
- `floor(n)` times `true` on the same launch path: the launch cost (fork, GNU time, exec, reap) a box adds to every
  wall time. D-053 judges wall against X plus this floor; cmdbench writes it into each CSV's header.
- `peak_tree_kib` is the largest sample of the tree's RSS sum; a run shorter than one sample has 0
  there, so report max(peak_tree_kib, maxrss_kib).
- `maxrss_kib` comes from GNU time (`/usr/bin/time -f %M`, package `time`; `BENCH_KIT_GNU_TIME` overrides), which
  launches the command (D-048, spike S10). A command forked straight from Python carries the driver's pages until
  `exec`, and Linux keeps that high-water mark in the child's `ru_maxrss`: `true` read 18 MB beside a bare driver
  and 223 MB beside one holding 200 MiB (exarch's handoff 2026-10-14). GNU time is a small C program, so its child's
  floor is about 1.6 MB. It costs about 0.3 ms of wall and 0.5 ms of CPU per launch, inside C-13's bar. Its own
  process is left out of the sampled tree. Missing GNU time stops the run (no silent fallback).
"""
import ctypes
import errno
import itertools
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .. import ownership, procfs
from .procstat import Tree

_GNU_TIME = {}
TOKEN = "BENCH_KIT_CMD_RUN"
_seq = itertools.count(1)
_PR_SET_CHILD_SUBREAPER, _PR_GET_CHILD_SUBREAPER = 36, 37  # prctl(2)
_libc = ctypes.CDLL(None, use_errno=True)
_ONE_LAUNCH = threading.Lock()  # the subreaper bit is the process's, not the thread's (D-116)
REAPERS = {}                    # pid -> the thread that reaps an escaped child of this process when it ends

ERR_START, ERR_LINE = 1 << 16, 500  # of a failed command's messages: the bytes read, the characters kept of the first line


def _subreaper(on=None):
    """The process's PR_SET_CHILD_SUBREAPER bit: set it when `on` is given, else read it. OSError on failure."""
    if on is None:
        v = ctypes.c_int(0)
        rc = _libc.prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(v), 0, 0, 0)
    else:
        rc = _libc.prctl(_PR_SET_CHILD_SUBREAPER, ctypes.c_ulong(1 if on else 0), 0, 0, 0)
    if rc != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), "prctl CHILD_SUBREAPER")
    return bool(v.value) if on is None else bool(on)


def own_children():
    """This process's children, from each of its threads' /proc/self/task/<tid>/children (no scan of /proc)."""
    out = set()
    for f in Path("/proc/self/task").glob("*/children"):
        try:
            out.update(int(x) for x in f.read_text().split())
        except (OSError, ValueError):
            continue  # a thread that ended while we looked
    return out


def _stat(pid):
    """(state, comm) of a process from /proc/PID/stat, or None when it is gone."""
    try:
        s = procfs.text(f"/proc/{pid}/stat")
    except OSError:
        return None
    return s[s.rindex(")") + 2:].split()[0], s[s.index("(") + 1:s.rindex(")")]


def _left(pids):
    """Children left after a launch -> [(comm, pid)] of the live ones, each reaped by its own pid on a thread when it
    ends; one that already ended (a zombie) is reaped now and not listed. Never waitpid(-1)."""
    live = []
    for pid in sorted(pids):
        st = _stat(pid)
        if st is None:
            continue
        if st[0] == "Z":
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass
            continue
        live.append((st[1], pid))
        th = threading.Thread(target=_reap, args=(pid,), daemon=True, name=f"bench_kit-reap-{pid}")
        REAPERS[pid] = th
        th.start()
    return live


def _reap(pid):
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass  # someone else reaped it by its pid


def gnu_time():
    """The GNU time binary, checked once per path; RuntimeError naming the package when it is missing."""
    path = os.environ.get("BENCH_KIT_GNU_TIME", "/usr/bin/time")
    if path not in _GNU_TIME:
        try:
            out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
            ok = "GNU" in out.stdout + out.stderr
        except OSError:
            ok = False
        _GNU_TIME[path] = ok
    if not _GNU_TIME[path]:
        raise RuntimeError(f"probes.cmd needs GNU time at {path} (Arch package `time`) to read a command's own peak "
                           "RSS (D-048); install it, or point BENCH_KIT_GNU_TIME at it")
    return path


def _resolve(argv0, cwd, env):
    """FileNotFoundError for a command that cannot run, as Popen raised before GNU time launched it."""
    if "/" in argv0:
        found = Path(cwd or ".", argv0)
        found = str(found) if found.is_file() and os.access(found, os.X_OK) else None
    else:
        found = shutil.which(argv0, path=(env or os.environ).get("PATH", os.defpath))
    if not found:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), argv0)


@dataclass
class Result:
    wall_s: float
    cpu_pct: float        # percent of one core over the wall time
    maxrss_kib: int       # ru_maxrss: the largest single process of the tree
    peak_tree_kib: int    # the largest sample of the tree's RSS sum (0 for a run under one sample)
    rc: int
    err: str              # the first stderr line, for the CSV note of an invalid row
    escaped: list = None  # [(comm, pid)] left running by the command: its token, or reparented here (T-064, T-140)


def survivors(token, proc=None):
    """[(comm, pid)] of this user's processes whose environment holds `TOKEN=token`. Only read."""
    want, uid, out = f"{TOKEN}={token}".encode() + b"\0", os.getuid(), []
    for d in Path(proc or "/proc").glob("[0-9]*"):
        try:
            if d.stat().st_uid != uid or want not in (d / "environ").read_bytes():
                continue
            out.append((procfs.text(d / "comm").strip(), int(d.name)))
        except (OSError, ValueError):
            continue  # gone, or not ours to read
    return sorted(out, key=lambda x: x[1])


def run(argv, cwd=None, env=None, errfile=None, sample_every=0.5):
    """Run argv to completion: wall time from a blocking wait4, rusage CPU of the child tree, the tree's
    RSS sampled on a side thread, the first stderr line when `errfile` is given."""
    timer = gnu_time()
    _resolve(argv[0], cwd, env)
    token = f"{os.getpid()}-{next(_seq)}-{os.urandom(4).hex()}"
    env = {**(env if env is not None else os.environ), TOKEN: token}
    if not _ONE_LAUNCH.acquire(blocking=False):
        raise RuntimeError("probes.cmd.run: another launch is running in this process; the subreaper bit that finds an "
                           "escaped child is the whole process's (D-116), so launches run one at a time")
    try:
        fd, rfile = tempfile.mkstemp(prefix="bench_kit-maxrss-")
        os.close(fd)
        err = open(errfile, "wb", opener=ownership.closed) if errfile else subprocess.DEVNULL
        before = own_children()
        was = _subreaper()
        _subreaper(True)
        try:
            t0 = time.monotonic()
            p = subprocess.Popen([timer, "-f", "%M", "-o", rfile, "--", *argv], cwd=cwd, env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
            tree, stop, peak = Tree(p.pid, skip_root=True), threading.Event(), [0]

            def sampler():
                while not stop.is_set():
                    try:
                        peak[0] = max(peak[0], tree.sample().rss_kib)
                    except OSError:
                        pass
                    stop.wait(sample_every)

            th = threading.Thread(target=sampler, daemon=True)
            th.start()
            _pid, status, ru = os.wait4(p.pid, 0)
            wall = time.monotonic() - t0
            stop.set()
            th.join()
        finally:
            if not was:
                _subreaper(False)
        orphans = _left(own_children() - before - {p.pid})
    finally:
        _ONE_LAUNCH.release()
    p.returncode = os.waitstatus_to_exitcode(status)  # Popen must not wait again
    try:
        report = Path(rfile).read_text(errors="replace").strip().splitlines()
    finally:
        os.unlink(rfile)
    if not report or not report[-1].isdigit():
        raise RuntimeError(f"GNU time wrote no peak RSS for {argv[0]} (exit {p.returncode}): {report}")
    maxrss = int(report[-1])
    killed = re.search(r"terminated by signal (\d+)", " ".join(report[:-1]))
    rc = -int(killed.group(1)) if killed else p.returncode  # the command's own signal, as wait4 gave it before
    first = ""
    if errfile:
        err.close()
        try:
            with open(errfile, "rb") as fh:
                first = fh.read(ERR_START).decode(errors="replace").strip().splitlines()[0][:ERR_LINE]
        except (OSError, IndexError):
            pass
    cpu = (ru.ru_utime + ru.ru_stime) / wall * 100 if wall > 0 else 0.0
    found = {pid: comm for comm, pid in survivors(token)}
    found.update({pid: comm for comm, pid in orphans if pid not in found})
    return Result(wall, cpu, maxrss, peak[0], rc, first, sorted(((c, p) for p, c in found.items()), key=lambda x: x[1]))


def floor(n=10, cwd=None, env=None):
    """The box's launch cost on this path: `true` run n times -> {"n", "wall_ms", "cpu_ms"} (medians). D-053's wall bar
    is X plus this floor (spike S11: 0.5 ms on the workstation, 1.0 on the AMD desktop, 1.6 on the old notebook)."""
    if n < 1:
        raise ValueError("floor: n >= 1")
    walls, cpus = [], []
    for _ in range(n):
        r = run(["true"], cwd=cwd, env=env)
        if r.rc:
            raise RuntimeError(f"floor: `true` exited {r.rc}")
        walls.append(r.wall_s * 1000)
        cpus.append(r.cpu_pct * r.wall_s / 100 * 1000)
    walls.sort()
    cpus.sort()
    mid = lambda v: (v[(len(v) - 1) // 2] + v[len(v) // 2]) / 2  # noqa: E731
    return {"n": n, "wall_ms": round(mid(walls), 3), "cpu_ms": round(mid(cpus), 3)}
