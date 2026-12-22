# SPDX-License-Identifier: GPL-3.0-or-later
"""The in-run monitor: foreign busy cores per L3 domain while a run is measured (D-026; DESIGN 12a; T-022).

    mon = Monitor(roots=rig.our_pids())   # this process's tree is always ours; add a rig's daemons
    mon.start()
    a = mon.mark(); ...the run...; vals = mon.window(a, mon.mark())   # {metric: cores}
    mon.stop()

The owner during a long run (2026-10-10): "Shouldn't there be some monitor?" Marks (D-022) see only the
sessions that cooperate; this sees everything. Once a second, and at every `mark()`, it reads per-cpu busy time from
/proc/stat (user, nice, system, irq, softirq, steal: 0.2 ms, S2 part A) and the time of our own processes: the roots,
this process, and every descendant, walked through /proc/<pid>/task/<tid>/children (no scan of all of /proc, which
cost S2 7-11 ms a sample). A process's own time is split across the L3 domains by where its threads last ran (stat
field 39). Foreign = a domain's busy time minus ours, floored at 0.
- Reaped time is counted once (`account`; fixed in 0.2.8, journal 0018). A child's time moves into its reaper's
  `cutime` when it is reaped; 0.2.7 counted that jump on top of the time already counted while the child ran, so
  every window that closed after a reap (each cmdbench launch, chunk, queue step) read foreign too low, often 0
  (2026-10-11). Now the reaper's jump first takes over what was counted for the vanished processes it
  reaped (through vanished parents: timeout reaping sh, python reaping timeout), in their domains, and only the rest,
  the tail since they were last seen, is new; a child born and reaped between two readings goes to the reaper's
  domain. A process that left the tree and was reaped elsewhere keeps what was counted while it was ours.
- Own domains: every L3 domain that meets `cpus` (default: the first root's affinity, or this process's); other: the
  rest. A box with one L3 domain (or none listed) has no `other` metrics.
- Per window: `foreign_own_l3_mean` / `_peak` and `foreign_other_l3_mean` / `_peak`, in cores. The mean is exact
  between the two marks; the peak is the largest whole tick (about a second) inside the window (S2: a 4.3-core burst
  read as 0.08 over a run's mean), or the mean when no whole tick fits. A window under a second is coarse: /proc/stat
  counts hundredths of a second.
- A run pinned to some threads of its cores also gets `foreign_sibling_mean` / `_peak`: foreign cores on the SMT
  siblings of `cpus`, a part of the own L3's figure, never beside it. Spike S12 (2026-10-15): a busy sibling cost the timed
  command 62 to 114 %, a busy other core 0 to 2 %, and the own-L3 figure says 1.0 for both (T-060).
- Recorded and shown, never deciding (D-021), and no process names, ever. A window whose own-L3 mean is over BUSY_BAR is
  marked busy where it is shown (D-143; S2 part B, two L3 domains: 1 foreign core on the run's L3 domain cost it +3.8 %, 2 cores
  +6.6 %, 4 cores +13.6 %). On a box with one L3 domain that is every core; the bar was not measured on such a box.
- Counted foreign although ours: a process that left our tree (a daemon that forked twice, now under init), and a rig
  started by another process unless its pids are in `roots` (`Rig.our_pids()`).
"""
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .. import loadcheck
from ..rig import ccds, format_cpus, parse_cpus

HZ = os.sysconf("SC_CLK_TCK")
METRICS = (("foreign_own_l3_mean", "cores"), ("foreign_own_l3_peak", "cores"),
           ("foreign_other_l3_mean", "cores"), ("foreign_other_l3_peak", "cores"),
           ("foreign_sibling_mean", "cores"), ("foreign_sibling_peak", "cores"))
NAMES = frozenset(m for m, _ in METRICS)
BUSY_BAR = loadcheck.BAR  # foreign cores on the run's own L3 domain, its mean (D-143): the load check's bar (D-093)


def cpu_busy(text=None):
    """{cpu: busy ticks} from /proc/stat (or `text`): user, nice, system, irq, softirq, steal."""
    out = {}
    for line in (Path("/proc/stat").read_text() if text is None else text).splitlines():
        if line.startswith("cpu") and line[3:4].isdigit():
            f = line.split()
            v = [int(x) for x in f[1:9]]
            out[int(f[0][3:])] = v[0] + v[1] + v[2] + v[5] + v[6] + v[7]
    return out


