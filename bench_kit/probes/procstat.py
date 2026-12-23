# SPDX-License-Identifier: GPL-3.0-or-later
"""CPU and memory of a contender's process tree, read from /proc (from unda (music_player)
bench/probes/procstat.py, its journal 0158).

  tree = Tree(root_pid, extra_names=("cava",), rt=RT)   # the root, its descendants, and helpers
  a = tree.sample(); time.sleep(30); b = tree.sample()
  cpu_pct(a, b)        # percent of ONE core over the window (100 = a core fully busy)
  b.rss_kib, b.pss_kib # resident set; proportional set (shared pages split between sharers)
  hidden(a, b)         # what happened between the two that neither shows: a memory peak, a child that came and went

A process that exits during the window keeps the time it used in it, through its parent's
cutime/cstime (counted once it is reaped). Helpers that are not descendants (cava, started by
rmpc through a shell that exits; a D-Bus-activated service) are matched by name, but only among
processes whose environment carries the rig's token (BENCH_KIT_RT=<RT>), so the owner's own
processes never count.

Resolution (C-14, T-040, D-127; `bench_kit/known.py` holds both against known work):
- CPU: /proc counts in ticks of 10 ms, user and system time each rounded down, so one process is known to 2 ticks: a
  window of 2 s gives it within 1 point, 1 s within 2.
- The moment (T-177, D-148): finding the tree means a walk of the whole of /proc, tens of ms on a loaded box. The counts are
  read again after it, for the tree's own processes only, and `at` is the middle of that read (`timed`).
- Memory: a sample sees one moment. The kernel keeps each process's own high-water mark (VmHWM), so a peak between two
  samples is missed by `rss_kib` but not unseen: `hidden` gives its size. A child that ended between two samples
  leaves only its page faults in its parent's count: `hidden` says so, as what it held after it was last seen, if it
  ever was, is not known.
"""
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import procfs

HZ = os.sysconf("SC_CLK_TCK")
TRIES = 5


def _stat(pid):
    """(ppid, utime+stime, cutime+cstime, comm, minflt, cminflt), times in clock ticks, or None if gone."""
    try:
        raw = procfs.text(f"/proc/{pid}/stat")
    except OSError:
        return None
    name = raw[raw.index("(") + 1:raw.rindex(")")]
    f = raw[raw.rindex(")") + 2:].split()
    return int(f[1]), int(f[11]) + int(f[12]), int(f[13]) + int(f[14]), name, int(f[7]), int(f[8])


def _kib(pid, path, key):
    try:
        for line in procfs.lines(procfs.text(f"/proc/{pid}/{path}")):
            if line.startswith(key):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def _status_kib(pid):
    """(VmRSS, VmHWM) of one read of /proc/PID/status, so the mark is never below the size; (0, 0) when it is gone."""
    got = {}
    try:
        for line in procfs.lines(procfs.text(f"/proc/{pid}/status")):
            if line.startswith(("VmRSS:", "VmHWM:")):
                got[line[:5]] = int(line.split()[1])
    except OSError:
        pass
    return got.get("VmRSS", 0), got.get("VmHWM", 0)


def _carries(pid, needle):
    try:
        return needle in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return False


def timed(read, n):
    """(the middle of the read, what `read()` gave) for a read of `n` processes or threads. When the scheduler takes the cpu
    away in the middle of it the counts are of two moments, so a read that took too long is done again: the shortest of
    TRIES stands."""
    best = None
    for _ in range(TRIES):
        t0 = time.monotonic()
        got = read()
        took = time.monotonic() - t0
        if best is None or took < best[0]:
            best = took, t0 + took / 2, got
        if took < 0.001 + 0.0001 * n:
            break
    return best[1:]


@dataclass
class Sample:
    at: float
    ticks: dict = field(default_factory=dict)  # pid -> own + reaped children's ticks
    stat: dict = field(default_factory=dict)   # pid -> (its parent, own ticks, reaped children's ticks)
    rss_kib: int = 0
    pss_kib: int = 0
    names: list = field(default_factory=list)
    mem: dict = field(default_factory=dict)     # pid -> (comm, VmRSS, VmHWM) in KiB; VmHWM: its largest RSS so far
    faults: dict = field(default_factory=dict)  # pid -> (its own minor faults, those of the children it reaped)


