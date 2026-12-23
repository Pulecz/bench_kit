# SPDX-License-Identifier: GPL-3.0-or-later
"""The kit's instruments against work whose size is known (the trust rows that need no camera and no owner's screen):

    python -I tools/known.py C-14             # one row per case, then PASS / FAIL; exit 0, 1 on a FAIL, 3 when nothing ran

A row compares what a probe said with what the work says of itself, on this box, now. A case this box cannot run says
why and is neither a PASS nor a FAIL. `WINDOWS` repeats are judged one by one: the worst of them decides.

- C-14 (T-040), `probes.procstat` and `probes.threads`: processes and threads that burn a known share of a core and log
  their own getrusage every 10 ms; a 200 MiB peak that lives 0.2 s between two samples; a child that comes and goes.
- C-17 (T-043), `reach`: a window in the headless rig that answers five keys and ignores the rest.
- C-18 (T-044), `probes.counters`: a program of a few machine instructions whose count is known exactly, run for N and
  for 2N turns, so that the start (taskset, exec) cancels; and the clock beside cpufreq's `cpuinfo_avg_freq` of the CPU
  it is pinned to, read every 20 ms. Needs `perf` and an x86-64 CPU.
- C-19 (T-045) and C-20 (T-046): the kit's own tests of both, on this box: names, paths and an escape planted before
  every writer; and a shared network, a HOME outside the rig, other CPUs, each refused.
"""
import contextlib
import json
import os
import platform
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import clean, procfs
from .probes import counters, procstat, threads

WINDOWS, SECONDS = 5, 3.0
PY = [sys.executable, "-I", "-S", "-c"]


@dataclass
class Row:
    check: str
    case: str
    measured: str
    truth: str
    error: str
    bar: str
    ok: object  # True, False, or None: not run here, `error` says why

    def line(self):
        head = f"{ {True: 'PASS', False: 'FAIL', None: 'not run'}[self.ok]:<8}{self.check}  {self.case}: "
        if self.ok is None:
            return head + self.error
        return head + f"{self.measured}, truth {self.truth}{', ' * bool(self.error)}{self.error} (bar: {self.bar})"


# Each burner appends "<monotonic s> <its own CPU s>" to its own file every 10 ms; `at` reads the CPU at any moment.
BURN = """
import itertools, os, resource, sys, threading, time
def burn(duty, name, clock, secs=1e9):
    with open(os.path.join(sys.argv[1], name), "w", buffering=1) as log:
        t = start = time.monotonic()
        log.write(f"{t} {clock()}\\n")
        while time.monotonic() - start < secs:
            end = clock() + duty * 0.01
            while clock() < end:
                pass
            t = max(t + 0.01, time.monotonic() - 0.01)
            time.sleep(max(0.0, t - time.monotonic()))
            log.write(f"{time.monotonic()} {clock()}\\n")
def own():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime
def forked(duty, name, secs=1e9):
    pid = os.fork()
    if pid == 0:
        burn(duty, name, own, secs)
        os._exit(0)
    return pid
"""
ONE = BURN + "burn(float(sys.argv[2]), 'one', own)\n"
TREE = BURN + "forked(0.2, 'a'); forked(0.4, 'b'); burn(0.3, 'root', own)\n"
SHORT = BURN + "for i in itertools.count():\n    os.waitpid(forked(0.5, f'child{i}', 0.4), 0)\n"
THREADS = BURN + """
def short():
    for i in itertools.count():
        t = threading.Thread(target=burn, args=(0.5, f"short{i}", time.thread_time, 0.4), name="short")
        t.start(); t.join()
threading.Thread(target=burn, args=(0.1, "low", time.thread_time), name="low").start()
threading.Thread(target=burn, args=(0.3, "high", time.thread_time), name="high").start()
short()
"""
# "MiB seconds" on stdin: hold that much for that long, "up" once it is touched and "down" once it is given back
HOLD = """
import sys, time
print("ready", flush=True)
for line in sys.stdin:
    mib, secs = line.split()
    b = bytearray(int(mib) << 20)
    for i in range(0, len(b), 4096):
        b[i] = 1
    print("up", flush=True)
    time.sleep(float(secs))
    del b
    print("down", flush=True)
"""