def domains():
    """The L3 domains as cpu sets, the larger cache first; one domain of every cpu when sysfs lists fewer than two."""
    found = ccds()
    if len(found) >= 2:
        return [parse_cpus(k) for k in sorted(found, key=lambda k: (-found[k], min(parse_cpus(k))))]
    return [set(cpu_busy())]


def siblings(cpus):
    """The SMT siblings of `cpus` that are not in `cpus`: empty for whole cores, and on a box without SMT."""
    out = set()
    for c in cpus:
        try:
            out |= parse_cpus(Path(f"/sys/devices/system/cpu/cpu{c}/topology/thread_siblings_list").read_text().strip())
        except OSError:
            pass
    return out - set(cpus)


def _stat(path):
    """(utime + stime, cutime + cstime, last cpu, parent pid) from a stat file, or None when it is gone."""
    try:
        raw = Path(path).read_text()
    except OSError:
        return None
    f = raw[raw.rindex(")") + 2:].split()
    return int(f[11]) + int(f[12]), int(f[13]) + int(f[14]), int(f[36]), int(f[1])


def _tids(pid):
    try:
        return [int(t) for t in os.listdir(f"/proc/{pid}/task")]
    except OSError:
        return []


def tree(roots):
    """`roots` and every descendant, through each thread's `children` file."""
    out, todo = set(), list(roots)
    while todo:
        pid = todo.pop()
        if pid in out:
            continue
        out.add(pid)
        for tid in _tids(pid):
            try:
                todo += [int(c) for c in Path(f"/proc/{pid}/task/{tid}/children").read_text().split()]
            except OSError:
                pass
    return out


def split(total, thread_ticks, last_cpu, dom_of):
    """A process's tick delta `total` per domain: in proportion to its threads' deltas {domain: ticks}, or all to the
    domain of `last_cpu` when no thread moved (a reaped child's time, a thread that exited)."""
    moved = sum(thread_ticks.values())
    if moved <= 0:
        return {dom_of.get(last_cpu, 0): total}
    return {d: total * t / moved for d, t in thread_ticks.items()}


def _add(attr, d, ticks):
    attr[d] = attr.get(d, 0) + ticks


def account(prev, now, dom_of):
    """One reading of our processes, reaped time counted once (0.2.8). `prev`: {pid: (own, kids, ppid, attr)} from
    the last reading, `attr` the ticks given to each domain so far; `now`: {pid: (own, kids, ppid, last cpu, threads)}
    for the live tree, `own` = utime + stime, `kids` = cutime + cstime, `threads` = {domain: ticks its threads moved}.
    Returns (the new state, {domain: ticks} of vanished processes nobody live in the tree reaped, kept as ours).
    Our ticks per domain = the sum of every live `attr` plus everything kept so far."""
    owed, kept = {}, {}
    for v in set(prev) - set(now):  # each vanished process's ticks go to its nearest live ancestor, its reaper
        a, seen = prev[v][2], {v}
        while a not in now and a in prev and a not in seen:
            seen.add(a)
            a = prev[a][2]
        if a in now:
            owed.setdefault(a, []).append(prev[v][3])
        else:
            for d, x in prev[v][3].items():
                _add(kept, d, x)
    state = {}
    for pid, (own, kids, ppid, cpu, threads) in now.items():
        old = prev.get(pid)
        attr = dict(old[3]) if old else {}
        for d, x in split(max(own - (old[0] if old else 0), 0), threads, cpu, dom_of).items():
            _add(attr, d, x)
        jump = max(kids - (old[1] if old else 0), 0)
        pool = {}
        for m in owed.get(pid, []):
            for d, x in m.items():
                _add(pool, d, x)
        mass = sum(pool.values())
        take = min(jump, mass)
        for d, x in pool.items() if mass > 0 else ():  # what was counted for the reaped, now held by the reaper
            _add(attr, d, take * x / mass)
            _add(kept, d, (mass - take) * x / mass)  # counted while ours, reaped elsewhere (or not yet): kept
        if jump > take:  # the tail since they were last seen (all of it when they were seen at 0 ticks: 0.2.9)
            if pool:
                _add(attr, max(pool, key=pool.get), jump - take)
            else:
                for d, x in split(jump - take, threads, cpu, dom_of).items():
                    _add(attr, d, x)
        state[pid] = (own, kids, ppid, attr)
    return state, kept


