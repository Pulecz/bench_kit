# SPDX-License-Identifier: GPL-3.0-or-later
"""A night queue: several benches in series from one file (D-023; DESIGN 12g; blik's night.sh of 2026-10-11).

    python -I tools/queue.py QUEUE.toml [--dry-run]

The file:
  [queue]
  name = "night"
  log = "~/tmp/bench-night"            # series.log, a <step>.log per step, pids, summary.json; relative to the
                                       # directory the queue starts from, unlike `dir` (D-030)
  alongside = ["amdgpu_top", "-J", "-s", "1000"]   # optional: one command run beside every step (D-072): started
                                       # before it in its own session, stdout to <log>/<step>.alongside, stopped by
                                       # its recorded pid after it (SIGTERM, SIGKILL after 5 s)
  soft_at = "14:00"                    # optional, the owner's window (D-037, D-156): a step starts only if its `minutes`
  stop_at = "15:00"                    # end by soft_at; the step running at stop_at is stopped (SIGTERM, SIGKILL 60 s
                                       # later) and no more start. The next such time after the queue's start, soft_at
                                       # the last one before stop_at; `always` steps are outside the window
  serves = ["webapp:B-9"]               # optional: the asks this night serves, each `<repo>:B-n` (D-086)
  quiet_services = ["model-server.socket", "model-server.service"]   # optional (D-187): system services that would disturb
                                       # the steps. Those that run are stopped before the first step and started again after
                                       # the last one, also when a step failed or the queue was stopped; when one cannot be
                                       # stopped no step starts. It needs a user who may do that without a password
  redact = { "/mnt/private" = "corpus:real" }   # optional: paths no stored file may name, with the label they read as.
                                       # HOME always reads `~`, and no stored log keeps a terminal escape (C-19): each
                                       # <step>.log is cleaned when its step ends
  [[step]]
  name = "blik-parity"
  dir = "../blik"                      # relative to the queue file
  argv = ["python", "-I", "bench/chunks.py", "--run", "parity", "--keep-going", "--max-wait-min", "30"]
  quiet = { cores = 1.5, load1 = 2, wait_min = 15 }   # optional: start only under 1.5 busy cores (5 s samples,
                                           # /proc/stat) and, with `load1`, under that 1-minute load (T-094: a
                                           # consumer's own preflight reads load1), polled every 30 s; after 15 min the
                                           # step is skipped
  outputs = ["bench/results/*.csv"]        # optional: files under `dir` changed during the step, in summary.json; a
                                           # pattern relative to `dir` and inside it, refused otherwise (T-156)
  minutes = 45                             # the step's estimate; every step but an `always` one needs it with soft_at
  always = true                            # optional: the step runs even after the queue was stopped (D-072), e.g.
                                           # the step that restarts a service a first step stopped

The owner, 2026-10-11: "Would it be too much work to run both benchmarks from ../bench_kit?" Steps run in series and
the next one runs after a failure. Each runs in its own session (`start_new_session`) with its process group id
written to `pids`; a SIGTERM or SIGINT to the queue stops that group only (a second one kills it), records the step,
and starts nothing more. The queue holds one timed mark (D-022) for its whole run; the steps' own marks and waits
skip it (it is their ancestor). While a step runs, the in-run monitor (`probes.disturb`, D-026) counts foreign busy
cores per L3 domain, and `probes.gpuload` (D-029) the foreign GPU load on the display's GPU (`gpu` in summary.json;
none where the machine has no render node); the step's `end` line and `summary.json` carry them, never deciding. A
step with `always = true` still runs after a stop, at once (no quiet wait), and a further signal stops it as any
other. Exit: 0 every step exited 0, 1 otherwise, 2 a bad queue file.
"""
import datetime
import json
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from . import box_requires, clean, manifest, marker, ownership, preflight, procfs, rig
from .probes import disturb, gpuload, thermal

