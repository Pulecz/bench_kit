# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-read a run's bookkeeping (C-1, T-027): the same facts are written in several files, by different lines of code
at different moments, and this names every place where two of them disagree.

    python -I tools/crosscheck.py LOGDIR_OR_STATE.json ...

- A queue's log dir: `summary.json` against the last series in `series.log` (each step's start, end, rc, wait, skip
  note), against `pids` (one line per started step), and each listed output against its file's mtime (changed inside the
  step, not after it).
- A chunked run's `<run>.state.json`: each chunk against its last line in `<run>.verdict.md` (result, time, minutes)
  and its CSVs: the start and end in the CSV's `.manifest.json` lie inside the chunk, and so does the mtime.

What cannot be read here is listed as not checked, never counted as agreement: an output whose dir is on another box, a
CSV that was moved, an mtime later than the run where the manifest places the run (a copy or a git operation writes a
file again: 92 of blik's CSVs carry one second of 2026-11-11). With no manifest a late file is a mismatch. Times are judged
with SLACK_S: the writers stamp whole seconds at two moments. The program of a step starts after the step's monitors, later than
that on a busy box, so its pid's stamp has to lie inside the step. Exit: 0 no mismatch, 1 any, 2 nothing to check or a path
that is neither.
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

from . import clean

SLACK_S = 2.0
STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (.*)$")
START = re.compile(r"^start (\S+) \(load1 [\d.]+, busy cores -?[\d.]+, waited (\d+) s\)$")
END = re.compile(r"^end (\S+) rc=(-?\d+)")
SKIP = re.compile(r"^skip (\S+): (.*)$")
VERDICT = re.compile(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) ([^\s:]+): (.+)$")
IN_MIN = re.compile(r"^(\S+) in ([\d.]+) min ")


def _ts(s, fmt="%Y-%m-%d %H:%M:%S"):
    return dt.datetime.strptime(s, fmt).timestamp()


class Found:
    """What a check read: how many facts were compared, every disagreement, and what could not be read."""

    def __init__(self):
        self.compared, self.bad, self.unchecked = 0, [], []

    def same(self, where, what, a, b):
        self.compared += 1
        if a != b:
            self.bad.append(f"{where}: {what}: {a!r} against {b!r}")

    def near(self, where, what, a, b, slack=SLACK_S):
        """Two stamps of one moment."""
        self.compared += 1
        if a is None or b is None or abs(_ts(a) - _ts(b)) > slack:
            self.bad.append(f"{where}: {what}: {a} against {b}")

    def inside(self, where, what, a, lo, hi):
        """A stamp of a moment between two others; `hi` None: no later one was written."""
        self.compared += 1
        if a is None or not _ts(lo) - SLACK_S <= _ts(a) <= (_ts(hi) if hi else float("inf")) + SLACK_S:
            self.bad.append(f"{where}: {what}: {a} is not inside {lo} to {hi}")

    def add(self, other):
        self.compared += other.compared
        self.bad += other.bad
        self.unchecked += other.unchecked


def last_series(text):
    """The last series of a series.log: {started, ended, starts: {step: (stamp, waited)}, ends: {step: (stamp, rc)}, skips:
    {step: note}, twice: [step]}. A log dir used again holds several series; summary.json is the last one's."""
    out = None
    for line in text.splitlines():
        m = STAMP.match(line)
        if not m:
            continue
        at, msg = m.groups()
        if msg.startswith("series start"):
            out = {"started": at, "ended": None, "starts": {}, "ends": {}, "skips": {}, "twice": []}
        elif out is None:
            continue
        elif msg == "series end":
            out["ended"] = at
        else:
            for rx, key in ((START, "starts"), (END, "ends"), (SKIP, "skips")):
                g = rx.match(msg)
                if g:
                    if g[1] in out[key]:
                        out["twice"].append(g[1])
                    out[key][g[1]] = g[2] if key == "skips" else (at, int(g[2]))
    return out


def _manifest_inside(f, where, csv, lo, hi):
    """The run's own start and end in the CSV's manifest, inside lo..hi. -> True when both are there to read."""
    side = csv.with_name(csv.name[:-len(csv.suffix)] + ".manifest.json") if csv.suffix else csv
    if side == csv or not side.is_file():
        return False
    doc = clean.lined(json.loads(side.read_text()))
    at = [(doc.get(k) or {}).get("time") if isinstance(doc.get(k), dict) else None for k in ("start", "end")]
    if None in at:
        return False
    for k, t in zip(("start", "end"), at):
        f.compared += 1
        if not lo - SLACK_S <= dt.datetime.strptime(t, "%Y-%m-%dT%H:%M:%S%z").timestamp() <= hi + SLACK_S:
            f.bad.append(f"{where}: {side.name} has {k} {t}, outside the run that lists it")
    return True


def _mtime_inside(f, where, path, lo, hi, placed=False):
    m = path.stat().st_mtime
    day = dt.datetime.fromtimestamp(m).strftime("%Y-%m-%d %H:%M:%S")
    if m > hi + SLACK_S and placed:
        f.unchecked.append(f"{where}: {path.name} was written again {day}; its manifest places the run")
        return
    f.compared += 1
    if not lo - SLACK_S <= m <= hi + SLACK_S:
        f.bad.append(f"{where}: {path.name} was last written {day}, {'after' if m > hi else 'before'} the run that lists it")


def queue_dir(logd):
    """A queue's log dir -> Found."""
    logd, f = Path(logd), Found()
    where = logd.name
    summary = clean.lined(json.loads((logd / "summary.json").read_text()))
    log = last_series((logd / "series.log").read_text())
    if log is None:
        f.bad.append(f"{where}: series.log holds no series")
        return f
    f.near(where, "series start", summary["started"], log["started"])
    f.near(where, "series end", summary.get("ended"), log["ended"])
    f.same(where, "a step logged twice in one series", [], log["twice"])
    names = [s["name"] for s in summary["steps"]]
    f.same(where, "steps in series.log and not in summary.json", [],
           sorted((set(log["starts"]) | set(log["ends"]) | set(log["skips"])) - set(names)))
    # pids holds every series of this dir with no mark between them: the last series' are its last lines, one per step
    # started, in order (stamps cannot part two series inside one second)
    lines = [p for p in map(str.split, (logd / "pids").read_text().splitlines() if (logd / "pids").is_file() else [])
             if len(p) == 4 and not p[2].endswith(":alongside")]
    lines = lines[len(lines) - min(len(log["starts"]), len(lines)):]
    f.same(where, "the steps started, against the last lines of pids", list(log["starts"]), [p[2] for p in lines])
    pids = {p[2]: f"{p[0]} {p[1]}" for p in lines}
    for s in summary["steps"]:
        at, n = f"{where}/{s['name']}", s["name"]
        if s["start"] is None:
            f.same(at, "a step that never started has a start or end line", (False, False), (n in log["starts"], n in log["ends"]))
            if not s["note"].startswith("not started: the queue was stopped"):  # that one writes no line
                f.same(at, "why it was skipped", s["note"], log["skips"].get(n))
            f.same(at, "rc of a step that never started", None, s["rc"])
            continue
        f.near(at, "start", s["start"], log["starts"].get(n, (None, None))[0])
        f.same(at, "seconds waited", s["waited_s"], log["starts"].get(n, (None, None))[1])
        f.near(at, "end", s["end"], log["ends"].get(n, (None, None))[0])
        f.same(at, "rc", s["rc"], log["ends"].get(n, (None, None))[1])
        f.inside(at, "the pid's stamp", pids.get(n), s["start"], s["end"])
        d = Path(s["dir"]).expanduser()
        for o in s["outputs"]:
            if not (d / o).is_file():
                f.unchecked.append(f"{at}: {o} is not under {s['dir']} here")
            elif s["end"]:
                lo, hi = _ts(s["start"]), _ts(s["end"])
                _mtime_inside(f, at, d / o, lo, hi, _manifest_inside(f, at, d / o, lo, hi))
    return f


def _find(base, rel):
    """A CSV's path as the state holds it: absolute, or relative to the dir the run started in, which is above `base`."""
    if Path(rel).expanduser().is_absolute():
        return Path(rel).expanduser() if Path(rel).expanduser().is_file() else None
    return next((d / rel for d in (base, *base.parents) if (d / rel).is_file()), None)


def state_file(path):
    """A chunked run's `<run>.state.json` -> Found."""
    path, f = Path(path).resolve(), Found()
    run = path.name[:-len(".state.json")]
    chunks = clean.lined(json.loads(path.read_text()))["chunks"]
    said = {}
    vpath = path.with_name(f"{run}.verdict.md")
    for line in vpath.read_text().splitlines() if vpath.is_file() else []:
        m = VERDICT.match(line)
        if m:
            said[m[2]] = (m[1], m[3])  # a chunk run again: its last line is the state's
    f.same(run, "chunks in verdict.md and not in the state", [], sorted(set(said) - set(chunks)))
    for cid, s in chunks.items():
        at = f"{run}/{cid}"
        when, text = said.get(cid, (None, ""))
        f.near(at, "finished", f"{s['finished']}:00", when and f"{when}:00", slack=60)
        m = IN_MIN.match(text)
        if m:
            f.same(at, "result", s["result"], m[1])
            f.same(at, "minutes", float(s["minutes"]), float(m[2]))
        else:
            f.same(at, "result", s["result"], text.split(" - ")[0])
        hi = _ts(s["finished"], "%Y-%m-%d %H:%M") + 60  # the minute it finished in
        for c in s.get("csv", []):
            p = _find(path.parent, c)
            if p is None:
                f.unchecked.append(f"{at}: {c} is not here")
            else:
                lo = hi - 120 - s["minutes"] * 60
                _mtime_inside(f, at, p, lo, hi, _manifest_inside(f, at, p, lo, hi))
    return f


def check(path):
    """A queue's log dir or a `*.state.json` -> Found; ValueError when it is neither."""
    p = Path(path)
    if p.is_dir() and (p / "summary.json").is_file() and (p / "series.log").is_file():
        return queue_dir(p)
    if p.name.endswith(".state.json") and p.is_file():
        return state_file(p)
    raise ValueError(f"crosscheck: {path} is neither a queue's log dir (summary.json, series.log) nor a *.state.json")


@clean.verdict
def main(argv=None):
    ap = argparse.ArgumentParser(description="cross-read a run's logs, states and file times (C-1)")
    ap.add_argument("path", nargs="+", help="a queue's log dir, or a chunked run's .state.json")
    total = Found()
    for p in ap.parse_args(argv).path:
        try:
            f = check(p)
        except (ValueError, OSError, KeyError) as e:
            clean.say(f"crosscheck: {p}: {e.__class__.__name__}: {e}" if not isinstance(e, ValueError) else str(e), file=sys.stderr)
            return 2
        total.add(f)
        clean.say(f"{p}: {f.compared} facts compared, {len(f.bad)} mismatches, {len(f.unchecked)} not checked")
    for b in total.bad:
        clean.say(f"MISMATCH {b}")
    for u in total.unchecked:
        clean.say(f"not checked: {u}")
    clean.say(f"crosscheck: {total.compared} facts compared, {len(total.bad)} mismatches, {len(total.unchecked)} not checked")
    return 1 if total.bad else 0


if __name__ == "__main__":
    sys.exit(main())
