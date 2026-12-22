# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware counters around one command (T-014, D-035; RESEARCH_benchmark_tools.md 3b): `perf stat` counts the
command's cycles, instructions and task-clock, so a slower run tells a lower clock from a lower IPC. S2 part A2 (journal
0022) is the case: a build on the other CCD cost the solver 2.4 % of its clock and none of its IPC, where wall time
alone could not say which.

    ok, why = counters.available()
    res, vals = counters.run(argv, scratch / "run1.perf", errfile=scratch / "run1.err")
    # res: the cmd.Result of the wrapped command; vals: {"cpu_ghz": 5.296, "ipc": 4.663}, or {} when perf counted nothing

- `perf` is an external tool and optional (D-035): `available()` says why not when it is missing or the kernel refuses
  to count; a bench then records no counter rows rather than guessing.
- User space only: at `perf_event_paranoid` 2 a user counts its own processes' `:u` events, so IPC and clock describe
  the command's own code; its time in the kernel is not counted.
- `cpu_ghz` = cycles per task-clock nanosecond: the real average clock while the command ran, unlike a per-second
  `cpuinfo_avg_freq` read (2520 MHz once in a 5.29 GHz run, S2 A2). `ipc` = instructions per cycle.
- The counters follow children (perf's default), so a shell wrapper and what it starts count together; the wall time
  `cmd.run` reports includes perf's own start, a few milliseconds, and its peak RSS has perf's own size as a floor
  (GNU time launches perf, D-048).
- A hybrid CPU (Intel's performance and efficiency cores) has a counter set per kind of core, and `perf stat` prints a
  line per set: `cpu_core/cycles/u` and `cpu_atom/cycles/u`, one of them `<not counted>` for a pinned command. A command
  that moved between the kinds has both, each scaled up as if it had run there all the time; `counts` takes each by the
  share of the time it ran (T-171, journal 0173).
"""
import shutil
import subprocess
from pathlib import Path

from . import cmd

EVENTS = "cycles,instructions,task-clock"
METRICS = {"cpu_ghz": "GHz", "ipc": "ratio"}
NAMES = frozenset(METRICS)


def available():
    """(True, "") when `perf stat` counts cycles here, else (False, why)."""
    if not shutil.which("perf"):
        return False, "perf is not installed"
    r = subprocess.run(["perf", "stat", "-x,", "-e", "cycles", "--", "true"], capture_output=True, text=True)
    if r.returncode != 0 or not _events(r.stderr).get("cycles"):
        first = (r.stderr.strip().splitlines() or ["no output"])[0]
        return False, f"perf stat cannot count cycles here: {first}"
    return True, ""


def wrap(argv, out):
    """argv under `perf stat`, its counts written to `out` as CSV (`-x,`)."""
    return ["perf", "stat", "-x,", "-e", EVENTS, "-o", str(out), "--", *argv]


def _events(text):
    """{event: [(value, ns it was counted for)]}, an entry per counter set that counted it."""
    out = {}
    for line in text.splitlines():
        f = line.split(",")
        if len(f) > 3 and not line.startswith("#"):
            try:
                value, ran = float(f[0]), float(f[3])
            except ValueError:
                continue  # "<not counted>" / "<not supported>": the event stays missing
            name = f[2].split("/")[1] if "/" in f[2] else f[2].split(":")[0]  # cpu_core/cycles/u, cycles:u
            out.setdefault(name, []).append((value, ran))
    return out


def counts(text):
    """{"cycles", "instructions", "task-clock" (ms)} from a `perf stat -x,` file; {} when an event is missing or was not
    counted. An event counted by two sets (a hybrid CPU) is the sum of each one's value by its share of the time."""
    got = {}
    for name, sets in _events(text).items():
        whole = sum(ran for _v, ran in sets)
        got[name] = sets[0][0] if len(sets) == 1 or not whole else sum(v * ran for v, ran in sets) / whole
    if not {"cycles", "instructions", "task-clock"} <= set(got) or not got["cycles"] or not got["task-clock"]:
        return {}
    return got


def parse(text):
    """{"cpu_ghz", "ipc"} from a `perf stat -x,` file; {} when an event is missing or was not counted."""
    got = counts(text)
    if not got:
        return {}
    return {"cpu_ghz": round(got["cycles"] / (got["task-clock"] * 1e6), 3),
            "ipc": round(got["instructions"] / got["cycles"], 3)}


def run(argv, out, **kw):
    """`cmd.run` of argv under perf; returns (the cmd.Result, the counter values or {})."""
    res = cmd.run(wrap(argv, out), **kw)
    try:
        text = Path(out).read_text()
    except OSError:
        text = ""
    return res, parse(text)
