# SPDX-License-Identifier: GPL-3.0-or-later
"""sway's tree, for any sway: the owner's (env None) or the rig's (env = rig.driver_env()).

    n = wait_window(pid, 20, env)          # the first window node owned by pid (or its children)
    focus(pid, env); focused_pid(env)      # the focus guard before every synthetic key
    with no_titlebar():                    # a batch on the owner's display: windows without sway's titlebar (D-140)
        ...
"""
import contextlib
import glob
import os
import subprocess
import time
from pathlib import Path

from .. import clean


class NoAnswer(RuntimeError):
    """sway did not say what windows there are: it is gone, or not where `env` points. Never the same as "no window"."""


def swaymsg(*args, env=None):
    return subprocess.run(["swaymsg", "-r", *args], capture_output=True, text=True, errors="replace", env=env, timeout=10).stdout


def tree(env=None):
    """sway's whole tree; NoAnswer when there is none to read (T-188: a sway that was stopped read as "no window")."""
    r = subprocess.run(["swaymsg", "-r", "-t", "get_tree"], capture_output=True, text=True, errors="replace", env=env, timeout=10)
    try:
        got = clean.parsed(r.stdout)
    except ValueError:
        got = None
    if r.returncode or not isinstance(got, dict) or "nodes" not in got:
        raise NoAnswer(f"window: sway gives no tree (swaymsg exit {r.returncode}): {clean.line(r.stderr.strip()[-200:]) or 'it said nothing'}")
    return got


def windows(env=None):
    """Every window node (con / floating_con with a pid)."""
    out, stack = [], [tree(env)]
    while stack:
        n = stack.pop()
        if n.get("pid") and n.get("type") in ("con", "floating_con") and (
                n.get("app_id") is not None or n.get("window_properties") is not None or n.get("shell")):
            out.append(n)
        for k in ("nodes", "floating_nodes"):
            stack.extend(n.get(k, []))
    return out


def find(pid, env=None, pids=None):
    """The first window of `pid` (or of any pid in `pids`, e.g. a process tree)."""
    want = set(pids or ()) | {pid}
    return next((n for n in windows(env) if n["pid"] in want), None)


def wait_window(pid, timeout, env=None, pids=None, period=0.01):
    """The window once it is there, or None. Not for the time a start takes: it looks every `period`, and each look has a cost."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        n = find(pid, env, pids() if callable(pids) else pids)
        if n:
            return n
        time.sleep(period)
    return None


def focused_pid(env=None):
    stack = [tree(env)]
    while stack:
        n = stack.pop()
        if n.get("focused"):
            return n.get("pid")
        for k in ("nodes", "floating_nodes"):
            stack.extend(n.get(k, []))
    return None


def focus(pid, env=None):
    subprocess.run(["swaymsg", "-q", f"[pid={pid}] focus"], env=env, timeout=10)
    return focused_pid(env) == pid


def config_border(path):
    """The `default_border` a sway config sets, its last line winning, the files it includes read where it includes them
    (sway(5): relative to the including file); None when none sets it. A value or an include written with a sway
    variable raises ValueError: only sway knows what it stands for."""
    path, val = Path(path), None
    for line in path.read_text(errors="replace").splitlines():
        words = line.split()
        if words[:1] not in (["default_border"], ["include"]) or len(words) < 2:
            continue
        rest = " ".join(words[1:]).strip("\"'")
        full = os.path.expanduser(os.path.expandvars(rest)) if words[0] == "include" else rest
        if "$" in full:
            raise ValueError(f"window: {path}: `{line.strip()}` uses a sway variable; pass the value: no_titlebar(back=...)")
        if words[0] == "default_border":
            val = full
        else:
            for f in sorted(glob.glob(str(path.parent / full))):
                val = config_border(f) or val if Path(f).is_file() else val
    return val


@contextlib.contextmanager
def no_titlebar(env=None, back=None, log=print):
    """`default_border none` for the windows made inside the `with`, on the owner's sway (env None) as in the rig, whose
    config has it (T-021; blik:D-122: sway's 31 px titlebar came and went by run, and those windows showed 5-14 ms
    later). At the end, an exception included, sway gets back what its config sets, or `normal`, sway's own default. sway
    does not tell the value it holds, so one the owner set by hand since the config was loaded is not seen: `back=` names
    it. A signal that ends the process without an exception (SIGTERM unless the bench turns it into one, SIGKILL) skips
    the end: the line logged first is the command to run then."""
    if back is None:
        v = clean.parsed(swaymsg("-t", "get_version", env=env) or "{}")
        if not v.get("loaded_config_file_name"):
            raise RuntimeError("window.no_titlebar: sway does not answer, or names no config file")
        back = config_border(v["loaded_config_file_name"]) or "normal"

    def put(value):
        got = clean.parsed(swaymsg("default_border", *value.split(), env=env) or "[]")
        if not got or not all(x.get("success") for x in got):
            raise RuntimeError(f"swaymsg default_border {value} failed: {got}; run it by hand: swaymsg default_border {back}")
    log(f"window: sway default_border none; at the end, or by hand after a kill: swaymsg default_border {back}")
    try:
        put("none")
        yield back
    finally:
        put(back)
        log(f"window: sway default_border {back} again")
