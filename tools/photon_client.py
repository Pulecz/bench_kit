# SPDX-License-Identifier: GPL-3.0-or-later
"""A Wayland test client that answers a key X ms late, for `probes.photon`'s trust run (`tools/photon_check.py`,
T-114, D-095):

    python -I tools/photon_client.py        # in the rig: WAYLAND_DISPLAY and XDG_RUNTIME_DIR from its environment

A 256x256 window (min = max size, so sway floats it) with two shm buffers filled in advance, dark (32) and light
(224). On a key press it reads CLOCK_MONOTONIC (`t_recv`, the time the read that brought the key returned), waits
until `t_recv + X` (keys 0 / 1 / 2 / 5 / a: X = 0 / 1 / 2 / 5 / 10 ms), attaches the other buffer, asks
`wp_presentation` for feedback and commits (`t_commit`). One line per event on stdout, flushed:

    ready w=256 h=256 t=<ns>
    clock_id=<id>
    key seq=<n> x_ms=<X> t_recv=<ns> t_commit=<ns> level=<the new gray>
    presented seq=<n> t_pres=<ns> refresh_ns=<ns> flags=<bits> t_seen=<ns>
    discarded seq=<n>

It draws nothing after a key, so the time from the key to the commit is X plus the wait's overshoot, and every time
it prints is its own. Stdlib only (`bench_kit.wayland`). Exits when the compositor closes it or the connection ends.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import wayland as wl  # noqa: E402

SIZE = 256
DARK, LIGHT = 32, 224
DELAY_MS = {11: 0, 2: 1, 3: 2, 6: 5, 30: 10}  # evdev KEY_0, KEY_1, KEY_2, KEY_5, KEY_A
XRGB8888 = 1


def say(line):
    print(line, flush=True)


class Client:
    def __init__(self):
        c = self.c = wl.Connection()
        self.compositor, _ = c.bind("wl_compositor", 4)
        self.shm, _ = c.bind("wl_shm", 1)
        self.wm, _ = c.bind("xdg_wm_base", 1, self._wm)
        self.seat, _ = c.bind("wl_seat", 1)
        self.pres, _ = c.bind("wp_presentation", 1, self._pres)
        self.surface = c.new_id()
        c.send(self.compositor, 0, wl.u32(self.surface))  # wl_compositor.create_surface
        self.xdg_surface = c.new_id(self._xdg_surface)
        c.send(self.wm, 2, wl.u32(self.xdg_surface, self.surface))  # xdg_wm_base.get_xdg_surface
        self.toplevel = c.new_id(self._toplevel)
        c.send(self.xdg_surface, 1, wl.u32(self.toplevel))  # xdg_surface.get_toplevel
        c.send(self.toplevel, 3, wl.string("photon-check"))  # set_app_id
        c.send(self.toplevel, 2, wl.string("photon-check"))  # set_title
        c.send(self.toplevel, 8, wl.i32(SIZE, SIZE))  # set_min_size
        c.send(self.toplevel, 7, wl.i32(SIZE, SIZE))  # set_max_size
        self.keyboard = c.new_id(self._keyboard)
        c.send(self.seat, 1, wl.u32(self.keyboard))  # wl_seat.get_keyboard
        self.bufs = []
        for gray in (DARK, LIGHT):
            b = wl.ShmBuffer(c, self.shm, SIZE, SIZE, SIZE * 4, XRGB8888)
            b.fill(gray)
            self.bufs.append(b)
        self.showing, self.seq, self.mapped, self.closed = 0, 0, False, False
        self.feedback = {}
        c.send(self.surface, 6)  # wl_surface.commit: no buffer yet, asks for the first configure
        self.clock_id = None

    def run(self):
        while not self.closed:
            self.c.read()

    # ---------- events ----------
    def _wm(self, op, body, t):
        if op == 0:  # ping(serial)
            self.c.send(self.wm, 3, wl.u32(wl.decode(body, "u")[0]))  # pong

    def _pres(self, op, body, t):
        if op == 0:  # clock_id(clk_id)
            self.clock_id = wl.decode(body, "u")[0]
            say(f"clock_id={self.clock_id}")

    def _toplevel(self, op, body, t):
        if op == 1:  # close
            self.closed = True

    def _xdg_surface(self, op, body, t):
        if op == 0:  # configure(serial)
            self.c.send(self.xdg_surface, 4, wl.u32(wl.decode(body, "u")[0]))  # ack_configure
            if not self.mapped:
                self._show(self.showing)
                self.mapped = True
                say(f"ready w={SIZE} h={SIZE} t={time.monotonic_ns()}")
            else:
                self.c.send(self.surface, 6)  # commit the ack

    def _keyboard(self, op, body, t):
        if op == 0:  # keymap(format, fd, size): not needed, the key codes are evdev's
            os.close(self.c.take_fd())
        elif op == 3:  # key(serial, time, key, state)
            _serial, _time, key, state = wl.decode(body, "uuuu")
            if state == 1 and key in DELAY_MS:
                x = DELAY_MS[key]
                end = t + x * 1_000_000
                while True:  # sleep most of it, then spin: time.sleep alone overshoots by a timer slack
                    left = end - time.monotonic_ns()
                    if left <= 0:
                        break
                    if left > 300_000:
                        time.sleep((left - 200_000) / 1e9)
                self.showing ^= 1
                self.seq += 1
                t_commit = self._show(self.showing, self.seq)
                say(f"key seq={self.seq} x_ms={x} t_recv={t} t_commit={t_commit} "
                    f"level={LIGHT if self.showing else DARK}")

    def _feedback(self, seq):
        def handler(op, body, t):
            if op == 1:  # presented(tv_sec_hi, tv_sec_lo, tv_nsec, refresh, seq_hi, seq_lo, flags)
                hi, lo, ns, refresh, _shi, _slo, flags = wl.decode(body, "uuuuuuu")
                say(f"presented seq={seq} t_pres={wl.stamp_ns(hi, lo, ns)} refresh_ns={refresh} flags={flags} t_seen={t}")
            elif op == 2:  # discarded
                say(f"discarded seq={seq}")
        return handler

    # ---------- requests ----------
    def _show(self, which, seq=None):
        c = self.c
        c.send(self.surface, 1, wl.u32(self.bufs[which].id), wl.i32(0, 0))  # attach(buffer, x, y)
        c.send(self.surface, 9, wl.i32(0, 0, SIZE, SIZE))  # damage_buffer
        if seq is not None:
            fb = c.new_id(self._feedback(seq))
            c.send(self.pres, 1, wl.u32(self.surface, fb))  # wp_presentation.feedback(surface, callback)
        c.send(self.surface, 6)  # commit
        return time.monotonic_ns()


def main():
    if sys.argv[1:]:  # it takes none; before this check `--help` opened the window on whatever display it found
        print(__doc__)
        return 0 if sys.argv[1:] in (["--help"], ["-h"]) else 2
    try:
        Client().run()
    except wl.Error as e:
        if "closed the connection" not in str(e):
            raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
