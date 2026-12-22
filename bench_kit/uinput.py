# SPDX-License-Identifier: GPL-3.0-or-later
"""Keys on the OWNER'S real display through a virtual /dev/uinput keyboard (python-evdev), from blik's
bench. The compositor sees a real keyboard, so every client gets its normal keymap.

ONLY for runs on the owner's display with their go, behind a focus guard before every key
(`probes.window.focused_pid(None) == pid`): uinput keys go to whatever window has the owner's
focus. Never in the agent's own (headless) runs - use `vkbd` there (the headless sway has no
libinput; the owner's real sway would take these keys).
"""
import time

NAMES = {
    "Right": "KEY_RIGHT", "Left": "KEY_LEFT", "Up": "KEY_UP", "Down": "KEY_DOWN", "Page_Down": "KEY_PAGEDOWN",
    "Page_Up": "KEY_PAGEUP", "Home": "KEY_HOME", "End": "KEY_END", "space": "KEY_SPACE",
    "bracketright": "KEY_RIGHTBRACE", "bracketleft": "KEY_LEFTBRACE", "equal": "KEY_EQUAL", "minus": "KEY_MINUS",
    **{c: f"KEY_{c.upper()}" for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
}


class Keys:
    def __init__(self, names=None):
        import evdev  # noqa: PLC0415 - optional dependency, only when keys are needed
        from evdev import ecodes as e

        self.e = e
        use = {n: NAMES[n] for n in (names or NAMES)}
        self.codes = {n: getattr(e, v) for n, v in use.items()}
        self.dev = evdev.UInput({e.EV_KEY: list(self.codes.values())}, name="bench-kit-keyboard")
        time.sleep(0.5)  # let the compositor pick the device up

    def tap(self, name, hold=0.02):
        code = self.codes[name]
        self.dev.write(self.e.EV_KEY, code, 1)
        self.dev.syn()
        time.sleep(hold)
        self.dev.write(self.e.EV_KEY, code, 0)
        self.dev.syn()

    def close(self):
        self.dev.close()
