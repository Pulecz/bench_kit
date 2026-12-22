# SPDX-License-Identifier: GPL-3.0-or-later
"""Does a key reach the contender? Asked before a key is timed, for every contender and every key (C-17, T-043, D-129).

A virtual key that a program ignores leaves a gap nobody sees: swayimg and oculante once ignored every wtype key, and
pqiv's `next` was never measured on 2026-10-13. Here each key is sent once and the window watched; one line per contender
and key says what happened, and a key with no effect reads MISSING.

    probe = region.RegionProbe(rect, denv); probe.start()
    found = reach.check("swayimg", {"next": "Right", "zoom": "plus"}, kb.tap, probe, alive=lambda: p.poll() is None)
    for row in reach.rows(found): writer.row(**row)         # metric reach_<key>, invalid with the reason as its note
    reach.require(found)                                    # or: stop here, naming every key that did nothing

- States: `reached` (the picture changed after the key), `MISSING` (it did not, within `timeout`), `not still` (it never
  stopped changing by itself, so a change proves nothing), `ended` (the program went away: a key that quits it is no
  answer).
- The picture must stand still for `still` seconds first: longer than a cursor's blink, so that a blink is not taken for
  an answer.
- The caller picks content on which each key shows: `next` on the last image changes nothing, and reads MISSING.
- `ms` is from before the key was sent to the middle of the first capture that differs: a check, not a measurement.
"""
import time
from dataclasses import dataclass

import numpy as np

LEVELS, PIXELS = 8, 64  # a change: at least PIXELS pixels (or 1 % of a smaller region) that moved by more than LEVELS


@dataclass
class Key:
    contender: str
    key: str
    state: str  # reached, MISSING, not still, ended
    ms: object  # milliseconds to the first changed capture, or None
    note: str = ""


def changed(a, b):
    return int((np.abs(a - b) > LEVELS).sum()) >= min(PIXELS, max(1, a.size // 100))


def _captures(probe, after, until):
    """The probe's samples whose capture began after `after`, as they arrive, until the moment `until`."""
    last = after
    while True:
        new = [s for s in probe.snapshot() if s[0] > last and s[0] - s[1] / 2 >= after]
        for s in new:
            last = s[0]
            yield s
        if probe.error:
            raise RuntimeError(f"reach: the screen probe stopped: {probe.error}")
        if time.monotonic() >= until:
            return
        if not new:
            time.sleep(0.002)


def _still(probe, still, settle):
    """The picture once it has not changed for `still` seconds, or None when it did not stop within `settle`."""
    now = time.monotonic()
    ref = None
    for s in _captures(probe, now, now + settle):
        if ref is None or changed(ref[4], s[4]):
            ref = s
        elif s[0] - ref[0] >= still:
            return s[4]
    return None


def check(contender, keys, tap, probe, timeout=1.0, still=0.7, settle=10.0, alive=None):
    """[Key] for each of `keys`, {name: what `tap` is called with}, in order. `tap`: `vkbd.VirtualKeyboard.tap`, or any
    function that sends one key. `probe`: a started `region.RegionProbe` on the contender's window. `alive`: a function,
    False once the contender is gone."""
    out = []
    for name, what in keys.items():
        probe.clear()
        before = _still(probe, still, settle)
        if before is None:
            out.append(Key(contender, name, "not still", None, f"the picture kept changing for {settle:g} s before the key"))
            continue
        t0 = time.monotonic()
        tap(what)
        hit = next((s for s in _captures(probe, t0, t0 + timeout) if changed(before, s[4])), None)
        if alive is not None and not alive():
            out.append(Key(contender, name, "ended", None, "the program was gone after the key"))
        elif hit is None:
            out.append(Key(contender, name, "MISSING", None, f"no change on the screen within {timeout:g} s of the key"))
        else:
            out.append(Key(contender, name, "reached", round((hit[0] - t0) * 1000, 1)))
    return out


def rows(found, version="", condition="warm", run=1):
    """The results rows of `check`: a key that was not reached is an invalid row whose note says so."""
    return [{"contender": k.contender, "version": version, "condition": condition, "metric": f"reach_{k.key}", "unit": "ms",
             "run": run, "value": "" if k.ms is None else k.ms, "valid": "yes" if k.state == "reached" else "no",
             "note": "" if k.state == "reached" else f"{k.state}: {k.note}"} for k in found]


def missing(found):
    """One line per key that was not reached, for a log: never an empty cell that nobody asks about."""
    return [f"{k.contender}: {k.key} {k.state} ({k.note})" for k in found if k.state != "reached"]


def require(found):
    """RuntimeError that names every contender and key not reached."""
    bad = missing(found)
    if bad:
        raise RuntimeError("reach: " + "; ".join(bad))
