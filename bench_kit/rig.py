# SPDX-License-Identifier: GPL-3.0-or-later
"""The rig: everything a contender touches is private, and nothing is ever stopped by name.

    rig = Rig("blik", scratch=Path("bench/scratch"))
    rig.up(gui=True)                      # private D-Bus + a headless sway on the display's GPU
    env = rig.env_for("swayimg", fresh=True)
    p = rig.spawn_contender(["swayimg", f], env)   # its own session, pinned, no network
    ...
    rig.down()                            # recorded pids, then a sweep of what carries our RT

- **The runtime dir** `RT = /tmp/bench-kit-<project>-<uid>` (0700) holds the D-Bus socket, the
  headless sway's Wayland and IPC sockets and, with `audio=True`, PipeWire and pulse.
- **Every environment** made here carries `BENCH_KIT_RT=<RT>`. A process is ours only if it was
  started here (its recorded pid) or its `/proc/<pid>/environ` carries that line. sway runs
  with a file capability (cap_sys_nice), which makes its environ unreadable: it is known by its
  IPC socket name (`sway-ipc.<uid>.<pid>.sock`) and, as a last resort, by its name `sway` AND
  this rig's config path on its command line (unda c6bb6f7: the path alone matched a shell).
  The owner's rule (2026-10-08): never kill by name or pattern.
- **The headless sway** renders on the GPU that drives the owner's display (boot_vga = 1,
  `WLR_RENDERER=gles2`): with the software renderer GL clients fell back to llvmpipe (unda
  journal 0158: 202 % of a core). Its output mode copies the owner's display. X11-only programs
  use the rig sway's own Xwayland, whose `$DISPLAY` is asked from sway, never guessed.
- **Contenders** get a fresh HOME and XDG dirs under the scratch, none of the owner's session
  variables, no network (`NO_NET`), and their CPUs - when they are started through
  `spawn_contender`, which reads the set back from the started process and stops the batch on a
  mismatch. A project that starts its contenders itself pins them itself (blik:D-116).
- **A profile** (`Rig(project, scratch, profile="unda")`, `profiles.py`, D-010) sets what `up`
  starts, the contenders' CPUs ("big" L3 CCD by default), where the driver runs ("unpinned", or
  "other": the driver, its probes and the daemons it starts on the CPUs the contenders do not
  use), the publishing rule and the owner paths watched during a run. Without one the rig
  behaves as before 0.2.0.
- **Watched owner paths** (a profile's `watch`, or `up(watch=...)`): file metadata under the
  owner's HOME at `up`, compared at `down`; a change raises and names only the top-level dirs.
- **The load check** (`loadcheck`, D-093): `up` reads the box for a second before it starts anything
  and refuses (`loadcheck.Busy`) when someone else's work keeps more than 1.5 cores busy on the
  contenders' L3 domain, naming the busiest processes; `Rig(..., force=True)` or BENCH_KIT_FORCE=1
  runs anyway. `down` reads it again. Both go to `rig.load` and `<scratch>/load.json`.
"""

import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import clean, loadcheck, marker, ownership, procfs, vklayers

CONF = Path(__file__).resolve().parent / "conf"
SENTINEL = ".bench-kit-scratch"
REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
# Every contender runs in its own empty network namespace (unda: strawberry fetched lyrics on its
# own). Loopback is brought up (termusic's TUI talks to its own server over 127.0.0.1), then every
# capability is dropped before the program starts: the owner's uid with none, no network but itself.
NO_NET = ["unshare", "--user", "--map-current-user", "--net", "--keep-caps", "--", "sh", "-c",
          'ip link set lo up && exec setpriv --inh-caps=-all --ambient-caps=-all -- "$@"', "no-net"]
# Variables that point a process at the owner's session; never passed to a contender.
DROP = ("PIPEWIRE_REMOTE", "PIPEWIRE_RUNTIME_DIR", "PULSE_SERVER", "PULSE_COOKIE", "PULSE_SINK",
        "DBUS_SESSION_BUS_ADDRESS", "MPD_HOST", "MPD_PORT", "WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK",
        "I3SOCK", "XAUTHORITY", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
        "XDG_CACHE_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS", "JACK_DEFAULT_SERVER", "ALSA_CONFIG_PATH",
        "GNOME_KEYRING_CONTROL", "SSH_AUTH_SOCK", "GPG_AGENT_INFO", "DESKTOP_STARTUP_ID")
# Held back from a contender (D-164): a variable named like a credential, or like the place of one, and one whose value shows it:
# a URL with anything before an `@` (a password can hold any character, and a token can stand alone there), the same without its
# scheme under a name of that kind (`user:pw@proxy:3128`), a private key, or a token of a service that marks its own.
SECRET = re.compile(r"TOKEN|SECRET|(?<!BY)(?<!COM)PASS(?!TH|IVE|AGE|PORT)|CREDENTIAL|BEARER|COOKIE|AUTH(?!OR)|(?<!MON)(?<!TUR)KEY(S|FILE)?(_|$)|"
                    r"(?<!OLD)(?<!^)PWD$|PW$|_PAT$|NETRC|DSN|WEBHOOK|JWT|OTP(_|$)", re.I)
SECRET_VALUE = re.compile(r"://\S*@|^(?:[Bb]earer|[Bb]asic) +\S{8}|-----BEGIN [A-Z ]*PRIVATE KEY|(?<![A-Za-z0-9])(gh[a-z]_|github_pat_|glpat-|xox[a-z]-|sk-[A-Za-z]*-?|npm_|pypi-|hf_|"
                          r"AKIA|ASIA|AIza|eyJ[A-Za-z0-9_-]*\.eyJ)[A-Za-z0-9_-]{12}")