POLL_S = 30
SAMPLE_S = 5.0
QUEUE_KEYS, QUIET_KEYS = {"name", "log"}, {"cores", "wait_min"}
STEP_KEYS = {"name", "dir", "argv", "quiet", "outputs", "always", "requires", "minutes"}  # requires: `fleet preflight` (T-083)
QUIET_OPTIONAL = {"load1"}  # T-094
QUEUE_OPTIONAL = {"alongside", "serves", "redact", "soft_at", "stop_at", "quiet_services"}
SERVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@_.:-]{0,200}\.(service|socket|timer)\Z")  # a whole unit name, and never an option
SERVICE_S = 120  # systemctl waits for a service to stop or start; a service's own limit is 90 s where it sets none
HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]\Z")
WINDOW_MAX_H = 18  # a limit further ahead than any night is one that has just passed: refused, never taken as tomorrow's
STOP_STEP_S = 60  # a step stopped at `stop_at` gets this long after SIGTERM before SIGKILL (D-037)
SERVES = re.compile(r"^[a-z0-9_]+:B-[1-9][0-9]*\Z")  # an asker's benchmark id (D-086; the kit has none of its own)
STOP_S = 5  # an alongside command gets this long after SIGTERM before SIGKILL


def _name(v, what):
    if not isinstance(v, str) or not v or not all(c.isalnum() or c in "-_." for c in v):
        raise ValueError(f"queue: {what} {v!r} must be letters, digits, - _ or .")
    return v


def load(path):
    """The queue file, checked strictly: {name, log, file, alongside, steps: [{name, dir, argv, quiet, outputs, always,
    requires}]}."""
    path = Path(path).resolve()
    doc = clean.parsed(path.read_text(), tomllib.loads)
    if set(doc) - {"queue", "step"}:
        raise ValueError(f"queue: unknown top-level keys {sorted(set(doc) - {'queue', 'step'})} (want [queue], [[step]])")
    q = doc.get("queue")
    if not isinstance(q, dict) or not QUEUE_KEYS <= set(q) or set(q) - QUEUE_KEYS - QUEUE_OPTIONAL:
        raise ValueError(f"queue: [queue] needs {sorted(QUEUE_KEYS)}, optional {sorted(QUEUE_OPTIONAL)}")
    alongside = q.get("alongside")
    if alongside is not None and (not isinstance(alongside, list) or not alongside
                                  or not all(isinstance(a, str) and a for a in alongside)):
        raise ValueError("queue: [queue] alongside must be a non-empty list of strings (one command beside every step)")
    serves = q.get("serves", [])
    if not isinstance(serves, list) or not all(isinstance(v, str) and SERVES.match(v) for v in serves):
        raise ValueError(f"queue: [queue] serves = {serves!r}: want a list of the asks' ids, each `<repo>:B-n` (D-086)")
    redact = q.get("redact", {})
    if not isinstance(redact, dict) or not all(isinstance(v, str) and v and k.startswith("/") for k, v in redact.items()):
        raise ValueError("queue: [queue] redact must map absolute paths to labels, { \"/mnt/private\" = \"corpus:real\" }")
    services = q.get("quiet_services", [])
    if not isinstance(services, list) or not all(isinstance(v, str) and SERVICE.match(v) for v in services):
        raise ValueError(f"queue: [queue] quiet_services = {services!r}: want a list of systemd units, each with its ending "
                         "(.service, .socket, .timer)")
    for k in ("soft_at", "stop_at"):
        if k in q and not (isinstance(q[k], str) and HHMM.match(q[k])):
            raise ValueError(f"queue: [queue] {k} = {q[k]!r}: want a time of day, \"HH:MM\"")
    steps, seen = [], set()
    if not isinstance(doc.get("step") or [], list) or not isinstance(q["log"], str):
        raise ValueError("queue: want [[step]] tables, and [queue] log as a path in quotes")
    for s in doc.get("step") or []:
        if not isinstance(s, dict) or not isinstance(s.get("dir", ""), str):
            raise ValueError(f"queue: a step is a table with its dir as a path in quotes, not {s!r}")
        if set(s) - STEP_KEYS or not {"name", "dir", "argv"} <= set(s):
            raise ValueError(f"queue: a step has keys {sorted(s)}; needs name, dir, argv, optional quiet, outputs, always, "
                             "requires, minutes")
        name = _name(s["name"], "step name")
        if name in seen:
            raise ValueError(f"queue: step {name!r} twice")
        seen.add(name)
        argv = s["argv"]
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise ValueError(f"queue: step {name!r}: argv must be a non-empty list of strings")
        quiet = s.get("quiet")
        if quiet is not None and (not isinstance(quiet, dict) or not QUIET_KEYS <= set(quiet)
                                  or set(quiet) - QUIET_KEYS - QUIET_OPTIONAL
                                  or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
                                             for v in quiet.values())):
            raise ValueError(f"queue: step {name!r}: quiet = {{ cores = N, wait_min = M }}, optional load1 = L, "
                             "numbers >= 0")
        outputs = s.get("outputs", [])
        if not isinstance(outputs, list) or not all(isinstance(g, str) for g in outputs):
            raise ValueError(f"queue: step {name!r}: outputs must be a list of globs")
        for g in outputs:  # 2026-12-06: Path.glob raised on an absolute one after a step of 3 h 09 min (T-156)
            if not g or g.startswith("~") or Path(g).is_absolute() or ".." in Path(g).parts:
                raise ValueError(f"queue: step {name!r}: outputs {g!r} must be a pattern relative to the step's dir and "
                                 "inside it")
        always = s.get("always", False)
        if not isinstance(always, bool):
            raise ValueError(f"queue: step {name!r}: always must be true or false")
        minutes = s.get("minutes")
        if minutes is not None and (not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or minutes <= 0):
            raise ValueError(f"queue: step {name!r}: minutes = {minutes!r}: want the step's estimate, a number over 0")
        if minutes is None and "soft_at" in q and not always:
            raise ValueError(f"queue: step {name!r} needs `minutes`: soft_at starts a step only if its estimate ends by then")
        requires = s.get("requires")
        if requires is not None:  # checked on the box at plan time by `fleet preflight`, never by the queue (T-083)
            box_requires.validate(requires, f"queue: step {name!r}")
        steps.append({"name": name, "dir": (path.parent / s["dir"]).resolve(), "argv": argv, "quiet": quiet, "outputs": outputs,
                      "always": always, "requires": requires, "minutes": minutes})
    if not steps:
        raise ValueError("queue: no [[step]]")
    return {"name": _name(q["name"], "queue name"), "log": Path(os.path.abspath(os.path.expanduser(q["log"]))), "file": str(path),
            "alongside": q.get("alongside", []), "serves": serves, "redact": redact, "steps": steps,
            "soft_at": q.get("soft_at"), "stop_at": q.get("stop_at"), "quiet_services": list(dict.fromkeys(services))}


