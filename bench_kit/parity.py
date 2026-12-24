#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""The parity verdict per metric (O-1, D-015): may the headless rig stand in for the owner's display?

    python -I tools/parity.py A1.csv -- B1.csv [-- A2.csv -- B2.csv ...] [--skip m,m] [--tolerance m=1e-10]
                              [--capture cap:m1,m2] [--fit 'FIT BAR:m1,m2'] [--frame 'PERIOD:m1,m2']
                              [--deterministic m,m] [--write DIR]

Every `--` separates two sides, and the sides pair in turn: A1 -- B1 -- A2 -- B2 (several CSVs between two `--` pool
runs into one side). Each pair is a twin: one chunk on the owner's display (A) and the same chunk, with identical
arguments and both rigs pinned alike (blik:D-116), on the headless rig (B). The pairs are printed first; a side
whose manifests name both a display and a headless rig (`rig.kind`) is refused (blik, 2026-10-11: written as
`A -- B A2 -- B2`, B1 and A2 pooled into one side and the verdict was wrong without an error). Every pair goes through `compare.judge` under D-009 (a row flags over max(5 %, 3 ms) AND
over the larger IQR, with n >= 5 on both sides). Then per metric, over every pair and every contender,
strictly:
- SKIP: named in `--skip`, bound to a rig by nature (blik: `open_ncc_fit`, `idle_vram_dev_delta`), and the
  monitor's foreign cores (D-026);
