# SPDX-License-Identifier: GPL-3.0-or-later
"""A corpus's place in the page cache, without root: out of it, in it, and how much of it is there (T-055, D-141).

    evict(corpus)              # every file written back, then dropped from memory (posix_fadvise DONTNEED)
    warm(corpus)               # every file read once
    cached_pct(corpus)         # the share of its bytes in memory now, from util-linux's fincore

A disk read and a memory read of the same file differ by a factor of tens, and nothing in a result said which one a run
made. After reeve's `scan_bench.evict` and its `fincore` reading (reeve's handoff 2026-10-14). `cmdbench.run(cache="cold")`
does it before every launch and records the share.
- Only the corpus: the measured program's own binary and libraries stay in memory. Emptying the whole cache
  (`/proc/sys/vm/drop_caches`) is root's, and takes every other program's files with it.
- A page still being written is not dropped, so each file is synced first. A page some process has mapped is not
  dropped either, and a tmpfs file IS its pages: `cached_pct` after `evict` tells, never assume.
- The drive's own cache is not reached: "cold" means "not in this machine's memory".
"""
import os
import subprocess
from pathlib import Path

COLD_MAX = 1.0    # percent of the corpus in memory at most, for a launch to count as cold
WARM_MIN = 99.0   # and at least, for warm
METRIC = "corpus_cached_pct"
NAMES = frozenset((METRIC,))  # shown by compare and parity, never judged: a condition of the run, not a result
_BATCH = 500      # files per fincore call: a corpus of any size fits the argument list


def files(root):
    """The regular files under `root` (or `root` itself), symlinks not followed."""
    root = Path(root)
    if not root.is_dir():
        return [root]
    return [Path(d) / n for d, _dirs, names in os.walk(root) for n in names
            if not (Path(d) / n).is_symlink() and (Path(d) / n).is_file()]


def evict(root):
    """Write back and drop every file of `root`; returns how many. A file that cannot be opened raises."""
    found = files(root)
    for f in found:
        fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)
    return len(found)


def warm(root):
    """Read every file of `root` once; returns how many."""
    found = files(root)
    for f in found:
        with open(f, "rb", buffering=0) as fh:
            while fh.read(1 << 20):
                pass
    return len(found)


def cached_pct(root):
    """The percent of `root`'s bytes in the page cache; None when it holds no byte."""
    found, res, size = files(root), 0, 0
    for i in range(0, len(found), _BATCH):
        r = subprocess.run(["fincore", "--bytes", "--noheadings", "--raw", "--output", "RES,SIZE", "--", *found[i:i + _BATCH]],
                           capture_output=True, text=True, timeout=300)
        if r.returncode:
            raise RuntimeError(f"pagecache: fincore exit {r.returncode}: {r.stderr.strip()[:200]}")
        for line in r.stdout.splitlines():
            in_memory, whole = line.split()
            res, size = res + int(in_memory), size + int(whole)
    return round(min(100 * res / size, 100.0), 1) if size else None  # RES counts whole pages, SIZE bytes


def put(root, state):
    """`root` made "cold" or "warm": (the share then, None or why it is not that state)."""
    if state not in ("cold", "warm"):
        raise ValueError(f"pagecache: state {state!r} is not cold or warm")
    for _ in range(3):  # a machine short of memory holds some pages for a moment (it moves them), and an eviction passes those by
        (evict if state == "cold" else warm)(root)
        pct = cached_pct(root)
        if pct is None or (pct <= COLD_MAX if state == "cold" else pct >= WARM_MIN):
            break
    if pct is None:
        return pct, "the corpus holds no byte"
    if state == "cold" and pct > COLD_MAX:
        fs = subprocess.run(["stat", "-f", "-c", "%T", str(root)], capture_output=True, text=True).stdout.strip()
        return pct, f"not cold: {pct} % of the corpus is still in memory after its eviction (on {fs or '?'})"
    if state == "warm" and pct < WARM_MIN:
        return pct, f"not warm: only {pct} % of the corpus is in memory after reading it"
    return pct, None
