# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-project rig profiles (D-010): what a project's runs need from the rig, named once.

    rig = Rig("unda", scratch, profile="unda")      # bench_kit/conf/profiles/unda.toml
    rig = Rig("x", scratch, profile="path/x.toml")  # a project's own file
    rig.up()                                       # gui / audio / reserve from the profile

Fields (unknown ones fail loudly):
- `gui`, `audio`, `dbus`: what `Rig.up` starts when the call does not say;
- `reserve`: "owner" (the owner's bar, kit 0.1.1) or [top, bottom] pixels of the headless output;
- `contenders`: "big" (the CCD with the larger L3), "small" or "all" (unpinned);
- `driver`: "unpinned", or "other" (the driver, its probes and the daemons it starts go to the
  CPUs the contenders do not use; unda's batch 1);
- `probes`: the probe names a run records in its manifest (`manifest.static(probes=...)`);
- `publish`: "gated" (headless numbers wait for the parity verdict, D-006) or "local" (results never
  leave the owner's machine; no parity gate, D-011);
- `watch`: paths under the owner's HOME whose files must not change during a run (unda's player
  configs); checked by metadata at `up` and `down`.
"""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import clean

DIR = Path(__file__).resolve().parent / "conf" / "profiles"
CHOICES = {"contenders": ("big", "small", "all"), "driver": ("unpinned", "other"), "publish": ("gated", "local")}


@dataclass
class Profile:
    name: str
    gui: bool = False
    audio: bool = False
    dbus: bool = True
    reserve: object = "owner"
    contenders: str = "big"
    driver: str = "unpinned"
    probes: list = field(default_factory=list)
    publish: str = "gated"
    watch: list = field(default_factory=list)

    def record(self):
        """What a manifest keeps of the profile."""
        return {"name": self.name, "publish": self.publish, "contenders": self.contenders, "driver": self.driver,
                "reserve": self.reserve, "probes": list(self.probes), "watch": list(self.watch)}


def load(name_or_path):
    """A kit profile by name (conf/profiles/<name>.toml) or a project's own TOML file by path."""
    s = str(name_or_path)
    path = Path(s) if (s.endswith(".toml") or "/" in s) else DIR / f"{s}.toml"
    if not path.is_file():
        have = ", ".join(sorted(p.stem for p in DIR.glob("*.toml")))
        raise SystemExit(f"profiles: no profile {s!r} (kit profiles: {have})")
    data = clean.parsed(path.read_text(), tomllib.loads)
    known = set(Profile.__dataclass_fields__) - {"name"}
    unknown = set(data) - known
    if unknown:
        raise SystemExit(f"profiles: {path.name}: unknown keys {sorted(unknown)} (known: {sorted(known)})")
    for key, allowed in CHOICES.items():
        if key in data and data[key] not in allowed:
            raise SystemExit(f"profiles: {path.name}: {key} = {data[key]!r}, not one of {allowed}")
    r = data.get("reserve", "owner")
    if r != "owner" and not (isinstance(r, list) and len(r) == 2 and all(isinstance(v, int) and v >= 0 for v in r)):
        raise SystemExit(f"profiles: {path.name}: reserve = {r!r}, not \"owner\" or [top, bottom]")
    return Profile(name=path.stem, **data)
