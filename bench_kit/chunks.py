# SPDX-License-Identifier: GPL-3.0-or-later
"""Named runs in chunks of about 30 minutes (from blik's bench, its journal 0097), each chunk its own
CSV + manifest, a state file so a crashed chunk reruns alone, compare steps with a verdict file.

usage (from the project's repo root):
  python -I ../bench_kit/tools/chunks.py --matrix bench/matrix.toml --results bench/results --status RUN
  python -I ../bench_kit/tools/chunks.py --matrix bench/matrix.toml --results bench/results --run RUN
         [--only ID,ID] [--redo] [--keep-going] [--max-wait-min 30]

The matrix (TOML), per run:
  [RUN]
  note = "..."
  command = ["python", "-I", "bench/bench.py"]       # each chunk appends its args + --tag RUN-ID
  checks = { display = "DP-1", mode = "3440x1440@175Hz", contenders = ["feh"] }   # preflight.run kwargs:
      # display, mode, contenders (by comm name; a process carrying BENCH_KIT_RT is the bench's own),
      # disk + disk_gb (5), load_limit (load1, 1.5), hog_limit (one process's share of ONE core, 0.25;
      # raise it when the owner works beside a bench that uses every core); false = no preflight
  [[RUN.chunk]]
  id = "A"; args = [...]; estimate_min = 12; pause_before_min = 0   # an optional `checks` overrides
  [[RUN.chunk]]
  id = "AvB"; compare = { a = ["A"], b = ["B"], controls = ["swayimg", "qview"] }
                          # optional: skip = [...] (shown, never flagged), deterministic = [...] (equality
                          # from n = 1), tolerance = { final_energy = "1e-10", ratio_pct = "0.5%" } (within a
                          # bar from n = 1, D-019), informal = true (n < 5 sides: medians + min-max, never PASS / FAIL),
                          # capture = { probe_capture_ms = ["open_t_image"] } (not judged where the capture moved, D-025)
                          # fit = { "open_ncc_fit 0.95" = ["open_t_image"] } (not judged where the picture was wrong, D-133)
  on_fail = "mark"     # a FAILED or NOT COMPARABLE compare marks every later chunk's record (owner: continue, mark)
A top-level `project = "blik"` names the project for the run's mark (default: the repo dir's name). A run holds a
`timed` mark (D-022, `bench_kit.marker`) while it runs, and before every measured chunk other projects' live marks
are waited out like load and hogs (a check key `marks = false` turns that off). While a chunk runs, the in-run monitor
(`probes.disturb`, D-026) counts foreign busy cores per L3 domain (own: the kit's contender CCD); the chunk's state
and verdict line carry the mean and peak: recorded and shown, never deciding.

Before every measured chunk the preflight runs; load and CPU hogs are waited out (up to
--max-wait-min, default 5), the rest fails at once with its fix printed. A chunk the preflight
skipped runs again on a plain `--run` (it is not done); `--redo` reruns done chunks too. --keep-going (the overnight run, the
owner asleep): a chunk whose checks still fail or whose command fails is recorded and the next one
runs. The verdict file `RESULTS/RUN.verdict.md` gets one line per chunk and every compare's text.
"""
import json
import shlex
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from . import clean, compare, marker, ownership, preflight, rig
from .probes import disturb

WAITABLE = {"load", "hogs", "marks"}
POLL_S = 30


def log(msg):
    clean.tell(f"chunks [{time.strftime('%H:%M:%S')}]: {msg}", flush=True)


