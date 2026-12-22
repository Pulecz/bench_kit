# SPDX-License-Identifier: GPL-3.0-or-later
"""What a step needs on a fleet box, checked there before a plan is shown (T-083, POSTMORTEM 2026-10-16: an approved
plan met an unmounted packs path, missing Pillow and python-evdev, no write access to /dev/uinput and a missing
`magick` only at run time).

    requires = { bins = ["magick"], python = ["PIL", "evdev"], devices = ["/dev/uinput"],
                 paths = { packs = "~/packs" } }

- `bins`: on PATH (`shutil.which`);
- `python`: importable by the box's `python` (`importlib.util.find_spec`, so nothing is imported);
- `devices`: present, readable and writable by the user (a key device is written to);
- `paths`: present; each under a label, and only the label is ever printed (a path can name private data, D-016).

The controller sends this file's source to the box's `python -I -` with the steps as JSON in argv[1]; it prints one JSON
document and measures nothing. Stdlib only, no import from the kit: the box has no kit installed.
"""
import importlib.util
import json
import os
import shutil
import sys

KINDS = ("bins", "python", "devices", "paths")


def validate(requires, where):
    """A `requires` table as a queue step or `--require` names it -> itself; ValueError naming `where` otherwise."""
    want = (f"{where}: requires = {{ bins = [..], python = [..], devices = [..], paths = {{ label = \"path\" }} }}, "
            "each optional, names non-empty")
    if not isinstance(requires, dict) or not requires or set(requires) - set(KINDS):
        raise ValueError(want)
    for kind in ("bins", "python", "devices"):
        v = requires.get(kind, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise ValueError(want)
    p = requires.get("paths", {})
    if not isinstance(p, dict) or not all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in p.items()):
        raise ValueError(want)
    return requires


def check(requires, which=shutil.which, find_spec=importlib.util.find_spec, access=os.access,
          exists=os.path.exists, expand=os.path.expanduser):
    """{kind: [names] or {label: path}} -> {"missing": [...], "ok": n}; a missing item reads `kind:name`, a path
    `paths:label`, never its value."""
    missing, ok = [], 0
    for b in requires.get("bins", []):
        if which(b):
            ok += 1
        else:
            missing.append(f"bins:{b}")
    for m in requires.get("python", []):
        try:
            found = find_spec(m) is not None
        except (ImportError, ValueError):
            found = False
        if found:
            ok += 1
        else:
            missing.append(f"python:{m}")
    for d in requires.get("devices", []):
        if not exists(d):
            missing.append(f"devices:{d} (absent)")
        elif not access(d, os.R_OK | os.W_OK):
            missing.append(f"devices:{d} (no read and write access)")
        else:
            ok += 1
    for label, p in sorted(requires.get("paths", {}).items()):
        if exists(expand(p)):
            ok += 1
        else:
            missing.append(f"paths:{label}")
    return {"missing": missing, "ok": ok}


def main(argv):
    steps = json.loads(argv[1])
    print(json.dumps({name: check(req) for name, req in steps.items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