class _Burner:
    def __init__(self, code, *args):
        self.dir = tempfile.TemporaryDirectory(prefix="bench-kit-known-")
        self.p = subprocess.Popen([*PY, code, self.dir.name, *map(str, args)])
        self.tree = procstat.Tree(self.p.pid)

    def series(self, name=""):
        out = []
        for f in Path(self.dir.name).glob(f"{name}*"):
            rows = [tuple(map(float, l.split())) for l in f.read_text().splitlines(True) if l.endswith("\n")]
            if rows:
                out.append(rows)
        return out

    def ready(self, names):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if all(any(len(s) > 5 for s in self.series(n)) for n in names):
                return self
            time.sleep(0.01)
        raise RuntimeError(f"a burner wrote no log within 20 s: {names}")

    def close(self):
        """Its whole group of forks: each is a child of the recorded pid, read before that one is stopped."""
        for pid in self.tree.pids():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        self.p.wait()
        self.dir.cleanup()


def at(rows, t):
    """The CPU seconds of one logged series at moment `t`: 0 before it began, its last value after it ended."""
    if t < rows[0][0]:
        return 0.0
    for (t0, c0), (t1, c1) in zip(rows, rows[1:]):
        if t0 <= t <= t1:
            return c0 + (c1 - c0) * (t - t0) / (t1 - t0) if t1 > t0 else c1
    return rows[-1][1]


def _truth(series, a, b):
    """Percent of one core that the logged series used between the moments a and b."""
    return 100 * sum(at(s, b) - at(s, a) for s in series) / (b - a)


def _worst(check, case, pairs, bar, unit="%"):
    """One row of (measured, truth) pairs, the pair with the largest difference shown."""
    m, t = max(pairs, key=lambda p: abs(p[0] - p[1]))
    return Row(check, case, f"{m:.2f} {unit}", f"{t:.2f} {unit}", f"worst of {len(pairs)}: {m - t:+.2f} points",
               f"{bar:g} point", abs(m - t) <= bar)


def c14_cpu(windows=WINDOWS, seconds=SECONDS):
    cases = [(f"one process at {d:.0%} of a core", _Burner(ONE, d), ("one",)) for d in (0.05, 0.25, 0.5, 1.0)]
    cases += [("a root and two children", _Burner(TREE), ("root", "a", "b")),
              ("children that come and go", _Burner(SHORT), ("child",))]
    th = _Burner(THREADS)
    try:
        for _c, b, names in cases:
            b.ready(names)
        th.ready(("low", "high", "short"))
        got, by_thread = {c: [] for c, *_ in cases}, {"low": [], "high": [], "short": []}
        with ThreadPoolExecutor(1) as pool:
            for _ in range(windows):
                t0 = time.monotonic()
                side = pool.submit(lambda: (threads.window(th.tree, seconds), time.monotonic()))
                a = [b.tree.sample() for _c, b, _n in cases]
                time.sleep(seconds)  # the measured window itself
                z = [b.tree.sample() for _c, b, _n in cases]
                for (c, b, _n), x, y in zip(cases, a, z):
                    got[c].append((procstat.cpu_pct(x, y), _truth(b.series(), x.at, y.at)))
                rows, t1 = side.result()
                for n in by_thread:
                    said = sum(v for k, v in rows if k.endswith(f"/{n}") or (n == "short" and "(ended" in k))
                    by_thread[n].append((said, _truth(th.series(n), t0, t1)))
        return ([_worst("C-14", c, p, 1.0) for c, p in got.items()]
                + [_worst("C-14", {"short": "threads that come and go"}.get(n, f"a thread of the same process: {n}"), p, 1.0)
                   for n, p in by_thread.items()])
    finally:
        for _c, b, _n in cases:
            b.close()
        th.close()


