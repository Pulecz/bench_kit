# SPDX-License-Identifier: GPL-3.0-or-later
"""Keys and a pointer into a (headless) sway: the virtual-keyboard protocol with the FULL standard keymap, and
the wlr virtual pointer.

    kb = VirtualKeyboard(env)      # env with WAYLAND_DISPLAY + XDG_RUNTIME_DIR of the rig's sway
    kb.tap("Right"); kb.tap("shift+n"); kb.close()
    ptr = VirtualPointer(env)      # made once per run too
    ptr.move_to(640, 360); ptr.click(); ptr.close()
    ptr.nudge(0.25, 0)             # a motion of a quarter pixel from where move_to put it (D-138)
    ptr.scroll(3)                  # three scroll notches down (negative: up), where the pointer is
    with kb.held("ctrl"):          # Ctrl down across the block: Ctrl+scroll (blik's strip-view zoom)
        ptr.scroll(-1)

Why not wtype: wtype makes a new virtual keyboard per call and uploads a keymap holding only the
keys it types. Clients that read the keymap once (swayimg, winit 0.28 apps such as oculante)
then misread every key - blik's bench measured them ignoring all wtype keys (blik journal
0024 era). And the first event of each wtype call is lost while the device appears (unda
journal 0158). This keyboard is made ONCE, before the contenders start, and uploads the keymap
a real keyboard has (`xkbcli compile-keymap --layout us`), so every client sees an ordinary
keyboard. A headless sway has no libinput, so /dev/uinput cannot reach it (and must never be
used in the agent's own runs: the owner's real sway would take those keys).

Why not `wlrctl pointer`: it makes a new virtual pointer per call and destroys it on exit, so the
client binds the new wl_pointer after the call's events are gone; every click is lost and
`swaymsg -t get_seats` shows no device (blik, 2026-10-12, its journal 0135). The pointer here
lives for the whole run, like the keyboard (D-028).

A small client of the Wayland wire protocol (stdlib only): wl_display, wl_registry, wl_seat,
zwp_virtual_keyboard_manager_v1, zwp_virtual_keyboard_v1, zwlr_virtual_pointer_manager_v1,
zwlr_virtual_pointer_v1. The keymap travels as a memfd over SCM_RIGHTS.
"""

import array
import contextlib
import os
import socket
import struct
import subprocess
import time

from . import clean

# Linux evdev key codes (linux/input-event-codes.h) under X keysym names, as the benches name keys.
CODES = {"Escape": 1, "minus": 12, "equal": 13, "BackSpace": 14, "Tab": 15, "bracketleft": 26,
         "bracketright": 27, "Return": 28, "Control_L": 29, "semicolon": 39, "apostrophe": 40, "grave": 41,
         "Shift_L": 42, "backslash": 43, "comma": 51, "period": 52, "slash": 53, "Alt_L": 56, "space": 57,
         "KP_Subtract": 74, "KP_Add": 78, "Home": 102, "Up": 103, "Page_Up": 104, "Left": 105, "Right": 106,
         "End": 107, "Down": 108, "Page_Down": 109, "Insert": 110, "Delete": 111}
CODES.update({str(d): 2 + (d - 1) % 10 for d in range(1, 11)} | {"0": 11})
for row, first in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    CODES.update({ch: first + i for i, ch in enumerate(row)})
CODES.update({f"F{n}": 58 + n for n in range(1, 11)} | {"F11": 87, "F12": 88})
# Modifier bits of the standard keymap's real modifiers: Shift, Lock, Control, Mod1 (Alt).
MODS = {"shift": (42, 1), "ctrl": (29, 4), "alt": (56, 8)}
KEYMAP_XKB_V1 = 1
# Pointer buttons (linux/input-event-codes.h).
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
# A scroll notch as libinput sends it: 15 units on the vertical axis (wl_pointer axis 0), discrete step 1, source 0.
NOTCH, AXIS_VERTICAL, SOURCE_WHEEL = 15, 0, 0
# Steps in a layout pixel for `nudge`: a client is told positions as wl_fixed, 24.8 bits.
SUBPIXEL = 256


def _u32(*vals):
    return struct.pack(f"={len(vals)}I", *vals)


def _str(s):
    b = s.encode() + b"\0"
    return _u32(len(b)) + b + b"\0" * (-len(b) % 4)


def _ms():
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


