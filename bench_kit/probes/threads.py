# SPDX-License-Identifier: GPL-3.0-or-later
"""CPU per thread and memory per mapping of a process tree (from unda's bench/threads.py, its T-121 to
T-123; bench_kit T-004): which thread burns the time a whole-tree CPU figure reports, and which
mapping holds the memory.

    tree = procstat.Tree(pid)
    rows = window(tree, 10)       # [(process/thread comm, % of ONE core)], largest first
    mem = mappings(tree.pids())   # PSS by mapping: heap, anonymous, each file
"""
import os
import time
from collections import defaultdict
from pathlib import Path

from ..rig import comm
from .procstat import again, timed, used

HZ = os.sysconf("SC_CLK_TCK")


def _tids(pid):
    try:
        return os.listdir(f"/proc/{pid}/task")
    except OSError:
        return []


def thread_ticks(pids):
    """{(tid, "process/thread"): utime + stime ticks} over every thread of `pids`; a thread that exits
    between two samples simply drops out."""
    out = defaultdict(int)
    for pid in pids:
        for tid in _tids(pid):
            try:
                name = Path(f"/proc/{pid}/task/{tid}/comm").read_text().strip()
                f = Path(f"/proc/{pid}/task/{tid}/stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            out[(tid, f"{comm(pid)}/{name}")] += int(f[11]) + int(f[12])  # utime, stime
    return out


def _read(tree):
    """(the moment, {pid: stat}, `thread_ticks`) of the tree, both counts from one read after the walk (T-177)."""
    pids = tree.pids()
    at, (procs, ticks) = timed(lambda: (again(pids), thread_ticks(pids)), sum(len(_tids(p)) for p in pids))
    return at, procs, ticks


def window(tree, secs=10.0):
    """[(process/thread, % of one core)] over `secs`, largest first; threads of the same name add up. The rows add up to
    the tree's own figure: a thread or process that started in the window counts from 0, and the time of those that ended
    in it, whose names are gone, stands as `<process>/(ended threads)` and `(ended processes)` (C-14; until 0.3.0 both
    were left out in silence)."""
    t0, was, a = _read(tree)
    time.sleep(secs)
    t1, now, b = _read(tree)
    before = {tid: v for (tid, _name), v in a.items()}
    per, live = defaultdict(float), defaultdict(lambda: [0, 0])  # pid -> [ticks, threads] of the threads that are there
    owner = {tid: pid for pid in now for tid in _tids(pid)}
    for (tid, name), v in b.items():
        spent = v - before.get(tid, 0)
        per[name] += spent
        live[owner.get(tid)][0] += spent
        live[owner.get(tid)][1] += 1
    for pid, st in now.items():
        spent, n = live[pid]
        rest = st[1] - (was[pid][1] if pid in was else 0) - spent
        if rest > 2 * (n + 1):  # each count is rounded down by up to 2 ticks
            per[f"{st[3]}/(ended threads)"] += rest
    ended = used(was, now)[1]
    if ended > 2:
        per["(ended processes)"] += ended
    return sorted(((k, v / HZ / (t1 - t0) * 100) for k, v in per.items()), key=lambda kv: -kv[1])


def mappings(pids, top=18):
    """PSS (KiB) of `pids` by mapping, from /proc/<pid>/smaps: {total_kib, threads, split (Pss_Anon /
    Pss_File / Pss_Shmem), largest_anon [(size, pss)], by_name [(name, kib)] largest first}. A malloc
    arena is a 64 MiB reservation (one per busy thread), a big allocation its own mapping."""
    by, split, anon = defaultdict(int), defaultdict(int), []
    for pid in pids:
        try:
            lines = Path(f"/proc/{pid}/smaps").read_text().splitlines()
            roll = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
        except OSError:
            continue
        name, size = None, 0
        for line in lines:
            f = line.split()
            if not f:
                continue
            if "-" in f[0] and len(f) >= 5 and not f[0].endswith(":"):
                path = " ".join(f[5:]) if len(f) > 5 else ""
                name = path.rsplit("/", 1)[-1] if path.startswith("/") else (path or "[anonymous]")
            elif f[0] == "Size:":
                size = int(f[1])
            elif f[0] == "Pss:" and name:
                by[name] += int(f[1])
                if name == "[anonymous]":
                    anon.append((size, int(f[1])))
        for line in roll:
            f = line.split()
            if f and f[0] in ("Pss_Anon:", "Pss_File:", "Pss_Shmem:"):
                split[f[0].rstrip(":")] += int(f[1])
    threads = sum(len(os.listdir(f"/proc/{pid}/task")) for pid in pids if os.path.isdir(f"/proc/{pid}/task"))
    return {"total_kib": sum(by.values()), "threads": threads, "split": dict(split),
            "largest_anon": sorted(anon, key=lambda a: -a[1])[:10],
            "by_name": sorted(by.items(), key=lambda kv: -kv[1])[:top]}