def window(q, now=None):
    """(soft, stop): the queue's limits as clock times (time.time()), None for one it does not set, for a queue started at
    `now`. Each is the next such time of day; with both, soft_at is the last one before stop_at, so a queue started between
    them starts nothing more. ValueError when that is over WINDOW_MAX_H ahead: the time has passed, and the night would run
    through to the next one."""
    now = time.time() if now is None else now
    today = datetime.datetime.fromtimestamp(now).date()

    def at(hhmm, day):
        return datetime.datetime.combine(today + datetime.timedelta(days=day), datetime.time.fromisoformat(hhmm)).timestamp()

    last = q["stop_at"] or q["soft_at"]
    if not last:
        return None, None
    day = 0 if at(last, 0) > now else 1
    if at(last, day) - now > WINDOW_MAX_H * 3600:
        raise ValueError(f"queue: {'stop_at' if q['stop_at'] else 'soft_at'} {last} is {(at(last, day) - now) / 3600:.1f} h "
                         "ahead: today's has passed; set the window anew")
    stop = at(last, day) if q["stop_at"] else None
    if not q["soft_at"]:
        return None, stop
    soft = at(q["soft_at"], day)
    return (at(q["soft_at"], day - 1) if stop and soft > stop else soft), stop


def window_text(q, soft, stop):
    def when(ts):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    return "; ".join(([f"a step starts only if its minutes end by {when(soft)}"] if q["soft_at"] else [])
                     + ([f"stopped at {when(stop)}"] if q["stop_at"] else []))


def _too_late(q, s, soft, stop):
    """Why step `s` may not start now, by the window; None when it may."""
    now = time.time()
    if s["always"]:
        return None
    if stop and now >= stop:
        return f"not started: past stop_at {q['stop_at']}"
    if soft and now + s["minutes"] * 60 > soft:
        return (f"not started: about {s['minutes']:g} min from {time.strftime('%H:%M', time.localtime(now))} would end after "
                f"soft_at {q['soft_at']}")
    return None


