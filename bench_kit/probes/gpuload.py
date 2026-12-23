# SPDX-License-Identifier: GPL-3.0-or-later
"""Foreign GPU load while a run is measured: the GPU's twin of `probes.disturb` (D-029; reeve's handoff, 2026-10-12).

    mon = Monitor(roots=rig.our_pids())   # device: the GPU the rig renders on, unless a PCI address is given
    mon.start()
    a = mon.mark(); ...the run...; vals = mon.window(a, mon.mark())   # {metric: value}
    mon.stop()
    vals = reading(2.0)                   # one 2 s window, for a preflight before anything starts

reeve's local model fell from about 25 to 5.5 tokens/s beside another program on the same GPU (2026-10-11), and
nothing recorded it: marks see only the sessions that cooperate, `disturb` counts CPU, `gpumem` gives memory. Once a
second, and at every `mark()`, this reads:
- the device's `gpu_busy_percent` (amdgpu sysfs: the firmware's GFX activity, a sampled value, not a sum);
- every readable DRM client of that device: the fdinfo of each fd that points at /dev/dri/, counted once per
  (`drm-pdev`, `drm-client-id`), with its gfx and compute engine time (`drm-engine-gfx`, `drm-engine-compute`:
  cumulative ns; Vulkan compute may land on either ring; i915's 3D ring is `drm-engine-render`,
  read on an old notebook 2026-10-16) and its VRAM (`drm-total-vram`: on kernel 7.2 the
  resident counts summed to 1528 MiB over 9 clients of a device with 871 MiB in use, 2026-10-12);
- the device's VRAM in use (`gpumem.devices`).
Ours = clients held by a process of our tree (the roots, this process and every descendant: `disturb.tree`);
foreign = every other readable client. Unattributed = busy minus ours minus foreign, floored at 0: clients of other
users (a system Ollama) and of processes whose fdinfo the user cannot read (sway, which holds capabilities) land
there.

Per window (METRICS), as shares of the window's time:
- `gpu_busy_mean`: the mean of the busy samples inside the window, ends included;
- `ours_gpu_mean`, `foreign_gpu_mean`: engine-seconds per second (gfx and compute can overlap, so over 1 is
  possible); `foreign_gpu_peak`: the largest whole tick inside the window, never below the mean;
- `unattributed_gpu_mean`;
- `foreign_vram_mib`: the foreign clients' VRAM at the window's end; `gpu_vram_used_mib`: the device's.
A client first seen inside the window counts its whole time since it was created; a client gone between two readings
loses the time since it was last seen (under a tick). Video decode / encode, jpeg and copy engines are not counted.
Without `gpu_busy_percent` (not amdgpu) the busy and unattributed metrics are left out. A tick checks every fd of
new pids and of our tree, and re-reads the DRM fds found before; every `full_every`-th tick and every mark check
all fds (14 ms for 9000 fds here), so a foreign process that opens the GPU later is seen within `full_every` ticks,
its time counted at once. Recorded and shown, never deciding (as D-026); counts only, never process names.
"""
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import procfs
from . import gpumem
from .disturb import tree  # noqa: F401 (also the API's: the tree a reading calls ours)

ENGINES = ("gfx", "compute", "render")  # amdgpu names no render engine, i915 no gfx: never counted twice
METRICS = (("gpu_busy_mean", "share"), ("ours_gpu_mean", "share"), ("foreign_gpu_mean", "share"),
           ("foreign_gpu_peak", "share"), ("unattributed_gpu_mean", "share"), ("foreign_vram_mib", "MiB"),
           ("gpu_vram_used_mib", "MiB"))
NAMES = frozenset(m for m, _ in METRICS)


