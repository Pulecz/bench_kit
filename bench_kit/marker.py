# SPDX-License-Identifier: GPL-3.0-or-later
"""A mark for every check that holds the machine, so another session can see it (D-022; DESIGN 12b, 12f).

    python -I tools/marker.py [--project P]            the live marks; exit 0 free, 3 a timed run is live, 4 busy only,
                                                       5 a bench plan is on
    python -I tools/marker.py plan --start "WHAT" [--until HH:MM] [--project P]   a plan mark, held between runs
    python -I tools/marker.py plan --end [--project P]
    python -I tools/busy.py [--project P] [--wait-min N] -- CMD ...   CMD under a busy mark

The owner, 2026-10-11: "bench_kit needs to know about this if two sessions are running any kind of checks at the
same time." That morning a release build of one session ended 33 s before a rig check of another, and neither
knew the other was live. A mark is one JSON file in `/run/user/<uid>/bench_kit/` (`BENCH_KIT_MARK_DIR` overrides,
for tests): its kind, project, what, the holding pid with that pid's start time and the boot id, when it started,
and an optional ETA and cpu list.
- `timed`: a measurement that must not be disturbed: `Rig.up` to `Rig.down`, a `chunks` run, a `cmdbench` run, a
  queue. `busy`: a check that disturbs others: a build, a test suite, through `tools/busy.py`. `plan`: a session's
  benchmark plan, held across its runs and the gaps between them (D-034; blik, 2026-10-12, the owner: "flag bench:
  on/off is more reliable"), from `plan --start` to `plan --end`, held by the session's `claude` process (else the
  calling shell) and never past `--until` (4 h when not given). A queue needs none: its timed mark spans the night.
- A mark is stale when its pid is gone, or the pid's start time or the boot id differ (a reused pid, a reboot), or
  its `until` has passed; `live()` removes stale files and says so.
- A mark held by the caller or one of its ancestors is never waited on (a queue's steps run inside the queue's
  mark), and neither is one of the caller's own project when it names one (a chunk run and its own rig).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import clean, ownership, procfs

KINDS = ("timed", "busy", "plan")
FREE, TIMED, BUSY, PLAN = 0, 3, 4, 5
PLAN_HOURS = 4
INTERPRETER = re.compile(r"python[0-9.]*|sh|bash|dash|zsh|node|perl|ruby")
KEYS = {"kind", "project", "what", "pid", "start_time", "boot_id"}  # what makes a JSON file a mark


def mark_dir():
    """The marks' directory (0700), made on first use; a box without a user runtime dir fails loudly, and so does a directory
    that others can write to: a mark stops other sessions, and a stale one is deleted."""
    if os.environ.get("BENCH_KIT_MARK_DIR"):
        d = Path(os.environ["BENCH_KIT_MARK_DIR"])
    else:
        run = Path(f"/run/user/{os.getuid()}")
        if not run.is_dir():
            raise SystemExit(f"marker: {run} does not exist (no user runtime dir); set BENCH_KIT_MARK_DIR")
        d = run / "bench_kit"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not ownership.mine(d):
        raise SystemExit(f"marker: {d} must be a directory of yours that nobody else can write to")
    return d


def _stat(pid):
    try:
        s = procfs.text(f"/proc/{pid}/stat")
    except OSError:
        return None
    return s[s.rindex(")") + 2:].split()


def start_time(pid):
    """Field 22 of /proc/<pid>/stat (clock ticks after boot), or None when the pid is gone."""
    f = _stat(pid)
    return int(f[19]) if f else None


def boot_id():
    return procfs.text("/proc/sys/kernel/random/boot_id").strip()


def ancestors(pid=None):
    """`pid` (default: this process) and every ancestor up to init."""
    out, pid = set(), pid or os.getpid()
    while pid and pid > 1 and pid not in out:
        out.add(pid)
        f = _stat(pid)
        pid = int(f[1]) if f else 0
    return out


def session_pid(pid=None):
    """The process a plan mark is held by: the nearest ancestor that is a Claude Code session (`claude`), else the
    parent of `pid` (the shell that ran the command)."""
    pid = pid or os.getpid()
    for p in sorted(ancestors(pid) - {pid}, key=lambda q: -(start_time(q) or 0)):
        try:
            if procfs.text(f"/proc/{p}/comm").strip() == "claude":
                return p
        except OSError:
            continue
    f = _stat(pid)
    return int(f[1]) if f else os.getppid()


def until_ts(hhmm, now=None):
    """The next HH:MM from `now` (today, else tomorrow) as a timestamp."""
    h, m = (int(x) for x in hhmm.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"marker: --until {hhmm!r} is not HH:MM")
    now = now or time.time()
    t = time.mktime(time.localtime(now)[:3] + (h, m, 0, 0, 0, -1))
    return t if t > now else t + 86400


def put(kind, project, what, pid=None, name=None, eta=None, cpus=None, until=None):
    """Write a mark held by `pid` (default: this process); returns its path. `name` defaults to
    `<kind>-<project>-<pid>`; a rig uses `rig-<project>` so its `down` finds it from another process. `until` (a
    timestamp) makes the mark stale after it."""
    if kind not in KINDS:
        raise ValueError(f"marker: kind {kind!r} is not one of {KINDS}")
    pid = pid or os.getpid()
    st = start_time(pid)
    if st is None:
        raise ValueError(f"marker: pid {pid} is not running")
    name = name or f"{kind}-{project}-{pid}"
    if not all(c.isalnum() or c in "-_." for c in name):
        raise ValueError(f"marker: name {name!r} must be letters, digits, - _ or .")
    doc = {"kind": kind, "project": str(project), "what": str(what)[:160], "pid": pid, "start_time": st,
           "boot_id": boot_id(), "holder": os.getpid(), "started": time.strftime("%Y-%m-%d %H:%M:%S"),
           "eta": eta, "cpus": cpus, "until": until}
    path = mark_dir() / f"{name}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n")
    tmp.replace(path)
    return path


def drop(path):
    Path(path).unlink(missing_ok=True)


@contextmanager
def hold(kind, project, what, **kw):
    """A mark for the duration of a `with` block, dropped however the block ends."""
    path = put(kind, project, what, **kw)
    try:
        yield path
    finally:
        drop(path)


def is_live(doc):
    try:
        if doc.get("until") is not None and time.time() > float(doc["until"]):
            return False
        return doc["boot_id"] == boot_id() and start_time(int(doc["pid"])) == doc["start_time"]
    except (KeyError, TypeError, ValueError):
        return False


def live(project=None, stale=None):
    """The live marks of others (each doc with its `file` name): not held by this process or its ancestors, not of
    `project` when given.
    A stale mark is removed, its name goes to the `stale` list when one is passed. A file that is no mark stays, unread."""
    mine = ancestors()
    out = []
    for p in sorted(mark_dir().glob("*.json")):
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError):
            doc = None
        if not isinstance(doc, dict) or not KEYS <= set(doc):
            continue
        if not is_live(doc):
            p.unlink(missing_ok=True)
            if stale is not None:
                stale.append(p.name)
            continue
        if doc["pid"] in mine or (project and doc.get("project") == project):
            continue
        out.append({**doc, "file": p.name})
    return out


def describe(doc):
    eta = f", ETA {doc['eta']}" if doc.get("eta") else ""
    cpus = f", cpus {doc['cpus']}" if doc.get("cpus") else ""
    until = f", until {time.strftime('%H:%M', time.localtime(doc['until']))}" if doc.get("until") else ""
    return f"{doc['kind']} {doc['project']} since {doc['started']} (pid {doc['pid']}{eta}{cpus}{until}): {doc['what']}"


def status(marks):
    kinds = {m["kind"] for m in marks}
    return TIMED if "timed" in kinds else PLAN if "plan" in kinds else BUSY if marks else FREE


def plan_main(argv):
    """`marker.py plan --start WHAT [--until HH:MM]` / `plan --end`: a session's bench plan (D-034)."""
    ap = argparse.ArgumentParser(prog="marker.py plan", description="a bench plan held between its runs (D-034)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--start", metavar="WHAT", help="what the plan runs, for the other sessions")
    g.add_argument("--end", action="store_true", help="drop this session's plan mark")
    ap.add_argument("--until", metavar="HH:MM", help=f"stale after this time (default: {PLAN_HOURS} h from now)")
    ap.add_argument("--project", default=Path.cwd().name)
    a = ap.parse_args(argv)
    holder = session_pid()
    path = mark_dir() / f"plan-{a.project}-{holder}.json"
    if a.end:
        if not path.exists():
            clean.say(f"no plan mark of {a.project} held by pid {holder}")
            return 1
        drop(path)
        clean.say(f"plan ended: {a.project}")
        return 0
    until = until_ts(a.until) if a.until else time.time() + PLAN_HOURS * 3600
    put("plan", a.project, a.start, pid=holder, name=path.stem, until=until)
    clean.say(f"plan on: {a.project}, held by pid {holder} until {time.strftime('%H:%M', time.localtime(until))}: {a.start}")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["plan"]:
        return plan_main(argv[1:])
    ap = argparse.ArgumentParser(description="the live bench_kit marks: what holds the machine now (D-022)")
    ap.add_argument("--project", help="leave this project's own marks out")
    a = ap.parse_args(argv)
    gone = []
    marks = live(a.project, gone)
    for name in gone:
        clean.say(f"removed a stale mark: {name}")
    for m in marks:
        clean.say(describe(m))
    rc = status(marks)
    clean.say({FREE: "free: no other check holds the machine", TIMED: "a timed run is live: start nothing heavy; wait or ask the owner",
           PLAN: "a bench plan is on: start nothing heavy; wait for its end or ask the owner",
           BUSY: "busy checks only: a timed run waits for them"}[rc])
    return rc


