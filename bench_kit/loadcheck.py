# SPDX-License-Identifier: GPL-3.0-or-later
"""The load check around a rig run (D-093; a Rust GUI study's handoff 2026-10-29, item 4).

    chk = loadcheck.check(cpus=rig.contender_cpus())   # 1 s: loadavg, foreign busy cores, the top foreign processes
    loadcheck.refuse_above(chk, force=False)            # raises Busy above BAR

One run of that study went beside a game at 922 % of a core and a screen recorder at 569 % (load 12-19) while the marker (D-022)
showed the box free: marks see only the sessions that cooperate. This reads the box itself, as the in-run monitor does
(`probes.disturb`, D-026): busy time per L3 domain from /proc/stat over `seconds`, minus our own tree (`roots`, this
process and every descendant). `Rig.up()` runs it before it starts anything and refuses when the foreign busy cores on
the contenders' L3 domain(s) exceed BAR (1.5, D-022's bar for a quiet box; S2 part B) unless forced (`Rig(force=True)`
or BENCH_KIT_FORCE=1); `Rig.down()` runs it again, record only. Both records go to `<scratch>/load.json`, which
outlives the rig, and to `rig.load`; `manifest.capture(phase, rig=rig)` copies them into a manifest.
- Process names only (comm), never arguments, as `manifest._top_processes`; `processes=False` records none.
- A window of 1 s: a foreign load that idles that second is not seen. A sustained one (a game, a build) is.
- A caller that runs several rigs side by side (a project's test suites) says so with BENCH_KIT_OURS (`rig.OURS`, D-186): what its
  other rigs use is left out of the judged number and stands beside it as `ours_own_l3`. The in-run monitor still counts them
  as foreign: a measurement beside them is disturbed, whoever started them.
Memory (D-109; unda's handoff 2026-11-19, its POSTMORTEM: swap full and the display GPU out of VRAM while a GUI
calibrate ran, another program of the user aborted). `headroom()` reads MemAvailable and swap, and the free VRAM of a render node
(amdgpu's `mem_info_vram_*`; a GPU without them, Intel's, is recorded as not counted). `Rig.up()` refuses below
the rig's floors (`Rig(mem_floor_gib=8, vram_floor_gib=2)`, unda's own bars; the VRAM floor on a GUI rig's display
GPU), `Rig.headroom()` runs the same check for a driver between runs; the same force overrides both.
"""
import os
import time
from pathlib import Path

from . import procfs

BAR = 1.5
MEM_FLOOR_GIB = 8.0   # MemAvailable at a rig start (D-109; unda's headroom())
VRAM_FLOOR_GIB = 2.0  # free VRAM on a GUI rig's display GPU (D-109)
FORCE_ENV = "BENCH_KIT_FORCE"
TOP = 5


class Busy(RuntimeError):
    """A rig start refused: the box is busy with someone else's work (D-093) or short of memory (D-109)."""


def forced(force=False):
    return bool(force) or os.environ.get(FORCE_ENV) == "1"


def _ticks():
    """{pid: (comm, utime + stime)} of every process now."""
    out = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            st = procfs.text(d / "stat")
        except OSError:
            continue
        f = st[st.rindex(")") + 2:].split()
        out[int(d.name)] = (st[st.index("(") + 1:st.rindex(")")], int(f[11]) + int(f[12]))
    return out


def top_foreign(a, b, ours, secs, n=TOP):
    """The `n` busiest processes between tick maps `a` and `b` that are not in `ours`, as "comm 92.0%" (of one core)."""
    hz = os.sysconf("SC_CLK_TCK")
    rows = []
    for pid, (comm, t) in b.items():
        if pid in a and pid not in ours and secs > 0:
            pct = (t - a[pid][1]) / hz / secs * 100
            if pct >= 1:
                rows.append((pct, comm))
    rows.sort(reverse=True)
    return [f"{comm} {pct:.1f}%" for pct, comm in rows[:n]]


def check(cpus=None, roots=(), seconds=1.0, processes=True, top=TOP, beside=None):
    """One reading over `seconds`: {"time", "load" (1, 5, 15 min), "own_l3" (the cpus), "foreign_own_l3",
    "foreign_other_l3" (None on a one-domain box), "top_foreign" (names, or "not recorded"), "bar"}. `cpus`: the
    contenders' cpus (None: every cpu). `beside`: a function that gives the pids of the caller's own other programs, asked at both
    ends of the second; they are not foreign then, and {"ours_own_l3"} says how many cores they and their children had busy."""
    from .probes import disturb
    from .rig import format_cpus
    want = set(cpus) if cpus else set(range(os.cpu_count() or 1))
    mon = disturb.Monitor(roots=roots, cpus=want, every=seconds)
    near = disturb.Monitor(roots=roots, cpus=want, every=seconds) if beside else None  # with the caller's other programs as ours

    def look():
        if near:
            near.roots = [*roots, *beside()]
    pa = _ticks() if processes else {}
    look()
    mon.start()
    try:
        if near:
            near.start()
        a, na = mon.mark(), near and near.mark()
        t0 = time.monotonic()
        time.sleep(seconds)
        look()
        b, nb = mon.mark(), near and near.mark()
        secs = time.monotonic() - t0
        vals = every = mon.window(a, b)
        if near:
            vals = near.window(na, nb)
    finally:
        mon.stop()
        if near:
            near.stop()
    pb = _ticks() if processes else {}
    ours = disturb.tree([*(near or mon).roots, os.getpid()])
    own = set().union(*(mon.doms[i] for i in mon.own_doms))
    own_l3 = [v.get("foreign_own_l3_mean") or 0 for v in (every, vals)]
    return {
        **({"ours_own_l3": round(max(own_l3[0] - own_l3[1], 0), 3)} if near else {}),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "load": procfs.text("/proc/loadavg").split()[:3],
        "own_l3": format_cpus(own),
        "foreign_own_l3": vals.get("foreign_own_l3_mean"),
        "foreign_other_l3": vals.get("foreign_other_l3_mean"),
        "top_foreign": top_foreign(pa, pb, ours, secs, top) if processes else "not recorded",
        "bar": BAR,
    }