def client(text):
    """One fdinfo text -> {pdev, id, ns (gfx + compute), vram_kib}, or None when it is not a DRM client."""
    kv = dict((k.strip(), v.strip()) for k, v in (line.split(":", 1) for line in procfs.lines(text) if ":" in line))
    if "drm-client-id" not in kv:
        return None

    def kib(*keys):
        for k in keys:
            if k in kv:
                parts = kv[k].split()
                return int(parts[0]) * gpumem.UNITS.get(parts[1] if len(parts) > 1 else "B", 1)
        return 0

    ns = sum(int(kv[f"drm-engine-{e}"].split()[0]) for e in ENGINES if f"drm-engine-{e}" in kv)
    return {"pdev": kv.get("drm-pdev", ""), "id": kv["drm-client-id"], "ns": ns,
            "vram_kib": kib("drm-total-vram", "drm-memory-vram")}


def clients(pairs, pdev):
    """[(pid, fdinfo text)] -> {(pdev, client id): {ns, vram_kib, pids}} for the device `pdev`, each client once
    (a forked or duplicated fd is the same client)."""
    out = {}
    for pid, text in pairs:
        c = client(text)
        if c is None or c["pdev"] != pdev:
            continue
        key = (c["pdev"], c["id"])
        if key in out:
            out[key]["pids"].add(pid)
        else:
            out[key] = {"ns": c["ns"], "vram_kib": c["vram_kib"], "pids": {pid}}
    return out


def _drm_fds(pid):
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return []
    out = []
    for fd in fds:
        try:
            if os.readlink(f"/proc/{pid}/fd/{fd}").startswith("/dev/dri/"):
                out.append(fd)
        except OSError:
            pass
    return out