SECRET_ADDRESS = re.compile(r"PROXY|URL|URI|CONN|ADDR|HOST|SERVER|DATABASE", re.I), re.compile(r"[^\s:@/]*:[^\s@]+@")
TOKEN = "BENCH_KIT_RT"
HOMES = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")


def secret(name, value):
    """Is this variable a credential, by its name or by what it holds?"""
    named, address = SECRET_ADDRESS
    return bool(SECRET.search(name) or SECRET_VALUE.search(value) or (named.search(name) and address.search(value)))


def log(msg):
    """`rig: HH:MM:SS msg`: a log of any run says when the rig held the machine (unda, 2026-10-11: two sessions
    spent an hour placing a rig check in time from commit times)."""
    clean.say(f"rig: {time.strftime('%H:%M:%S')} {msg}", flush=True)


def comm(pid):
    try:
        return procfs.text(f"/proc/{pid}/comm").strip()
    except OSError:
        return None


def gone(pid):
    """The process no longer runs: no /proc entry, or a zombie waiting for its parent to reap it
    (a killed child of the driver stays one until the driver's Popen.wait)."""
    try:
        st = procfs.text(f"/proc/{pid}/stat")
    except OSError:
        return True
    return st[st.rindex(")") + 2 :].split()[0] == "Z"


