# SPDX-License-Identifier: GPL-3.0-or-later
"""The implicit Vulkan layers a contender would load, and the variables that turn them off (T-106, D-139).

    more, record = vklayers.off(env)   # env: the contender's; `Rig.env_for` does this and keeps `rig.vk_layers`

An implicit layer is a library the Vulkan loader puts into every program that uses Vulkan, unasked, because a manifest
in one of its `implicit_layer.d` directories says so: overlays, frame generators, capture hooks. One desktop has ten besides
Mesa's; one of them replaced vkcube's swapchain inside the rig (T-100, journal 0090). A contender is measured without
them, on every box the same.
- Every manifest names its own off switch (`disable_environment`). The loader skips an implicit layer that names none
  (its text: "doesn't contain required layer object disable_environment in the manifest JSON file, skipping this
  layer"), so such a one is recorded as skipped, not switched.
- `VK_LAYER_MESA_device_select` stays: it is the driver's own part, and `MESA_VK_DEVICE_SELECT` needs it.
- The directories are the loader's, read from the contender's own environment: its fresh HOME hides the owner's
  `~/.local/share/vulkan`, so a layer there (Steam's) is neither loaded nor listed.
- A switch is a name a manifest's author chose, and any package or any variable of the caller's can bring a manifest. Only a
  name that begins as every known one does is set (`SWITCH`), to a short word. Another one is refused and named, and its layer
  stays on: HOME, NODE_OPTIONS, and ELECTRON_DISABLE_SANDBOX too, so "DISABLE" anywhere in the name is not enough.
- A bench that measures a layer takes its variable out of the environment again: `record["off"]` names it.
"""
import re
from pathlib import Path

from . import clean

KEEP = ("VK_LAYER_MESA_device_select",)
SUB = "vulkan/implicit_layer.d"
SWITCH = re.compile(r"DISABLE_[A-Za-z0-9_]+")
VALUE = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def dirs(env):
    """Where the loader looks for implicit layers under `env`, each once, in its order (as strace shows loader 1.4.363 open
    them)."""
    only = env.get("VK_IMPLICIT_LAYER_PATH")
    if only:
        found = only.split(":")
    else:
        home = env.get("HOME", "")
        roots = [env.get("XDG_CONFIG_HOME") or f"{home}/.config", *(env.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":"),
                 "/etc", env.get("XDG_DATA_HOME") or f"{home}/.local/share",
                 *(env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")]
        found = (env.get("VK_ADD_IMPLICIT_LAYER_PATH") or "").split(":") + [f"{r}/{SUB}" for r in roots if r]
    return [Path(d) for d in dict.fromkeys(found) if d]


def layers(env):
    """[(layer name, its disable_environment or {})] of every manifest in `dirs`, and the names of unreadable files."""
    out, unreadable = [], []
    for d in dirs(env):
        for f in sorted(d.glob("*.json")) if d.is_dir() else [d] if d.suffix == ".json" and d.is_file() else []:
            try:
                doc = clean.parsed(f.read_text())
                for one in doc["layers"] if "layers" in doc else [doc["layer"]]:
                    out.append((str(one["name"]), {str(k): str(v) for k, v in (one.get("disable_environment") or {}).items()}))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                unreadable.append(f.name)
    return out, unreadable


def off(env):
    """(the variables to add to `env`, the record: {"off": {layer: its variables}, "kept": [...], "switch refused":
    {layer: its variables}, "skipped by the loader": [...], "unreadable": [...]}, the last three only when there are any)."""
    found, unreadable = layers(env)
    more, rec = {}, {"off": {}, "kept": sorted({n for n, _ in found if n in KEEP})}
    for name, switch in found:
        if name in KEEP:
            continue
        if any(not SWITCH.fullmatch(k) or not VALUE.fullmatch(v) for k, v in switch.items()):
            rec.setdefault("switch refused", {})[name] = " ".join(switch)
        elif switch:
            more.update(switch)
            rec["off"][name] = " ".join(f"{k}={v}" for k, v in switch.items())
        else:
            rec.setdefault("skipped by the loader", []).append(name)
    if unreadable:
        rec["unreadable"] = unreadable
    return more, rec
