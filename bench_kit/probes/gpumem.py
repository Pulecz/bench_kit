# SPDX-License-Identifier: GPL-3.0-or-later
"""GPU memory per process (/proc/<pid>/fdinfo DRM clients) and per device (amdgpu sysfs); from blik's
bench (spike S10). fdinfo on kernel 7.2 once reported 923 GiB resident for one Xwayland client on a
16 GiB card, so the device-wide delta around a launch is the cross-check."""
from pathlib import Path

from .. import procfs

UNITS = {"B": 1 / 1024, "KiB": 1, "MiB": 1024, "GiB": 1024 * 1024}


def process_kib(pid):
    """(VRAM KiB, GTT KiB) over the process's DRM clients, or (None, None) when it cannot be read (`clients_kib`)."""
    texts = []
    try:
        for f in Path(f"/proc/{pid}/fdinfo").iterdir():
            try:
                texts.append(f.read_text())
            except OSError:
                continue
    except OSError:
        return None, None
    return clients_kib(texts)


def clients_kib(texts):
    """(VRAM KiB, GTT KiB) over the fdinfo `texts`, one count per DRM client. None for a counter that no client's driver has
    (i915 has neither: a row must not claim 0 there); 0 only when it is known, as for a process without a client."""
    seen = {}
    for text in texts:
        kv = dict(line.split(":", 1) for line in procfs.lines(text) if ":" in line)
        if "drm-client-id" not in kv:
            continue

        def kib(*keys):
            for k in keys:
                if k in kv:
                    parts = kv[k].split()
                    return int(parts[0]) * UNITS.get(parts[1] if len(parts) > 1 else "B", 1)
            return None

        seen[(kv.get("drm-pdev", "").strip(), kv["drm-client-id"].strip())] = (
            kib("drm-resident-vram", "drm-memory-vram"), kib("drm-resident-gtt", "drm-memory-gtt"))

    def total(i):
        known = [c[i] for c in seen.values() if c[i] is not None]
        return sum(known) if known or not seen else None

    return total(0), total(1)


def devices():
    """{pci address: (used bytes, total bytes)} of every DRM device with amdgpu's VRAM counters."""
    out = {}
    for dev in Path("/sys/class/drm").glob("card[0-9]*/device"):
        used, total = dev / "mem_info_vram_used", dev / "mem_info_vram_total"
        if used.exists() and total.exists():
            out[dev.resolve().name] = (int(used.read_text()), int(total.read_text()))
    return out
