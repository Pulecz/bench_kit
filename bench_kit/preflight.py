# SPDX-License-Identifier: GPL-3.0-or-later
"""The checks before a measured run: a list of Check rows, each with the exact fix.

    rows = preflight.run(display="DP-1", contenders=["feh", "imv"], disk=Path("bench"))
    preflight.report(rows); ok = preflight.passed(rows)

level "fail" stops a measured batch; "warn" is printed. A contender already running (the owner's
own copy) is DETECTED by name and refused - never killed (the owner's rule, 2026-10-08).
"""
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import clean, marker, procfs
from .rig import comm


@dataclass
class Check:
    name: str
    ok: bool
    level: str  # fail / warn
    msg: str
    fix: str = ""


def kernel_installed():
    """The running kernel's modules are still installed (else a reboot is pending; unda's check)."""
    run = os.uname().release
    r = subprocess.run(["pacman", "-Qo", f"/usr/lib/modules/{run}"], capture_output=True, text=True)
    return run, r.returncode == 0


def governors():
    return sorted({p.read_text().strip() for p in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_governor")})


def cpu_hogs(window=1.0, limit=0.25):
    """Processes above `limit` of one core over `window` s: (name, share) - names only."""
    def sample():
        out = {}
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                try:
                    f = procfs.text(p / "stat").rsplit(")", 1)[1].split()
                    out[int(p.name)] = int(f[11]) + int(f[12])
                except (OSError, IndexError):
                    pass
        return out
    hz = os.sysconf("SC_CLK_TCK")
    a = sample()
    time.sleep(window)
    b = sample()
    hogs = [(comm(pid) or "?", round((t - a.get(pid, t)) / hz / window, 2)) for pid, t in b.items()
            if pid != os.getpid() and (t - a.get(pid, t)) / hz / window > limit]
    return sorted(hogs, key=lambda x: -x[1])


def running(names):
    """Which of these program names have a process of our uid (detection only). By comm name: a CLI
    bench whose contenders are everyday tools (tar, xz) sees the owner's own uses of them; a process
    whose environment carries a rig token (`BENCH_KIT_RT=`, a bench's own) is not counted."""
    found = set()
    for p in Path("/proc").iterdir():
        try:
            if p.name.isdigit() and p.stat().st_uid == os.getuid():
                c = comm(int(p.name))
                if c in names and not any(e.startswith(b"BENCH_KIT_RT=") for e in (p / "environ").read_bytes().split(b"\0")):
                    found.add(c)
        except OSError:
            pass
    return sorted(found)


def output_state(name):
    import json
    try:
        outs = json.loads(subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True, text=True, timeout=5).stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return next((o for o in outs if o.get("name") == name), None)


def busy_cores(seconds=2.0):
    """Cores busy over `seconds`, from /proc/stat (user, nice, system, irq, softirq, steal): what is running now,
    where load1 is the last minute's average (13.28 on cpus idle for a minute after a build, blik 2026-10-11)."""
    def read():
        f = [int(x) for x in procfs.text("/proc/stat").split("\n", 1)[0].split()[1:9]]
        return f[0] + f[1] + f[2] + f[5] + f[6] + f[7]
    a, t0 = read(), time.monotonic()
    time.sleep(seconds)
    return (read() - a) / os.sysconf("SC_CLK_TCK") / (time.monotonic() - t0)


def uptime_swap(uptime="/proc/uptime", meminfo="/proc/meminfo"):
    """(hours up, MB of swap in use) for the uptime check (D-032)."""
    mem = {}
    for line in Path(meminfo).read_text().splitlines():
        k, _, v = line.partition(":")
        if k in ("SwapTotal", "SwapFree"):
            mem[k] = int(v.split()[0])
    return float(Path(uptime).read_text().split()[0]) / 3600, (mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) // 1024


def uptime_check(hours, swap_mb, limit_h=24):
    """A warning, never a refusal (D-032): on DP-1 the probe's capture, and every screen time with it, grows with
    uptime (blik T-061, its journals 0139-0144: 13 ms on a fresh boot, 18 at 2.8 days, 24-25 at 3.5 days with swap
    full)."""
    ok = hours <= limit_h and swap_mb == 0
    return Check("uptime", ok, "warn", f"up {hours:.1f} h (<= {limit_h}), swap in use {swap_mb} MB (0)",
                 "reboot before a display run: screen times grow with uptime on this display")


def run(display=None, mode=None, contenders=(), disk=None, disk_gb=5, load_limit=1.5, hog_limit=0.25, marks=None,
        uptime_h=24):
    """`marks`: a project name (or True) adds a check that no other session's mark is live (D-022): a project's
    own marks and the caller's ancestors' are left out."""
    rows = []
    rel, ok = kernel_installed()
    rows.append(Check("kernel", ok, "fail", f"kernel {rel}: " + ("its modules are installed" if ok else "its modules are gone"),
                      "" if ok else "reboot first (a kernel update is pending)"))
    gov = governors()
    rows.append(Check("governor", gov == ["performance"], "fail", f"governor {','.join(gov) or '?'}",
                      "sudo cpupower frequency-set -g performance"))
    load1 = os.getloadavg()[0]
    rows.append(Check("load", load1 < load_limit, "fail", f"load1 {load1:.2f} (< {load_limit})", "wait, or close what runs"))
    hogs = cpu_hogs(limit=hog_limit)
    rows.append(Check("hogs", not hogs, "fail", "no process above {:.0%} of a core".format(hog_limit) +
                      (": " + ", ".join(f"{n} {u:.0%}" for n, u in hogs[:6]) if hogs else ""), "close them"))
    if marks:
        others = marker.live(marks if isinstance(marks, str) else None)
        rows.append(Check("marks", not others, "fail", "no other check holds the machine" +
                          (": " + "; ".join(marker.describe(m) for m in others) if others else ""),
                          "wait for it to end, or ask the owner"))
    if disk:
        free = shutil.disk_usage(disk).free / 2**30
        rows.append(Check("disk", free > disk_gb, "fail", f"{free:.0f} GB free (> {disk_gb})", "free some space"))
    if contenders:
        on = running(set(contenders))
        rows.append(Check("contenders", not on, "fail", "no contender running" + (f": {', '.join(on)} (the owner's own)" if on else ""),
                          "close them yourself (the bench never kills them)"))
    if display:
        o = output_state(display)
        cur = o.get("current_mode") if o else None
        have = f"{cur['width']}x{cur['height']}@{cur['refresh'] / 1000:g}Hz" if cur else None
        rows.append(Check("display", bool(o and o.get("active") and o.get("power", True)), "fail",
                          f"{display} " + ("active and powered" if o and o.get("active") and o.get("power", True) else "off or missing"),
                          f"swaymsg output {display} power on"))
        if mode:
            rows.append(Check("mode", have == mode, "fail", f"{display} mode {have} (want {mode})", f"swaymsg output {display} mode {mode}"))
        idle = running({"swayidle"})
        rows.append(Check("swayidle", not idle, "fail", "swayidle " + ("RUNNING: the outputs go dark mid-batch" if idle else "not running"),
                          "stop it for the batch (pgrep -a swayidle, then kill THAT pid), restart it afterwards"))
        lock = running({"swaylock", "gtklock", "hyprlock"})
        rows.append(Check("lock", not lock, "fail", "no screen locker" + (f": {', '.join(lock)}" if lock else ""), "unlock"))
        rows.append(uptime_check(*uptime_swap(), limit_h=uptime_h))
    return rows


def passed(rows):
    return all(r.ok or r.level != "fail" for r in rows)


def report(rows, out=clean.say):
    for r in rows:
        out(f"  {'ok  ' if r.ok else ('FAIL' if r.level == 'fail' else 'warn')}  {r.msg}" + ("" if r.ok or not r.fix else f"   -> {r.fix}"))
