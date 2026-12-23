# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit - a benchmark rig for programs on Linux / sway - GUI, TUI and command line - shared by
the owner's projects (blik, unda, bag).

The kit holds what every benchmark of programs needs and no project's specifics:
- `rig` + `profiles`: a private runtime dir, D-Bus, optional PipeWire, a headless sway on the
  display's GPU, a fresh HOME per contender, no network, CPU placement read back, watched owner
  paths, and stopping processes ONLY by recorded pid or by proof (an environment token);
- `vkbd` (keys and a pointer into the headless sway) and `uinput` (keys on the owner's real display);
- `probes`: process-tree CPU and memory (`procstat`), per thread (`threads`), a pty screen
  (`ptyprobe`), a screen region (`region`), first audio (`sinktap`), one command to completion
  (`cmd`);
- `manifest`, `chunks`, `compare`, `parity`, `results`, `report`: the rig record, chunked runs,
  run-to-run comparison, the per-metric parity verdict (O-1) and one-sided tables over the long CSV
  format;
- `corpus` + `cmdbench`: the command-line half (public corpora, a round-robin driver);
- `marker`: a mark for every check that holds the machine, so another session sees it (D-022);
- `queue`: several benches in series from one file, a night's run (D-023);
- `crosscheck`: a run's logs, states and file times read against each other (C-1).
Each project keeps its contenders, media, metrics and pass bar (DESIGN D-001).

Consumers import it from the sibling checkout and pin the version they were written for:
    sys.path.insert(0, str(Path(os.environ.get("BENCH_KIT", REPO.parent / "bench_kit"))))
    import bench_kit; bench_kit.require("0.2")
In 0.x the minor is the breaking part (D-014): `require("0.1.4")` fails on 0.2.0, since 0.2 renamed
or changed a default; read CHANGELOG, then raise the pin. `API` lists what a consumer may import.
"""

import os
import subprocess
from pathlib import Path

__version__ = "0.4.8"  # equal to VERSION, checked by a test (0.2.13 shipped "0.2.12": found by a consumer)
HOME = Path(__file__).resolve().parent.parent


# What a consumer may import (D-014; a test checks every name). A rename or a removal here, or a changed
# default, bumps the minor in 0.x; an addition bumps the patch.
API = {
    "rig": ("Rig", "check_pinned", "bench_cpus", "ccds", "core_kinds", "parse_cpus", "format_cpus", "owner_canaries", "canaries_dead",
            "NO_NET", "TOKEN", "REAL_HOME"),
    "vklayers": ("off", "layers", "dirs", "KEEP"),
    "profiles": ("load", "Profile"),
    "preflight": ("run", "passed", "report", "Check", "busy_cores", "uptime_swap", "uptime_check"),
    "marker": ("put", "drop", "hold", "live", "is_live", "describe", "status", "mark_dir", "main", "busy_main", "KINDS",
               "FREE", "TIMED", "BUSY", "PLAN", "plan_main", "session_pid", "until_ts"),
    "manifest": ("static", "capture", "write", "redact_argv", "redact_pairs", "driver_state", "cpu_affinity", "probes_record",
                 "PROBE_NOTES", "owning_package", "packages_header", "compilers", "build_record", "diff"),
    "labels": ("load", "text", "packages", "record", "pick"),
    "results": ("load", "aggregate", "valid", "Writer", "from_wide", "write_long", "FIELDS"),
    "compare": ("report", "verdict", "main", "compare", "judge", "load_side", "is_time", "selftest", "within",
                "parse_tolerance", "tolerance_text", "parse_capture", "header_capture", "mwu_p", "u_counts", "p_text",
                "P_MIN_N"),
    "parity": ("verdict", "status", "table", "write", "main", "RULE"),
    "chunks": ("main", "run_chunks", "Run"),
    "report": ("table", "levers", "gate", "main", "rename_rows"),
    "corpus": ("pick", "build"),
    "pagecache": ("evict", "warm", "cached_pct", "put", "files", "METRIC", "NAMES", "COLD_MAX", "WARM_MIN"),
    "cmdbench": ("Contender", "run", "env_without"),
    "queue": ("load", "problems", "run", "main"),
    "crosscheck": ("check", "queue_dir", "state_file", "main"),
    "clean": ("escapes", "Escapes", "pairs", "paths", "text", "doc", "file"),
    "reach": ("check", "rows", "missing", "require", "Key"),   # needs numpy
    "known": ("main", "CHECKS", "loop_program"),
    "fleet": ("run", "start", "status", "fetch", "stop", "clean", "facts", "payload", "call", "remote", "box_main", "main",
              "wait", "preflight", "history", "set_performance", "restore", "governors", "power", "GOVERNOR_FAILED", "ON_BATTERY",
              "MODE_REFUSED"),   # through exarch (D-042)
    "sweep": ("points", "ident", "argv", "fill", "record", "contenders", "parse_space", "main"),
    "service": ("Service", "answers", "listens"),
    "vkbd": ("VirtualKeyboard", "VirtualPointer", "BUTTONS", "layout_size"),
    "probes.procstat": ("Tree", "cpu_pct", "used", "hidden"),
    "probes.threads": ("thread_ticks", "window", "mappings"),
    "probes.cmd": ("run", "Result"),
    "probes.counters": ("available", "wrap", "parse", "counts", "run", "EVENTS", "METRICS", "NAMES"),   # needs perf
    "probes.disturb": ("Monitor", "Reading", "METRICS", "NAMES", "domains", "cpu_busy", "tree", "split", "account", "foreign",
                       "summarize", "text", "BUSY_BAR", "busy_runs"),
    "probes.gpuload": ("Monitor", "Reading", "METRICS", "NAMES", "ENGINES", "client", "clients", "scan", "display_device",
                       "busy_percent", "step", "summarize", "reading", "text"),
    "probes.sinktap": ("Tap", "built", "BIN"),
    "probes.ptyprobe": ("PtyProbe",),       # needs pyte
    "probes.region": ("RegionProbe", "grab", "stats", "ncc", "false_positives"),   # needs numpy
    "probes.window": ("swaymsg", "tree", "windows", "find", "wait_window", "focused_pid", "focus",
                      "no_titlebar", "config_border"),
    "probes.gpumem": ("process_kib", "devices", "UNITS"),
    "probes.photon": ("PhotonProbe", "CLOCK_MONOTONIC"),   # D-095, D-096
    "probes.frames": ("FrameProbe", "place"),   # needs numpy; opt-in beside probes.region (D-132)
    "uinput": ("Keys", "NAMES"),            # needs evdev
}
if not (HOME / "bench_kit" / "fleet.py").is_file():
    del API["fleet"]  # a copy without the fleet layer (layers.toml, D-123)


def require(minimum):
    """Fail loudly when this checkout cannot serve the version a consumer was written for: older than
    it, or (in 0.x) another minor, which renamed or changed a default (D-014)."""
    have = tuple(int(x) for x in __version__.split("."))
    want = tuple(int(x) for x in str(minimum).split("."))
    if have[: len(want)] < want:
        raise SystemExit(f"bench_kit {__version__} at {HOME} is older than the {minimum} this bench needs")
    if want[0] == 0 and len(want) > 1 and have[1] != want[1]:
        raise SystemExit(f"bench_kit {__version__} at {HOME} is not the 0.{want[1]} this bench was written for: in 0.x a "
                         f"new minor renames or changes a default (CHANGELOG), then require(\"0.{have[1]}\")")


def describe():
    """`git describe --tags --dirty` of the kit checkout (recorded in every manifest), or the version. A copy with no
    `.git` (a fleet run unpacks `git archive`, D-042) takes the controller's describe from `BENCH_KIT_DESCRIBE`,
    marked "controller" (exarch's handoff 2026-10-13: the copy had lost the commit)."""
    try:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(HOME), "describe", "--tags", "--dirty", "--always"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            return f"{__version__} ({r.stdout.strip()})"
    except OSError:
        pass
    sent = os.environ.get("BENCH_KIT_DESCRIBE", "").strip()
    return f"{__version__} ({sent}, controller)" if sent else __version__