def foreign(busy_a, busy_b, own_a, own_b, secs):
    """Foreign cores per domain between two readings: busy ticks minus ours, floored at 0, over `secs`."""
    if secs <= 0:
        return [0.0] * len(busy_b)
    return [max(busy_b[d] - busy_a[d] - (own_b[d] - own_a[d]), 0) / HZ / secs for d in range(len(busy_b))]


@dataclass(frozen=True)
class Reading:
    t: float
    busy: tuple   # busy ticks per domain, cumulative
    own: tuple    # our ticks per domain, a running sum (only differences between readings mean anything)
    sib: tuple = None  # (busy ticks, our ticks) on the SMT siblings of a pinned run's cpus; None: no such siblings


MIN_WINDOW_S = 0.1  # under 10 ticks of /proc/stat a window gives no number (T-070: 6.24 cores on 4 cpus over 1 ms)


def summarize(a, b, ticks, own_doms, other_doms):
    """The metrics between readings `a` and `b`; a peak is the largest of the consecutive `ticks` inside
    [a.t, b.t], never below the mean (a burst at an edge of the window is in the mean only). A window shorter than
    MIN_WINDOW_S gives {}: no value, never a number made of a tick or two (T-070)."""
    if b.t - a.t < MIN_WINDOW_S:
        return {}
    mean = foreign(a.busy, b.busy, a.own, b.own, b.t - a.t)
    inside = [t for t in ticks if a.t <= t.t <= b.t]
    steps = [foreign(x.busy, y.busy, x.own, y.own, y.t - x.t) for x, y in zip(inside, inside[1:])]
    out = {}
    for side, doms in (("own", own_doms), ("other", other_doms)):
        if not doms:
            continue
        m = sum(mean[d] for d in doms)
        out[f"foreign_{side}_l3_mean"] = round(m, 3)
        out[f"foreign_{side}_l3_peak"] = round(max([sum(s[d] for d in doms) for s in steps] + [m]), 3)
    if a.sib and b.sib:
        def on(x, y):
            return foreign(x.sib[:1], y.sib[:1], x.sib[1:], y.sib[1:], y.t - x.t)[0]
        out["foreign_sibling_mean"] = round(on(a, b), 3)
        out["foreign_sibling_peak"] = round(max([on(x, y) for x, y in zip(inside, inside[1:])] + [on(a, b)]), 3)
    return out


