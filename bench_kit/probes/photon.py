# SPDX-License-Identifier: GPL-3.0-or-later
"""When a frame that changes a screen region reaches the compositor's output, timed to a fraction of a millisecond
(T-114, D-095, D-096; a Rust GUI study):

    p = PhotonProbe((x, y, w, h), env); p.start(); p.armed.wait(5)
    t0 = time.monotonic_ns(); <press a key>
    s = p.wait_first(t0, lambda level: level > 128, timeout=2.0)   # (t_seen, t_stamp, level) or None
    ...; p.stop.set(); p.join()

A client that stays connected to sway: `zwlr_screencopy_v1` `copy_with_damage` of the region in a loop, one sample
per frame that changed it, no `grim` process (so no capture time to guard, DESIGN 13). A sample is
`(t_seen, t_stamp, level)`: `t_seen` the CLOCK_MONOTONIC ns at which the probe read the frame's `ready` event, the time
it reports (D-095); `t_stamp` the time inside that event, kept as a second column; `level` the region's mean gray
(0-255), for telling which picture a frame shows.

Why `t_seen` (spike S3b, journal 0096): on the kit's headless rig the `ready` stamp moves exactly with a client's
delay but precedes the compositor's own presented time (`wp_presentation`) by the frame's render, 0.26-1.25 ms by
box and on the AMD desktop 0.2-1.5 ms with idle; the receive time followed the presented time within 0.2 ms in 100 % of 1500
keys. The probe's own trust run is `tools/photon_check.py` (its bar in DESIGN 13).

- `region` is in the output's own coordinates; the rig's one headless output starts at 0,0, so a sway tree `rect`
  works as is. With several outputs, `output` names one (wl_output v4 `name`).
- The probe refuses a presentation clock other than CLOCK_MONOTONIC (`clock_id` 1), so `t_seen` and `t_stamp` compare
  with `time.monotonic_ns()`.
- On a real display the read comes before the presented time, by up to one refresh (measured with `probes.frames`, the same
  request: 0.3 to 17.6 ms, journal 0178). The 0.2 ms above holds on the rig's headless output.
- One frame per re-arm: a contender that changes the region on consecutive frames may be read a frame late. A
  contender that draws on the GPU is read only once its drawing is finished (spike S21: 2,000 keys, an AMD and an Intel box).
- A Vulkan program that presents with explicit sync (GTK4, egui, iced): never read early either (spike S22, 4,000 keys), within
  0.22 ms of the presented time on an AMD desktop. On an Intel notebook one case of four FAILed the 0.2 ms bar: 88.2 % of
  keys, at most 0.35 ms late, by a steady amount, so a difference between two delays held.
- Works on an output that is powered on; the rig's headless output always is.
- The read loop runs in a child process of its own (`Reader`, started by the thread, stopped by its recorded pid): in
  the driver's process another Python thread waking at the same moment holds the interpreter lock, and the read time
  waits for it (T-116: on a notebook, a probe thread beside the check's pipe reader read `ready` 0.08 ms
  later at the median than the test client read `presented`; 64.6 % of keys within the 0.2 ms bar).
"""
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import wayland as wl

CLOCK_MONOTONIC = 1
KIT = Path(__file__).resolve().parents[2]
CHILD = ("import sys; sys.path.insert(0, sys.argv[1]); from bench_kit.probes import photon; "
         "sys.exit(photon.child(sys.argv[2:]))")