def standard_keymap(layout="us"):
    r = subprocess.run(["xkbcli", "compile-keymap", "--layout", layout], capture_output=True, text=True, timeout=10)
    if r.returncode != 0 or "xkb_keymap" not in r.stdout:
        raise RuntimeError(f"xkbcli compile-keymap --layout {layout} failed: {r.stderr.strip()}")
    return r.stdout


def layout_size(env):
    """(width, height) of the output layout: the union of the active outputs' rects (`swaymsg -t get_outputs`)."""
    r = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], env=env, capture_output=True, text=True, timeout=10)
    rects = [o["rect"] for o in clean.parsed(r.stdout or "[]") if o.get("active")] if r.returncode == 0 else []
    if not rects:
        raise WaylandError(f"no active output from swaymsg -t get_outputs: {r.stderr.strip()}")
    return max(x["x"] + x["width"] for x in rects), max(x["y"] + x["height"] for x in rects)


class WaylandError(RuntimeError):
    pass


class _Client:
    """One connection to the compositor; its globals read, and those in `need` bound (`self.bound`)."""

    def __init__(self, env, need):
        path = os.path.join(env["XDG_RUNTIME_DIR"], env["WAYLAND_DISPLAY"])
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self.sock.settimeout(5)
        self.next_id = 2
        self.rbuf = b""
        self.globals = {}
        registry = self._new()
        self._send(1, 1, _u32(registry))  # wl_display.get_registry
        self.roundtrip(registry=registry)
        missing = set(need) - {iface for iface, _ in self.globals.values()}
        if missing:
            self.sock.close()
            raise WaylandError(f"the compositor offers no {', '.join(sorted(missing))}")
        self.bound = {}
        for iface in need:  # version 1 of each: all these clients use
            name = next(n for n, (i, _) in self.globals.items() if i == iface)
            self.bound[iface] = self._new()
            self._send(registry, 0, _u32(name) + _str(iface) + _u32(1, self.bound[iface]))  # wl_registry.bind

    # ---------- the wire ----------
    def _new(self):
        oid, self.next_id = self.next_id, self.next_id + 1
        return oid

    def _send(self, obj, opcode, payload=b"", fds=()):
        msg = _u32(obj, ((8 + len(payload)) << 16) | opcode) + payload
        if fds:
            self.sock.sendmsg([msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))])
        else:
            self.sock.sendall(msg)

    def _events(self):
        while True:
            while len(self.rbuf) < 8:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise WaylandError("the compositor closed the connection")
                self.rbuf += chunk
            obj, word = struct.unpack("=II", self.rbuf[:8])
            size = word >> 16
            if size < 8:  # shorter than its own header: the same bytes would be read for ever
                raise WaylandError(f"a malformed event header (size {size})")
            while len(self.rbuf) < size:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise WaylandError("the compositor closed the connection")
                self.rbuf += chunk
            body, self.rbuf = self.rbuf[8:size], self.rbuf[size:]
            yield obj, word & 0xFFFF, body

    def roundtrip(self, registry=None):
        """wl_display.sync, reading events until its callback: registry globals are collected and a
        protocol error is raised (a refused virtual device shows up here)."""
        cb = self._new()
        self._send(1, 0, _u32(cb))
        for obj, op, body in self._events():
            if obj == 1 and op == 0:  # wl_display.error(object, code, message)
                oid, code, n = struct.unpack("=III", body[:12])
                raise WaylandError(f"protocol error on object {oid}, code {code}: {body[12:12 + n - 1].decode(errors='replace')}")
            if registry and obj == registry and op == 0:  # global(name, interface, version)
                name, n = struct.unpack("=II", body[:8])
                iface = body[8:8 + n - 1].decode()
                version = struct.unpack("=I", body[8 + n + (-n % 4):][:4])[0]
                self.globals[name] = (iface, version)
            if obj == cb and op == 0:
                return

    def _destroy(self, obj, opcode):
        try:
            self._send(obj, opcode)
            self.roundtrip()
        except (OSError, WaylandError):
            pass
        self.sock.close()


