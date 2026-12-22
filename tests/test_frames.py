# SPDX-License-Identifier: GPL-3.0-or-later
"""The connected screen probe (`probes.frames`, T-019, D-132): where a region lies, how a pixel reads, and the time and the
picture of real frames, held against the test client's own presented times and against grim."""
import os
import queue
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import unittest

from .common import REPO, tmpdir  # noqa: I001 (also puts the kit on the path)

import numpy as np

from bench_kit import rig, vkbd
from bench_kit.probes import frames, region

sys.path.append(str(REPO / "tools"))  # last: tools/queue.py is not the stdlib's queue
import photon_check as pc  # noqa: E402


def out(name, x, y, w, h, **kw):
    return {"name": name, "active": True, "power": True, "transform": "normal", "rect": dict(x=x, y=y, width=w, height=h), **kw}


class Pure(unittest.TestCase):
    def test_a_region_lies_whole_on_one_shown_output(self):
        outs = [out("eDP-1", 0, 0, 1920, 1200, active=False), out("DP-1", 2560, 0, 2560, 1600), out("HDMI-A-1", 5120, 0, 1000, 1000, power=False),
                out("DP-2", 0, 2000, 800, 600, transform="90")]
        self.assertEqual(frames._place((2600, 10, 64, 64), outs), ("DP-1", (40, 10, 64, 64)))  # S17: an output not at 0,0
        for bad, why in (((100, 100, 64, 64), "does not lie"), ((5100, 0, 64, 64), "does not lie"), ((5200, 0, 64, 64), "powered off"),
                         ((10, 2010, 64, 64), "rotated")):
            with self.assertRaisesRegex(ValueError, why):
                frames._place(bad, outs)

    def test_a_pixel_reads_the_same_in_every_format(self):
        want = 0.299 * 200 + 0.587 * 100 + 0.114 * 50  # red 200, green 100, blue 50
        pad = bytes(8)
        for fmt, px in ((1, bytes((50, 100, 200, 255))), (0x34324258, bytes((200, 100, 50, 255)))):
            g = frames.to_gray((px * 3 + pad) * 2, fmt, 3, 2, 20)
            self.assertEqual(g.shape, (2, 3))
            self.assertAlmostEqual(float(g.mean()), want, places=3)
        ten = [round(v * 1023 / 255) for v in (200, 100, 50)]
        for fmt, word in ((0x30335258, ten[0] << 20 | ten[1] << 10 | ten[2]), (0x30334258, ten[2] << 20 | ten[1] << 10 | ten[0])):
            self.assertAlmostEqual(float(frames.to_gray(word.to_bytes(4, "little") * 6, fmt, 3, 2, 12).mean()), want, delta=0.2)
        two = bytes((10, 10, 10, 255)) + bytes((90, 90, 90, 255))
        self.assertGreater(frames.to_gray(two, 1, 1, 2, 4, flip=True)[0, 0], 80)  # upside down: the last row first
        with self.assertRaisesRegex(Exception, "not known here"):
            frames.to_gray(two, 0x36314752, 1, 2, 4)


class Live(unittest.TestCase):
    def test_times_and_pictures_of_real_frames(self):
        d, client, kb, probe = tmpdir(), None, None, None
        r = rig.Rig("kittest-frames", d / "scratch")
        log = open(d / "client.log", "w")
        try:
            st = r.up(gui=True, dbus=False)
            denv, lines = r.driver_env(), queue.Queue()
            kb = vkbd.VirtualKeyboard(denv)
            client = r.spawn_contender([sys.executable, "-I", str(REPO / "tools" / "photon_client.py")], r.env_for("c", fresh=True),
                                       no_net=False, stdout=subprocess.PIPE, text=True, bufsize=1)
            threading.Thread(target=pc.pump, args=(client, lines, log, {}), daemon=True).start()
            self.assertTrue(pc.wait_line(lines, "ready", 10))

            def flip():
                kb._key(vkbd.CODES["0"], True)
                pc.wait_line(lines, "key ", 2)
                t = int(pc.kv(pc.wait_line(lines, "presented", 2))["t_pres"]) / 1e9
                kb._key(vkbd.CODES["0"], False)
                kb.roundtrip()
                return t
            flip()
            rect = pc.window_rect(st["gui"]["swaysock"], denv)
            # the window's left edge: half of the region is the window, half the background, so the picture has a shape
            reg = (rect["x"] - 32, rect["y"] + 96, 64, 64)
            probe = frames.FrameProbe(reg, denv)
            probe.start()
            self.assertTrue(probe.armed.wait(5), probe.error)
            gray, _, _ = region.grab(reg, denv)
            self.assertEqual(probe.last()[4].shape, gray.shape)
            self.assertLess(float(np.abs(probe.last()[4] - gray).max()), 0.01)  # the same picture as grim's, pixel by pixel
            late = []
            for _ in range(20):
                t0, before = time.monotonic(), probe.last()[2]
                pres = flip()
                s = probe.wait_first(t0, lambda s: abs(s[2] - before) > 20)
                self.assertIsNotNone(s, "a flip was not seen")
                late.append((s[0] - pres) * 1000)
            self.assertLess(statistics.median(late), 1.0, late)
            self.assertTrue(all(-0.1 < v < 1000 / 175 for v in late), late)  # within a refresh, never before the frame
            self.assertEqual(probe.starved, 0)
            # a still screen gives no sample, and its picture stays at hand
            probe.clear()
            self.assertIsNone(probe.wait_first(0, timeout=0.3))
            self.assertIsNotNone(probe.last())
            self.assertIsNone(probe.capture_ms())
            # held: a change is not read; resumed: the screen as it is now, without a new change
            self.assertTrue(probe.hold())
            was = probe.last()[2]
            flip()
            self.assertIsNone(probe.wait_first(0, timeout=0.3))
            probe.resume()
            s = probe.wait_first(0)
            self.assertGreater(abs(s[2] - was), 20)
            self.assertEqual(probe.capture_ms(), 0.0)
            # a reader that dies is an error for the driver, not a screen that never changes
            os.kill(probe.proc.pid, signal.SIGKILL)
            with self.assertRaisesRegex(Exception, "reader ended"):
                probe.wait_first(time.monotonic(), timeout=3)
        finally:
            if probe:
                probe.stop.set()
                probe.join(3)
            if client:
                r.stop_contender(client)
            if kb:
                kb.close()
            r.down(check=False, quiet=True)
            log.close()
            shutil.rmtree(d)

    def test_a_region_off_the_screen_is_an_error_at_once(self):
        d = tmpdir()
        r = rig.Rig("kittest-frames2", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            p = frames.FrameProbe((99999, 0, 64, 64), r.driver_env())
            p.start()
            with self.assertRaisesRegex(ValueError, "does not lie"):
                p.wait_first(0, timeout=3)
            p.join(3)
        finally:
            r.down(check=False, quiet=True)
            shutil.rmtree(d)
