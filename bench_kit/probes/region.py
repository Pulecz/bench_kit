# SPDX-License-Identifier: GPL-3.0-or-later
"""A screen region sampled in a loop through grim (from blik's bench): when did the picture change,
and when did it settle on image content.

    p = RegionProbe((x, y, w, h), env); p.start(); ...; p.snapshot(); p.stop.set()
    p.hold()      # from a launch until the window maps, and while an idle number is taken
    p.resume()

A probe can be the thing it measures: back-to-back grim copies keep sway busy, and a Vulkan
viewer's start waits on the compositor (blik spike S14: its surface setup 28-73 ms with the probe
against 10-12 ms without; blik:D-117). `hold()` stops the copies and returns once the one in
flight has finished; nothing is lost from a launch, since a window shows no pixels before it maps.
On a real 60 Hz screen a watched window's own frame came 13 to 16 ms later while this probe ran (spike S6 part E, journal
0182). There it put the first paint that Chromium and blik report themselves 106 to 137 ms later (part F, journal 0221): use
`probes.frames` on a real screen, and read a program's own paint times in runs without a probe.
Each sample is (t_mid, duration, mean, std, gray) with t_mid the middle of the grim call that saw
it (CLOCK_MONOTONIC seconds). On blik's rig (DP-1, 2026-10-08) a sample every 6.9 ms median, 11.5 ms
max, 0 false positives in a 5 s idle check (`false_positives`). Works on any sway output grim can
capture: the owner's (env None) or the rig's headless one (env = rig.driver_env()). Needs numpy.

A powered-off output draws no frame, and grim waits for one forever (2026-10-15: an old notebook's eDP-1 after a
`--display off` run). `grab` therefore times out (GRAB_TIMEOUT_S) and raises, and the probe reads the output's power
from sway before its first capture and refuses an output it sees off (T-071).

**A failed capture** (T-129, D-146): grim times out now and then on a busy box. The probe tries again after RETRY_S; a
second failure in a row sets `error` and stops the sampling until the next `resume()`, so it costs one window of a batch
and not the rest. `resume()` clears `error`, except where the output was found powered off: that ends the probe. Every failed
capture stays in `failures`, and `failed(t0, t1)` gives those that touch a run: the picture may have changed while nothing
looked, so a screen time from such a run is not judged. The first sample after a hole says so too: its duration is the whole
hole, its time the middle of it.
"""
import subprocess
import threading
import time

import numpy as np

from .. import clean


GRAB_TIMEOUT_S = 2.0  # the slowest capture seen is about 25 ms (blik, DP-1); an off output never answers
RETRY_S = 1.0  # after a failed capture (T-129)

ROOM = 2 << 30  # bytes of pictures a probe holds: 258 of a 1080p screen, 64 of a 4K one


def grab(region, env=None, timeout=GRAB_TIMEOUT_S):
    """One grim capture of (x, y, w, h) -> (grayscale float array, t_start, t_end). RuntimeError after `timeout`
    seconds without a frame (T-071)."""
    x, y, w, h = region
    t0 = time.monotonic()
    try:
        r = subprocess.run(["grim", "-g", f"{x},{y} {w}x{h}", "-t", "ppm", "-"], capture_output=True, env=env,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"grim gave no frame of {w}x{h}+{x}+{y} within {timeout} s: is the output powered off? "
                           "(swaymsg -t get_outputs; T-071)") from None
    t1 = time.monotonic()
    if r.returncode != 0:
        raise RuntimeError(f"grim failed: {r.stderr.decode(errors='replace').strip()}")
    parts = r.stdout.split(b"\n", 3)  # P6\n<w> <h>\n255\n<rgb>
    pw, ph = (int(v) for v in parts[1].split())
    px = np.frombuffer(parts[3], dtype=np.uint8, count=pw * ph * 3).reshape(ph, pw, 3)
    return px.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32), t0, t1


def output_off(region, env=None):
    """The name of the output under the region's top-left corner when sway reports it powered off, else None. None
    too when sway cannot be asked (no swaymsg, no socket): `grab`'s timeout is the guard then."""
    try:
        r = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True, text=True, env=env, timeout=5)
        outs = clean.parsed(r.stdout) if r.returncode == 0 else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    x, y = region[0], region[1]
    for o in outs:
        rc = o.get("rect") or {}
        if (o.get("active") and rc.get("x", 0) <= x < rc.get("x", 0) + rc.get("width", 0)
                and rc.get("y", 0) <= y < rc.get("y", 0) + rc.get("height", 0)):
            return o.get("name") if o.get("power") is False else None
    return None


