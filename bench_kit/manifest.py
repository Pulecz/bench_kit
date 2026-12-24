#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""The rig manifest of a run (from blik's bench, its journal 0097): everything that could make two
runs differ, so numbers years apart stay comparable (blik's owner, 2026-10-08: "log everything ...
long term numbers").

    m_start = manifest.capture("start")
    static, packages = manifest.static("blik", tested=Path("target/release/blik"), repo=REPO,
                                       files=[...], argv=sys.argv, contenders={"feh": "feh 3.13"},
                                       extra={"rig": "headless", ...})
    manifest.write(csv_path, static, packages, m_start, manifest.capture("end"))

Writes `<csv stem>.manifest.json` and `<csv stem>.packages.txt` (`pacman -Q` under a first line naming the
measuring machine as `host` does, D-119; the list's sha256 is in the JSON, so two rigs compare in one line). Process names only, never their arguments (an argument can
be a private path); the kernel command line has its root= UUID redacted; open windows are counted
per app_id, never titles. The `redact` map ({path: label}) and HOME -> `~` reach every string the manifest
records (D-016, a solver workbench's handoff 2026-10-10: a home path in `tested.binary` and the host name reached a
published repository); `host=` a label or False; `write(..., packages=False)` keeps the package list off the
disk (its count and sha256 stay); `capture(..., processes=False)` leaves the process names out. The names of the owner's
unpublished projects in what the kit reads from the machine read as the labels of their label map (`labels`, D-163).

The tested binary's record carries the compilers it names itself (T-132, D-157), and `static(..., builds={"old": path,
"new": {"binary": path, "describe": "v1.2-3-gabc1234"}})` records one build per contender, for a run that compares two builds
of one program (T-143): binary, sha256, age, version, package, compilers, and what the caller adds.
"""

import hashlib
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from . import clean, gitread, ownership, procfs, rig
from . import labels as label_map
from .probes import thermal



def _run(argv):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"? ({e.__class__.__name__})"
    return r.stdout.strip() if r.returncode == 0 else f"? (exit {r.returncode})"


VERSION_MAX, VERSION_S = 1 << 16, 20.0


def _version(argv):
    """What the tested program says of itself. It is started as a contender is: no credential of the caller's, a HOME of its own that
    is empty and goes after it, no network. It has `VERSION_S` seconds and `VERSION_MAX` bytes, and what it started ends with it, also a
    program in a session of its own: they have a process namespace, and the kernel ends all of it with its first process (`_end`).
    `setsid`: from `unshare`'s own group the program could end that one, and its number would be known to nobody any more."""
    with tempfile.TemporaryDirectory(prefix="bench-kit-version-", ignore_cleanup_errors=True) as home:
        try:
            p = subprocess.Popen([rig.NO_NET[0], "--pid", "--fork", "--kill-child", *rig.NO_NET[1:], "setsid", *map(str, argv)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 env={**rig.passed(os.environ)[0], "HOME": home}, start_new_session=True)
        except OSError as e:
            return f"? ({e.__class__.__name__})"
        end, said, there = time.monotonic() + VERSION_S, b"", os.pidfd_open(p.pid)
        try:
            for fd in (p.stdout.fileno(), there):  # all it says, then its end; it is not reaped yet, so its number is still its group's
                while select.select([fd], [], [], max(0.0, end - time.monotonic()))[0]:
                    if fd == there or not (block := os.read(fd, VERSION_MAX)):
                        break
                    said += block
                    if len(said) > VERSION_MAX:
                        return f"? (over {VERSION_MAX >> 10} KB)"
                else:
                    return "? (TimeoutExpired)"
        finally:
            _end(p)
            p.stdout.close()
            os.close(there)
    return said.decode(errors="replace").replace("\r\n", "\n").strip() if p.returncode == 0 else f"? (exit {p.returncode})"


def _end(p):
    """End `p`, an `unshare --pid --fork` that is not waited for yet, and all in its namespace. The first process there gets its SIGKILL by a
    handle: the one that `--kill-child` promises is a death signal, which a program can switch off for itself."""
    try:
        os.kill(p.pid, signal.SIGSTOP)  # halted it starts no child and reaps none, so the number read below is its child's
        os.waitid(os.P_PID, p.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT)
        for child in procfs.text(f"/proc/{p.pid}/task/{p.pid}/children").split():
            fd = os.pidfd_open(int(child))
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                select.select([fd], [], [], 10.0)  # it is gone after all the others; one that the kernel holds is not waited for
            finally:
                os.close(fd)
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def _read(path, default="?"):
    try:
        return procfs.text(path).strip()
    except OSError:
        return default


def _sha256(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    except OSError:
        return "?"


def _one_or_mixed(values):
    vals = sorted(set(values))
    return vals[0] if len(vals) == 1 else "mixed: " + ", ".join(vals)


def cpu_state():
    cpus = sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq"))
    return {
        "governor": _one_or_mixed(_read(c / "scaling_governor") for c in cpus),
        "epp": _one_or_mixed(_read(c / "energy_performance_preference", "n/a") for c in cpus),
        "driver": _one_or_mixed(_read(c / "scaling_driver") for c in cpus),
        "boost": _read("/sys/devices/system/cpu/cpufreq/boost", "n/a"),
        "online_cpus": len(cpus),
    }


def mem_mb(meminfo="/proc/meminfo"):
    """MemTotal, MemAvailable, SwapTotal and SwapFree in MB; a queue step reads it at its start and end
    (2026-10-17: a small notebook's two rounds disagree and nothing said whether the box swapped)."""
    mem = {}
    for line in procfs.lines(_read(meminfo, "")):
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            mem[k] = int(v.split()[0]) // 1024  # MB
    return mem


def mem_text(start, end):
    """`mem: swap used 0 -> 412 MB, available 3200 -> 2900 MB` for a step's end line; what /proc lacks is left out."""
    used = lambda m: m["SwapTotal"] - m["SwapFree"] if "SwapTotal" in m and "SwapFree" in m else None  # noqa: E731
    parts = [f"{label} {a} -> {b} MB" for label, a, b in (("swap used", used(start), used(end)),
             ("available", start.get("MemAvailable"), end.get("MemAvailable"))) if a is not None and b is not None]
    return "mem: " + (", ".join(parts) or "nothing readable")


def machine_state(processes=True):
    mem = mem_mb()
    temps = {}
    for hw in Path("/sys/class/hwmon").glob("hwmon*"):
        if _read(hw / "name") == "k10temp":
            for t in sorted(hw.glob("temp*_input")):
                label = _read(t.with_name(t.name.replace("_input", "_label")), t.name)
                temps[label] = int(_read(t, "0")) / 1000
    load = _read("/proc/loadavg").split()[:3]
    return {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "uptime_s": int(float(_read("/proc/uptime", "0").split()[0])),
        "load": load,
        "mem_mb": mem,
        "cpu_temp_c": temps,
        "cpu_thermal": thermal.read(),  # clock min/median/max, package temperature, throttle counts (journal 0069)
        "top_cpu_processes": _top_processes() if processes else "not recorded",
    }


def _proc_ticks():
    out = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            st = procfs.text(d / "stat")
        except OSError:
            continue
        comm = st[st.index("(") + 1 : st.rindex(")")]
        f = st[st.rindex(")") + 2 :].split()
        out[d.name] = (comm, int(f[11]) + int(f[12]))
    return out


def _top_processes(n=10, secs=1.0):
    """CPU use over the next `secs`, by process name only (never the arguments)."""
    clk = os.sysconf("SC_CLK_TCK")
    a = _proc_ticks()
    time.sleep(secs)
    b = _proc_ticks()
    rows = []
    for pid, (comm, t) in b.items():
        if pid in a:
            pct = (t - a[pid][1]) / clk / secs * 100
            if pct > 0:
                rows.append((pct, comm))
    rows.sort(reverse=True)
    return [f"{comm} {pct:.1f}%" for pct, comm in rows[:n]]


# What of the kernel's command line a record keeps: what can move a number. A disk's, a key's or a network's name can
# stand in any other word (resume=, cryptdevice=, rd.luks.name=, ip=), so of those only the name before the `=` is kept.
CMDLINE = set("""quiet splash loglevel ro rw preempt mitigations threadirqs nowatchdog nmi_watchdog watchdog split_lock_detect nosmt
    maxcpus nr_cpus isolcpus nohz nohz_full rcu_nocbs rcu_nocb_poll irqaffinity mem memmap hugepages hugepagesz default_hugepagesz
    transparent_hugepage numa numa_balancing amd_pstate intel_pstate cpufreq.default_governor idle tsc clocksource nohpet hpet
    iommu amd_iommu intel_iommu pcie_aspm pci nopti pti kpti nospectre_v1 nospectre_v2 spectre_v2 spec_store_bypass_disable retbleed
    spec_rstack_overflow l1tf mds tsx tsx_async_abort srbds mmio_stale_data gather_data_sampling reg_file_data_sampling
    init_on_alloc init_on_free page_alloc.shuffle randomize_kstack_offset slab_nomerge audit selinux apparmor lsm security
    cgroup_no_v1 cgroup_disable systemd.unified_cgroup_hierarchy psi nokaslr elevator noibrs noibpb schedstats nomodeset video
    """.split())
MODULES = {"amdgpu", "radeon", "i915", "xe", "nouveau", "nvidia", "nvidia_drm", "nvidia-drm", "nvidia_modeset", "drm", "drm_kms_helper", "usbcore",
           "snd_hda_intel", "processor", "intel_idle", "cpuidle", "workqueue", "zswap", "nvme", "nvme_core", "pcie_aspm", "rcutree", "rcupdate", "kvm",
           "kvm_amd", "kvm_intel"}


def kernel_words(line):
    """The kernel's command line for a record: the words of `CMDLINE` and of the modules in `MODULES` as they are, of any other
    its name, and nothing of a word without a `=` that is not known."""
    out = []
    for word in line.split():
        name, eq, value = word.partition("=")
        if (name in CMDLINE or name.split(".")[0] in MODULES) and re.fullmatch(r"[\w.,:+/@-]*", value, re.A):
            out.append(word)
        else:
            out.append(f"{name}=<redacted>" if eq and re.fullmatch(r"[\w.-]+", name, re.A) else "<redacted>")
    return " ".join(out)


def kernel():
    running = os.uname().release
    installed = _run(["pacman", "-Q", "linux"])
    modules = subprocess.run(["pacman", "-Qo", f"/usr/lib/modules/{running}"], capture_output=True).returncode == 0
    # pacman "linux 7.2.8.arch1-2" vs uname "7.2.8-arch1-2": compare with dots and dashes unified
    norm = lambda s: re.sub(r"[.-]", "", s)  # noqa: E731
    inst_ver = installed.split()[-1] if installed and not installed.startswith("?") else "?"
    cmdline = kernel_words(_read("/proc/cmdline"))
    return {
        "running": running,
        "installed": installed,
        "match": norm(running) == norm(inst_ver),
        "modules_installed": modules,
        "cmdline": cmdline,
        "microcode": _run(["pacman", "-Q", "amd-ucode"]),
    }


# What draws, decodes or lays out a frame, named in the record one by one (T-020; from blik's manifest). blik's owner,
# 2026-10-11: "keep noting every package that could affect gpu, so not just kernel, mesa, radeon drivers and such".
STACK_PACKAGES = ("mesa", "vulkan-radeon", "vulkan-icd-loader", "libdrm", "sway", "xorg-xwayland")  # "not installed" when absent
MORE_PACKAGES = ("libglvnd", "llvm-libs", "spirv-tools", "wayland", "pixman", "grim", "vulkan-intel", "vulkan-nouveau", "nvidia-utils",
                 "libjpeg-turbo", "libpng", "libwebp", "libavif", "dav1d", "aom", "libheif", "libjxl", "giflib", "librsvg", "libtiff",
                 "gdk-pixbuf2", "imlib2", "glycin", "gtk3", "gtk4", "qt5-base", "qt6-base")  # named when installed
PREFIXES = ("linux-firmware", "wlroots")  # split packages, and a version in the name


def graphics_packages(listed):
    """{name: "name version"} of the packages above, out of `pacman -Q`'s text."""
    have = {ln.split(" ", 1)[0]: ln for ln in listed.splitlines() if " " in ln}
    return {**{p: have.get(p, "not installed") for p in STACK_PACKAGES},
            **{p: v for p, v in have.items() if p in MORE_PACKAGES or p.startswith(PREFIXES)}}


def graphics(listed=None):
    gpus = []
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
        dev = card / "device"
        gpus.append({
            "card": card.name,
            "pci": _read(dev / "uevent", "").split("PCI_SLOT_NAME=")[-1].split()[0] if "PCI_SLOT_NAME" in _read(dev / "uevent", "") else "?",
            "vram_total_mb": int(_read(dev / "mem_info_vram_total", "0")) // 1048576,
            "boot_vga": _read(dev / "boot_vga"),
            "vbios": _read(dev / "vbios_version"),  # amdgpu's; "?" where the driver has no such file
        })
    windows = []
    try:
        tree = clean.parsed(_run(["swaymsg", "-t", "get_tree", "-r"]))
        stack = [tree]
        while stack:
            node = stack.pop()
            if node.get("pid") and node.get("type") in ("con", "floating_con"):
                windows.append(node.get("app_id") or (node.get("window_properties") or {}).get("class") or "?")
            for k in ("nodes", "floating_nodes"):
                stack.extend(node.get(k, []))
    except (ValueError, TypeError):
        pass
    return {
        "packages": graphics_packages(packages() if listed is None else listed),
        "gpus": gpus,
        "outputs": _outputs(),
        "open_windows": {"count": len(windows), "by_app_id": dict(sorted(Counter(windows).items()))},
    }


def _outputs():
    try:
        outs = clean.parsed(_run(["swaymsg", "-t", "get_outputs", "-r"]))
    except ValueError:
        return "?"
    return [{
        "name": o.get("name"),
        "active": o.get("active"),
        "mode": f"{o['current_mode']['width']}x{o['current_mode']['height']}@{o['current_mode']['refresh'] / 1000:.3f}Hz"
        if o.get("current_mode") else None,
        "scale": o.get("scale"),
        "adaptive_sync": o.get("adaptive_sync_status"),
        "make_model": f"{o.get('make', '')} {o.get('model', '')}".strip(),
    } for o in outs]


SECTION_MAX = 1 << 16  # bytes read of a section: a compiler's note is a few hundred
NAMES_MAX = 1 << 20    # of the table of section names; a file that claims more is not read
COMPILERS_MAX = 20     # and 200 characters each: a program can write anything there, and the record is printed


def elf_sections(path, names):
    """{name: bytes} of these sections of a 64-bit little-endian ELF file; {} for any other file. Read here, since a
    measuring box need not have binutils."""
    out = {}
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if len(head) < 64 or head[:6] != b"\x7fELF\x02\x01":
                return {}
            table, = struct.unpack_from("<Q", head, 0x28)
            size, count, strings = struct.unpack_from("<3H", head, 0x3A)
            whole = os.fstat(f.fileno()).st_size  # a size in the file is a claim: nothing larger than the file is asked for
            if size != 64 or size * count > whole:
                return {}
            f.seek(table)
            raw = f.read(size * count)
            sections = [struct.unpack_from("<2I4Q", raw, i * size) for i in range(count)]
            if sections[strings][5] > min(whole, NAMES_MAX):
                return {}
            f.seek(sections[strings][4])
            text = f.read(sections[strings][5])
            left = {name: name.encode() + b"\0" for name in names}
            for s in sections:
                name = next((n for n, raw in left.items() if text.startswith(raw, s[0])), None)
                if name and s[1] != 8 and s[5] <= whole:  # 8: a section without bytes in the file
                    del left[name]  # the first of a name: 65,000 of one name are read once
                    f.seek(s[4])
                    out[name] = f.read(min(s[5], SECTION_MAX))
    except (OSError, struct.error, IndexError, ValueError):
        return {}
    return out


def compilers(path):
    """The compilers a binary names itself, sorted: the lines of its `.comment` section (GCC, clang, rustc, and the linker
    where it signs), or Go's version from its build info. [] when it names none (a script, a stripped section). A Rust
    program has a GCC line as well: the C start code it is linked with."""
    got = elf_sections(path, (".comment", ".go.buildinfo"))
    out = {t.decode(errors="replace").strip() for t in got.get(".comment", b"").split(b"\0") if t.strip()}
    go = got.get(".go.buildinfo", b"")
    if go.startswith(b"\xff Go buildinf:") and len(go) > 33 and go[15] & 2:  # since Go 1.18: a length byte, then the version
        out.add(go[33:33 + go[32]].decode(errors="replace"))
    return sorted({clean.line(t)[:200] for t in out} - {""})[:COMPILERS_MAX]


def build_record(binary, version_argv=None):
    """What names one build: the binary, its sha256, age, version, package and compilers."""
    p = Path(binary)
    return {"binary": str(binary), "binary_sha256": _sha256(binary),
            "binary_mtime": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(p.stat().st_mtime)) if p.exists() else "?",
            "version": _version(version_argv or [str(binary), "--version"]), "package": owning_package(binary),
            "compilers": compilers(binary)}


def repo_state(repo, tested=None, version_argv=None, exported=True):
    """The project under test: its git state, and the tested binary's version, hash and age. `exported=False` reads
    git only (the driver's own revision is never the tested build). The tree's own settings run nothing (`gitread`)."""
    # A fleet payload has no .git (T-097): `fleet` exports the payload's describe, and a step that builds another
    # commit exports that one (a build from an archive, 2026-10-17). Set, it wins; git's own answer is kept beside it.
    described = os.environ.get("BENCH_KIT_TESTED_DESCRIBE") if exported else None
    lines = gitread.changed(repo)
    git_describe = gitread.describe(repo, lines)
    out = {
        "describe": described or git_describe,
        "describe_source": "BENCH_KIT_TESTED_DESCRIBE" if described else "git",
        **({"git_describe": git_describe} if described else {}),
        "head": gitread.read(repo, "rev-parse", "HEAD"),
        "log": gitread.read(repo, "log", "-5", "--oneline", "--no-show-signature").splitlines(),
        "status_short": ["? (not known)"] if lines is None else lines,
    }
    if tested:
        out.update(build_record(tested, version_argv))
    return out


def owning_package(path):
    """The pacman package that owns `path`, as "name version", or "? (...)" when none does. On a fleet box there is no
    clone and often no git, so this is what names a packaged binary (2026-10-14: `tested.describe`
    read "? (FileNotFoundError)" and `--version` failed; `/usr/bin/gpe-coarse` is gpe-multilevel's)."""
    if not Path(path).exists():
        return "? (missing)"
    s = _run(["pacman", "-Qo", str(Path(path).resolve())])
    return s.split(" is owned by ", 1)[1] if " is owned by " in s else s


def _given_build(v):
    given = dict(v) if isinstance(v, dict) else {"binary": v}
    if "binary" not in given:
        raise ValueError(f"manifest: a build needs its `binary`: {given}")
    return {**build_record(given.pop("binary"), given.pop("version_argv", None)), **given}


def files_sha256(paths, repo):
    return {str(Path(p).relative_to(repo)) if Path(p).is_relative_to(repo) else str(p): _sha256(p) for p in paths}


def packages():
    return _run(["pacman", "-Q"])


def capture(phase, processes=True, rig=None):
    """The part that can change during a run (start / end); `processes=False` records no process names. With `rig`
    (a `Rig`), its load check (D-093: before its start and, once it is down, after) goes in as `rig_load`, its process
    names left out under `processes=False`."""
    out = {"phase": phase, **machine_state(processes), "cpu": cpu_state()}
    if rig is not None:
        out["rig_load"] = _rig_load(rig, processes)
        if _rig_isolation(rig)["checked"]:
            out["rig_isolation"] = _rig_isolation(rig)
        if getattr(rig, "vk_layers", None):
            out["rig_vulkan_layers"] = rig.vk_layers
    return out


def _rig_load(rig, processes):
    """A copy of `rig.load` (D-093, D-109) for a manifest; under `processes=False` its process names are left out."""
    load = json.loads(json.dumps(rig.load))
    if not processes and load:
        for chk in load.values():
            if isinstance(chk, dict):  # "headroom" is a list of memory readings, no process names (D-109)
                chk["top_foreign"] = "not recorded"
    return load


def _rig_isolation(rig):
    """What `rig.check_contender` read back, counted (C-20): how many contenders, on which CPUs, with which network and
    HOME. 0 checked says so: a project that starts its contenders itself and never calls the check proves nothing."""
    got = json.loads(json.dumps(getattr(rig, "isolation", None) or {"checked": 0}))
    return got if got["checked"] else {"checked": 0, "note": "no contender was read back (rig.check_contender)"}


def cpu_affinity():
    """Where the driver runs and where `rig.spawn_contender` pins a contender (bench_kit T-006): a
    project that starts its contenders itself records its own placement next to this (blik:D-116). `core_kinds`: a hybrid
    CPU's fast (P) and slow (E) cpus, so a reader knows which a run was allowed, never which it used (D-142)."""
    from .rig import bench_cpus, core_kinds, format_cpus
    mine, _ = bench_cpus()
    return {"driver": format_cpus(os.sched_getaffinity(0)),
            "spawn_contender": format_cpus(mine) if mine else "all (one L3 domain)",
            "core_kinds": {k: format_cpus(v) for k, v in core_kinds().items()} or "one kind"}


# What a probe does to what it measures (kit T-005): recorded with the probe's name.
PROBE_NOTES = {
    "sinktap": "keeps the PipeWire graph running: a paused player's output then delivers digital silence, which "
               "an analyzer client sees as sound (unda journal 0160)",
    "region": "grim screen copies load the compositor; held (RegionProbe.hold) from each launch until the window maps "
              "and while an idle number is taken (blik:D-117, spike S14)",
    "ptyprobe": "the program runs in a pty of a fixed size with TERM=xterm-256color whatever the caller's (D-111); "
                "terminal queries are answered by the probe",
    "procstat": "/proc samples of the process tree, every sample period",
    "threads": "/proc samples per thread over a window",
}


# What a probe fixes for what it runs, recorded as fields (D-111: the terminal a TUI was measured in). The ptyprobe's
# value is ptyprobe.TERM, written here so the manifest needs no pyte; a test holds the two equal.
PROBE_FACTS = {"ptyprobe": {"term": "xterm-256color"}}


def probes_record(names):
    """[{name, note, and the probe's facts}] for the probes a run used."""
    return [{"name": n, "note": PROBE_NOTES.get(n, ""), **PROBE_FACTS.get(n, {})} for n in names]


redact_pairs = clean.pairs  # its old name, in bench_kit.API


def redact_argv(argv, mapping):
    """argv with every occurrence of a mapped path (as given and resolved) replaced by `<label>` and HOME by
    `~`: the owner's paths never reach a record (bag: `--corpus /home/user/private` -> `<corpus:real>`)."""
    pp = clean.pairs(mapping)
    return [clean.text(str(a), pp) for a in argv]


def driver_state(driver):
    """The consumer's own bench script: its path, sha256 and its repository's state (D-016; a consumer whose
    `repo` is the program under test; a consumer had no record of the bench's own revision)."""
    d = Path(driver).resolve()
    top = gitread.read(d.parent, "rev-parse", "--show-toplevel")
    return {"path": str(d), "sha256": _sha256(d),
            "repo": repo_state(top, exported=False) if not top.startswith("?") else {"describe": top}}


def static(project, repo, tested=None, files=(), argv=(), contenders=None, extra=None, version_argv=None,
           probes=None, profile=None, kind="gui", redact=None, host=None, driver=None, builds=None):
    """The part of the manifest that does not change during a run. `probes`: the probe names the run
    used (each recorded with what it does to the measurement); `profile`: the rig profile, whose name
    and publishing rule are recorded (D-010, D-011); `redact` = {path: label}, applied with HOME -> `~` to
    every string of the record (D-016); `host`: None = /etc/hostname, a string = that label, False = not
    recorded; `driver`: the consumer's bench script, recorded with its repository's state; `builds` = {contender: binary,
    or {"binary": path, "version_argv": [...], any key of its own}}: that contender's build (D-157); `kind="cli"`
    leaves out the graphics stack (sway, Mesa, GPUs)."""
    from . import describe
    unknown = sorted(set(builds or {}) - set(contenders)) if contenders else []
    if unknown:
        raise ValueError(f"manifest: builds name {', '.join(unknown)}, which `contenders` does not")
    cpu_model = next((l.split(":", 1)[1].strip() for l in procfs.lines(_read("/proc/cpuinfo", "")) if l.startswith("model name")), "?")
    pk = packages()
    doc = {
        "manifest_version": 2,
        "project": project,
        "bench_kit": describe(),
        "host": (_read("/etc/hostname", os.uname().nodename) if host is None else host if host else "not recorded"),
        "cpu_model": cpu_model,
        "kernel": kernel(),
        "graphics": graphics(pk) if kind != "cli" else "not recorded (kind = cli)",
        "kind": kind,
        "tested": repo_state(repo, tested, version_argv),
        "files_sha256": files_sha256(files, repo),
        "command": [str(a) for a in argv],
        "driver": driver_state(driver) if driver else None,
        "contender_versions": contenders or {},
        **({"builds": {k: _given_build(v) for k, v in builds.items()}} if builds else {}),
        "cpu_affinity": cpu_affinity(),
        "probes": probes_record(probes or (profile.probes if profile else [])),
        "profile": profile.record() if profile else None,
        "packages_count": len(pk.splitlines()),
        "packages_sha256": hashlib.sha256(pk.encode()).hexdigest(),
    }
    doc.update(extra or {})
    return clean.doc(doc, clean.pairs(redact)), pk


def packages_header(host):
    """The first line of `<stem>.packages.txt`: whose `pacman -Q` the list is (D-119, exarch's handoff 2026-12-02: a
    CSV named after another machine made the list beside it read as that machine's). `host` is the manifest's own
    value, so a label stays the label and `host=False` ("not recorded") never names the box. The manifest's
    `packages_count` and `packages_sha256` cover the lines below it, the plain `pacman -Q` output."""
    who = "host not recorded" if host == "not recorded" else f"host: {host}"
    return (f"# pacman -Q of the measuring machine (the one that ran the bench), {who}; the manifest's packages_count"
            " and packages_sha256 cover the lines below")


def labelled(doc, pk, labels=None):
    """(record, package list) with the label map's labels in place of its names (D-163); the count and the checksum are those
    of the list as saved, and `name_labels` in the record says how far it went. `labels` as in `write`."""
    names, every = label_map.pick(labels)
    if not names:
        return doc, pk
    doc, pk = label_map.record(doc, names, every), label_map.packages(pk, names)
    return {**doc, "packages_count": len(pk.splitlines()), "packages_sha256": hashlib.sha256(pk.encode()).hexdigest(),
            "name_labels": "all" if every else "machine"}, pk


def write(csv_path, static_part, pk, start, end, packages=True, rig=None, processes=True, labels=None):
    """`<stem>.manifest.json` beside the CSV, and `<stem>.packages.txt` unless `packages=False` (the manifest
    keeps the count and the sha256 either way, D-016); the list's first line names the measuring machine as the
    manifest's `host` does (`packages_header`, D-119). With `rig` (a `Rig`, once it is down), its load check goes in
    as `rig_load`, as `capture` does (D-097), and what it read back from its contenders as `rig_isolation` (C-20), and
    the implicit Vulkan layers it turned off as `rig_vulkan_layers` (D-139);
    `processes=False` leaves the load check's process names out. `labels` (D-163): None puts the label map's labels into what
    the kit read from the machine (package list, process names, window names, a repository's last commits and changed files),
    "all" into the caller's own words too, False into nothing; without a map on this machine nothing changes."""
    csv_path = Path(csv_path)
    stem = csv_path.with_suffix("")
    doc = {**static_part, "start": start, "end": end}
    if rig is not None:
        doc["rig_load"], doc["rig_isolation"] = _rig_load(rig, processes), _rig_isolation(rig)
        doc["rig_vulkan_layers"] = getattr(rig, "vk_layers", None) or {"note": "this process made no environment with env_for"}
    doc, pk = labelled(clean.doc(doc), pk, labels)
    ownership.write_own(f"{stem}.manifest.json", json.dumps(doc, indent=1, sort_keys=False) + "\n")
    if packages:
        ownership.write_own(f"{stem}.packages.txt", packages_header(static_part["host"]) + "\n" + pk + "\n")
    return Path(f"{stem}.manifest.json")


def packages_of(manifest_path, names=None):
    """{package: version} of the `.packages.txt` beside a manifest, without its first line (D-119); None without the file.
    `names` (`labels.load`): labels in place of the names in it."""
    p = Path(str(manifest_path).removesuffix(".manifest.json") + ".packages.txt")
    if not p.is_file():
        return None
    return dict(ln.split(" ", 1) for ln in label_map.packages(p.read_text(), names).splitlines() if " " in ln and not ln.startswith("#"))


def diff(a_path, b_path):
    """What differs between the rigs of two runs, one line each: every field of the two manifests but what changes during a
    run, then every other changed package of the lists beside them. Both sides get the label map's labels first, so a record
    from before D-163 does not differ by a name."""
    from .compare import flat
    names, _ = label_map.pick(None)
    a, b = (flat(label_map.record(clean.lined(clean.record(Path(p).read_text())), names)) for p in (a_path, b_path))
    for side in (a, b):
        side.pop("name_labels", None)
    out = [f"{k}: {a.get(k, '-')} -> {b.get(k, '-')}" for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
    pa, pb = packages_of(a_path, names), packages_of(b_path, names)
    if pa and pa == pb:
        out = [ln for ln in out if not ln.startswith("packages_sha256: ")]  # one list, saved with and without labels
    if pa is None or pb is None:
        return out + ["other packages: not compared, " + " and ".join(str(p) for p, k in ((a_path, pa), (b_path, pb)) if k is None)
                      + " has no .packages.txt beside it"]
    named = {k.removeprefix("graphics.packages.") for k in (*a, *b) if k.startswith("graphics.packages.")}
    other = sorted(n for n in set(pa) | set(pb) if pa.get(n) != pb.get(n) and n not in named)
    return out + ([f"other packages changed: {len(other)}"] + [f"  {n}: {pa.get(n, '-')} -> {pb.get(n, '-')}" for n in other]
                  if other else [])


@clean.program
def main(argv=None):
    """`--diff A.manifest.json B.manifest.json`: what differs between two runs' rigs. Else print the rig as a run would
    record it (no run)."""
    if argv and argv[0] in ("-h", "--help"):
        clean.say(main.__doc__)
        return 0
    if argv and argv[0] == "--diff":
        if len(argv) != 3:
            clean.say("manifest: want --diff A.manifest.json B.manifest.json", file=sys.stderr)
            return 2
        try:
            clean.say(clean.lines(diff(argv[1], argv[2])) or "no difference")
        except (OSError, ValueError) as e:
            clean.tell(f"manifest: {e}", file=sys.stderr)
            return 2
        return 0
    s, pk = static("probe", Path.cwd(), argv=argv or sys.argv)
    clean.say(json.dumps(labelled({**s, "now": capture("now")}, pk)[0], indent=1))
    return 0


if __name__ == "__main__":
    main()
