# SPDX-License-Identifier: GPL-3.0-or-later
"""A command-line bench driver (from bag's `run_bench` / `one`, its bench/bench.py;
archive_tool handoff 2026-10-09): contenders x a corpus, N runs round-robin per run (so drift is
shared across contenders, blik's lesson), `probes.cmd.run` per launch, rows through
`results.Writer`, the manifest written beside the CSV with the corpus recorded by its label.

    cs = [Contender("xz-9", lambda work, corpus: ["tar", "-cJf", str(work / "out.tar.xz"), "-C", str(corpus), "."],
                    version="xz 5.8.1", verify=my_unpack_and_diff)]
    run(cs, corpus=Path("/tmp/corpora/mixed"), label="mixed", runs=5, csv_path=results / "x.csv", repo=REPO)

A `verify(contender, work, corpus)` hook returns (ok, note, extra metrics {name: (value, unit)});
an invalid run keeps its row with valid = no and the note (bag: unpack + `diff -rq`). Metrics per
run: wall_s (s), cpu_pct (pct of one core), peak_rss_kib (kB), plus the hook's, plus the in-run monitor's foreign busy
cores per L3 domain during the launch (`probes.disturb`, D-026; `monitor=False` leaves them out): recorded and shown,
never flagged.

T-064 (D-053, D-058): the header carries the box's launch floor (`true_floor_wall_ms`, `true_floor_cpu_ms`, `true` run
`floor_n` times on the same path before the first run): D-053 judges wall against X plus it. A launch whose command
left processes running (a daemon) gets `escaped_procs` (count) and every row of it is invalid, the note naming them:
its wall, CPU and memory miss those processes.

T-055 (D-141): `cache="cold"` evicts the corpus from the page cache before every launch, `cache="warm"` reads it once;
either way the share then in memory is a row (`corpus_cached_pct`, shown and never judged), and a launch whose corpus is
not in that state (a tmpfs corpus is never cold) is invalid, the note saying so.

T-054, T-056 (D-154): a contender may carry its own `env`, laid over the run's (recorded in the manifest as
`contender_env`), and a `before(contender, work, corpus)` hook that runs before each launch of that contender only, ahead
of the cache's state, the monitor's window and the clock. A hook that raises ends the batch, as `verify` does; the header's
`before` names the contenders that have one. The manifest is a file others read: a secret goes into the run's `env`, which is
not recorded, never into a contender's.
"""
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import labels as label_map
from . import clean, manifest, marker, ownership, pagecache, results
from . import sweep as _sweep
from .probes import cmd, disturb

METRICS = (("wall_s", "s"), ("cpu_pct", "pct"), ("peak_rss_kib", "kB"))


@dataclass
class Contender:
    id: str
    argv: Callable  # (work dir, corpus dir) -> argv list
    version: str = ""
    verify: Optional[Callable] = None  # (contender, work, corpus) -> (ok, note, {metric: (value, unit)})
    env: Optional[Callable | dict] = None  # {NAME: value}, or (work dir, corpus dir) -> one: laid over the run's environment
    before: Optional[Callable] = None  # (contender, work, corpus): before each launch of this contender, untimed

    def env_for(self, work, corpus):
        return {str(k): str(v) for k, v in ((self.env(work, corpus) if callable(self.env) else self.env) or {}).items()}