class PhotonProbe(threading.Thread):
    """The driver's side: starts the `Reader` child, collects its samples. `stop.set()` then `join()` ends both."""

    def __init__(self, region, env=None, output=None, keep=100000):
        super().__init__(daemon=True)
        self.region, self.env, self.output_name, self.keep = tuple(int(v) for v in region), env, output, keep
        self.lock = threading.Lock()
        self.samples = []
        self.stop = threading.Event()
        self.armed = threading.Event()  # set once the first frame has been read
        self.error = None
        self.clock_id = None
        self.frames = 0
        self.proc = None

    # ---------- reading ----------
    def snapshot(self):
        with self.lock:
            return list(self.samples)

    def clear(self):
        with self.lock:
            self.samples.clear()

    def first(self, t0, pred=None):
        """The first sample read after `t0` (monotonic ns) whose level satisfies `pred`, or None."""
        with self.lock:
            return next((s for s in self.samples if s[0] > t0 and (pred is None or pred(s[2]))), None)

    def wait_first(self, t0, pred=None, timeout=2.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end and self.error is None:
            s = self.first(t0, pred)
            if s:
                return s
            time.sleep(0.0005)
        if self.error:
            raise self.error
        return None

    # ---------- the child ----------
    def run(self):
        argv = [sys.executable, "-I", "-c", CHILD, str(KIT), *map(str, self.region)]
        if self.output_name:
            argv += ["--output", self.output_name]
        try:
            self.proc = subprocess.Popen(argv, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        except OSError as e:
            self.error = e
            return
        fd, rest = self.proc.stdout.fileno(), b""
        try:
            while not self.stop.is_set():
                if not select.select([fd], [], [], 0.05)[0]:
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    if self.error is None:
                        self.error = wl.Error(f"the probe's reader ended (rc {self.proc.wait()})")
                    return
                *lines, rest = (rest + chunk).split(b"\n")
                for line in lines:
                    self._line(line.decode())
        finally:
            self.proc.terminate()  # the pid recorded at the start
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()

    def _line(self, line):
        kind, _, rest = line.partition(" ")
        if kind == "frame":
            t_seen, t_stamp, level = rest.split()
            with self.lock:
                self.samples.append((int(t_seen), int(t_stamp), float(level)))
                if len(self.samples) > self.keep:
                    del self.samples[: self.keep // 2]
            self.frames += 1
            self.armed.set()
        elif kind == "clock":
            self.clock_id = int(rest)
        elif kind == "error":
            self.error = wl.Error(rest)


def child(argv):
    """The `Reader` in its own process: `x y w h [--output NAME]`; prints `clock <id>`, then `frame <t_seen> <t_stamp>
    <level>` per frame, or `error <text>` and exit 1. Ends when its parent goes away."""
    out = argv[argv.index("--output") + 1] if "--output" in argv else None
    r = Reader(tuple(int(v) for v in argv[:4]), out)
    try:
        r.run()
    except Exception as e:  # noqa: BLE001 - reported to the parent, which raises it
        print(f"error {e.__class__.__name__}: {e}", flush=True)
        return 1
    return 0


class Reader:
    """The screencopy loop, single threaded: the read time is taken as soon as `recv` returns (wayland.Connection)."""

    def __init__(self, region, output=None):
        self.region, self.output_name = region, output
        self.clock_id, self.parent = None, os.getppid()

    def run(self):
        c = wl.Connection()
        try:
            c.bind("wp_presentation", 1, self._presentation)
            self.mgr, version = c.bind("zwlr_screencopy_manager_v1", 3)
            if version < 2:
                raise wl.Error(f"zwlr_screencopy_manager_v1 version {version}: copy_with_damage needs 2")
            self.mgr_version = version
            self.shm, _ = c.bind("wl_shm", 1)
            self.out = self._output(c)
            c.roundtrip()
            print(f"clock {self.clock_id}", flush=True)
            if self.clock_id != CLOCK_MONOTONIC:
                raise wl.Error(f"the presentation clock is {self.clock_id}, not CLOCK_MONOTONIC (1)")
            self.c, self.buf, self.frame = c, None, None
            while os.getppid() == self.parent:
                if self.frame is None:
                    self._arm()
                c.read(0.05)
        finally:
            c.close()

    def _output(self, c):
        outs = c.offered("wl_output")
        if len(outs) == 1 and self.output_name is None:
            return c.bind("wl_output", 1)[0]
        names = {}
        for n, v in outs:
            if v < 4:
                raise wl.Error("several outputs and no wl_output name event (version 4) to tell them apart")
            oid = c.new_id()
            c.handlers[oid] = lambda op, body, t, oid=oid: names.__setitem__(oid, wl.decode(body, "s")[0]) if op == 4 else None
            c.send(c.registry, 0, wl.u32(n), wl.string("wl_output"), wl.u32(4, oid))  # wl_registry.bind
        c.roundtrip()
        hit = [oid for oid, name in names.items() if name == self.output_name]
        if len(hit) != 1:
            raise wl.Error(f"output {self.output_name!r} not among {sorted(names.values())}")
        return hit[0]

    def _presentation(self, op, body, t):
        if op == 0:  # clock_id(clk_id)
            self.clock_id = wl.decode(body, "u")[0]

    def _arm(self):
        self.frame = self.c.new_id(self._frame_event)
        x, y, w, h = self.region
        self.c.send(self.mgr, 1, wl.u32(self.frame), wl.i32(0), wl.u32(self.out),
                    wl.i32(x, y, w, h))  # capture_output_region(frame, overlay_cursor, output, x, y, w, h)

    def _copy(self):
        self.c.send(self.frame, 2, wl.u32(self.buf.id))  # zwlr_screencopy_frame_v1.copy_with_damage(buffer)

    def _frame_event(self, op, body, t):
        if op == 0:  # buffer(format, width, height, stride): the wl_shm form
            fmt, w, h, stride = wl.decode(body, "uuuu")
            b = self.buf
            if b is None or (b.format, b.width, b.height, b.stride) != (fmt, w, h, stride):
                self.buf = wl.ShmBuffer(self.c, self.shm, w, h, stride, fmt)
            if self.mgr_version < 3:
                self._copy()
        elif op == 6:  # buffer_done (version 3): every buffer form is announced
            self._copy()
        elif op == 2:  # ready(tv_sec_hi, tv_sec_lo, tv_nsec)
            stamp = wl.stamp_ns(*wl.decode(body, "uuu"))
            self._done()  # re-armed by the loop; the line is written after the request
            print(f"frame {t} {stamp} {self.buf.level():.1f}", flush=True)
        elif op == 3:  # failed
            self._done()
            raise wl.Error("screencopy failed (the output went away, or the region is outside it)")

    def _done(self):
        self.c.send(self.frame, 1)  # zwlr_screencopy_frame_v1.destroy
        self.frame = None