def _ends_by(p, at):
    """Wait for `p` to end, until the clock time `at` (None: for ever). True when it ended. A sleep on its pidfd:
    `Popen.wait(timeout)` looks 20 times a second, beside a measurement."""
    if at is None:
        p.wait()
        return True
    fd = os.pidfd_open(p.pid)
    try:
        return bool(select.select([fd], [], [], max(0, at - time.time()))[0])
    finally:
        os.close(fd)


def shell_error(argv):
    """Why the script of a `sh -c` / `bash -c` step does not parse (the shell's own -n, nothing runs), or None (T-131:
    an apostrophe in a quoted text stopped two nights on both boxes at rc 2 after a clean dry run). The system's own shell is
    asked, never the file a step names, and no start file of bash is read: a dry run runs nothing of the queue's."""
    if Path(argv[0]).name not in ("sh", "bash") or len(argv) < 3 or not (argv[1].startswith("-") and argv[1].endswith("c")):
        return None
    shell = shutil.which(Path(argv[0]).name, path="/usr/bin:/bin")
    if not shell:
        return None
    r = subprocess.run([shell, "-n", "-c", argv[2]], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                       env={"PATH": "/usr/bin:/bin"})
    return None if r.returncode == 0 else (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0]


def problems(q):
    """What would stop a step from starting: a missing dir, a command not found (a step's, or the alongside one), a
    `sh -c` script that does not parse."""
    out = []
    if q["alongside"] and not shutil.which(q["alongside"][0]):
        out.append(f"alongside: {q['alongside'][0]!r} not found")
    if q["quiet_services"] and not shutil.which("systemctl"):
        out.append("quiet_services: 'systemctl' not found")
    for s in q["steps"]:
        if not s["dir"].is_dir():
            out.append(f"{s['name']}: no dir {s['dir']}")
        elif not (shutil.which(s["argv"][0]) or (s["dir"] / s["argv"][0]).is_file()):
            out.append(f"{s['name']}: {s['argv'][0]!r} not found")
        elif shell_error(s["argv"]):
            out.append(f"{s['name']}: its script does not parse: {shell_error(s['argv'])}")
    return out


def warnings(q):
    """What may fail a step after it started (T-069): an `outputs` glob whose directory is missing under the step's
    dir, that no earlier step's argv makes (a `mkdir` naming it) and that is not the queue's log dir or above it. A
    warning, never a refusal: a command may make its own output dir. 2026-10-15: a consumer's driver lost every timed
    step of a night to a missing bench/results."""
    out, made = [], []
    for s in q["steps"]:
        for g in s["outputs"]:
            parent = Path(g).parent
            if any(c in str(parent) for c in "*?[") or str(parent) == ".":
                continue
            full = (s["dir"] / parent).resolve()
            log = q["log"].resolve()
            if full in (log, *log.parents):  # the queue makes its log dir, parents too, before any step
                continue
            if not full.is_dir() and not any(str(parent) in m for m in made):
                out.append(f"{s['name']}: its outputs dir {parent} does not exist under {s['dir']}, and no earlier "
                           "step makes it: the command must create it, or the step fails at its first write")
        if (s["argv"] and Path(s["argv"][0]).name == "mkdir") or (s["argv"][:2] == ["sh", "-c"] and "mkdir" in s["argv"][2]):
            made.append(" ".join(s["argv"]))
    return out


def stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load1():
    """The 1-minute load average, the figure a consumer's own preflight reads (T-094: blik's "1-minute load above 2")."""
    return os.getloadavg()[0]


def _read(path, default="?"):
    try:
        return procfs.text(path).strip()
    except OSError:
        return default