def run(contenders, corpus, label, runs, csv_path, repo, scratch=None, first=False, env=None, header=None,
        log=clean.tell, sweep=None, monitor=True, floor_n=10, cpus=None, cache=None, labels=None, **static_kw):
    """Runs 1..runs (0..runs with `first`: run 0 is reported as `<label>-first`) of every contender,
    round-robin. Each launch gets a fresh work dir under `scratch` (default: beside the CSV). `sweep`: the
    space the contenders came from (`sweep.contenders`), recorded in the manifest as `sweep` (D-018). `monitor`:
    the `foreign_*` metrics per launch, and a `monitor` header naming the cpus of each side (D-026). `cpus`: the cpus the
    contenders' argv pins itself to (taskset), for the monitor only: it then also names a busy SMT sibling (T-060). `cache`: None (as it is),
    "cold" or "warm", the corpus's state in the page cache before every launch (module doc, D-141). `labels`: as
    `manifest.write`'s, the label map's labels for the names in the manifest and the package list (D-163).
    `static_kw` goes to `manifest.static`; its `extra` joins the `corpus`, `sweep` and `contender_env` fields cmdbench
    writes (a key named like one of them exits). Returns the CSV path."""
    given, corpus = Path(corpus), Path(corpus).resolve()
    if not corpus.is_dir():
        raise SystemExit(f"cmdbench: corpus {corpus} is not a directory")
    clash = sorted(set(static_kw.get("extra") or {}) & {"corpus", "sweep", "contender_env"})
    if clash:
        raise SystemExit(f"cmdbench: extra key(s) {', '.join(clash)} are cmdbench's own manifest fields; rename them")
    if cache not in (None, "cold", "warm"):
        raise SystemExit(f"cmdbench: cache {cache!r} is not None, \"cold\" or \"warm\"")
    label_map.pick(labels)  # a wrong value stops here, not after the runs
    bad = [c.id for c in contenders if not c.id or "/" in c.id or "\0" in c.id]
    if bad:  # each id names a work dir that is deleted after its launch
        raise SystemExit(f"cmdbench: contender id(s) {', '.join(map(repr, bad))}: an id names a directory, so it holds no '/'")
    # every form of the path the record could hold: resolved, with its links, and as typed
    hidden = {str(corpus), os.path.abspath(given)} | ({str(given)} if "/" in str(given).strip("./") else set())
    static_kw["redact"] = {**(static_kw.get("redact") or {}), **{p: f"corpus:{label}" for p in hidden}}
    csv_path = Path(csv_path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(scratch or csv_path.parent / "cmdbench-work")
    if why := ownership.made(scratch):  # a directory of each launch is made in it, and deleted
        raise SystemExit(f"cmdbench: the scratch {why}")
    scratch = scratch.resolve()
    files = [p for p in corpus.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    head = {"date": time.strftime("%Y-%m-%d"), "corpus": label, "corpus_bytes": total, "corpus_files": len(files),
            "runs": runs, "first": "yes" if first else "no", "contenders": ",".join(c.id for c in contenders)}
    if cache:
        head["corpus_cache"] = cache
    if any(c.before for c in contenders):
        head["before"] = ",".join(c.id for c in contenders if c.before)
    mon = disturb.Monitor(cpus=cpus) if monitor else None
    if mon:
        head["monitor"] = mon.describe()
    head.update(header or {})
    with marker.hold("timed", static_kw.get("project", "cmdbench"), f"cmdbench {label} ({len(contenders)} contenders x {runs} runs)"):
        if floor_n:
            fl = cmd.floor(floor_n, cwd=scratch, env=env)
            head.update(floor_n=fl["n"], true_floor_wall_ms=fl["wall_ms"], true_floor_cpu_ms=fl["cpu_ms"])
            log(f"cmdbench: launch floor ({fl['n']} x true): wall {fl['wall_ms']:.2f} ms, cpu {fl['cpu_ms']:.2f} ms")
        return _run(contenders, corpus, label, runs, csv_path, repo, scratch, first, env, head, files, log, sweep, static_kw, mon,
                    cache, labels)


def _run(contenders, corpus, label, runs, csv_path, repo, scratch, first, env, head, files, log, sweep, static_kw, mon,
         cache, labels):
    m_start = manifest.capture("start")
    # the caller's own manifest fields join the two cmdbench writes (archive_tool handoff 2026-10-31, item 1)
    extra = {"corpus": {"label": label, "bytes": head["corpus_bytes"], "files": len(files)},
             **({"sweep": _sweep.record(sweep)} if sweep else {})}
    # what each contender's environment adds, the launch's own dirs as `{work}` and `{corpus}`
    envs = {c.id: c.env_for(Path("{work}"), Path("{corpus}")) for c in contenders if c.env}
    if envs:
        extra["contender_env"] = envs
    extra.update(static_kw.pop("extra", None) or {})  # its keys were checked in `run`
    m_static, m_packages = manifest.static(static_kw.pop("project", "cmdbench"), repo, kind="cli",
                                           contenders={c.id: c.version for c in contenders}, extra=extra,
                                           **static_kw)
    w = results.Writer(csv_path, head, redact=static_kw["redact"])
    pp = clean.pairs(static_kw["redact"])
    try:
        if mon:
            mon.start()
        for r in range(0 if first else 1, runs + 1):
            cond = f"{label}-first" if r == 0 else label
            for c in contenders:
                work = scratch / f"{c.id}-{r}"
                if work.exists():
                    shutil.rmtree(work)
                work.mkdir(parents=True)
                own = c.env_for(work, corpus)
                launch_env = {**(env if env is not None else os.environ), **own} if own else env
                if c.before:
                    c.before(c, work, corpus)
                cached, not_so = pagecache.put(corpus, cache) if cache else (None, None)
                a = mon.mark() if mon else None
                res = cmd.run(c.argv(work, corpus), cwd=work, env=launch_env, errfile=scratch / f"{c.id}-{r}.err")
                foreign = mon.window(a, mon.mark()) if mon else {}
                ok, note, extra = res.rc == 0, (f"exit {res.rc}: {res.err}" if res.rc else ""), {}
                if ok and c.verify:
                    ok, note, extra = c.verify(c, work, corpus)
                if res.escaped:
                    names = ", ".join(f"{comm} ({pid})" for comm, pid in res.escaped)
                    ok, note = False, "; ".join(x for x in (note, f"{len(res.escaped)} processes outlived the command, "
                                                            f"not in its numbers: {names}") if x)
                if not_so:
                    ok, note = False, "; ".join(x for x in (note, not_so) if x)
                vals = {"wall_s": (round(res.wall_s, 3), "s"), "cpu_pct": (round(res.cpu_pct, 1), "pct"),
                        "peak_rss_kib": (max(res.peak_tree_kib, res.maxrss_kib), "kB")}
                vals.update({m: (v, "cores") for m, v in foreign.items()})
                if cached is not None:
                    vals[pagecache.METRIC] = (cached, "pct")
                if res.escaped:
                    vals["escaped_procs"] = (len(res.escaped), "count")
                vals.update(extra or {})
                for metric, (value, unit) in vals.items():
                    w.row(contender=c.id, version=c.version, condition=cond, metric=metric, unit=unit, run=r,
                          value=value, valid="yes" if ok else "no", note=note)
                log(f"cmdbench: run {r} {c.id}: " + (f"{res.wall_s:.2f} s, cpu {res.cpu_pct:.0f} %" if ok else f"INVALID: {clean.text(note, pp)}")
                    + (f", {disturb.text(foreign)}" if foreign else ""))
                shutil.rmtree(work, ignore_errors=True)
    finally:
        if mon:
            mon.stop()
        w.close()
        manifest.write(csv_path, m_static, m_packages, m_start, manifest.capture("end"), labels=labels)
        for f in scratch.glob("*.err"):
            f.unlink()
    return csv_path


def env_without(names, base=None):
    """The environment minus `names`, with LC_ALL=C (bag: compressor knobs such as XZ_DEFAULTS)."""
    e = dict(base if base is not None else os.environ)
    for n in names:
        e.pop(n, None)
    e["LC_ALL"] = "C"
    return e
