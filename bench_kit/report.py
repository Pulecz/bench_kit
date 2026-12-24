# SPDX-License-Identifier: GPL-3.0-or-later
"""One side's numbers as a table (from bag's bench/bench.py `report()`; archive_tool
handoff 2026-10-09): medians per contender x condition over long CSVs, the metric columns taken from
the data, n shown, invalid rows counted. `compare` needs two sides; a single run had no table.

    python -I tools/report.py results/run-*.csv [--metrics pack_s,ratio_pct] [--parity parity.json]
        [--rename pack_s=wall_s,peak_rss_mb=peak_rss_kib:1024]   (old CSVs' names; :F scales the value)
        [--fit 'open_ncc_fit 0.95:open_t_image']   (or the CSV's own `# fit:` header line, D-133)

The D-011 gate: when a CSV's manifest says a headless rig under a gated profile (or none: gated is the
default, D-006), the table opens with NOT PUBLISHABLE and the metrics without a parity PASS (O-1);
`--parity` names the `parity.json` of `tools/parity.py`. Numbers are still shown; a `local` profile
(unda) has no gate. A screen time whose contender's median fit is under the declared bar is shown `(untrusted: ...)`, and one
without a fit too: the number may be of another picture. `levers(data, pairs, metric, cond)` prints candidate-vs-baseline deltas for named pairs. A project's
own winner rule stays in the project (bag's stays in bag).
"""
import statistics
import sys
from pathlib import Path

from . import clean, compare, results
from .probes import disturb


def gate(paths, parity=None):
    """(gated: any CSV's manifest says a headless rig under a gated or absent profile, metrics with a parity
    PASS in `parity` (a parity.json path), the gated files' names). The record decides, never the caller; a CSV without one is
    in `unknown`."""
    gated, names = False, []
    for p in paths:
        m = compare.manifest_of(p) or {}
        rig = m.get("rig")
        kind = rig.get("kind") if isinstance(rig, dict) else rig
        if kind == "headless" and ((m.get("profile") or {}).get("publish") or "gated") != "local":
            gated = True
            names.append(Path(p).name)
    passed = set()
    if parity:
        try:
            passed = {k for k, v in clean.record(Path(parity).read_text())["metrics"].items() if v["status"] == "PASS"}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise SystemExit(f"report: {parity} is no parity.json that `parity --write` made: {type(e).__name__}: {e}") from None
    return gated, passed, names


def unknown(paths):
    """The names of the CSVs whose record does not say what they were measured on: no manifest, or one of a program with
    a window that names no rig (its bench writes it) and no profile that keeps the results local."""
    out = []
    for p in paths:
        m = compare.manifest_of(p) or {}
        rig, profile = m.get("rig"), m.get("profile")
        kind = rig.get("kind") if isinstance(rig, dict) else rig
        if not (kind or m.get("kind") == "cli" or (isinstance(profile, dict) and profile.get("publish") == "local")):
            out.append(Path(p).name)
    return out


def untrusted(data, fits, metric, key):
    """` (untrusted: ...)` for a screen time whose (contender, condition) showed the wrong picture or has no fit, else "" (D-133)."""
    guard = compare.fit_for(fits, metric, key[1])
    if not guard:
        return ""
    name, bar = guard
    fit = med(data.get(name, {}).get(key, []))
    if fit is None:
        return f" (untrusted: no {name})"
    return f" (untrusted: {name} {fit:.3f} < {bar:g})" if compare.under(fit, bar) else ""


def med(values):
    return statistics.median(values) if values else None


def rename_rows(rows, rename):
    """Map old metric names to new ones in place (archive_tool handoff 2026-10-31, item 2: a consumer's CSVs from
    before cmdbench). `rename` = {old: new} or {old: (new, factor)}: a factor scales the value and takes the new
    name's unit from the rows already carrying it. A metric left with two units exits, naming them."""
    unit_of = {}
    for r in rows:
        if r.get("metric") not in rename:
            unit_of.setdefault(r.get("metric"), r.get("unit"))
    for r in rows:
        spec = rename.get(r.get("metric"))
        if spec is None:
            continue
        new, factor = spec if isinstance(spec, tuple) else (spec, None)
        r["metric"] = new
        if factor is not None:
            if r.get("value", "") != "":
                r["value"] = repr(float(r["value"]) * factor)
            r["unit"] = unit_of.get(new, r.get("unit"))
    units = {}
    for r in rows:
        units.setdefault(r.get("metric"), set()).add(r.get("unit"))
    mixed = {m: u for m, u in units.items() if len(u) > 1}
    if mixed:
        raise SystemExit("report: metric(s) with two units after renaming: "
                         + "; ".join(f"{m}: {', '.join(sorted(map(str, u)))}" for m, u in sorted(mixed.items()))
                         + " (give a factor: old=new:F)")
    return rows