class VirtualKeyboard(_Client):
    def __init__(self, env, layout="us"):
        super().__init__(env, ("wl_seat", "zwp_virtual_keyboard_manager_v1"))
        self.kbd = self._new()
        self._send(self.bound["zwp_virtual_keyboard_manager_v1"], 0,
                   _u32(self.bound["wl_seat"], self.kbd))  # create_virtual_keyboard(seat, id)
        km = standard_keymap(layout).encode() + b"\0"
        fd = os.memfd_create("bench-kit-keymap", os.MFD_CLOEXEC)
        try:
            os.write(fd, km)
            self._send(self.kbd, 0, _u32(KEYMAP_XKB_V1, len(km)), fds=[fd])  # keymap(format, fd, size)
        finally:
            os.close(fd)
        self._send(self.kbd, 2, _u32(0, 0, 0, 0))  # modifiers: none
        self.roundtrip()
        time.sleep(0.2)  # let the compositor hand the new keyboard to the focused client

    def _key(self, code, pressed):
        self._send(self.kbd, 1, _u32(_ms(), code, 1 if pressed else 0))

    def tap(self, name, hold=0.02):
        """Press and release `name` (a key from CODES, optionally `shift+` / `ctrl+` / `alt+` first)."""
        *mods, key = name.split("+") if name not in CODES else [name]
        if key not in CODES:
            raise KeyError(f"no key code for {key!r} (bench_kit.vkbd.CODES)")
        mask = 0
        for m in mods:
            code, bit = MODS[m.lower()]
            self._key(code, True)
            mask |= bit
        if mask:
            self._send(self.kbd, 2, _u32(mask, 0, 0, 0))
        self._key(CODES[key], True)
        self.roundtrip()
        time.sleep(hold)
        self._key(CODES[key], False)
        for m in reversed(mods):
            self._key(MODS[m.lower()][0], False)
        if mask:
            self._send(self.kbd, 2, _u32(0, 0, 0, 0))
        self.roundtrip()

    @contextlib.contextmanager
    def held(self, *mods):
        """Hold modifiers (`shift`, `ctrl`, `alt`) down for the block, for what another device sends meanwhile (a
        scroll notch with Ctrl: blik's strip-view zoom, D-074). Released in a `finally`."""
        codes = [MODS[m.lower()] for m in mods]
        mask = 0
        for code, bit in codes:
            self._key(code, True)
            mask |= bit
        self._send(self.kbd, 2, _u32(mask, 0, 0, 0))  # modifiers(depressed, latched, locked, group)
        self.roundtrip()
        try:
            yield self
        finally:
            for code, _ in reversed(codes):
                self._key(code, False)
            self._send(self.kbd, 2, _u32(0, 0, 0, 0))
            self.roundtrip()

    def close(self):
        self._destroy(self.kbd, 3)