class Run:
    def __init__(self, matrix, results, name):
        spec = clean.parsed(Path(matrix).read_text(), tomllib.loads)
        if name not in spec:
            raise SystemExit(f"chunks: no run {name!r} in {matrix} (have {', '.join(spec)})")
        own = spec[name]
        if not isinstance(own, dict) or not isinstance(own.get("chunk"), list) or not all(isinstance(c, dict) and isinstance(c.get("id"), str) for c in own["chunk"]):
            raise SystemExit(f"chunks: {matrix}: [{name}] needs [[{name}.chunk]] tables, each with an id")
        self.name, self.spec, self.results = name, own, Path(results)
        self.project = spec.get("project") if isinstance(spec.get("project"), str) else None
        self.state_path = self.results / f"{name}.state.json"
        self.verdict_path = self.results / f"{name}.verdict.md"
        self.state = clean.record(self.state_path.read_text()) if self.state_path.exists() else {"chunks": {}, "marks": []}

    def save(self):
        self.results.mkdir(parents=True, exist_ok=True)
        ownership.write_own(self.state_path, json.dumps(clean.doc(self.state), indent=1, sort_keys=True) + "\n")

    def verdict(self, line, body=None):
        self.results.mkdir(parents=True, exist_ok=True)
        new = not self.verdict_path.exists()
        with open(self.verdict_path, "a", opener=ownership.own) as fh:
            if new:
                fh.write(f"# {self.name} - verdicts\n\n{clean.text(self.spec.get('note', ''))}\n\n")
            fh.write(f"- {time.strftime('%Y-%m-%d %H:%M')} {clean.line(clean.text(line))}\n")
            if body:
                fh.write("\n```\n" + clean.text(body).rstrip() + "\n```\n\n")

    def csvs(self, chunk_id):
        return sorted(str(p) for p in self.results.glob(f"*-{self.name}-{chunk_id}.csv"))

    def status(self):
        clean.tell(f"{self.name}: {self.spec.get('note', '')}")
        left = 0
        for c in self.spec["chunk"]:
            s = self.state["chunks"].get(c["id"])
            est = c.get("estimate_min", 0) + c.get("pause_before_min", 0)
            if s:
                clean.tell(f"  {c['id']:16} {s['result']:8} {s['finished']}, {s.get('minutes', 0)} min" + (f"  {s['note']}" if s.get("note") else ""))
            else:
                left += est
                clean.tell(f"  {c['id']:16} left     ~{est} min")
        for m in self.state.get("marks", []):
            clean.tell(f"  MARK: {m}")
        clean.tell(f"  about {left} min left")


def checks_ok(kwargs, max_wait_min):
    """Run the preflight; wait out load and hogs. Returns (ok, failed rows text)."""
    end = time.monotonic() + max_wait_min * 60
    while True:
        rows = preflight.run(**kwargs)
        bad = [r for r in rows if not r.ok and r.level == "fail"]
        if not bad:
            return True, ""
        if all(r.name in WAITABLE for r in bad) and time.monotonic() < end:
            log("waiting: " + "; ".join(r.msg for r in bad))
            time.sleep(POLL_S)
            continue
        return False, "; ".join(f"{r.msg} -> {r.fix}" for r in bad)


def run_chunks(run, only=None, redo=False, keep_going=False, max_wait_min=5, cwd=None):
    def pending(cid):
        s = run.state["chunks"].get(cid)
        return s is None or (s["result"] == "skipped" and str(s.get("note", "")).startswith("preflight"))

    todo = [c for c in run.spec["chunk"] if (only is None or c["id"] in only) and (redo or pending(c["id"]))]
    if not todo:
        log("nothing left to run")
        return 0
    project = run.project or Path(cwd or ".").resolve().name
    with marker.hold("timed", project, f"chunks {run.name} ({len(todo)} chunks)"):
        return _run_todo(run, todo, keep_going, max_wait_min, cwd, project)