def table(paths, metrics=None, out=clean.say, parity=None, rename=None, fit=None):
    """Medians per (contender, condition) from long CSVs; metric columns from the data when not given.
    Opens with the D-011 banner when a CSV is a gated headless run (`gate`). `rename`: old metric names
    mapped to new ones on load (`rename_rows`); the gate still reads every CSV's manifest. Returns (data,
    invalid, versions) of `results.aggregate`."""
    say = out
    out = lambda text: say(clean.line(text))  # noqa: E731
    missing = [str(p) for p in paths if not Path(p).is_file()]
    if missing:
        raise SystemExit(f"report: no such CSV: {', '.join(missing)} (an unexpanded glob means no run wrote one)")
    rows = []
    for p in paths:
        rows += results.load(p)[1]
    if rename:
        rename_rows(rows, rename)
    data, invalid, versions = results.aggregate(rows)
    cols = metrics or sorted(data)
    gated, passed, names = gate(paths, parity)
    if gated:
        blocked = [c for c in cols if c not in passed]
        if blocked:
            out(f"NOT PUBLISHABLE (D-011 gate, O-1 open): headless run under a gated profile ({', '.join(names)}); "
                f"no parity PASS for: {', '.join(blocked)}")
        else:
            out(f"publishable: headless run with a parity PASS for every metric shown ({Path(parity).name})")
    blind = unknown(paths)
    if blind:
        out(f"NOT PUBLISHABLE: no manifest, or one that names no rig, beside {', '.join(blind)}: nothing says what the run was "
            "measured on")
    cell = clean.cell
    fits = compare.what_holds(paths, paths, fit=fit)[0]["fit"]
    keys = sorted({k for m in data.values() for k in m}, key=lambda k: (k[1], k[0]))
    out("| contender | condition | n | " + " | ".join(map(cell, cols)) + " |")
    out("|---|---|---|" + "---|" * len(cols))
    for k in keys:
        n = max(len(data.get(m, {}).get(k, [])) for m in cols)
        out(f"| {cell(k[0])} | {cell(k[1])} | {n} | " + " | ".join(
            "-" if med(data.get(m, {}).get(k, [])) is None else f"{med(data[m][k]):.3f}{cell(untrusted(data, fits, m, k))}"
            for m in cols) + " |")
    for (metric, contender, cond), n in sorted(invalid.items()):
        out(f"- invalid: {contender} {cond} {metric}: {n} row(s)")
    busy = {k: n for k, n in disturb.busy_runs(data).items() if n[0]}
    for (contender, cond), (over, n) in sorted(busy.items()):
        out(f"- busy: {contender} {cond}: {over} of {n} run(s)")
    if busy:
        out(f"  ({disturb.BUSY_WHY})")
    return data, invalid, versions


def levers(data, pairs, metric, cond, out=clean.say, fit=None):
    """pairs = [(candidate, baseline)]: the median delta in the metric's unit, and the factor. `fit` as `compare.parse_fit` takes
    it: a side that showed the wrong picture is named on the line."""
    say = out
    out = lambda text: say(clean.line(text))  # noqa: E731
    fits = compare.parse_fit(fit)
    for a, b in pairs:
        va, vb = med(data.get(metric, {}).get((a, cond), [])), med(data.get(metric, {}).get((b, cond), []))
        if va is None or vb is None:
            continue
        out(f"- {a} vs {b} on {cond}: {metric} {va - vb:+.3f}" + (f" (x{va / vb:.2f})" if vb else "")
            + "".join(f" {c}{t}" for c in (a, b) if (t := untrusted(data, fits, metric, (c, cond)))))


@clean.program
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    metrics, parity = None, None
    if "--metrics" in argv:
        i = argv.index("--metrics")
        metrics = [m for m in argv[i + 1].split(",") if m]
        argv = argv[:i] + argv[i + 2:]
    if "--parity" in argv:
        i = argv.index("--parity")
        parity = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    rename = None
    if "--rename" in argv:
        i = argv.index("--rename")
        rename = {}
        for pair in (p for p in argv[i + 1].split(",") if p):
            old, sep, new = pair.partition("=")
            if not sep or not old or not new:
                raise SystemExit(f"report: --rename takes old=new or old=new:F, not {pair!r}")
            name, colon, factor = new.partition(":")
            rename[old] = (name, float(factor)) if colon else name
        argv = argv[:i] + argv[i + 2:]
    fit = None
    if "--fit" in argv:
        i = argv.index("--fit")
        fit = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if not argv:
        clean.say(__doc__)
        return 2
    table(argv, metrics, parity=parity, rename=rename, fit=fit)
    return 0