def wait_for(pred, timeout, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return None


def parse_cpus(s):
    cpus = set()
    for part in s.split(","):
        a, _, b = part.partition("-")
        cpus.update(range(int(a), int(b or a) + 1))
    return cpus


def format_cpus(cpus):
    """{0, 1, 2, 5} -> "0-2,5": the sysfs list form, `parse_cpus`'s inverse."""
    out, run = [], []
    for c in sorted(cpus):
        if run and c == run[-1] + 1:
            run.append(c)
            continue
        if run:
            out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
        run = [c]
    if run:
        out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
    return ",".join(out)


def check_pinned(pid, want, wait=0.0):
    """Raise when process `pid` may run on other CPUs than `want` (None = all). `wait` seconds for a
    child that sets its own affinity after a fork (a pty child). A process already gone passes."""
    want = set(want) if want else set(range(os.cpu_count() or 1))
    end = time.monotonic() + wait
    while True:
        try:
            got = os.sched_getaffinity(pid)
        except ProcessLookupError:
            return
        if got == want:
            return
        if time.monotonic() >= end:
            raise RuntimeError(f"pid {pid} runs on CPUs {format_cpus(got)}, the rig wants {format_cpus(want)}")
        time.sleep(0.01)


def _off_loopback(pid):
    """The devices process `pid` has a route to besides the loopback. Routes, not the device list: a box with the ipip or
    sit module loaded shows `tunl0` / `sit0`, down, in every new namespace."""
    v4 = procfs.lines(procfs.text(f"/proc/{pid}/net/route"))[1:]
    v6 = Path(f"/proc/{pid}/net/ipv6_route")
    v6 = procfs.lines(procfs.text(v6)) if v6.exists() else []
    return sorted(({r.split()[0] for r in v4} | {r.split()[-1] for r in v6}) - {"lo"})


def _environ(pid):
    return dict(x.split("=", 1) for x in Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace").split("\0") if "=" in x)


def watch_snapshot(paths, root):
    """{relative file: [size, mtime_ns]} under each of `paths` (relative to `root`): metadata only. A list,
    not a tuple: `up` writes the snapshot through json.dumps and `down` compares the read-back (lists)
    with a fresh one; tuples read as changed on every file (unda handoff 2026-10-09, 0.2.1)."""
    snap = {}
    for d in paths:
        base = Path(root) / d
        items = [base] if base.is_file() else (base.rglob("*") if base.is_dir() else [])
        for f in items:
            try:
                if f.is_file() and not f.is_socket():
                    st = f.stat()
                    snap[str(f.relative_to(root))] = [st.st_size, st.st_mtime_ns]
            except OSError:
                pass
    return snap


def watch_diff(before, after):
    """The top-level dirs (two path parts) whose files changed, appeared or went: no file names."""
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    return sorted({"/".join(k.split("/")[:2]) for k in changed})


def core_kinds(root="/sys/devices"):
    """{"P": the fast cores' cpus, "E": the slow ones'} on a hybrid CPU (the kernel's `cpu_core` and `cpu_atom` lists; 0-3
    and 4-11 on an Intel notebook), {} on a CPU of one kind. What a run was allowed, not where it ran: S23 found no reading of
    that which neither misnames a launch nor slows it (T-118, DESIGN 19)."""
    out = {}
    for kind, name in (("P", "cpu_core"), ("E", "cpu_atom")):
        try:
            out[kind] = parse_cpus((Path(root) / name / "cpus").read_text().strip())
        except OSError:
            return {}
    return out


def ccds():
    """{cpu list: L3 KiB} per L3 domain (the 9950X3D: two CCDs, one with the 96 MB stacked cache)."""
    out = {}
    for c in sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*")):
        idx = c / "cache" / "index3"
        if idx.is_dir():
            out[(idx / "shared_cpu_list").read_text().strip()] = int((idx / "size").read_text().strip().rstrip("K"))
    return out


def bench_cpus():
    """(the CPUs of the L3 domain with the larger cache, the rest). `spawn_contender` pins to the
    first; the second is unused (meant for the driver and probes, which nothing pins yet).
    (None, None) on a single-domain machine: not pinned."""
    domains = ccds()
    if len(domains) < 2:
        return None, None
    best = max(domains, key=lambda k: domains[k])
    mine = parse_cpus(best)
    return mine, set(range(os.cpu_count() or 1)) - mine


def display_render_node():
    """The render node of the GPU the console boots on (boot_vga = 1), else the first one."""
    nodes = sorted(Path("/sys/class/drm").glob("renderD*"))
    for n in nodes:
        try:
            if (n / "device" / "boot_vga").read_text().strip() == "1":
                return f"/dev/dri/{n.name}"
        except OSError:
            pass
    return f"/dev/dri/{nodes[0].name}" if nodes else ""


def owner_display_mode(name="DP-1"):
    """The owner's output mode as a sway mode string (from the owner's own sway), or None."""
    try:
        outs = json.loads(subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True,
                                         text=True, timeout=5).stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    for o in outs:
        m = o.get("current_mode")
        if o.get("name") == name and m:
            return f"{m['width']}x{m['height']}@{m['refresh'] / 1000:g}Hz"
    return None


def owner_reserved(name="DP-1"):
    """(top, bottom) pixels the owner's bar reserves on that output: the output height minus a
    workspace's usable rect there (DP-1, 2026-10-08: a 24 px bar at the bottom, workspaces 3440x1416).

    A workspace sway has not laid out reports a 0x0 rect: its output was powered off from the session's start (the
    test boxes' dark bare sessions, exarch:D-062). That rect says nothing of a bar, so it reserves nothing (T-130,
    D-120): read as one, it reserved one box's whole height, `gaps bottom 1600` in the rig, and every window there was
    2560x60 (journal 0156)."""
    try:
        outs = json.loads(subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True, text=True, timeout=5).stdout or "[]")
        wss = json.loads(subprocess.run(["swaymsg", "-t", "get_workspaces", "-r"], capture_output=True, text=True, errors="replace", timeout=5).stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0, 0
    o = next((o for o in outs if o.get("name") == name and o.get("rect")), None)
    w = next((w for w in wss if w.get("output") == name), None)
    if not o or not w:
        return 0, 0
    if w["rect"]["width"] <= 0 or w["rect"]["height"] <= 0:
        return 0, 0
    top = w["rect"]["y"] - o["rect"]["y"]
    return top, o["rect"]["height"] - w["rect"]["height"] - top


# sway's own floor (its MIN_SANE_H): gaps that leave a workspace less than this are shrunk by sway itself, so a reserve
# past it never shows as an error (2026-12-10: `gaps bottom 1600` on a 1600 px output, a 60 px workspace)
MIN_FREE_PX = 60


def mode_size(mode):
    """(width, height) of a sway mode string, `WxH`, `WxH@R` or `WxH@RHz`; ValueError on anything else."""
    m = re.fullmatch(r"([0-9]+)x([0-9]+)(?:@[0-9]+(?:\.[0-9]+)?(?:Hz)?)?", mode)
    if not m or int(m[1]) <= 0 or int(m[2]) <= 0:
        raise ValueError(f"rig: mode {mode!r} is not WIDTHxHEIGHT[@RATE[Hz]]")
    return int(m[1]), int(m[2])


def check_reserve(mode, top, bottom):
    """Refuse a reserve that leaves the rig's windows less than MIN_FREE_PX of the mode's height, or has a negative
    side (T-130, D-120): sway would shrink the gaps on its own and every contender would draw a strip."""
    _, h = mode_size(mode)
    if top < 0 or bottom < 0 or h - top - bottom < MIN_FREE_PX:
        raise ValueError(f"rig: reserve top {top}, bottom {bottom} leaves {h - top - bottom} px of mode {mode}'s "
                         f"{h} (at least {MIN_FREE_PX}); pass reserve= explicitly (T-130)")


def kill_pids(pids, grace=2.0):
    """SIGTERM, then SIGKILL, to these pids (each one already proven ours by the caller).
    Returns the pids still alive."""
    pids = [p for p in pids if p != os.getpid()]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p in pids:
            try:
                os.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass
        if wait_for(lambda: all(gone(p) for p in pids), grace):
            return []
    return [p for p in pids if not gone(p)]


def owner_canaries(comms=("foot", "claude")):
    """{pid: comm} of the owner's terminals and Claude sessions: recorded before a batch, all must be
    alive after it (unda batch 1 recorded 12 foot + 3 claude, all alive)."""
    out = {}
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                if p.stat().st_uid == os.getuid() and comm(int(p.name)) in comms:
                    out[int(p.name)] = comm(int(p.name))
            except OSError:
                pass
    return out


def canaries_dead(recorded):
    return sorted(f"{c} {p}" for p, c in recorded.items() if comm(p) != c)


class Rig:
    def __init__(self, project, scratch, profile=None, force=False, mem_floor_gib=loadcheck.MEM_FLOOR_GIB,
                 vram_floor_gib=loadcheck.VRAM_FLOOR_GIB, redact=None):
        if not project.replace("-", "").replace("_", "").isalnum():
            raise SystemExit(f"rig: project name {project!r} must be letters, digits, - or _")
        from . import profiles
        self.project = project
        self.profile = profiles.load(profile) if isinstance(profile, (str, Path)) else profile
        self.home = REAL_HOME  # the root of watched owner paths (a test points it elsewhere)
        self.scratch = Path(scratch).resolve()
        self._scratch_given = Path(scratch)
        self.rt = Path(f"/tmp/bench-kit-{project}-{os.getuid()}")
        self.state_file = self.scratch / "rig.json"
        self.sway_conf = self.scratch / "sway-bench.conf"
        self.load_file = self.scratch / "load.json"
        self.redact = dict(redact or {})  # {path: label}: private paths a contender's log must not name (C-19)
        self.force = force  # start above the load check's bar (D-093); BENCH_KIT_FORCE=1 does the same
        self.load = None    # {"before": check, "after": check, "headroom": [...]} of the last up / down
        self._emptied = set()  # HOMEs env_for(fresh=True) emptied and no contender has used yet
        self.isolation = {"checked": 0, "network": {}, "home": {}, "cpus": {}}  # what check_contender read (C-20)
        self.held_back = []  # the names of the caller's variables env_for held back as credentials, by the last call (D-164)
        self.vk_layers = None  # the implicit Vulkan layers env_for turned off, by the last call (D-139)
        # D-109: below these the rig refuses to start, and headroom() between runs raises (0: not judged); the
        # VRAM floor applies to a GUI rig, whose sway renders on the display GPU
        self.mem_floor_gib, self.vram_floor_gib = mem_floor_gib, vram_floor_gib
        self.guard()

    # ---------- guards ----------
    def guard(self):
        rt = str(self.rt)
        if not rt.startswith("/tmp/bench-kit-") or len(rt) > 60:
            raise SystemExit(f"rig: RT {rt} must be a short private /tmp/bench-kit-* path")
        if self.scratch == REAL_HOME or REAL_HOME.is_relative_to(self.scratch):
            raise SystemExit(f"rig: scratch {self.scratch} contains the home dir")

    def _own_rt(self):
        """True when the runtime dir is there and the rig's: a real directory of this user, closed to everybody else. False
        when nothing is there. /tmp is everybody's and the name can be guessed, so whatever else stands there stops the rig
        before it lists, kills or removes anything by it. Once it is ours nobody else can swap it (/tmp is sticky)."""
        if not os.path.lexists(self.rt):
            return False
        if ownership.mine(self.rt, closed=True):
            return True
        raise SystemExit(f"rig: {self.rt} is not this rig's: it must be a directory of yours that nobody else can open (0700). "
                         "Look who made it; the rig does not touch it")

    def _own_scratch(self):
        """The scratch, made when it is missing, or the rig stops: HOMEs, logs and the rig's state lie there, and a scratch under
        /tmp has a name that can be guessed too. A link of this user's own may lead to it."""
        if why := ownership.made(self._scratch_given):
            raise SystemExit(f"rig: the scratch {why}")

    def scratch_rmtree(self, path):
        path = Path(path).resolve()
        if not (self.scratch / SENTINEL).is_file() or not path.is_relative_to(self.scratch) or path == self.scratch:
            raise SystemExit(f"rig: refusing to remove {path} (not under a marked scratch {self.scratch})")
        shutil.rmtree(path, ignore_errors=True)

    # ---------- state ----------
    def state(self):
        return json.loads(self.state_file.read_text()) if self.state_file.exists() else None

    # ---------- CPU placement ----------
    def contender_cpus(self):
        """The CPUs a contender is pinned to: the profile's "big" / "small" / "all" (None = unpinned);
        without a profile the larger-L3 CCD, as before. None on a single-domain machine."""
        mode = self.profile.contenders if self.profile else "big"
        domains = ccds()
        if mode == "all" or len(domains) < 2:
            return None
        pick = (max if mode == "big" else min)(domains, key=lambda k: domains[k])
        return parse_cpus(pick)

    def driver_cpus(self):
        """The driver's CPUs under a profile with `driver = "other"`: every CPU the contenders do not
        use (unda's batch 1). None = the driver stays where it is."""
        if not (self.profile and self.profile.driver == "other"):
            return None
        mine = self.contender_cpus()
        return (set(range(os.cpu_count() or 1)) - mine) if mine else None

    def save(self, st):
        self.state_file.write_text(json.dumps(st, indent=1))

    # ---------- environments ----------
    def env_for(self, who, fresh=False):
        """A private environment: HOME and XDG dirs under scratch/home/<who>, the rig's RT, its D-Bus,
        PipeWire and sway when up, none of the owner's session, the box's implicit Vulkan layers off but Mesa's own
        (`vklayers`, D-139), and the BENCH_KIT_RT token. The caller's variables pass but for `DROP` and those named like a
        credential (`SECRET`, D-164; their names are in `held_back`): a contender that needs one gets it from the caller."""
        self._own_scratch()
        runtime = self.rt if self._own_rt() else self.scratch / "no-runtime-dir"  # without a rig up nobody may make it meanwhile
        home = self.scratch / "home" / who
        if fresh:
            if home.exists():
                self.scratch_rmtree(home)
            if home.exists():  # the removal ignores errors: a file it could not remove is the last run's state
                raise RuntimeError(f"rig: HOME {home} is not empty after its removal; a fresh run needs it empty")
            self._emptied.add(home)
        for d in (".config", ".local/share", ".local/state", ".cache"):
            (home / d).mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in DROP and not k.startswith(("PULSE_", "UWSM_", "WLR_"))}
        self.held_back = sorted(k for k, v in env.items() if secret(k, v))
        for k in self.held_back:
            del env[k]
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
                   XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"),
                   XDG_RUNTIME_DIR=str(runtime), **{TOKEN: str(self.rt)})
        st = self.state() or {}
        if st.get("dbus"):
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={self.rt}/bus"
        if st.get("audio"):
            env["PIPEWIRE_RUNTIME_DIR"] = str(self.rt)
        if st.get("gui"):
            env.update(WAYLAND_DISPLAY=st["gui"]["wayland"], SWAYSOCK=st["gui"]["swaysock"])
            if st["gui"].get("x11"):
                env["DISPLAY"] = st["gui"]["x11"]
        switches, self.vk_layers = vklayers.off(env)
        env.update(switches)
        return env

    def driver_env(self):
        """The environment for the driver's own sway / grim / vkbd calls into the rig (the driver keeps
        its own HOME)."""
        self._own_rt()
        env = dict(os.environ)
        for k in ("WAYLAND_DISPLAY", "SWAYSOCK", "DISPLAY", "I3SOCK"):
            env.pop(k, None)
        st = self.state() or {}
        env["XDG_RUNTIME_DIR"] = str(self.rt)
        if st.get("gui"):
            env.update(WAYLAND_DISPLAY=st["gui"]["wayland"], SWAYSOCK=st["gui"]["swaysock"])
            if st["gui"].get("x11"):
                env["DISPLAY"] = st["gui"]["x11"]
        return env

    # ---------- processes ----------
    def our_pids(self):
        """Every process of our uid whose environment names our RT: what the rig started and anything
        those started. sway (unreadable environ) is not in here; see `sway_pids`."""
        needle = f"{TOKEN}={self.rt}".encode()
        pids = []
        for p in Path("/proc").iterdir():
            if not p.name.isdigit() or int(p.name) == os.getpid() or gone(int(p.name)):
                continue
            try:
                if p.stat().st_uid == os.getuid() and needle in (p / "environ").read_bytes().split(b"\0"):
                    pids.append(int(p.name))
            except OSError:
                pass
        return pids

    def sway_pids(self):
        """The rig's sway: every process of ours named `sway` whose command line names THIS rig's config file. The pid in
        a socket's name proves nothing: the number may be another sway's by now, the owner's own."""
        out = set()
        conf = str(self.sway_conf).encode()
        for p in Path("/proc").iterdir():
            try:
                if (p.name.isdigit() and p.stat().st_uid == os.getuid() and comm(int(p.name)) == "sway"
                        and conf in (p / "cmdline").read_bytes().split(b"\0")):
                    out.add(int(p.name))
            except OSError:
                pass
        return sorted(out)

    def _spawn(self, name, cmd, env, logf, find):
        """A daemon through `setsid -f` (re-parented at once, outlives the starter; unda: MPD exited
        with the script that started it), found again by `find`."""
        with open(logf, "ab", opener=ownership.closed) as out:
            subprocess.run(["setsid", "-f", *cmd], env=env, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT, check=True)
        pid = wait_for(find, 8.0)
        if not pid:
            raise RuntimeError(f"{name}: did not come up ({logf})")
        return {"name": name, "pid": pid, "cmd": Path(cmd[0]).name}

    def check_contender(self, pid, no_net=True, private_home=True, wait=2.0, *, cpus=None):
        """C-20: read the rig's three claims back from a contender just started, on every run, and raise RuntimeError
        where one does not hold (the caller stops the child):
        - its CPUs are the contender CPUs, or `cpus` (a set of CPU numbers) for a bench that pins its contenders to
          its own set (D-136); the manifest counts those as "the caller's";
        - with `no_net` (it was started behind NO_NET) its network namespace is not ours and has no route but the
          loopback's;
        - with `private_home` its HOME and XDG homes lie in this rig's scratch.
        `spawn_contender` calls it. A project that puts NO_NET before its own Popen or PtyProbe calls it with that pid
        right after the start: it returns within milliseconds, when the wrapper has made the namespace. What was read is
        counted in `self.isolation` (`rig_isolation` in the manifest); a process gone before it could be read is counted
        as such and proves nothing. `no_net=False` and `private_home=False` are recorded as asked for."""
        self.isolation["checked"] += 1

        def note(claim, text):
            self.isolation[claim][text] = self.isolation[claim].get(text, 0) + 1
        if cpus is not None:
            check_pinned(pid, set(cpus), wait=wait)
            note("cpus", f"{format_cpus(set(cpus))}, the caller's")
        else:
            cpus = self.contender_cpus()
            check_pinned(pid, cpus, wait=wait)
            note("cpus", format_cpus(cpus) if cpus else "all, as asked")
        end, mine, env, net = time.monotonic() + wait, os.readlink("/proc/self/ns/net"), {}, None
        try:
            while True:  # a child forked and not yet in its program still shows our namespace and our environment
                net, env = os.readlink(f"/proc/{pid}/ns/net"), _environ(pid)
                if (net != mine or not no_net) and (env.get(TOKEN) == str(self.rt) or not private_home):
                    break
                if time.monotonic() >= end:
                    break
                time.sleep(0.0005)
            off = _off_loopback(pid) if no_net and net != mine else []
        except (FileNotFoundError, ProcessLookupError):
            note("network", "gone before it was read")
            note("home", "gone before it was read")
            return
        except PermissionError:  # a program that made itself unreadable: nothing is claimed for it
            note("network", "not readable")
            note("home", "not readable")
            return
        if no_net and net == mine:
            raise RuntimeError(f"pid {pid} shares the box's network; the rig promises none (NO_NET)")
        if off:
            raise RuntimeError(f"pid {pid} has a route through {', '.join(off)}; the rig promises the loopback only")
        note("network", "loopback only" if no_net else "the box's, as asked")
        if not private_home:
            note("home", "the caller's, as asked")
            return
        if env.get(TOKEN) != str(self.rt):
            raise RuntimeError(f"pid {pid} was not started with this rig's environment (no {TOKEN}): start it with "
                               "env_for(), or say private_home=False")
        homes = {k: Path(env[k]).resolve() for k in HOMES if env.get(k)}
        out = [k for k in HOMES if k in homes and not homes[k].is_relative_to(self.scratch)]
        if "HOME" not in homes or out:
            raise RuntimeError(f"pid {pid} has {', '.join(out) or 'no HOME'} outside the rig's scratch: start it with "
                               "env_for(), or say private_home=False")
        note("home", "in the scratch, emptied for this run" if homes["HOME"] in self._emptied else "in the scratch, used before")
        self._emptied.discard(homes["HOME"])

    def spawn_contender(self, argv, env, no_net=True, log_path=None, private_home=True, **popen):
        """A contender in its own session (the pid group is the first thing stopped), pinned to the
        contender CPUs, with no network and its HOME in the scratch, all three read back by
        `check_contender` (a claim that does not hold stops it and raises). Returns the Popen."""
        cpus = self.contender_cpus()
        pre = (lambda: os.sched_setaffinity(0, cpus)) if cpus else None
        # The log is opened only when the caller passes no stdout of its own, and the parent's copy is
        # closed once Popen returns: the child writes through its own descriptor (hw_streamdeck: a loop of
        # launches held one open file each).
        out = open(log_path, "ab", opener=ownership.closed) if log_path and "stdout" not in popen else subprocess.DEVNULL
        try:
            p = subprocess.Popen((NO_NET + list(argv)) if no_net else list(argv), env=env, stdin=subprocess.DEVNULL,
                                 stdout=popen.pop("stdout", out), stderr=popen.pop("stderr", subprocess.STDOUT if log_path else subprocess.DEVNULL),
                                 start_new_session=True, preexec_fn=pre, **popen)
        finally:
            if out is not subprocess.DEVNULL:
                out.close()
        p.bench_kit_log = log_path if out is not subprocess.DEVNULL else None  # cleaned by stop_contender (C-19)
        try:
            self.check_contender(p.pid, no_net=no_net, private_home=private_home)
        except RuntimeError:
            self.stop_contender(p)
            raise
        return p

    def start_daemon(self, name, cmd, env=None, ready=None, timeout=8.0):
        """A project's own daemon (unda's MPD) as one of the rig's: started with the rig's token,
        recorded, stopped by `down` in reverse order. `ready` = a callable that turns true once it
        serves."""
        st = self.state()
        if not st:
            raise SystemExit("rig: start_daemon needs the rig up")
        logs = self.scratch / "logs"
        logs.mkdir(exist_ok=True)
        entry = self._spawn(name, list(cmd), env or self.env_for(name), logs / f"{name}.log",
                            lambda: self._new_ours(procfs.short(Path(cmd[0]).name), st))
        st["procs"].append(entry)
        self.save(st)
        if ready and not wait_for(ready, timeout):
            raise RuntimeError(f"{name}: not ready ({logs / (name + '.log')})")
        return entry

    def stop_contender(self, proc, grace=2.0):
        """Its pid group, then every stray proven ours that is not a rig daemon. Never by name. Then the log
        `spawn_contender` opened for it loses its escapes, the owner's HOME and the
        paths of `redact` (C-19)."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                proc.wait(grace)
                break
            except subprocess.TimeoutExpired:
                continue
        daemons = {e["pid"] for e in (self.state() or {}).get("procs", [])}
        strays = [p for p in self.our_pids() if p not in daemons]
        killed = kill_pids(strays) if strays else []
        log_path = getattr(proc, "bench_kit_log", None)
        if log_path and Path(log_path).is_file():
            clean.file(log_path, clean.pairs(self.redact))
        return killed

    # ---------- up / down ----------
    def up(self, dbus=None, audio=None, gui=None, mode=None, reserve=None, watch=()):
        """Start the private daemons. gui=True adds a headless sway whose output copies the mode of DP-1 in
        the sway session the rig runs under (or `mode`; 3440x1440@175Hz when there is none) and what the
        bar reserves there (or `reserve` = (top, bottom)), so a contender's window has the size it has on
        that screen: the owner's display on a workstation, a test box's own panel there (2560x1600@57.731Hz on one;
        DESIGN 15). A caller comparing boxes at one size passes `mode` and `reserve`. A reserve leaving under
        MIN_FREE_PX of the height raises ValueError before sway starts (`check_reserve`, T-130). Arguments left out come from
        the profile (else dbus on, audio and gui off, the owner's bar). Under `driver = "other"` the
        driver moves to its CPUs first, so the daemons follow it. `watch` adds owner paths to the
        profile's. Idempotent: a rig already up with the same parts is kept."""
        pr = self.profile
        dbus = (pr.dbus if pr else True) if dbus is None else dbus
        audio = (pr.audio if pr else False) if audio is None else audio
        gui = (pr.gui if pr else False) if gui is None else gui
        if reserve is None and pr and pr.reserve != "owner":
            reserve = tuple(pr.reserve)
        drv = self.driver_cpus()
        if drv:
            os.sched_setaffinity(0, drv)
        paths = sorted(set(pr.watch if pr else []) | set(watch))
        self._own_scratch()
        st, there = self.state(), self._own_rt()
        if st and there and all(self.alive(e) for e in st["procs"]) and bool(st.get("gui")) == gui and bool(st.get("audio")) == audio:
            self._mark(st)
            return st
        if there or st:
            self.down(quiet=True, check=False)
        (self.scratch / SENTINEL).touch()
        # D-093: before anything starts; the caller's own tree is ours, everything else is foreign
        before = loadcheck.check(cpus=self.contender_cpus())
        self.load = {"before": before, "after": None, "headroom": []}
        try:
            loadcheck.refuse_above(before, self.force)
            self._headroom("up", gui)  # D-109: memory, after the CPU check
        finally:
            self.load_file.write_text(json.dumps(self.load, indent=1))
        if before["forced"]:
            log(f"load check above the bar, forced: {loadcheck.text(before)}")
        if not self._own_rt():  # there still: ours, with something the removal could not take (a mount)
            self.rt.mkdir(mode=0o700)
        logs = self.scratch / "logs"
        logs.mkdir(exist_ok=True)
        st = {"rt": str(self.rt), "procs": [], "dbus": False, "audio": False, "gui": None,
              "profile": pr.name if pr else None, "driver_cpus": format_cpus(os.sched_getaffinity(0)),
              "watch": paths, "load_before": before}
        self.save(st)
        if paths:
            (self.scratch / "watch.json").write_text(json.dumps(watch_snapshot(paths, self.home)))
        env = self.env_for("rig", fresh=True)
        try:
            if dbus:
                st["procs"].append(self._spawn("dbus", ["dbus-daemon", f"--config-file={CONF / 'dbus-session.conf'}", "--nofork",
                                                        "--nopidfile", f"--address=unix:path={self.rt}/bus"], env,
                                               logs / "dbus.log", lambda: self._new_ours("dbus-daemon", st)))
                st["dbus"] = True
                self.save(st)
            if audio:
                env = self.env_for("rig")
                env["PIPEWIRE_RUNTIME_DIR"] = str(self.rt)
                wp = Path(env["XDG_CONFIG_HOME"]) / "wireplumber" / "wireplumber.conf.d"
                wp.mkdir(parents=True, exist_ok=True)
                shutil.copy(CONF / "wireplumber-bench.conf", wp / "bench.conf")
                for name, cmd, ready in (("pipewire", ["pipewire", "-c", str(CONF / "pw.conf")], lambda: (self.rt / "pipewire-0").exists()),
                                         ("wireplumber", ["wireplumber", "--profile", "bench"], None),
                                         ("pipewire-pulse", ["pipewire-pulse"], lambda: (self.rt / "pulse" / "native").exists())):
                    st["procs"].append(self._spawn(name, cmd, env, logs / f"{name}.log", lambda n=procfs.short(Path(cmd[0]).name): self._new_ours(n, st)))
                    self.save(st)
                    if ready and not wait_for(ready, 8):
                        raise RuntimeError(f"{name}: not ready ({logs / (name + '.log')})")
                st["audio"] = True
                self.save(st)
            if gui:
                mode = mode or owner_display_mode() or "3440x1440@175Hz"
                top, bottom = reserve if reserve is not None else owner_reserved()
                check_reserve(mode, top, bottom)
                gaps ="\n".join(f"gaps {side} {px}" for side, px in (("top", top), ("bottom", bottom)) if px) or "# (nothing reserved)"
                self.sway_conf.write_text((CONF / "sway-bench.conf").read_text().replace("@MODE@", mode).replace("@GAPS@", gaps))
                senv = dict(self.env_for("rig"), WLR_BACKENDS="headless", WLR_RENDERER="gles2",
                            WLR_LIBINPUT_NO_DEVICES="1", WLR_RENDER_DRM_DEVICE=display_render_node())
                st["procs"].append(dict(self._spawn("sway", ["sway", "-c", str(self.sway_conf)], senv, logs / "sway.log",
                                                    lambda: next(iter(self.sway_pids()), None)), by_env=False))
                self.save(st)
                sock = self.rt / f"sway-ipc.{os.getuid()}.{st['procs'][-1]['pid']}.sock"
                sock = sock if wait_for(sock.exists, 8) else None
                way = wait_for(lambda: next((p.name for p in sorted(self.rt.glob("wayland-*")) if not p.name.endswith(".lock")), None), 8)
                if not (sock and way):
                    raise RuntimeError(f"sway did not come up ({logs / 'sway.log'})")
                # The rig sway's own Xwayland display, asked from sway itself (its exec children get it):
                # the owner's X display lives in the same /tmp/.X11-unix, so it is never guessed.
                xfile = self.rt / "xdisplay"
                subprocess.run(["swaymsg", "-s", str(sock), "-q", "exec", f'echo "$DISPLAY" > {xfile}'], env=senv, timeout=5)
                xdisp = wait_for(lambda: xfile.exists() and xfile.read_text().strip(), 5) or ""
                st["gui"] = {"wayland": way, "swaysock": str(sock), "x11": xdisp, "mode": mode, "reserved_top_bottom": [top, bottom],
                             "render_node": senv["WLR_RENDER_DRM_DEVICE"], "renderer": "gles2"}
                self.save(st)
        except Exception:
            self.down(quiet=True, check=False)
            raise
        self._mark(st)
        log(f"up ({self._parts(st)})")
        return st

    @staticmethod
    def _parts(st):
        return ", ".join(k for k in ("dbus", "audio", "gui") if st.get(k)) or "no daemons"

    def _mark(self, st):
        """The rig's timed mark (D-022), held by its first live daemon, so it lasts as long as the rig and is found
        by name from the process that brings the rig down."""
        procs = [e["pid"] for e in st["procs"] if self.alive(e)]
        marker.put("timed", self.project, f"rig up ({self._parts(st)})", pid=procs[0] if procs else None,
                   name=f"rig-{self.project}")

    def _new_ours(self, name, st):
        known = {e["pid"] for e in st["procs"]}
        return next((p for p in self.our_pids() if p not in known and comm(p) == name), None)

    def alive(self, entry):
        pid = entry["pid"]
        if comm(pid) != procfs.short(entry["cmd"]):
            return False
        if entry.get("by_env", True):
            try:
                return f"{TOKEN}={self.rt}".encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
            except OSError:
                return False
        return pid in self.sway_pids()

    def _headroom(self, phase, gui):
        hr = loadcheck.headroom(display_render_node() if gui else None)
        hr["phase"] = phase
        self.load.setdefault("headroom", []).append(hr)
        if loadcheck.refuse_low(hr, self.mem_floor_gib, self.vram_floor_gib if gui else 0, self.force):
            log(f"memory under the floors, forced: {loadcheck.headroom_text(hr)}")
        return hr

    def headroom(self):
        """The memory check between runs (D-109): MemAvailable, swap and, on a GUI rig, the display GPU's free VRAM,
        against this rig's floors. Raises loadcheck.Busy below them unless forced; returns the reading, which is
        also appended to `load["headroom"]` and load.json. A driver calls it before each run."""
        st = self.state() or {}
        if self.load is None:  # a driver in another process than the one that ran up()
            self.load = json.loads(self.load_file.read_text()) if self.load_file.exists() else {"headroom": []}
        try:
            return self._headroom("run", bool(st.get("gui")))
        finally:
            self.load_file.write_text(json.dumps(self.load, indent=1))

    def down(self, quiet=False, check=True):
        """Contenders and helpers (the sweep), then the daemons in reverse order, then a leftover sway
        (by socket, or comm + this config path). Returns how many processes are left. With watched
        owner paths, a change since `up` raises after the teardown (`check=False`: only logged). The load check's
        second reading (D-093) is taken first, unless `quiet`."""
        st = self.state() or {"procs": []}
        if st.get("load_before") and not quiet:
            # D-093, record only: the rig's own processes are ours until they are stopped below
            after = loadcheck.check(cpus=self.contender_cpus(), roots=[e["pid"] for e in st["procs"]])
            if self.load is None and self.load_file.exists():  # `rig.py down` in another process
                self.load = json.loads(self.load_file.read_text())
            kept = (self.load or {}).get("headroom") or []
            down_hr = loadcheck.headroom(display_render_node() if st.get("gui") else None)
            down_hr["phase"] = "down"  # record only
            self.load = {"before": st["load_before"], "after": after, "headroom": kept + [down_hr]}
            self.load_file.write_text(json.dumps(self.load, indent=1))
        daemons = {e["pid"] for e in st["procs"]}
        strays = [p for p in self.our_pids() if p not in daemons]
        if strays and not quiet:
            log(f"sweeping {len(strays)} strays: {sorted({comm(p) or '?' for p in strays})}")
        kill_pids(strays)
        for e in reversed(st["procs"]):
            if self.alive(e):
                kill_pids([e["pid"]])
        kill_pids(self.our_pids())
        kill_pids(self.sway_pids())
        self.state_file.unlink(missing_ok=True)
        if self._own_rt():
            shutil.rmtree(self.rt, ignore_errors=True)
        left = len(self.our_pids()) + len(self.sway_pids())
        marker.drop(marker.mark_dir() / f"rig-{self.project}.json")
        if not quiet:
            log(f"down ({left} processes left)")
        snap = self.scratch / "watch.json"
        if snap.exists():
            changed = watch_diff(json.loads(snap.read_text()), watch_snapshot(st.get("watch", []), self.home))
            snap.unlink()
            if changed:
                msg = f"the owner's watched paths changed during the run: {', '.join(changed)}"
                if check:
                    raise RuntimeError(msg)
                log(msg)
        return left

    def status(self):
        st = self.state()
        if not st:
            return "down"
        parts = [f"{e['name']} {e['pid']} {'alive' if self.alive(e) else 'DEAD'}" for e in st["procs"]]
        return "; ".join(parts) + f"; {len(self.our_pids())} processes carry the RT" + (f"; sway {st['gui']['mode']} on {st['gui']['render_node']}, X {st['gui']['x11'] or 'none'}" if st.get("gui") else "")


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(description="bench_kit rig: up / down / status / env for a project's scratch")
    ap.add_argument("cmd", choices=["up", "down", "status", "env"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--gui", action="store_true")
    ap.add_argument("--audio", action="store_true")
    ap.add_argument("--name", default="shell")
    ap.add_argument("--force", action="store_true", help="start above the load check's bar (D-093)")
    a = ap.parse_args(argv)
    r = Rig(a.project, a.scratch, force=a.force)
    if a.cmd == "up":
        st = r.up(gui=a.gui, audio=a.audio)
        clean.say(r.status())
    elif a.cmd == "down":
        sys.exit(1 if r.down() else 0)
    elif a.cmd == "status":
        clean.say(r.status())
    else:
        for k, v in sorted(r.env_for(a.name).items()):  # for a shell's eval
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):  # a name no shell takes, such as an exported function's
                print(f"export {k}={shlex.quote(v)}")


if __name__ == "__main__":
    main()