def scan(known=None, always=()):
    """([(pid, fdinfo text)] of every readable fd that points at /dev/dri/, {pid: [those fds]}). Every fd of every
    process is checked (14 ms for 9000 fds here) unless `known` (the dict a previous scan returned) is given: then
    only new pids and those in `always` are checked fd by fd, and the others' known DRM fds are re-read."""
    pairs, found = [], {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        fds = known[pid] if known is not None and pid in known and pid not in always else _drm_fds(pid)
        found[pid] = fds
        for fd in fds:
            try:
                pairs.append((pid, procfs.text(f"/proc/{pid}/fdinfo/{fd}")))
            except OSError:
                pass
    return pairs, found


def display_device():
    """The PCI address of the GPU the rig renders on (`rig.display_render_node`)."""
    from ..rig import display_render_node
    node = display_render_node()
    if not node:
        raise RuntimeError("gpuload: no DRM render node on this machine")
    return Path(f"/sys/class/drm/{Path(node).name}/device").resolve().name


def busy_percent(pdev):
    """The device's `gpu_busy_percent`, or None where the driver has none."""
    try:
        return int(Path(f"/sys/bus/pci/devices/{pdev}/gpu_busy_percent").read_text())
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class Reading:
    t: float
    busy: object                                 # gpu_busy_percent, or None
    clients: dict = field(default_factory=dict)  # (pdev, id) -> (ns, vram_kib, ours)
    vram_used_mib: object = None


def step(x, y):
    """(ours ns, foreign ns) between readings `x` and `y`: each client's growth, its whole time when it is new in `y`;
    a client gone by `y` adds nothing."""
    ours = foreign = 0
    for key, (ns, _vram, mine) in y.clients.items():
        d = max(ns - (x.clients[key][0] if key in x.clients else 0), 0)
        if mine:
            ours += d
        else:
            foreign += d
    return ours, foreign


def summarize(a, b, ticks):
    """The metrics between readings `a` and `b`, with the `ticks` taken between them (module doc)."""
    secs = b.t - a.t
    if secs <= 0:
        return {}
    inside = sorted((t for t in ticks if a.t < t.t < b.t), key=lambda t: t.t)
    chain = [a] + inside + [b]
    ours = foreign = 0
    for x, y in zip(chain, chain[1:]):
        o, f = step(x, y)
        ours, foreign = ours + o, foreign + f
    ours, foreign = ours / 1e9 / secs, foreign / 1e9 / secs
    whole = [step(x, y)[1] / 1e9 / (y.t - x.t) for x, y in zip(inside, inside[1:]) if y.t > x.t]
    out = {"ours_gpu_mean": round(ours, 3), "foreign_gpu_mean": round(foreign, 3),
           "foreign_gpu_peak": round(max(whole + [foreign]), 3)}
    samples = [r.busy for r in chain if r.busy is not None]
    if samples:
        out["gpu_busy_mean"] = round(sum(samples) / len(samples) / 100, 3)
        out["unattributed_gpu_mean"] = round(max(out["gpu_busy_mean"] - ours - foreign, 0), 3)
    out["foreign_vram_mib"] = round(sum(v for _ns, v, mine in b.clients.values() if not mine) / 1024, 1)
    if b.vram_used_mib is not None:
        out["gpu_vram_used_mib"] = b.vram_used_mib
    return out


class Monitor:
    """Foreign GPU load on one device, sampled once a second on a daemon thread (module doc)."""

    def __init__(self, roots=(), device=None, every=1.0, full_every=5):
        self.roots, self.every, self.full_every = [int(p) for p in roots], every, full_every
        self.device = device or display_device()
        self.ticks, self.tick_ms = [], []
        self._lock, self._stop, self._th = threading.Lock(), threading.Event(), None
        self._known, self._n = None, 0   # the last scan's {pid: DRM fds}; ticks since the last full scan

    def describe(self):
        """For a CSV header or a log line: the device, and whether its busy share is read."""
        return f"gpu {self.device}" + ("" if busy_percent(self.device) is not None else " (no gpu_busy_percent)")

    def _read(self, full=True):
        """A reading. A full scan checks every fd of every process; the others check new pids and our tree fd by fd
        and re-read the DRM fds found before: a foreign process that opens the GPU later is seen within
        `full_every` ticks, its whole time since then counted at once."""
        with self._lock:
            ours = tree(self.roots + [os.getpid()])
            full = full or self._known is None or self._n + 1 >= self.full_every
            pairs, self._known = scan(None if full else self._known, ours)
            self._n = 0 if full else self._n + 1
            found = clients(pairs, self.device)
            used = gpumem.devices().get(self.device)
            return Reading(time.monotonic(), busy_percent(self.device),
                           {k: (c["ns"], c["vram_kib"], bool(c["pids"] & ours)) for k, c in found.items()},
                           used[0] // 1048576 if used else None)

    def start(self):
        """The first reading (only differences between readings count), then the thread."""
        if self._th:
            raise RuntimeError("gpuload: the monitor is already running")
        if not Path(f"/sys/bus/pci/devices/{self.device}").exists():
            raise RuntimeError(f"gpuload: no PCI device {self.device}")
        self.ticks.append(self._read())
        self._th = threading.Thread(target=self._loop, name="bench_kit-gpuload", daemon=True)
        self._th.start()
        return self

    def _loop(self):
        while not self._stop.wait(self.every):
            t0 = time.thread_time()
            r = self._read(full=False)
            self.tick_ms.append((time.thread_time() - t0) * 1000)
            self.ticks.append(r)

    def mark(self):
        """A reading now, for `window`."""
        return self._read()

    def window(self, a, b):
        """The metrics between marks `a` and `b`."""
        with self._lock:
            ticks = list(self.ticks)
        return summarize(a, b, ticks)

    def cost_ms(self):
        """The mean CPU time of one tick, in ms."""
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


def reading(secs, roots=(), device=None):
    """One window of `secs` seconds from now: a preflight's look at the GPU before anything starts."""
    with Monitor(roots, device) as m:
        a = m.mark()
        time.sleep(secs)
        return m.window(a, m.mark())


def text(vals):
    """`gpu busy 0.42; foreign 0.30 mean, 0.55 peak; unattributed 0.10; foreign vram 812 MiB` ("" without values)."""
    if not vals:
        return ""
    out = []
    if "gpu_busy_mean" in vals:
        out.append(f"gpu busy {vals['gpu_busy_mean']:.2f}")
    out.append(f"foreign {vals['foreign_gpu_mean']:.2f} mean, {vals['foreign_gpu_peak']:.2f} peak")
    if "unattributed_gpu_mean" in vals:
        out.append(f"unattributed {vals['unattributed_gpu_mean']:.2f}")
    out.append(f"foreign vram {vals['foreign_vram_mib']:.0f} MiB")
    return "; ".join(out)