def c14_peak(windows=WINDOWS, mib=200):
    """A peak of `mib` MiB that lives 0.2 s between two samples, one that a sample meets, none, and a child's."""
    p = subprocess.Popen([*PY, HOLD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    tree = procstat.Tree(p.pid)

    def say(secs):
        p.stdin.write(f"{mib} {secs}\n")
        p.stdin.flush()

    try:
        p.stdout.readline()
        between, quiet, peaks = [], [], []
        a = tree.sample()
        quiet.append(procstat.hidden(a, tree.sample()))
        for _ in range(windows):  # the mark never falls, so each repeat is a fresh process
            q = subprocess.Popen([*PY, HOLD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            try:
                t = procstat.Tree(q.pid)
                q.stdout.readline()
                a = t.sample()
                q.stdin.write(f"{mib} 0.2\n")
                q.stdin.flush()
                q.stdout.readline(), q.stdout.readline()  # up, down
                b = t.sample()
                between.append((procstat.hidden(a, b).get("peak_kib", 0) / 1024, b.rss_kib / 1024))
            finally:
                q.stdin.close()
                q.wait()
                q.stdout.close()
        base = tree.sample()
        say(0.2)
        p.stdout.readline()
        met = tree.sample()
        p.stdout.readline()
        after = tree.sample()
        peaks.append(((met.rss_kib - base.rss_kib) / 1024, procstat.hidden(base, met, after)))
        steady = procstat.hidden(after, tree.sample())
    finally:
        p.stdin.close()
        p.wait()
        p.stdout.close()
    m, seen = max(between, key=lambda v: abs(v[0] - mib))
    bar = mib / 100
    rows = [Row("C-14", "a 0.2 s peak between two samples is flagged", f"{m:.1f} MiB", f"{mib} MiB",
                f"worst of {len(between)}: {(m - mib) / mib:+.2%}, sampled {seen:.0f} MiB", "1 %", abs(m - mib) <= bar)]
    m, flagged = peaks[0]
    rows.append(Row("C-14", "a peak that a sample meets", f"{m:.1f} MiB", f"{mib} MiB", f"{(m - mib) / mib:+.2%}, "
                    f"{'flagged too' if flagged else 'no flag'}", "1 %, no flag", abs(m - mib) <= bar and not flagged))
    rows.append(Row("C-14", "no peak, no flag", json.dumps([*quiet, steady]), "none", "", "no flag", not any([*quiet, steady])))
    return rows


def c14_child():
    """A child that starts, holds 200 MiB and ends between two samples: its size is lost, that it was there is not."""
    code = ("import subprocess, sys\nprint('ready', flush=True)\nfor _ in sys.stdin:\n"
            "    subprocess.run([sys.executable, '-I', '-S', '-c', 'bytearray(200 << 20)'])\n    print('done', flush=True)\n")
    p = subprocess.Popen([*PY, code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        p.stdout.readline()
        tree = procstat.Tree(p.pid)
        a = tree.sample()
        p.stdin.write("go\n")
        p.stdin.flush()
        p.stdout.readline()
        got = procstat.hidden(a, tree.sample())
    finally:
        p.stdin.close()
        p.wait()
        p.stdout.close()
    return [Row("C-14", "a child that came and went between samples", json.dumps(got), "one window", "", "flagged",
                got.get("children_ended") == 1)]


def loop_program(path, turns, nops=0):
    """A static x86-64 program at `path` that runs exactly (2 + nops) * turns + 4 instructions and exits 0."""
    body = b"\x90" * nops + b"\x48\xff\xc9"                       # nop ...; dec rcx
    code = (b"\x48\xb9" + struct.pack("<Q", turns) + body + b"\x75" + struct.pack("<b", -len(body) - 2)  # mov rcx; jnz
            + b"\x31\xff\xb8\x3c\x00\x00\x00\x0f\x05")             # xor edi, edi; mov eax, 60 (exit); syscall
    base, size = 0x400000, 64 + 56 + len(code)
    elf = (b"\x7fELF\x02\x01\x01" + bytes(9)
           + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, base + 120, 64, 0, 0, 64, 56, 1, 0, 0, 0)
           + struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, size, size, 4096))
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700)
    try:
        os.write(fd, elf + code)
    finally:
        os.close(fd)
    return str(path)


def _no_counters():
    if platform.machine() != "x86_64":
        return f"the known program is x86-64, this is {platform.machine()}"
    return counters.available()[1]


def c18_instructions(repeats=WINDOWS, turns=200_000_000):
    case = "instructions of a known program"
    why = _no_counters()
    if why:
        return [Row("C-18", case, "-", "-", why, "0.1 %", None)]
    rows = []
    with tempfile.TemporaryDirectory(prefix="bench-kit-known-") as d:
        for nops in (0, 6):
            got, want = [], (2 + nops) * turns
            progs = [loop_program(Path(d) / f"{nops}-{k}", k * turns, nops) for k in (1, 2)]
            for _ in range(repeats):
                n = []
                for prog in progs:
                    res, _v = counters.run([prog], Path(d) / "perf.csv")
                    n.append(counters.counts(Path(d, "perf.csv").read_text()).get("instructions", 0))
                    if res.rc:
                        raise RuntimeError(f"the known program exited {res.rc}")
                got.append(n[1] - n[0])
            m = max(got, key=lambda v: abs(v - want))
            rows.append(Row("C-18", f"{case}, {2 + nops} a turn", f"{m:.0f}", str(want),
                            f"worst of {repeats}: {m - want:+.0f}, {(m - want) / want:+.7%}", "0.1 %", abs(m - want) <= want / 1000))
    return rows


def c18_clock(repeats=WINDOWS, turns=3_000_000_000):
    """On the first and the last CPU this process may use: on a hybrid CPU those are one of each kind."""
    rows, cpus = [], sorted(os.sched_getaffinity(0))
    for cpu in sorted({cpus[0], cpus[-1]}):
        case, f = f"clock of CPU {cpu} beside cpufreq", Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/cpuinfo_avg_freq")
        why = _no_counters() or ("" if f.is_file() else "no cpuinfo_avg_freq here (a kernel before 6.15, or its driver)")
        if why:
            rows.append(Row("C-18", case, "-", "-", why, "2 %", None))
            continue
        pairs = []
        with tempfile.TemporaryDirectory(prefix="bench-kit-known-") as d:
            prog = loop_program(Path(d) / "loop", turns)
            for _ in range(repeats):
                seen, stop = [], threading.Event()

                def sample(seen=seen, stop=stop, f=f):
                    while not stop.wait(0.02):
                        seen.append(int(f.read_text()) / 1e6)

                th = threading.Thread(target=sample)
                th.start()
                try:
                    _res, vals = counters.run(["taskset", "-c", str(cpu), prog], Path(d) / "perf.csv")
                finally:
                    stop.set()
                    th.join()
                seen = sorted(seen[2:-1])  # not the start's and the exit's moments
                if not seen or not vals:
                    raise RuntimeError(f"CPU {cpu}: {len(seen)} cpufreq readings, perf {vals}")
                pairs.append((vals["cpu_ghz"], sum(seen) / len(seen)))
        m, t = max(pairs, key=lambda p: abs(p[0] / p[1] - 1))
        rows.append(Row("C-18", case, f"{m:.3f} GHz", f"{t:.3f} GHz", f"worst of {repeats}: {m / t - 1:+.2%}", "2 %",
                        abs(m / t - 1) <= 0.02))
    return rows


def c17(still=0.7, timeout=1.0):
    """tools/photon_client.py in the headless rig: it answers five keys with a new picture and no other key."""
    def not_run(why):
        return [Row("C-17", "keys sent to a client that knows five", "-", "-", why, "no miss", None)]
    try:
        from . import reach, rig
        from .probes import region, window
        from .vkbd import VirtualKeyboard
    except ImportError as e:
        return not_run(str(e))
    lacks = [p for p in ("sway", "swaymsg", "grim") if not shutil.which(p)]
    if lacks or os.environ.get("BENCH_KIT_NO_GUI"):
        return not_run(f"needs {', '.join(lacks)}" if lacks else "BENCH_KIT_NO_GUI is set")
    client = Path(__file__).resolve().parent.parent / "tools" / "photon_client.py"
    with tempfile.TemporaryDirectory(prefix="bench-kit-known-") as d:
        r = rig.Rig("known", Path(d) / "scratch", force=True)  # whether a key arrives does not depend on the box's load
        probe = None
        try:
            r.up(gui=True, dbus=False)
            env = r.driver_env()
            kb = VirtualKeyboard(env)
            p = r.spawn_contender([sys.executable, "-I", str(client)], r.env_for("client", fresh=True), no_net=False)
            n = window.wait_window(p.pid, 10, env)
            if not n:
                raise RuntimeError("the test client showed no window within 10 s")
            window.focus(p.pid, env)
            rect = n["rect"]
            probe = region.RegionProbe((rect["x"] + rect["width"] // 2 - 32, rect["y"] + rect["height"] // 2 - 32, 64, 64), env)
            probe.start()
            want = {**dict.fromkeys("0125a", "reached"), "x": "MISSING", "Right": "MISSING"}
            found = reach.check("client", {k: k for k in want}, kb.tap, probe, timeout, still, alive=lambda: p.poll() is None)
            kb.close()
        finally:
            if probe:
                probe.stop.set()
                probe.join(5)
            r.down(quiet=True)
    return [Row("C-17", f"key {k.key}, which the client {'knows' if want[k.key] == 'reached' else 'ignores'}",
                k.state + (f" {k.ms:.0f} ms" if k.ms is not None else ""), want[k.key], k.note, "no miss", k.state == want[k.key])
            for k in found]


# a class of the kit's own tests on this box; a skipped one is a case that was not run, never a PASS
UNITS = """
import json, sys, unittest
sys.path.insert(0, sys.argv[1])
got = unittest.TextTestRunner(stream=sys.stderr, verbosity=0).run(unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:]))
bad = [f"{t.id().rsplit('.', 1)[-1]}: {why.strip().splitlines()[-1]}" for t, why in got.failures + got.errors]
bad += ["unexpected success"] * len(got.unexpectedSuccesses)
print("\\n" + json.dumps({"ran": got.testsRun, "bad": bad, "skipped": [[t.id(), why] for t, why in got.skipped]}))
"""


def _units(check, case, *names):
    home = Path(__file__).resolve().parent.parent
    if not (home / "tests").is_dir():
        return [Row(check, case, "-", "-", "this copy of the kit has no tests/", "all", None)]
    r = subprocess.run([sys.executable, "-I", "-c", UNITS, str(home), *names], capture_output=True, text=True, timeout=600)
    last = r.stdout.strip().splitlines()[-1:] or ["{}"]
    got = json.loads(last[0]) if last[0].startswith("{") else {}
    if not got.get("ran"):
        return [Row(check, case, "-", "-", f"the tests did not run: {r.stderr.strip()[-200:]}", "all", False)]
    n, bad, skipped = got["ran"], got["bad"], got["skipped"]
    note = "; ".join([f"FAILED {b}" for b in bad] + [f"skipped {t.rsplit('.', 1)[-1]}: {why}" for t, why in skipped])
    return [Row(check, case, f"{n - len(bad) - len(skipped)} pass", f"{n} tests", note, "all", False if bad else None if skipped else True)]


def c19():
    return _units("C-19", "planted names, paths and an escape in no output", "tests.test_privacy")


def c20():
    return _units("C-20", "a broken claim of the rig stops the contender", "tests.test_kit.Isolation")


CHECKS = {"C-14": (c14_cpu, c14_peak, c14_child), "C-17": (c17,), "C-18": (c18_instructions, c18_clock), "C-19": (c19,),
          "C-20": (c20,)}


@clean.program
def main(argv):
    """python -I tools/known.py [C-n ...]: the trust rows this box can check against known work (default: all)."""
    if any(a in ("-h", "--help") for a in argv):
        print(__doc__)
        return 0
    unknown = [a for a in argv if a not in CHECKS]
    if unknown:
        print(f"known: no check {', '.join(unknown)}; there are {', '.join(CHECKS)}", file=sys.stderr)
        return 2
    from . import describe
    from .manifest import kernel
    cpu = next((l.split(":", 1)[1].strip() for l in procfs.lines(procfs.text("/proc/cpuinfo")) if l.startswith("model name")), "?")
    print(f"# known work, kit {describe()}, {cpu}, kernel {kernel()['running']}, {time.strftime('%Y-%m-%d %H:%M')}, load "
          f"{procfs.text('/proc/loadavg').split()[0]}", flush=True)
    rows = []
    for name in argv or CHECKS:
        for check in CHECKS[name]:
            for row in check():
                rows.append(row)
                print(row.line(), flush=True)
    bad, ran = [r for r in rows if r.ok is False], [r for r in rows if r.ok is not None]
    print(f"# {len(ran) - len(bad)} of {len(ran)} cases PASS, {len(rows) - len(ran)} not run here")
    return 1 if bad else 0 if ran else 3