class Monitor:
    """Foreign busy cores per L3 domain, sampled once a second on a daemon thread (module doc)."""

    def __init__(self, roots=(), cpus=None, every=1.0):
        self.roots, self.every = [int(p) for p in roots], every
        self.doms = domains()
        want = set(cpus) if cpus is not None else os.sched_getaffinity(self.roots[0] if self.roots else 0)
        self.sib = siblings(want)
        # ours is counted per group: a domain's group, plus one of its sibling cpus when the run is pinned
        self.dom_of = {c: i + (len(self.doms) if c in self.sib else 0) for i, d in enumerate(self.doms) for c in d}
        self.own_doms = [i for i, d in enumerate(self.doms) if d & want]
        self.other_doms = [i for i in range(len(self.doms)) if i not in self.own_doms]
        self.ticks, self.tick_ms = [], []
        self._lock, self._stop, self._th = threading.Lock(), threading.Event(), None
        self._state, self._kept, self._thr = {}, {}, {}   # `account`'s state and kept ticks; (pid, tid) -> its last ticks

    def describe(self):
        """For a CSV header or a log line: which cpus `own` and `other` stand for."""
        own = format_cpus(set().union(*(self.doms[i] for i in self.own_doms)))
        other = format_cpus(set().union(*(self.doms[i] for i in self.other_doms))) if self.other_doms else "none"
        return f"own l3 {own}; other l3 {other}" + (f"; siblings {format_cpus(self.sib)}" if self.sib else "")

    def _ours(self):
        """Read our tree and run `account`; returns our ticks per group (a running sum): one group per domain, then one per
        domain for its sibling cpus."""
        now, seen_t = {}, {}
        for pid in tree(self.roots + [os.getpid()]):
            st = _stat(f"/proc/{pid}/stat")
            if st is None:
                continue
            threads = {}
            for tid in _tids(pid):
                ts = _stat(f"/proc/{pid}/task/{tid}/stat")
                if ts is None:
                    continue
                seen_t[(pid, tid)] = ts[0]
                _add(threads, self.dom_of.get(ts[2], 0), max(ts[0] - self._thr.get((pid, tid), 0), 0))
            now[pid] = (st[0], st[1], st[3], st[2], threads)
        self._state, kept = account(self._state, now, self.dom_of)
        self._thr = seen_t
        for d, x in kept.items():
            _add(self._kept, d, x)
        own = dict(self._kept)
        for _own, _kids, _ppid, attr in self._state.values():
            for d, x in attr.items():
                _add(own, d, x)
        return tuple(own.get(g, 0) for g in range(2 * len(self.doms)))

    def _read(self):
        with self._lock:
            busy = cpu_busy()
            own, n = self._ours(), len(self.doms)
            return Reading(time.monotonic(), tuple(sum(busy.get(c, 0) for c in d) for d in self.doms),
                           tuple(own[d] + own[n + d] for d in range(n)),
                           (sum(busy.get(c, 0) for c in self.sib), sum(own[n:])) if self.sib else None)

    def start(self):
        """The first reading (the baseline: only differences between readings count), then the thread. Fails
        loudly when /proc/stat cannot be read."""
        if self._th:
            raise RuntimeError("disturb: the monitor is already running")
        self.ticks.append(self._read())
        self._th = threading.Thread(target=self._loop, name="bench_kit-disturb", daemon=True)
        self._th.start()
        return self

    def _loop(self):
        while not self._stop.wait(self.every):
            t0 = time.thread_time()
            r = self._read()
            self.tick_ms.append((time.thread_time() - t0) * 1000)
            self.ticks.append(r)

    def mark(self):
        """A reading now, for `window`."""
        return self._read()

    def window(self, a, b):
        """The metrics between marks `a` and `b`: own and other L3 (a one-domain box has no other), and the siblings'
        when the run is pinned to part of its cores."""
        with self._lock:
            ticks = list(self.ticks)
        return summarize(a, b, ticks, self.own_doms, self.other_doms)

    def cost_ms(self):
        """The mean CPU time of one tick, in ms (S2's budget: 10)."""
        return round(sum(self.tick_ms) / len(self.tick_ms), 2) if self.tick_ms else 0.0

    def stop(self):
        self._stop.set()
        if self._th:
            self._th.join()
            self._th = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def text(vals):
    """`own 0.08 mean, 0.30 peak; other 0.10 / 0.12` for a log or verdict line ("" without values)."""
    if not vals:
        return ""
    out = f"foreign cores own {vals['foreign_own_l3_mean']:.2f} mean, {vals['foreign_own_l3_peak']:.2f} peak"
    if "foreign_other_l3_mean" in vals:
        out += f"; other {vals['foreign_other_l3_mean']:.2f} mean, {vals['foreign_other_l3_peak']:.2f} peak"
    if "foreign_sibling_mean" in vals:
        out += f"; on the siblings {vals['foreign_sibling_mean']:.2f} mean, {vals['foreign_sibling_peak']:.2f} peak"
    return out + (f"; BUSY, over {BUSY_BAR:g} own" if vals["foreign_own_l3_mean"] > BUSY_BAR else "")


def busy_runs(data):
    """{(contender, condition): (runs over BUSY_BAR, runs with a reading)} of `results.aggregate`'s data (D-143)."""
    return {k: (sum(x > BUSY_BAR for x in v), len(v)) for k, v in data.get("foreign_own_l3_mean", {}).items() if v}


BUSY_WHY = (f"over {BUSY_BAR:g} foreign cores on the run's own L3 domain; shown, never judged (D-143; the bar was measured on "
            "one box with two L3 domains)")