- FAIL: any contender flagged on it (one flag fails the metric: the headless number is no stand-in);
- NOT COMPARABLE: in a pair that measured it the two sides' files do not say the same of it (D-174), or no row with n >= 5 on both sides;
- SKIP: a capture metric in every pair that has it;
- PASS: at least one comparable row and no flag.
A deterministic or tolerance metric (`--tolerance`, a `# tolerance:` header; D-013, D-019) is judged from n = 1
and counts as comparable. A screen time whose probe capture moved over 3 ms (`--capture`, a `# capture:` header;
D-025) is not comparable, nor is one whose contender's fit is under its bar (`--fit`, a `# fit:` header; D-133): a metric with
only such rows is NOT COMPARABLE, never FAIL. Every row left out is named
in the table's `excluded` column with its reason (bench_kit T-029, trust criterion C-3; 2026-10-13 a session claimed
"no `cap ` row" because the table hid them): `cap ` A / B ms, `cap?`, `fit`, `fit?`, `bar?` (its bar
stands in one side's file alone, D-170: the metric is NOT COMPARABLE), n<5 (grouped by condition), only A / only B,
and MISSING for a contender x condition whose rows hold no value on either side (pqiv's `next_t_image` on 2026-10-13,
dropped without a word before). `--write DIR` writes `parity.verdict.md` (the table, then every pair's compare in full)
and `parity.json` ({metric: {status, n_a, n_b, flagged, excluded}}, what `report --parity` reads for the D-011 gate).
Exit: 0 every metric PASS or SKIP, 1 any FAIL, 3 any NOT COMPARABLE and no FAIL. The verdict rows go
into the project's DESIGN by hand (bench_kit T-003); this prints them.
"""
import json
import sys
from pathlib import Path

from . import clean, compare, ownership
from . import pagecache
from .probes import disturb, gpuload

RULE = ("D-009 per row (over max(5 %, 3 ms) AND over the larger IQR, n >= 5 both sides); per metric strict: "
        "one flagged contender fails the metric (D-015)")


def rig_kinds(paths):
    """The `rig.kind` values (display / headless) the CSVs' manifests name; a CSV without one adds nothing."""
    rigs = [(compare.manifest_of(p) or {}).get("rig") for p in paths]
    return {str(r["kind"]) for r in rigs if isinstance(r, dict) and r.get("kind")}


def check_sides(pairs):
    """Refuse a side that pools CSVs of different rigs: a mis-written pair list, never a twin."""
    for i, (a_paths, b_paths) in enumerate(pairs, 1):
        for side, paths in (("A", a_paths), ("B", b_paths)):
            if len(rig_kinds(paths)) > 1:
                raise ValueError(f"pair {i} side {side} pools {', '.join(sorted(rig_kinds(paths)))} runs "
                                 f"({', '.join(Path(p).name for p in paths)}): write A1 -- B1 -- A2 -- B2")


def verdict(pairs, skip=(), tolerance=None, capture=None, frame=None, fit=None, deterministic=()):
    """pairs = [(a_paths, b_paths)] -> {metric: {status, n_a, n_b, rows, comparable, flagged: [text], excluded:
    [{pair, contender, cond, reason, detail}]}}: every row not judged, named (C-3). n per side
    is the smallest run count over the metric's rows that were judged (n >= 5 both sides), else the largest
    over all its rows: a run-0 row (`first-run`, n = 1) beside 15 warm runs must not read as n = 1, and a
    metric with 3 idle runs must show the 3 that kept it NOT COMPARABLE. What the files say of a metric is asked of
    `compare.what_holds` alone, per pair (D-174): a capture metric is skipped in the pair whose two sides call it one."""
    check_sides(pairs)
    asked = set(skip) | disturb.NAMES | gpuload.NAMES | pagecache.NAMES  # the monitors' foreign load (D-026, D-029): the box's, not the rig's
    per = {}
    new = lambda: {"status": None, "n_a": None, "n_b": None, "rows": 0, "comparable": 0, "flagged": [], "excluded": [],  # noqa: E731
                   "_n": [], "_open": False}
    for i, (a_paths, b_paths) in enumerate(pairs, 1):
        own = compare.parse_tolerance(tolerance)
        a, b = compare.load_side(a_paths, own), compare.load_side(b_paths, own)
        holds, alone = compare.what_holds(a_paths, b_paths, tolerance, capture, frame, fit, deterministic)
        skip = asked | set(holds["capture"])  # a capture metric is the probe's own time: skipped here, like a rig-bound one
        shown = set()
        for r in compare.judge(a, b, asked, alone=alone, **holds):
            m = per.setdefault(r["metric"], new())
            m["_open"] |= r["metric"] not in skip
            out = lambda reason, detail="": m["excluded"].append(  # noqa: E731
                {"pair": i, "contender": r["contender"], "cond": r["cond"], "reason": reason, "detail": detail})
            if r["mark"] in ("only A", "only B"):
                if r["metric"] not in skip:
                    gone = (b if r["mark"] == "only A" else a)[1].get((r["metric"], r["contender"], r["cond"]), 0)
                    out(r["mark"], f"{gone} rows without a value on side {'B' if r['mark'] == 'only A' else 'A'}" if gone else "")
                continue
            m["rows"] += 1
            m["_n"].append((r["enough"], len(r["va"]), len(r["vb"])))
            m["comparable"] += r["comparable"]
            if r["flagged"]:
                m["flagged"].append(f"{r['contender']} {r['cond']} {r['ma']:.1f} -> {r['mb']:.1f} ({r['pct']:+.1f} %){compare.busy_text(r)}")
            elif r["mark"] == "bar?":
                out("bar?", compare.alone_text(r["alone"]))
                shown.add(r["metric"])
            elif r["mark"] == "cap ":
                out("cap", f"A {r['cap'][0]:.1f} / B {r['cap'][1]:.1f} ms")
            elif r["mark"] == "cap?":
                out("cap?", "a side has no capture time")
            elif r["mark"] == "fit ":
                out("fit", f"{r['fit']['metric']} A {r['fit']['a']:.3f} / B {r['fit']['b']:.3f}, under {r['fit']['bar']:g}")
            elif r["mark"] == "fit?":
                out("fit?", f"a side has no {r['fit']['metric']}")
            elif r["mark"] == "frm?":
                out("frm?", f"{len(r['frame']['groups'])} frames of {r['frame']['period']:g} ms: not judged (D-110)")
            elif r["mark"] == "n<5":
                out("n<5", f"{len(r['va'])}/{len(r['vb'])}")
        for key in sorted(set(a[1]) | set(b[1])):  # rows whose every value is empty or invalid: not in the data at all
            metric, contender, cond = key
            if metric in skip or a[0].get(metric, {}).get((contender, cond)) or b[0].get(metric, {}).get((contender, cond)):
                continue
            m = per.setdefault(metric, new())
            m["_open"] = True
            m["excluded"].append({"pair": i, "contender": contender, "cond": cond, "reason": "MISSING",
                                  "detail": f"no value on either side: A {a[1].get(key, 0)}, B {b[1].get(key, 0)} rows empty or invalid"})
        here = a[0].keys() | b[0].keys() | {key[0] for key in (*a[1], *b[1])}
        for metric in sorted(alone.keys() & here - shown - asked):  # they disagree on it, and no row of this pair says so
            per.setdefault(metric, new())["excluded"].append({"pair": i, "contender": "-", "cond": "-", "reason": "bar?", "detail": compare.alone_text(alone[metric])})
    for metric, m in per.items():
        ns, opened = m.pop("_n"), m.pop("_open")
        judged = [(na, nb) for enough, na, nb in ns if enough]
        if judged:
            m["n_a"], m["n_b"] = min(na for na, _ in judged), min(nb for _, nb in judged)
        elif ns:
            m["n_a"], m["n_b"] = max(na for _, na, _ in ns), max(nb for _, _, nb in ns)
        unsaid = any(e["reason"] == "bar?" for e in m["excluded"])
        m["status"] = ("SKIP" if metric in asked else "FAIL" if m["flagged"] else "NOT COMPARABLE" if unsaid else
                       "SKIP" if not opened else "PASS" if m["comparable"] else "NOT COMPARABLE")
    return per


def status(per):
    """The whole: FAIL over NOT COMPARABLE over PASS (an empty verdict is NOT COMPARABLE)."""
    s = {m["status"] for m in per.values()}
    return "FAIL" if "FAIL" in s else "NOT COMPARABLE" if "NOT COMPARABLE" in s or not (s - {"SKIP"}) else "PASS"


def excluded_text(rows):
    """The rows a metric left out, for the table: each named with its reason; n<5 grouped by condition (a run-0
    row is n = 1 for every contender, so naming them one by one would bury the rest)."""
    parts, short = [], {}
    for e in rows:
        if e["reason"] == "n<5":
            short.setdefault(e["cond"], {}).setdefault((e["contender"], e["detail"]), []).append(str(e["pair"]))
        else:
            parts.append(f"{e['reason']} {e['contender']} {e['cond']}, pair {e['pair']}" + (f" ({e['detail']})" if e["detail"] else ""))
    for cond, who in sorted(short.items()):
        parts.append(f"n<5 {cond}: " + ", ".join(f"{c} {n} (pair {', '.join(ps)})" for (c, n), ps in sorted(who.items())))
    return "; ".join(parts) or "-"


def table(per):
    """Markdown lines: metric | status | n A | n B | flagged contenders | excluded rows (C-3)."""
    out = ["| metric | status | n A | n B | flagged | excluded |", "|---|---|---|---|---|---|"]
    for metric in sorted(per):
        m = per[metric]
        n = lambda v: "-" if v is None else str(v)  # noqa: E731
        out.append(f"| {clean.cell(metric)} | {m['status']} | {n(m['n_a'])} | {n(m['n_b'])} | {clean.cell('; '.join(m['flagged']) or '-')} "
                   f"| {clean.cell(excluded_text(m['excluded']))} |")
    return out


def write(per, pairs, skip, texts, out_dir):
    """parity.verdict.md + parity.json under `out_dir`; returns their paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md = [f"# Parity verdict: {status(per)}", "", f"Rule: {RULE}.", f"Skipped (rig-bound): {clean.line(', '.join(sorted(skip))) or 'none'}.", ""]
    for i, (a_paths, b_paths) in enumerate(pairs, 1):
        md.append(clean.line(f"- pair {i}: A {', '.join(Path(p).name for p in a_paths)} -- B {', '.join(Path(p).name for p in b_paths)}"))
    md += [""] + table(per) + [""]
    for i, text in enumerate(texts, 1):
        md += [f"## pair {i}", "```", text.rstrip("\n"), "```", ""]
    ownership.write_own(out_dir / "parity.verdict.md", clean.text("\n".join(md)))
    doc = {"status": status(per), "rule": RULE, "skip": sorted(skip),
           "pairs": [[[str(p) for p in a], [str(p) for p in b]] for a, b in pairs],
           "metrics": {m: {k: v for k, v in per[m].items()} for m in sorted(per)}}
    ownership.write_own(out_dir / "parity.json", json.dumps(clean.doc(doc), indent=1) + "\n")
    return out_dir / "parity.verdict.md", out_dir / "parity.json"


@clean.verdict
def main(argv):
    argv = list(argv)
    skip, out_dir, tol, cap, fit, frame, det = set(), None, None, None, None, None, set()
    if "--skip" in argv:
        i = argv.index("--skip")
        skip = set(argv[i + 1].split(",")) - {""}
        argv = argv[:i] + argv[i + 2:]
    if "--tolerance" in argv:
        i = argv.index("--tolerance")
        tol = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if "--capture" in argv:
        i = argv.index("--capture")
        cap = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if "--fit" in argv:
        i = argv.index("--fit")
        fit = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if "--frame" in argv:
        i = argv.index("--frame")
        frame = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if "--deterministic" in argv:
        i = argv.index("--deterministic")
        det = set(argv[i + 1].split(",")) - {""}
        argv = argv[:i] + argv[i + 2:]
    if "--write" in argv:
        i = argv.index("--write")
        out_dir = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    groups, cur = [], []
    for a in argv:
        if a == "--":
            groups.append(cur)
            cur = []
        else:
            cur.append(a)
    groups.append(cur)
    if len(groups) < 2 or len(groups) % 2 or not all(groups):
        clean.say(__doc__)
        return 2
    pairs = list(zip(groups[0::2], groups[1::2]))
    for i, (a, b) in enumerate(pairs, 1):
        clean.tell(f"pair {i}: A {', '.join(Path(p).name for p in a)} -- B {', '.join(Path(p).name for p in b)}")
    try:
        per = verdict(pairs, skip, tol, cap, frame, fit, det)
    except ValueError as e:
        clean.tell(f"refused: {e}")
        return 2
    texts = [compare.report(a, b, skip=skip, deterministic=det, tolerance=tol, capture=cap, frame=frame, fit=fit)["text"] for a, b in pairs]
    clean.say(clean.lines(table(per)))
    clean.say()
    clean.tell(f"{status(per)} ({RULE})")
    if out_dir:
        md, js = write(per, pairs, skip, texts, out_dir)
        clean.tell(f"written: {md}, {js}")
    return {"PASS": 0, "FAIL": 1, "NOT COMPARABLE": 3}[status(per)]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