def let_go(samples, keep, room):
    """After each new sample, the probe's lock held: at most `keep` samples, and at most `room` bytes of pictures. The oldest lose
    their picture (None) and keep their time and numbers, so a driver that needs one too late fails; it is never handed a
    later one for it."""
    if len(samples) > keep:
        del samples[: keep // 2]
    i = len(samples) - 1 - max(1, room // samples[-1][4].nbytes)
    while i >= 0 and samples[i][4] is not None:
        samples[i] = (*samples[i][:4], None)
        i -= 1


def stats(gray):
    return float(gray.mean()), float(gray.std())


def ncc(a, b):
    """Normalized cross-correlation of two equal-shape arrays; -1..1."""
    a = a - a.mean()
    b = b - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d else 0.0


class RegionProbe(threading.Thread):
    def __init__(self, region, env=None, keep=20000, room=ROOM):
        super().__init__(daemon=True)
        self.region, self.env, self.keep, self.room = region, env, keep, room  # `room`: bytes of pictures (`let_go`)
        self.lock = threading.Lock()
        self.samples = []
        self.stop = threading.Event()
        self.paused = threading.Event()  # set by hold(): the loop makes no grim call while it is set
        self.held = threading.Event()  # set by the loop once it is paused and no capture is in flight
        self.error = None  # of this hold / resume window: two captures in a row failed, or the output is off
        self.failures = []  # every failed capture: (start, end, message)
        self.over = False  # the output is off: no resume() brings the probe back

    def hold(self, timeout=0.5):
        """Stop sampling; return once the capture in flight, if any, has finished (True), or after
        `timeout` seconds without the loop's confirmation (False: the probe was not started, or died)."""
        self.paused.set()
        return self.held.wait(timeout)

    def resume(self):
        """Sample again, in a new window: the last window's `error` is gone (its failures stay in `failures`)."""
        if not self.over:
            self.error = None
        self.paused.clear()

    def failed(self, t0=None, t1=None):
        """The failed captures that touch [t0, t1] (monotonic seconds), as (start, end, message)."""
        with self.lock:
            return [f for f in self.failures if (t0 is None or f[1] >= t0) and (t1 is None or f[0] <= t1)]

    def _output_is_off(self):
        off = output_off(self.region, self.env)
        if off:
            self.over = True
            self.error = RuntimeError(f"output {off} is powered off: no frame to capture (T-071; fleet --display on)")
        return bool(off)

    def run(self):
        if self._output_is_off():
            return
        since = None  # the start of a failed capture whose second try is due
        while not self.stop.is_set():
            if self.paused.is_set() or self.error:
                since = None
                if self.paused.is_set():
                    self.held.set()
                time.sleep(0.001)
                continue
            self.held.clear()
            began = time.monotonic()
            try:
                gray, t0, t1 = grab(self.region, self.env)
            except Exception as e:  # noqa: BLE001 - surfaced to the driver
                with self.lock:
                    self.failures.append((began, time.monotonic(), str(e)))
                if since is None:
                    since, again = began, time.monotonic() + RETRY_S
                    while time.monotonic() < again and not (self.stop.is_set() or self.paused.is_set()):
                        time.sleep(0.005)
                    continue
                if self._output_is_off():
                    return
                self.error = e
                continue
            if since is not None:
                t0, since = since, None
            m, s = stats(gray)
            with self.lock:
                self.samples.append(((t0 + t1) / 2, t1 - t0, m, s, gray))
                let_go(self.samples, self.keep, self.room)

    def clear(self):
        with self.lock:
            self.samples.clear()

    def snapshot(self):
        with self.lock:
            return list(self.samples)

    def capture_ms(self, t0=None, t1=None):
        """The median grim capture time (ms) of the samples whose middle falls in [t0, t1] (monotonic seconds), or
        None. Record it per run beside the screen times and declare it (`# capture:`), so compare judges a screen time
        only where the capture held (D-025; blik journal 0122: DP-1 captures 12-14 ms one day, 17-18 the next)."""
        with self.lock:
            ds = sorted(d for t, d, *_ in self.samples if (t0 is None or t >= t0) and (t1 is None or t <= t1))
        if not ds:
            return None
        mid = len(ds) // 2
        return 1000 * (ds[mid] if len(ds) % 2 else (ds[mid - 1] + ds[mid]) / 2)


def false_positives(region, seconds=5.0, env=None, threshold=2.0):
    """Sample a STILL screen for `seconds`: (samples, period median s, period max s, changes seen).
    Any change over `threshold` grey levels on a still screen is a false positive."""
    ts, last, changes = [], None, 0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        g, t0, t1 = grab(region, env)
        ts.append((t0 + t1) / 2)
        m = float(g.mean())
        if last is not None and abs(m - last) > threshold:
            changes += 1
        last = m
    gaps = sorted(b - a for a, b in zip(ts, ts[1:])) or [0.0]
    return len(ts), gaps[len(gaps) // 2], gaps[-1], changes