def text(chk):
    other = "" if chk.get("foreign_other_l3") is None else f", {chk['foreign_other_l3']} on the other"
    top = chk["top_foreign"] if isinstance(chk["top_foreign"], str) else (", ".join(chk["top_foreign"]) or "none")
    return (f"load {' '.join(chk['load'])}; foreign busy cores {chk['foreign_own_l3']} on the contenders' L3 "
            f"(cpus {chk['own_l3']}){other}; top foreign: {top}"
            + (f"; not counted, the caller's own other rigs: {chk['ours_own_l3']}" if "ours_own_l3" in chk else ""))


def refuse_above(chk, force=False):
    """Raise Busy when the foreign busy cores on the contenders' L3 exceed BAR, unless forced. Returns whether the
    reading was above the bar (a forced start above it is recorded as such)."""
    above = (chk.get("foreign_own_l3") or 0) > BAR
    chk["above_bar"] = above
    chk["forced"] = above and forced(force)
    if above and not forced(force):
        raise Busy(f"rig: refusing to start, the box is busy: {text(chk)}; bar {BAR} cores. "
                   f"Rig(..., force=True) or {FORCE_ENV}=1 runs anyway (D-093)")
    return above


GIB = 1 << 30


def headroom(render_node=None, meminfo="/proc/meminfo", drm="/sys/class/drm"):
    """{"time", "mem_available_gib", "swap_used_gib", "swap_total_gib", "vram_node", "vram_free_gib",
    "vram_total_gib"}: the memory a run can still take. `render_node` ("/dev/dri/renderD128"): whose VRAM to read;
    None reads none, and a GPU without amdgpu's counters gives None for both VRAM values (D-109)."""
    kb = {}
    for line in procfs.lines(procfs.text(meminfo)):
        k, _, v = line.partition(":")
        if k in ("MemAvailable", "SwapTotal", "SwapFree"):
            kb[k] = int(v.split()[0])
    missing = {"MemAvailable", "SwapTotal", "SwapFree"} - set(kb)
    if missing:
        raise RuntimeError(f"loadcheck: {meminfo} has no {', '.join(sorted(missing))}")
    out = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "mem_available_gib": round(kb["MemAvailable"] * 1024 / GIB, 2),
           "swap_used_gib": round((kb["SwapTotal"] - kb["SwapFree"]) * 1024 / GIB, 2),
           "swap_total_gib": round(kb["SwapTotal"] * 1024 / GIB, 2),
           "vram_node": render_node or None, "vram_free_gib": None, "vram_total_gib": None}
    if render_node:
        dev = Path(drm) / Path(render_node).name / "device"
        try:
            total = int((dev / "mem_info_vram_total").read_text())
            used = int((dev / "mem_info_vram_used").read_text())
        except (OSError, ValueError):
            return out  # no VRAM counter (an Intel iGPU): recorded as not counted, never judged
        out["vram_free_gib"] = round((total - used) / GIB, 2)
        out["vram_total_gib"] = round(total / GIB, 2)
    return out


def headroom_text(hr):
    vram = ("no VRAM counter" if hr["vram_node"] and hr["vram_free_gib"] is None else
            f"VRAM free {hr['vram_free_gib']} of {hr['vram_total_gib']} GiB on {hr['vram_node']}" if hr["vram_node"]
            else "VRAM not read")
    return (f"MemAvailable {hr['mem_available_gib']} GiB, swap used {hr['swap_used_gib']} of "
            f"{hr['swap_total_gib']} GiB, {vram}")


def refuse_low(hr, mem_floor_gib=MEM_FLOOR_GIB, vram_floor_gib=VRAM_FLOOR_GIB, force=False):
    """Raise Busy when MemAvailable is under `mem_floor_gib` or the counted free VRAM under `vram_floor_gib`, unless
    forced (D-109). A floor of 0 or None is not judged. Records the floors and what was low in `hr`; returns whether
    anything was."""
    low = []
    if mem_floor_gib and hr["mem_available_gib"] < mem_floor_gib:
        low.append(f"MemAvailable {hr['mem_available_gib']} GiB under {mem_floor_gib}")
    if vram_floor_gib and hr["vram_free_gib"] is not None and hr["vram_free_gib"] < vram_floor_gib:
        low.append(f"free VRAM {hr['vram_free_gib']} GiB under {vram_floor_gib} on {hr['vram_node']}")
    hr["floors_gib"] = {"mem": mem_floor_gib or None, "vram": vram_floor_gib or None}
    hr["low"] = low
    hr["forced"] = bool(low) and forced(force)
    if low and not forced(force):
        raise Busy(f"rig: refusing, the box is short of memory: {'; '.join(low)} ({headroom_text(hr)}). "
                   f"Rig(..., force=True) or {FORCE_ENV}=1 runs anyway; Rig(mem_floor_gib=..., vram_floor_gib=...) "
                   f"sets the floors (D-109)")
    return bool(low)
