# SPDX-License-Identifier: GPL-3.0-or-later
"""A screen region read by a client that stays connected to the compositor: one sample per frame that changed it, timed when
sway had that frame ready (T-019, D-132). Opt-in, beside `probes.region`:

    p = FrameProbe((x, y, w, h), env); p.start(); p.armed.wait(5)
    p.clear(); ...; t, _, mean, std, gray = p.wait_first(t0, lambda s: s[2] > 128)     # t0: time.monotonic()
    p.last()      # the picture on the screen now: also when nothing has changed since `clear`
    p.stop.set(); p.join()

A sample is `(t, 0.0, mean, std, gray)`, the shape `region.RegionProbe` gives, so `region.ncc` and a driver's own reading of
samples work as they are. `t` is the CLOCK_MONOTONIC second at which the reader had the frame.

Why a second probe (spike S3, journal 0177). `RegionProbe` starts a `grim` per sample and puts the picture at the middle of
that call, so its times follow the capture: on three machines it read a change 4 to 10 ms late for a 64x64 region and 29 to 53
ms late for a whole output. This one read 540 changes within 0.48 ms of the compositor's own time, whatever the capture took.
On a real display the picture reaches the glass after `t`, at the next refresh: 0.3 to 17.6 ms later on two boxes' own screens
(spike S6 part D, journal 0178). A difference between two programs is not
touched by that (but see Chromium, next); an absolute time is.
**It can cost the watched program a display frame.** On an AMD desktop's 60 Hz screen Chromium had its first
paint 16 to 24 ms later with this probe running, every time and at any window size; a simple program's window moved 1.5 ms
at most (spike S6 parts E to G, journal 0233). Read a program's own paint times in runs without a probe, and compare a screen
time of Chromium with Chromium's only.
**Numbers of the two probes do not compare.** The second field, a capture time in `RegionProbe`, is 0 here: a project that
declares `# capture:` (D-025) gets `cap `, not a verdict, when one side was read by each.

What is different in use:
- A still screen gives no samples. `last()` holds the newest one, also after `clear()`.
- It keeps 2 GiB of pictures (`room`), 258 of a 1080p screen: an older sample keeps its time and numbers, its picture is None.
  `clear()` before each measurement, and read the samples soon after it.
- It keeps nothing busy: no frame, no copy. `hold()` / `resume()` exist for the same calls in a driver; after `resume` the
  first sample is the screen as it is then.
- Frames that follow each other at the display's rate are read as long as the driver keeps up with the pictures. `starved`
  counts the times it did not: the next sample then shows the newest picture, later than it came.
- `region` is in layout coordinates, as grim's `-g`. It must lie on one powered-on output without rotation.

How: the reader is a process of its own (`Reader`), because in the driver's process another thread can hold the interpreter at
the moment a frame comes (T-116). It only reads the socket and asks for the next frame. The pictures are shared memory;
this side turns them into gray and hands the buffer back. The time inside the compositor's event is not used: it lies up to
32 ms before the frame under load (D-095). Needs numpy, sway and `swaymsg`.
"""
import mmap
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .. import clean
from .. import wayland as wl
from .region import ROOM, let_go

KIT = Path(__file__).resolve().parents[2]
CHILD = ("import sys; sys.path.insert(0, sys.argv[1]); from bench_kit.probes import frames; "
         "sys.exit(frames.child(sys.argv[2:]))")
BUFFERS = 6
# wl_shm formats the compositor may name: the byte of red, green and blue in a pixel, or the shifts of a 10-bit one
BYTES = {0: (2, 1, 0), 1: (2, 1, 0), 0x34324241: (0, 1, 2), 0x34324258: (0, 1, 2)}
TENBIT = {0x30335241: (20, 10, 0), 0x30335258: (20, 10, 0), 0x30334241: (0, 10, 20), 0x30334258: (0, 10, 20)}
WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float32)  # region.grab's


def place(region, env=None):
    """(output name, the region in that output's own coordinates) for a region in layout coordinates. ValueError unless it
    lies whole on one output that is on and not rotated."""
    r = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True, text=True, env=env, timeout=5)
    if r.returncode != 0:
        raise ValueError(f"frames: sway does not answer: {r.stderr.strip()}")
    return _place(region, clean.parsed(r.stdout))


def _place(region, outs):
    x, y, w, h = (int(v) for v in region)
    for o in outs:
        rc = o.get("rect") or {}
        if not o.get("active") or not (rc["x"] <= x and rc["y"] <= y and x + w <= rc["x"] + rc["width"] and y + h <= rc["y"] + rc["height"]):
            continue
        if o.get("power") is False:
            raise ValueError(f"frames: output {o['name']} is powered off: it shows no frame (T-071)")
        if o.get("transform", "normal") != "normal":
            raise ValueError(f"frames: output {o['name']} is rotated ({o['transform']}); use probes.region")
        return o["name"], (x - rc["x"], y - rc["y"], w, h)
    raise ValueError(f"frames: the region {w}x{h}+{x}+{y} does not lie on one active output")