def program(cmd):
    """What a mark says about a command: its program's name, and the script's for an interpreter. Never an argument: a mark is
    read by every session and goes into other projects' records, and an argument can be a password."""
    name = Path(cmd[0]).name
    script = next((a for a in cmd[1:] if not a.startswith("-")), "") if INTERPRETER.fullmatch(name) else ""
    return f"{name} {Path(script).name}" if script and Path(script).is_file() else name


def busy_main(argv=None):
    """`tools/busy.py`: CMD under a busy mark. Refuses (exit 3, or 5 for a plan) while another session's timed or
    plan mark is live, or waits up to `--wait-min` for it to end; then returns CMD's exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        clean.say("usage: python -I tools/busy.py [--project P] [--wait-min N] -- CMD ...", file=sys.stderr)
        return 2
    i = argv.index("--")
    ap = argparse.ArgumentParser(description="a command under a busy mark (D-022)")
    ap.add_argument("--project", default=Path.cwd().name)
    ap.add_argument("--wait-min", type=float, default=0.0)
    a, cmd = ap.parse_args(argv[:i]), argv[i + 1:]
    end = time.monotonic() + a.wait_min * 60
    while True:
        held = [m for m in live() if m["kind"] in ("timed", "plan")]
        if not held:
            break
        if time.monotonic() >= end:
            for m in held:
                clean.say(f"busy: refused, a {'timed run' if m['kind'] == 'timed' else 'bench plan'} is live: {describe(m)}",
                      file=sys.stderr)
            if all(m.get("file") == f"rig-{a.project}.json" for m in held):
                # unda's handoff 2026-11-18: its own rig's mark is held by the rig's dbus-daemon, a session of its own,
                # so it is no ancestor of the caller. A check inside that rig is covered by the rig's timed mark.
                clean.say(f"busy: that is {a.project}'s own rig: a check inside it runs under the rig's timed mark, without "
                      "busy.py; a build or a test outside the rig waits for its down",
                      file=sys.stderr)
            else:
                clean.say("busy: wait (--wait-min N) or ask the owner", file=sys.stderr)
            return status(held)
        time.sleep(min(15.0, max(0.1, end - time.monotonic())))
    with hold("busy", a.project, program(cmd)):
        try:
            return subprocess.run(cmd).returncode
        except KeyboardInterrupt:
            return 130