def _run_todo(run, todo, keep_going, max_wait_min, cwd, project):
    rc_all = 0
    for c in todo:
        cid = c["id"]
        t0 = time.monotonic()
        if "compare" in c:
            spec = c["compare"]
            a = [p for i in spec["a"] for p in run.csvs(i)]
            b = [p for i in spec["b"] for p in run.csvs(i)]
            if not a or not b:
                result, note, body = "skipped", f"no CSV for {'A' if not a else 'B'}", None
            else:
                r = compare.report(a, b, spec.get("controls", ()), spec.get("skip", ()), spec.get("deterministic", ()),
                                   spec.get("informal", False), spec.get("tolerance"), spec.get("capture"),
                                   fit=spec.get("fit"))
                result, body = r["status"], r["text"]
                note = f"{r['flagged']} flagged, {r['comparable']} rows comparable ({', '.join(spec['a'])} vs {', '.join(spec['b'])})"
                # NOT COMPARABLE is no PASS (D-009): it marks like a FAIL
                if result != "PASS" and c.get("on_fail") == "mark":
                    run.state["marks"].append(f"{cid} {result} ({note}): numbers after it are not trusted until the noise is found")
            run.state["chunks"][cid] = {"result": result, "finished": time.strftime("%Y-%m-%d %H:%M"), "minutes": 0, "note": note}
            run.save()
            run.verdict(f"{cid}: {result} - {note}", body)
            log(f"compare {cid}: {result} - {note}")
            continue
        if c.get("pause_before_min"):
            log(f"{cid}: pausing {c['pause_before_min']} min first")
            time.sleep(c["pause_before_min"] * 60)
        checks = c.get("checks", run.spec.get("checks", {}))
        if checks is not False:  # other sessions' marks are waited out like load (D-022); `marks = false` turns it off
            checks = dict(checks)
            checks["marks"] = project if checks.pop("marks", True) else None
        ok, why = (True, "") if checks is False else checks_ok(checks, max_wait_min)
        if not ok:
            log(f"{cid}: NOT READY: {why}")
            if not keep_going:
                return 3
            run.state["chunks"][cid] = {"result": "skipped", "finished": time.strftime("%Y-%m-%d %H:%M"), "minutes": 0, "note": f"preflight: {why}"}
            run.save()
            run.verdict(f"{cid}: skipped - preflight: {why}")
            rc_all = 3
            continue
        tag = f"{run.name}-{cid}"
        argv = list(run.spec["command"]) + list(c.get("args", [])) + ["--tag", tag]
        log(f"chunk {cid} (~{c.get('estimate_min', '?')} min): {shlex.join(argv)}")
        with disturb.Monitor(cpus=rig.bench_cpus()[0]) as mon:
            a = mon.mark()
            rc = subprocess.run(argv, cwd=cwd).returncode
            foreign = mon.window(a, mon.mark())
        minutes = round((time.monotonic() - t0) / 60, 1)
        # A relative --results (blik passes "bench/results") yields relative CSV paths: resolve both sides.
        base = Path(cwd or ".").resolve()
        csvs = [str(Path(p).resolve().relative_to(base)) if Path(p).resolve().is_relative_to(base) else str(Path(p).resolve())
                for p in run.csvs(cid)]
        result = "done" if rc == 0 else "FAILED"
        note = "; ".join(run.state.get("marks", [])) if run.state.get("marks") else ""
        if rc != 0:
            note = f"exit {rc}" + (f"; {note}" if note else "")
        note = "; ".join(x for x in (note, f"{disturb.text(foreign)} ({mon.describe()})") if x)
        run.state["chunks"][cid] = {"result": result, "finished": time.strftime("%Y-%m-%d %H:%M"), "minutes": minutes, "csv": csvs, "note": note,
                                "foreign": foreign}
        run.save()
        run.verdict(f"{cid}: {result} in {minutes} min ({', '.join(Path(p).name for p in csvs) or 'no CSV'})" + (f" - {note}" if note else ""))
        log(f"chunk {cid} {result} in {minutes} min; {disturb.text(foreign)} (monitor {mon.cost_ms()} ms a tick)")
        if rc != 0:
            rc_all = rc
            if not keep_going:
                return rc
    return rc_all


@clean.program
def main(argv=None, defaults=None):
    d = defaults or {}
    ap = clean.Parser(description=__doc__.splitlines()[0])
    ap.add_argument("--matrix", default=d.get("matrix"), required="matrix" not in d)
    ap.add_argument("--results", default=d.get("results"), required="results" not in d)
    ap.add_argument("--status", metavar="RUN")
    ap.add_argument("--run", metavar="RUN")
    ap.add_argument("--only", default="")
    ap.add_argument("--redo", action="store_true")
    ap.add_argument("--keep-going", action="store_true", help="record a failed chunk and run the next (unattended runs)")
    ap.add_argument("--max-wait-min", type=float, default=5, help="minutes to wait for load / CPU hogs before a chunk")
    a = ap.parse_args(argv)
    name = a.status or a.run
    if not name:
        ap.print_help()
        return 2
    run = Run(a.matrix, a.results, name)
    if a.status:
        run.status()
        return 0
    rc = run_chunks(run, set(a.only.split(",")) if a.only else None, a.redo, a.keep_going, a.max_wait_min)
    run.status()
    if (run.spec.get("checks") or {}).get("display"):
        log("done - the owner may now restore:  sudo cpupower frequency-set -g powersave   (and restart swayidle)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
