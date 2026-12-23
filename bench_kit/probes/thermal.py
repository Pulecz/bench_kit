# SPDX-License-Identifier: GPL-3.0-or-later
"""CPU clock, package temperature and throttle counts, at a step's start and end and their extremes during it
(2026-10-17: an old notebook's warm marks came out about 11 % slower than the day before on the same binary, and no
manifest could tell heat or a held-down clock from the box's new packages; journal 0069).

    r = read()                         # one reading: {clock_mhz_min, clock_mhz_median, clock_mhz_max, clock_max_mhz,
                                       #   temp_c, temp_sensor, core_throttle, package_throttle}
    mon = Monitor().start(); ...the run...; w = mon.stop()   # {start, end, temp_c_peak, clock_mhz_median_min,
                                                              #   core_throttle_delta, package_throttle_delta, samples,
                                                              #   hot_s, clock_low_s, hot_clock_low_s, load_s,
                                                              #   clock_mhz_load_median, clock_mhz_load_p10}

A reading, from sysfs only (stdlib, no tool):
- the clock: `cpufreq/scaling_cur_freq` of every online cpu, as min / median / max in MHz, and the highest
  `cpuinfo_max_freq` (what the cores may reach);
- the package temperature, in this order: hwmon `coretemp`'s "Package id N" (the hottest package), else coretemp's
  hottest core (a Braswell Celeron names no package), else `k10temp`'s Tctl (AMD), else Tdie, else its
  first input; `temp_sensor` names which (e.g. "coretemp/Package id 0"). Other hwmon chips (drives, GPUs, boards)
  are left out;
- `thermal_throttle/core_throttle_count` summed over the cpus and `package_throttle_count` as the largest (each cpu
  of a package shows the package's count). AMD has no such files: then both are left out.
A value the box does not offer is left out of the dict, never guessed. The monitor samples once a second on a daemon
thread; its window keeps the first and last readings, the peak temperature, the lowest median clock and the throttle
counts' growth. Recorded and shown, never deciding (as D-026).
Where a box has no throttle counters (an old notebook: no `thermal_throttle` in sysfs), the window infers it from the
samples (D-080): `hot_s`, seconds at or above HOT_C; `clock_low_s`, seconds with the median clock under half
`clock_max_mhz`; `hot_clock_low_s`, both at once, the throttle signature (an idle box is slow but not hot). Each is
the sample count times the sampling interval.
A box that trims its clock instead of halving it (2026-10-18, one box: 2.8 down to 2.2 GHz, the cool half 6-12 % faster,
both halves `0 s` under half clock; journal 0072, T-098) shows in the clock under load: the monitor also reads
/proc/stat's busy and total jiffies with each sample, a sample counts as under load when at least LOAD_CORES cores were
busy since the one before, and the window keeps `load_s` with the median and the 10th percentile of the fastest core's
clock over those samples (`clock_mhz_load_median`, `clock_mhz_load_p10`). The fastest core is the busy one, and a
thermal trim caps every core. `read()` alone carries no jiffies (the manifest's reading is one moment, no interval).
"""
import statistics
import threading
from pathlib import Path

from .. import procfs

SYS = Path("/sys")
PROC = Path("/proc")
HOT_C = 85.0
LOAD_CORES = 1.0  # busy cores since the sample before, from which a sample counts as under load (T-098)


def _int(path):
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _label(inp):
    try:
        return inp.with_name(inp.name.replace("_input", "_label")).read_text().strip()
    except OSError:
        return inp.name.replace("_input", "")


def clocks(root=SYS):
    cpus = sorted((root / "devices/system/cpu").glob("cpu[0-9]*/cpufreq"))
    cur = [v / 1000 for v in (_int(c / "scaling_cur_freq") for c in cpus) if v is not None]
    top = [v / 1000 for v in (_int(c / "cpuinfo_max_freq") for c in cpus) if v is not None]
    out = {}
    if cur:
        out.update(clock_mhz_min=round(min(cur)), clock_mhz_median=round(statistics.median(cur)),
                   clock_mhz_max=round(max(cur)))
    if top:
        out["clock_max_mhz"] = round(max(top))
    return out


def package_temp(root=SYS):
    """-> (degrees C, "chip/label") or (None, None); the order in the module doc."""
    chips = {}
    for hw in sorted((root / "class/hwmon").glob("hwmon*")):
        try:
            name = (hw / "name").read_text().strip()
        except OSError:
            continue
        if name in ("coretemp", "k10temp"):
            for inp in sorted(hw.glob("temp*_input")):
                v = _int(inp)
                if v is not None:
                    chips.setdefault(name, []).append((_label(inp), v / 1000))
    core = chips.get("coretemp", [])
    for pick in ([t for t in core if t[0].startswith("Package")], core):
        if pick:
            label, v = max(pick, key=lambda t: t[1])
            return v, f"coretemp/{label}"
    k10 = chips.get("k10temp", [])
    for want in ("Tctl", "Tdie"):
        for label, v in k10:
            if label == want:
                return v, f"k10temp/{label}"
    if k10:
        return k10[0][1], f"k10temp/{k10[0][0]}"
    return None, None


def throttles(root=SYS):
    cpus = sorted((root / "devices/system/cpu").glob("cpu[0-9]*/thermal_throttle"))
    core = [v for v in (_int(c / "core_throttle_count") for c in cpus) if v is not None]
    pkg = [v for v in (_int(c / "package_throttle_count") for c in cpus) if v is not None]
    out = {}
    if core:
        out["core_throttle"] = sum(core)
    if pkg:
        out["package_throttle"] = max(pkg)
    return out