class Tree:
    def __init__(self, root, extra_names=(), rt=None, skip_root=False):
        self.root = root
        self.skip_root = skip_root  # a launcher at the root (GNU time in probes.cmd) is not the measured tree
        self.extra = set(extra_names)
        self.needle = f"BENCH_KIT_RT={rt}".encode() if rt else None

    def pids(self):
        stats = {}
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                s = _stat(int(p.name))
                if s:
                    stats[int(p.name)] = s
        kids = {}
        for pid, (ppid, *_rest) in stats.items():
            kids.setdefault(ppid, []).append(pid)
        out, todo = set(), [self.root] if self.root in stats else []
        while todo:
            pid = todo.pop()
            out.add(pid)
            todo.extend(kids.get(pid, []))
        if self.skip_root:
            out.discard(self.root)
        if self.extra and self.needle:
            out.update(pid for pid, s in stats.items() if s[3] in self.extra and _carries(pid, self.needle))
        return {pid: stats[pid] for pid in out}

    def sample(self):
        tree = self.pids()  # the walk: slow on a loaded box, so what it read is not of one moment
        at, stats = timed(lambda: again(tree), len(tree))
        s = Sample(at=at)
        for pid, (ppid, own, reaped, name, minflt, cminflt) in stats.items():
            s.ticks[pid] = own + reaped
            s.stat[pid] = (ppid, own, reaped)
            s.faults[pid] = (minflt, cminflt)
            s.mem[pid] = (name, *_status_kib(pid))
            s.rss_kib += s.mem[pid][1]
            s.pss_kib += _kib(pid, "smaps_rollup", "Pss:")
            s.names.append(name)
        return s


def again(pids):
    """`Tree.pids()`'s answer read once more, without the walk; a process that ended since is left out."""
    return {pid: st for pid in pids if (st := _stat(pid))}


def used(a, b):
    """(ticks of the processes in `b`, ticks of those that ended) between two {pid: (parent, own, reaped, ...)}. A pid only
    in `b` started in the window and counts from 0. A pid only in `a` is gone: its whole life's time went into its
    parent's reaped ticks, so what it had used by `a` is taken off again. Until 0.3.0 it was not, and a child that ended
    in the window added the CPU it had used before it (C-14, journal 0168)."""
    own = sum(st[1] - (a[pid][1] if pid in a else 0) for pid, st in b.items())
    before = dict.fromkeys(b, 0)  # pid -> what its descendants that are gone had used by `a`
    for pid, st in a.items():
        if pid in b:
            continue
        up = st[0]
        while up in a and up not in b:
            up = a[up][0]
        if up in b:
            before[up] += st[1] + st[2]
    ended = sum(max(0, st[2] - (a[pid][2] if pid in a else 0) - before[pid]) for pid, st in b.items())
    return own, ended


def cpu_pct(a, b):
    """Percent of one core used between two samples of the same tree, by what is there and by what ended."""
    return 100.0 * sum(used(a.stat, b.stat)) / HZ / (b.at - a.at)


def hidden(*samples):
    """What lies between consecutive samples of one tree and shows in none of them, or {} when nothing does:
    {"peak_kib": the largest rise of one process's high-water mark above its samples, "by": its comm, "children_ended":
    the number of windows in which a child was reaped, whose memory after the last sample that saw it is not known}.

    A rise counts from 1 MiB and 1 % of the largest sampled tree (C-13's bar for RSS). The mark never falls, so a peak
    below an earlier, larger one of the same process is not seen; one before the first sample is not in the window."""
    worst, by, ended = 0, "", 0
    floor = max(1024, 0.01 * max((s.rss_kib for s in samples), default=0))
    for a, b in zip(samples, samples[1:]):
        for pid, (name, rss, hwm) in b.mem.items():
            _n, rss_a, hwm_a = a.mem.get(pid, (name, 0, 0))
            rise = hwm - max(rss, rss_a, hwm_a)
            if rise >= floor and rise > worst:
                worst, by = rise, name
        # a reaped child's page faults join its parent's count, and no program runs without any
        ended += any(kids > a.faults.get(pid, (0, 0))[1] for pid, (_own, kids) in b.faults.items())
    return {**({"peak_kib": worst, "by": by} if worst else {}), **({"children_ended": ended} if ended else {})}