def to_gray(raw, fmt, w, h, stride, flip=False):
    """The picture as `region.grab` gives it: a float32 gray array of h x w."""
    if fmt in BYTES:
        px = np.frombuffer(raw, np.uint8, stride * h).reshape(h, stride)[:, :4 * w].reshape(h, w, 4)
        rgb = px[:, :, list(BYTES[fmt])].astype(np.float32)
    elif fmt in TENBIT:
        px = np.frombuffer(raw, np.uint32, stride // 4 * h).reshape(h, stride // 4)[:, :w]
        rgb = np.stack([((px >> s) & 1023) * (255 / 1023) for s in TENBIT[fmt]], axis=2).astype(np.float32)
    else:
        raise wl.Error(f"frames: the compositor's pixel format {fmt:#x} is not known here")
    g = rgb @ WEIGHTS
    return g[::-1].copy() if flip else g


class FrameProbe(threading.Thread):
    """The driver's side (module doc). Start it, wait for `armed`, end it with `stop.set()` and `join()`."""

    def __init__(self, region, env=None, keep=20000, room=ROOM):
        super().__init__(daemon=True)
        self.region, self.env, self.keep, self.room = tuple(int(v) for v in region), env, keep, room
        self.lock = threading.Lock()
        self.samples, self._last = [], None
        self.stop, self.armed, self.held = threading.Event(), threading.Event(), threading.Event()
        self.error, self.proc, self.frames, self.starved = None, None, 0, 0

    # ---------- what a driver reads ----------
    def snapshot(self):
        with self.lock:
            return list(self.samples)

    def clear(self):
        with self.lock:
            self.samples.clear()

    def last(self):
        """The newest sample, kept through `clear()`: what the region shows now. None before the first frame."""
        with self.lock:
            return self._last

    def first(self, t0, pred=None):
        """The first sample after `t0` (monotonic seconds) that satisfies `pred(sample)`, or None."""
        with self.lock:
            return next((s for s in self.samples if s[0] > t0 and (pred is None or pred(s))), None)

    def wait_first(self, t0, pred=None, timeout=2.0):
        end = time.monotonic() + timeout
        while True:
            s = self.first(t0, pred)
            if s or time.monotonic() > end:
                return s
            if self.error:
                raise self.error
            time.sleep(0.0005)

    def capture_ms(self, t0=None, t1=None):
        """0.0 where there are samples in [t0, t1], else None: no sample's time holds a capture (module doc)."""
        return 0.0 if any((t0 is None or s[0] >= t0) and (t1 is None or s[0] <= t1) for s in self.snapshot()) else None

    def hold(self, timeout=0.5):
        """Ask for no more frames; True once the reader has said so."""
        self.held.clear()
        self._tell(b"h")
        return self.held.wait(timeout)

    def resume(self):
        self.held.clear()
        self._tell(b"r")

    # ---------- the reader's other end ----------
    def _tell(self, word):
        if self.proc:
            try:
                os.write(self.proc.stdin.fileno(), word)
            except OSError as e:
                self.error = self.error or e

    def run(self):
        bufs, rest = {}, b""
        try:
            name, local = place(self.region, self.env)
            self.proc = subprocess.Popen([sys.executable, "-I", "-c", CHILD, str(KIT), name, *map(str, local)], env=self.env,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            self.error = e
            return
        fd = self.proc.stdout.fileno()
        try:
            while not self.stop.is_set() and self.error is None:
                if not select.select([fd], [], [], 0.05)[0]:
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    self.error = wl.Error(f"the probe's reader ended (rc {self.proc.wait()})")
                    return
                *lines, rest = (rest + chunk).split(b"\n")
                for line in lines:
                    self._line(line.decode(), bufs)
        except (OSError, ValueError, wl.Error) as e:
            self.error = e
        finally:
            self.proc.terminate()  # the pid recorded at the start
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
            self.proc.stdin.close()

    def _line(self, line, bufs):
        kind, _, rest = line.partition(" ")
        if kind == "frame":
            i, t, flip = (int(v) for v in rest.split())
            m, fmt, w, h, stride = bufs[i]
            g = to_gray(m, fmt, w, h, stride, flip & 1)
            self._tell(bytes((48 + i,)))  # the buffer is free again
            s = (t / 1e9, 0.0, float(g.mean()), float(g.std()), g)
            with self.lock:
                self._last = s
                self.samples.append(s)
                let_go(self.samples, self.keep, self.room)
            self.frames += 1
            self.armed.set()
        elif kind == "buffer":
            i, fd, fmt, w, h, stride = (int(v) for v in rest.split())
            with open(f"/proc/{self.proc.pid}/fd/{fd}", "rb") as f:
                bufs[i] = (mmap.mmap(f.fileno(), stride * h, prot=mmap.PROT_READ), fmt, w, h, stride)
        elif kind == "held":
            self.held.set()
        elif kind == "starved":
            self.starved += 1
        elif kind == "error":
            self.error = wl.Error(rest)


def child(argv):
    """The reader's process: `OUTPUT x y w h`. Says `buffer`, `frame`, `held`, `starved` or `error` lines; reads `h` (hold), `r`
    (resume) and a digit (that buffer is free). Ends with its parent."""
    try:
        Reader(argv[0], tuple(int(v) for v in argv[1:5])).run()
    except Exception as e:  # noqa: BLE001 - reported to the parent, which raises it
        print(f"error {e.__class__.__name__}: {e}", flush=True)
        return 1
    return 0


class Reader:
    """zwlr_screencopy, one request after the other: the time is taken as soon as the read returns (`wayland.Connection`)."""

    def __init__(self, output, region):
        self.output, self.region = output, region
        self.bufs, self.free = [], []
        self.frame = self.using = None
        self.held, self.whole, self.hungry, self.flags = False, True, False, 0

    def run(self):
        c = self.c = wl.Connection()
        self.mgr, self.version = c.bind("zwlr_screencopy_manager_v1", 3)
        if self.version < 2:
            raise wl.Error(f"zwlr_screencopy_manager_v1 version {self.version}: copy_with_damage needs 2")
        self.shm, _ = c.bind("wl_shm", 1)
        self.out = self._output()
        os.set_blocking(0, False)
        while True:
            if self.frame is None and not self.held and (self.free or not self.bufs):
                self._arm()
            elif self.frame is None and not self.held and not self.hungry:
                self.hungry = True
                print("starved", flush=True)
            ready = select.select([c.sock, 0], [], [], 1.0)[0]
            if c.sock in ready:
                c.read(0)
            if 0 in ready and not self._orders():
                return

    def _output(self):
        names = {}
        for n, v in self.c.offered("wl_output"):
            if v < 4:
                raise wl.Error("wl_output has no name event (version 4)")
            oid = self.c.new_id()
            self.c.handlers[oid] = lambda op, body, t, oid=oid: names.__setitem__(oid, wl.decode(body, "s")[0]) if op == 4 else None
            self.c.send(self.c.registry, 0, wl.u32(n), wl.string("wl_output"), wl.u32(4, oid))  # wl_registry.bind
        self.c.roundtrip()
        hit = [oid for oid, name in names.items() if name == self.output]
        if len(hit) != 1:
            raise wl.Error(f"output {self.output!r} not among {sorted(names.values())}")
        return hit[0]

    def _orders(self):
        """The parent's bytes; False when it has gone."""
        data = os.read(0, 4096)
        for b in data:
            if b == 104:  # h
                self.held = True
                if self.frame is not None:
                    self.c.send(self.frame, 1)  # destroy: the request for a frame that has not come
                    if self.using is not None:
                        self.free.append(self.using)
                    self.frame = self.using = None
                print("held", flush=True)
            elif b == 114:  # r
                self.held, self.whole = False, True
            else:
                self.free.append(b - 48)
                if self.hungry:  # frames may have come meanwhile: show the screen as it is
                    self.hungry, self.whole = False, True
        return bool(data)

    def _arm(self):
        self.flags, oid = 0, self.c.new_id()
        # an answer to a request withdrawn by `hold` may still be on its way: it belongs to no frame any more
        self.c.handlers[oid] = lambda op, body, t: self._event(op, body, t) if oid == self.frame else None
        self.frame = oid
        self.c.send(self.mgr, 1, wl.u32(self.frame), wl.i32(0), wl.u32(self.out), wl.i32(*self.region))  # capture_output_region

    def _event(self, op, body, t):
        if op == 0:  # buffer(format, width, height, stride)
            shape = tuple(wl.decode(body, "uuuu"))
            if not self.bufs:
                for i in range(BUFFERS):
                    fmt, w, h, stride = shape
                    b = wl.ShmBuffer(self.c, self.shm, w, h, stride, fmt, keep_fd=True)
                    self.bufs.append((b, shape))
                    self.free.append(i)
                    print(f"buffer {i} {b.fd} {fmt} {w} {h} {stride}", flush=True)
            elif shape != self.bufs[0][1]:
                raise wl.Error(f"the output changed under the probe: {self.bufs[0][1]} is now {shape}")
            if self.version < 3:
                self._copy()
        elif op == 6:  # buffer_done
            self._copy()
        elif op == 1:  # flags: 1 = upside down
            self.flags = wl.decode(body, "u")[0]
        elif op == 2:  # ready
            self.c.send(self.frame, 1)  # destroy
            i, self.frame, self.using = self.using, None, None
            if self.free and not self.held:
                self._arm()  # before the line is written, so that the next frame is not missed
            print(f"frame {i} {t} {self.flags}", flush=True)
        elif op == 3:  # failed
            raise wl.Error("screencopy failed (the output went away, or the region is outside it)")

    def _copy(self):
        self.using = self.free.pop(0)
        # the first picture, and the one after a hold, is asked for at once; the rest wait until the region changes
        self.c.send(self.frame, 0 if self.whole else 2, wl.u32(self.bufs[self.using][0].id))  # copy / copy_with_damage
        self.whole = False