def read(root=SYS):
    out = clocks(root)
    t, sensor = package_temp(root)
    if t is not None:
        out.update(temp_c=round(t, 1), temp_sensor=sensor)
    out.update(throttles(root))
    return out


def jiffies(proc=PROC):
    """/proc/stat's first line -> {jiffies_busy, jiffies_total, cpus}; {} when unreadable. Busy is user, nice, system,
    irq, softirq and steal; the total adds idle and iowait."""
    try:
        lines = procfs.lines(procfs.text(proc / "stat"))
        v = [int(x) for x in lines[0].split()[1:9]]
    except (OSError, ValueError, IndexError):
        return {}
    if len(v) < 8:
        return {}
    busy = v[0] + v[1] + v[2] + v[5] + v[6] + v[7]
    cpus = sum(1 for ln in lines if ln.startswith("cpu") and ln[3:4].isdigit())
    return {"jiffies_busy": busy, "jiffies_total": busy + v[3] + v[4], "cpus": cpus}


def _p10(values):
    """The 10th percentile by nearest rank: of 10 sorted values the first, of 11 the second."""
    v = sorted(values)
    return v[max(0, -(-len(v) // 10) - 1)]


def window(readings, every=1.0):
    """[reading, ...] (time order, one per `every` seconds) -> the window's record (module doc); {} for no readings."""
    if not readings:
        return {}
    first, last = readings[0], readings[-1]
    out = {"start": first, "end": last, "samples": len(readings)}
    temps = [r["temp_c"] for r in readings if "temp_c" in r]
    meds = [r["clock_mhz_median"] for r in readings if "clock_mhz_median" in r]
    if temps:
        out["temp_c_peak"] = max(temps)
    if meds:
        out["clock_mhz_median_min"] = min(meds)
    for k in ("core_throttle", "package_throttle"):
        if k in first and k in last:
            out[f"{k}_delta"] = last[k] - first[k]
    hot = [r["temp_c"] >= HOT_C for r in readings if "temp_c" in r]
    low = [r["clock_mhz_median"] * 2 < r["clock_max_mhz"] for r in readings
           if "clock_mhz_median" in r and "clock_max_mhz" in r]
    both = [r["temp_c"] >= HOT_C and r["clock_mhz_median"] * 2 < r["clock_max_mhz"] for r in readings
            if "temp_c" in r and "clock_mhz_median" in r and "clock_max_mhz" in r]
    for k, v in (("hot_s", hot), ("clock_low_s", low), ("hot_clock_low_s", both)):
        if v:
            out[k] = round(sum(v) * every, 1)
    keys = ("jiffies_busy", "jiffies_total", "cpus")
    loaded = [b["clock_mhz_max"] for a, b in zip(readings, readings[1:])
              if all(k in a and k in b for k in keys) and "clock_mhz_max" in b
              and b["jiffies_total"] > a["jiffies_total"]
              and (b["jiffies_busy"] - a["jiffies_busy"]) / (b["jiffies_total"] - a["jiffies_total"]) * b["cpus"]
              >= LOAD_CORES]
    if sum(1 for r in readings if all(k in r for k in keys)) > 1:
        out["load_s"] = round(len(loaded) * every, 1)
    if loaded:
        out.update(clock_mhz_load_median=round(statistics.median(loaded)), clock_mhz_load_p10=_p10(loaded))
    return out


def text(w):
    """One short line for a log: start -> end temperature (peak), median clock (lowest), throttle growth."""
    if not w:
        return "thermal: no reading"
    s, e = w["start"], w["end"]
    parts = []
    if "temp_c" in s and "temp_c" in e:
        parts.append(f"temp {s['temp_c']:.0f} -> {e['temp_c']:.0f} C (peak {w['temp_c_peak']:.0f})")
    if "clock_mhz_median" in s and "clock_mhz_median" in e:
        parts.append(f"clock median {s['clock_mhz_median']} -> {e['clock_mhz_median']} MHz "
                     f"(lowest {w['clock_mhz_median_min']}, max {e.get('clock_max_mhz', '?')})")
    for k in ("core_throttle_delta", "package_throttle_delta"):
        if k in w:
            parts.append(f"{k.replace('_delta', '')} +{w[k]}")
    if "hot_s" in w:
        parts.append(f"{w['hot_s']:g} s at >= {HOT_C:g} C")
    if "clock_low_s" in w:
        parts.append(f"{w['clock_low_s']:g} s under half clock" +
                     (f" ({w['hot_clock_low_s']:g} s both)" if "hot_clock_low_s" in w else ""))
    if "clock_mhz_load_median" in w:
        parts.append(f"under load {w['load_s']:g} s: fastest core median {w['clock_mhz_load_median']} MHz, "
                     f"p10 {w['clock_mhz_load_p10']}")
    elif "load_s" in w:
        parts.append("0 s under load")
    return "thermal: " + (", ".join(parts) if parts else "nothing readable")


class Monitor:
    """read() once a second on a daemon thread; stop() -> the window (module doc)."""

    def __init__(self, every=1.0, root=SYS, proc=PROC):
        self.every, self.root, self.proc = every, root, proc
        self._readings, self._lock, self._stop, self._th = [], threading.Lock(), threading.Event(), None

    def _take(self):
        r = {**read(self.root), **jiffies(self.proc)}  # the load beside each reading (T-098)
        with self._lock:
            self._readings.append(r)

    def start(self):
        self._take()
        self._th = threading.Thread(target=self._loop, name="bench_kit-thermal", daemon=True)
        self._th.start()
        return self

    def _loop(self):
        while not self._stop.wait(self.every):
            self._take()

    def stop(self):
        self._stop.set()
        if self._th:
            self._th.join()
        self._take()
        with self._lock:
            return window(list(self._readings), self.every)