class VirtualPointer(_Client):
    """A pointer made once per run (D-028). Positions are absolute, in layout pixels; the layout's size comes
    from `swaymsg -t get_outputs` unless `size` = (width, height) is given. A drag is `drag`, or `move_to` calls
    inside `with ptr.held("left"):` (D-112). `move_to` lands on whole pixels; `nudge` moves by a part of one
    (D-138)."""

    def __init__(self, env, size=None):
        super().__init__(env, ("wl_seat", "zwlr_virtual_pointer_manager_v1"))
        self.size = tuple(size) if size else layout_size(env)
        self.ptr = self._new()
        self._held = set()  # the button codes down now, each released by the `held` that pressed it
        self._at = None  # where the last `move_to` or `nudge` put the pointer, in 1/256 layout pixels
        self._send(self.bound["zwlr_virtual_pointer_manager_v1"], 0,
                   _u32(self.bound["wl_seat"], self.ptr))  # create_virtual_pointer(seat, id)
        self.roundtrip()
        time.sleep(0.3)  # let the focused client bind the new pointer

    def _inside(self, x, y):
        w, h = self.size
        if not (0 <= x <= w and 0 <= y <= h):
            raise ValueError(f"({x}, {y}) is outside the {w}x{h} layout")

    def move_to(self, x, y):
        """Motion to (x, y) in layout pixels, a fraction cut off; outside the layout is refused, never clamped."""
        self._inside(x, y)
        w, h = self.size
        self._send(self.ptr, 1, _u32(_ms(), int(x), int(y), w, h))  # motion_absolute(time, x, y, x_extent, y_extent)
        self._send(self.ptr, 4)  # frame
        self.roundtrip()
        self._at = (int(x) * SUBPIXEL, int(y) * SUBPIXEL)

    def nudge(self, dx, dy):
        """Motion by (dx, dy) layout pixels, fractions kept to 1/256 (Wayland's own resolution), from where the last
        `move_to` or `nudge` put the pointer: `nudge(0.25, 0)` reaches the client under it as a motion that
        crosses no pixel (D-138, blik's handoff 2026-12-22). It is sent as an absolute motion, so it lands there
        even when sway has warped the cursor since. Refused, with nothing sent: before any `move_to`, a step under
        1/256 on both axes (sway drops a motion that goes nowhere), an end outside the layout."""
        if self._at is None:
            raise ValueError("nudge: no move_to yet, so there is no position to move from")
        step = (round(dx * SUBPIXEL), round(dy * SUBPIXEL))
        if step == (0, 0):
            raise ValueError(f"nudge: ({dx!r}, {dy!r}) is under 1/{SUBPIXEL} of a pixel on both axes")
        x, y = self._at[0] + step[0], self._at[1] + step[1]
        self._inside(x / SUBPIXEL, y / SUBPIXEL)
        w, h = self.size
        self._send(self.ptr, 1, _u32(_ms(), x, y, w * SUBPIXEL, h * SUBPIXEL))  # motion_absolute, as move_to's
        self._send(self.ptr, 4)  # frame
        self.roundtrip()
        self._at = (x, y)

    def _button(self, code, state):
        self._send(self.ptr, 2, _u32(_ms(), code, state))  # button(time, button, state)
        self._send(self.ptr, 4)  # frame
        self.roundtrip()

    def click(self, button="left", hold=0.05):
        """Press and release `button` (a name from BUTTONS or an evdev code) where the pointer is."""
        with self.held(button):
            time.sleep(hold)

    @contextlib.contextmanager
    def held(self, button="left"):
        """Hold `button` (a name from BUTTONS or an evdev code) down for the block, where the pointer is: each
        `move_to` inside it is a motion with the button down, as a hand drags (D-112, unda's handoff 2026-11-28).
        The release goes out in a `finally`, whatever the block raises, so no button stays held on the rig's seat.
        A button already held is refused."""
        code = BUTTONS[button] if isinstance(button, str) else int(button)
        if code in self._held:
            raise ValueError(f"held: button {button!r} is already held")
        self._button(code, 1)
        self._held.add(code)
        try:
            yield self
        finally:
            self._held.discard(code)
            self._button(code, 0)

    def drag(self, x0, y0, x1, y1, steps=10, gap=0.01, button="left", hold=0.05):
        """Press `button` at (x0, y0), move to (x1, y1) in `steps` equal steps, each its own motion_absolute and
        frame with the button down and `gap` s apart, and release there (D-112). Both ends are refused outside the
        layout before anything is sent; every step lies between them. `hold` s pass between the press and the
        first step. egui starts a drag only once the pointer has moved more than 6 px with the button down."""
        if not isinstance(steps, int) or steps < 1:
            raise ValueError(f"drag: steps must be an int of 1 or more, not {steps!r}")
        self._inside(x0, y0)
        self._inside(x1, y1)
        self.move_to(x0, y0)
        with self.held(button):
            time.sleep(hold)
            for i in range(1, steps + 1):
                self.move_to(round(x0 + (x1 - x0) * i / steps), round(y0 + (y1 - y0) * i / steps))
                if i < steps:
                    time.sleep(gap)

    def scroll(self, notches, gap=0.02):
        """`notches` scroll notches on the vertical axis where the pointer is: positive scrolls down, negative up. Each
        notch is one frame (axis_source 0, axis_discrete 15 / 1), as a mouse sends it; `gap` s between them.
        Modifiers come from the keyboard: `with kb.held("ctrl"): ptr.scroll(1)` (D-074, blik's strip view)."""
        if not isinstance(notches, int) or notches == 0:
            raise ValueError(f"scroll: notches must be a non-zero int, not {notches!r}")
        step = 1 if notches > 0 else -1
        for i in range(abs(notches)):
            self._send(self.ptr, 5, _u32(SOURCE_WHEEL))  # axis_source
            self._send(self.ptr, 7, _u32(_ms(), AXIS_VERTICAL)  # axis_discrete(time, axis, value as wl_fixed, discrete)
                       + struct.pack("=ii", step * NOTCH * 256, step))
            self._send(self.ptr, 4)  # frame
            self.roundtrip()
            if i + 1 < abs(notches):
                time.sleep(gap)

    def close(self):
        self._destroy(self.ptr, 8)