def _systemctl(*args):
    """(exit code, its output, its last error line). It asks for no password: nobody is there to type one."""
    try:
        r = subprocess.run(["systemctl", "--no-ask-password", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           errors="replace", timeout=SERVICE_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)
    return r.returncode, r.stdout, (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1]


def active(services):
    """Those of `services` that run, or are on their way up or down. An answer that is not one word for each counts as all of them."""
    if not services:
        return []
    said = _systemctl("is-active", *services)[1].split()
    if len(said) != len(services):
        return list(services)
    return [s for s, word in zip(services, said) if word not in ("inactive", "failed", "unknown")]


def _hush(services, line):
    """Stop those of the queue's `quiet_services` that run, in one call, so that a socket does not bring its service back. -> (the
    stopped ones, why no step may start or None)."""
    run = active(services)
    if not run:
        return [], None
    _rc, _out, err = _systemctl("stop", *run)
    left = active(services)
    line(f"quiet services: stopped {', '.join(s for s in run if s not in left) or 'none'}"
         + (f"; still running: {', '.join(left)} ({err})" if left else ""))
    return run, f"{', '.join(left)} did not stop" if left else None


def _wake(stopped, line):
    """Start again what `_hush` stopped; asked twice, since the stop of a whole unit ends this queue's own systemctl too. -> those that
    did not come back."""
    err = ""
    for _ in range(2):
        gone = [s for s in stopped if s not in active(stopped)]
        if not gone:
            break
        err = _systemctl("start", *gone)[2]
    gone = [s for s in stopped if s not in active(stopped)]
    line(f"quiet services: running again: {', '.join(s for s in stopped if s not in gone) or 'none'}"
         + (f"; NOT RUNNING: {', '.join(gone)} ({err}): start it by hand" if gone else ""))
    return gone


def _alongside(q, s, logd):
    """Start the queue's alongside command for step `s` in its own session; its pid goes to `pids`. -> Popen or None."""
    if not q["alongside"]:
        return None
    with open(logd / f"{s['name']}.alongside", "ab", opener=ownership.closed) as out, \
            open(logd / f"{s['name']}.alongside.err", "ab", opener=ownership.closed) as err:
        a = subprocess.Popen(q["alongside"], stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
    with open(logd / "pids", "a", opener=ownership.closed) as fh:
        fh.write(f"{stamp()} {s['name']}:alongside {a.pid}\n")
    return a


def _stop(p):
    """Stop the group of a process this queue started (by its recorded pid): SIGTERM, SIGKILL after STOP_S. -> rc."""
    if p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            return p.wait(STOP_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    return p.wait()


def run(q):
    """Run the steps in series; returns the exit code. Writes series.log, <step>.log, pids and summary.json, for this user's eyes
    only: a step's log is cleaned when it ends and not before, and once more at the end of the series when it grew. They name a
    step's program, never its arguments."""
    logd = q["log"]
    if why := ownership.made(logd, 0o700):
        raise SystemExit(f"queue: the log directory {why}")

    pp = clean.pairs(q["redact"])

    def line(msg):
        with open(logd / "series.log", "a", opener=ownership.closed) as fh:
            fh.write(f"{stamp()} {clean.line(clean.text(msg, pp))}\n")

    cleaned = {}  # {a step's log: its size and time when it was cleaned}

    def tidy(path):
        now = path.stat()
        if cleaned.get(path) != (now.st_size, now.st_mtime_ns):
            clean.file(path, pp)
            now = path.stat()
            cleaned[path] = (now.st_size, now.st_mtime_ns)

    line(f"series start: queue {q['name']} ({q['file']}), {len(q['steps'])} steps"
         + (f", serves {', '.join(q['serves'])}" if q["serves"] else ""))
    soft, stop = window(q)
    if soft or stop:
        line(f"window: {window_text(q, soft, stop)}")
    line(f"governor {_read('/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor')}, kernel {os.uname().release}, "
         f"loadavg {_read('/proc/loadavg')}")
    if q["alongside"]:
        line(f"alongside every step: {marker.program(q['alongside'])}")
    try:
        gdev = gpuload.display_device()
    except RuntimeError as e:
        gdev = None
        line(f"no GPU monitor: {e}")
    state = {"p": None, "sig": None, "hits": 0}

    def on_signal(signum, _frame):
        state["sig"], state["hits"] = signum, state["hits"] + 1
        p = state["p"]
        if p is not None and p.poll() is None:
            try:  # the group of the step this queue started, recorded in `pids`; never anything else
                os.killpg(p.pid, signal.SIGKILL if state["hits"] > 1 else signal.SIGTERM)
            except ProcessLookupError:
                pass

    old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT)}
    summary = {"queue": q["name"], "file": q["file"], "serves": q["serves"], "started": stamp(), "steps": []}
    if soft or stop:
        summary["window"] = {"soft_at": q["soft_at"], "stop_at": q["stop_at"], "text": window_text(q, soft, stop)}
    stopped, kept, gone = [], None, []
    try:
        with marker.hold("timed", f"queue-{q['name']}", f"queue {q['name']} ({len(q['steps'])} steps)"):
            if q["quiet_services"]:
                stopped, kept = _hush(q["quiet_services"], line)
            for s in q["steps"]:
                rec = {"name": s["name"], "dir": str(s["dir"]), "program": marker.program(s["argv"], s["dir"]), "start": None, "end": None, "rc": None,
                       "waited_s": 0, "note": "", "outputs": [], "foreign": {}, "gpu": {}, "thermal": {}, "mem": {},
                       "always": s["always"], "minutes": s["minutes"]}
                summary["steps"].append(rec)
                if kept:  # an `always` step too: it clears away what the others did
                    rec["note"] = f"not started: {kept}"
                    line(f"skip {s['name']}: {rec['note']}")
                    continue
                if state["sig"] and not s["always"]:
                    rec["note"] = "not started: the queue was stopped"
                    continue
                late = _too_late(q, s, soft, stop)
                if s["quiet"] and not state["sig"] and not late:
                    bar, bar1, t0 = s["quiet"]["cores"], s["quiet"].get("load1"), time.monotonic()
                    while True:
                        busy = preflight.busy_cores(SAMPLE_S)
                        l1 = load1()
                        late = _too_late(q, s, soft, stop)  # the wait used up the time the step needed
                        if late or (busy < bar and (bar1 is None or l1 < bar1)) or (state["sig"] and s["always"]):
                            break
                        if state["sig"] or time.monotonic() - t0 >= s["quiet"]["wait_min"] * 60:
                            rec["note"] = (f"not started: {busy:.2f} busy cores" + (f", load1 {l1:.2f}" if bar1 is not None
                                                                                   else "")
                                           + f", not under {bar}" + (f" and {bar1}" if bar1 is not None else "")
                                           + f" in {s['quiet']['wait_min']} min")
                            break
                        time.sleep(POLL_S)
                    rec["waited_s"] = round(time.monotonic() - t0)
                rec["note"] = rec["note"] or late or ""
                if rec["note"]:
                    line(f"skip {s['name']}: {rec['note']}")
                    continue
                line(f"start {s['name']} (load1 {load1():.2f}, busy cores {preflight.busy_cores(1.0):.2f}, "
                     f"waited {rec['waited_s']} s)")
                rec["start"], t_start, hits = stamp(), time.time(), state["hits"]
                mon = disturb.Monitor(cpus=rig.bench_cpus()[0]).start()
                gm = gpuload.Monitor(device=gdev).start() if gdev else None
                th = thermal.Monitor().start()
                rec["mem"]["start"] = manifest.mem_mb()
                side = None
                try:
                    side = _alongside(q, s, logd)
                    a, ga = mon.mark(), (gm.mark() if gm else None)
                    with open(logd / f"{s['name']}.log", "ab", opener=ownership.closed) as out:
                        p = subprocess.Popen(s["argv"], cwd=s["dir"], stdin=subprocess.DEVNULL, stdout=out,
                                             stderr=subprocess.STDOUT, start_new_session=True)
                    state["p"] = p
                    with open(logd / "pids", "a", opener=ownership.closed) as fh:
                        fh.write(f"{stamp()} {s['name']} {p.pid}\n")
                    cut = not _ends_by(p, None if s["always"] else stop)
                    if cut:
                        line(f"stop {s['name']}: stop_at {q['stop_at']}")
                        os.killpg(p.pid, signal.SIGTERM)  # not reaped yet, so the number is still this step's group
                        if not _ends_by(p, time.time() + STOP_STEP_S):
                            os.killpg(p.pid, signal.SIGKILL)
                    rc = p.wait()
                    rec["foreign"] = mon.window(a, mon.mark())
                    if gm:
                        rec["gpu"] = gm.window(ga, gm.mark())
                finally:
                    if side:
                        rec["alongside"] = {"file": f"{s['name']}.alongside", "rc": _stop(side)}
                    for name in (f"{s['name']}.log", f"{s['name']}.alongside", f"{s['name']}.alongside.err"):
                        if (logd / name).is_file():
                            tidy(logd / name)
                    mon.stop()
                    if gm:
                        gm.stop()
                    rec["thermal"] = th.stop()
                    rec["mem"]["end"] = manifest.mem_mb()
                state["p"] = None
                rec.update(end=stamp(), rc=rc)
                if state["hits"] > hits:
                    rec["note"] = f"stopped by signal {state['sig']}"
                elif hits:
                    rec["note"] = "started after the stop (always)"
                elif cut:
                    rec["note"] = f"stopped at stop_at {q['stop_at']}"
                rec["outputs"] = sorted(str(f.relative_to(s["dir"])) for g in s["outputs"] for f in s["dir"].glob(g)
                                        if f.is_file() and f.stat().st_mtime >= t_start)
                line(f"end {s['name']} rc={rc}" + (f" ({rec['note']})" if rec["note"] else "")
                     + f"; {disturb.text(rec['foreign'])} ({mon.describe()})"
                     + (f"; {gpuload.text(rec['gpu'])} ({gm.describe()})" if gm and rec["gpu"] else "")
                     + f"; {thermal.text(rec['thermal'])}; {manifest.mem_text(rec['mem']['start'], rec['mem']['end'])}")
    finally:
        if stopped:
            gone = _wake(stopped, line)
        if q["quiet_services"]:
            summary["quiet_services"] = {"asked": q["quiet_services"], "stopped": stopped, "not_back": gone}
        for sig, h in old.items():
            signal.signal(sig, h)
        summary["ended"] = stamp()
        for path in list(cleaned):  # a program that a step left running wrote into its log since
            if path.is_file():
                tidy(path)
        ownership.write_new(logd / "summary.json", json.dumps(clean.doc(summary, pp), indent=1) + "\n", opener=ownership.closed)
        line("series end")
    rcs = [r["rc"] for r in summary["steps"]]
    return 0 if all(rc == 0 for rc in rcs) and not gone else 1


@clean.program
def main(argv=None):
    ap = clean.Parser(description="several benches in series from one file (D-023)")
    ap.add_argument("queue")
    ap.add_argument("--dry-run", action="store_true", help="check the file and print the steps; run nothing")
    a = ap.parse_args(argv)
    try:
        q = load(a.queue)
    except (ValueError, OSError, tomllib.TOMLDecodeError) as e:
        clean.tell(e, file=sys.stderr)
        return 2
    bad = problems(q)
    for s in q["steps"]:
        quiet = (f"  [quiet: under {s['quiet']['cores']} cores"
                 + (f" and load1 {s['quiet']['load1']}" if "load1" in (s["quiet"] or {}) else "")
                 + f", up to {s['quiet']['wait_min']} min]" if s["quiet"] else "")
        clean.tell(f"{s['name']}: (cd {shlex.quote(str(s['dir']))} && {shlex.join(s['argv'])}){quiet}" + ("  [always]" if s["always"] else ""))
    if q["alongside"]:
        clean.tell(f"alongside every step: {shlex.join(q['alongside'])}")
    if q["quiet_services"]:
        clean.tell(f"stopped while it runs, when they run: {', '.join(q['quiet_services'])}")
    if q["serves"]:
        clean.tell(f"serves: {', '.join(q['serves'])}")
    try:
        soft, stop = window(q)
        if soft or stop:
            clean.tell(f"window, if started now: {window_text(q, soft, stop)}")
    except ValueError as e:  # refuses a start; a dry run hours before the night only says it
        clean.tell(e, file=sys.stderr)
        if not a.dry_run:
            return 2
    for b in bad:
        clean.tell(f"problem: {b}", file=sys.stderr)
    for w in warnings(q):
        clean.tell(f"warning: {w}", file=sys.stderr)
    if bad:
        return 2
    if a.dry_run:
        clean.tell(f"log: {q['log']}")
        return 0
    return run(q)
