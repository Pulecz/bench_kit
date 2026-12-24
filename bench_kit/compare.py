#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare two sets of bench runs (from blik's bench, its journal 0097): the reliability pass (the
same run twice) and pre / post numbers (before and after a change, maybe years apart).

usage: python -I tools/compare.py A.csv [A2.csv ...] -- B.csv [B2.csv ...] [--controls a,b]
                                  [--skip metric,metric] [--deterministic metric,metric] [--informal]
                                  [--tolerance metric=1e-10,metric=0.5%] [--capture cap:m1,m2[;cap2:m3]]
                                  [--frame PERIOD:m1,m2[;PERIOD2:m3]] [--fit 'FIT BAR:m1,m2'] [--build-header KEY]
       python -I tools/compare.py --selftest

Per viewer x condition x metric: N, median, IQR and p95 on each side, and the median difference in
the metric's unit and in %. A row is FLAGGED (D-008, D-009) when, with N >= 5 on both sides:
- the difference is over max(5 %, 3 ms) for a metric in `ms` (by name in files without a unit),
  max(5 %, 0.5 points) for `*_cpu`, and 5 % for the rest - seconds (`s`) included, right for runs
  of seconds to minutes; AND
- the difference is over the larger IQR of the two sides: a shift inside the run-to-run spread is
  listed as `iqr`, not flagged (dozens of rows, each tested alone, flag a few by chance).
Fewer runs are listed as `n<5`, never flagged; when no row has N >= 5 on both sides the compare is
NOT COMPARABLE, never a PASS. The control line is the control viewers' median drift: a rig that
moved shows there, and a contender's own change is read against it. With a `.manifest.json` beside
each CSV, the rig differences are listed too (kernel, governor, packages, CPU affinity, ...). Exit
code: 0 PASS, 1 FAIL (anything flagged), 3 NOT COMPARABLE, 4 INFORMAL. Each side's build heads the rig
differences, marked when the two differ; the compare still runs (D-079). Options (D-013):
- `--build-header KEY`: read the build from the CSV's `# KEY:` header line first (`# webapp: webapp v0.2.0-...`);
- `--controls`: the contenders whose drift reads the rig (none by default; a project names its own);
- `--skip`: metrics shown but never flagged - bound to a rig by nature in a rig-vs-rig compare;
- `--deterministic` (or a `# deterministic: a, b` CSV header line): metrics with one true value for a
  fixed input (a compression ratio): judged by equality from n = 1, any difference flags, between the runs of one
  side too (0.3.0; before it only the two medians were compared);
- `--informal`: for sides with fewer runs than the bar (unda's batch 1, n = 3): medians with each
  side's min-max, never PASS or FAIL;
- `--tolerance` (or a `# tolerance: a=1e-10, b=0.5%` CSV header line; a matrix `tolerance = {...}`), D-019:
  metrics with one true value up to a known slack (a solver's final energy, equal to 5e-12 across schemes but
  not bit-identical): judged from n = 1 by `within()`: every value of both sides lies within the bar of every
  other, the bar an absolute number or a percentage of A's median; a wider spread flags. `within` is in
  `bench_kit.API` so a consumer's own report applies the same rule.
- `--capture` (or a `# capture: probe_capture_ms: open_t_image, next_t_image` CSV header line; a matrix `capture =
  { probe_capture_ms = [...] }`), D-025: a screen time is only as steady as the probe's capture time. A dependent
  row is marked `cap ` (shown, never flagged, not comparable) when that contender's median capture moved over
  3 ms between the sides, `cap?` when a side has no capture metric; its line shows both capture medians. The capture
  metric itself is shown and never flagged (it describes the probe, not a contender).
- `--fit` (or a `# fit: open_ncc_fit 0.95: open_t_image, next_t_image` CSV header line; a matrix `fit = { "open_ncc_fit 0.95" =
  [...] }`), D-133: a screen time counts only when the right picture was on the screen. A third part names the conditions the
  fit applies to (`...: open_t_image: first-run, warm`; the matrix key `"open_ncc_fit 0.95: first-run, warm"`, D-135); rows
  under other conditions are judged as without a fit. A dependent row is marked `fit ` (shown,
  never flagged, not comparable) when that contender's median fit is under the bar on either side, `fit?` when a side has no
  fit; its line shows both medians. Two headers with different bars: the higher one holds.
- `--frame` (or a `# frame: 17.33: m3_next, m4_search` CSV header line), D-110 (music_player:B-26): screen times
  that fall on values one display frame apart, which one a run gets being a draw against the display's frame. Each
  run of both sides goes to a frame: its whole periods above the lowest run, rounded. One frame: judged as any row. Two: each group's median on both sides by the bar above, and the share of runs in each group by Fisher's
  exact test (two-sided), flagged at p < 0.05; marked `frm ` when neither flags, its line showing the groups and
  the shares. At n = 5 a side moved 5 of 5 runs a frame flags (p 0.008); 4 of 5 does not (p 0.21). More than two
  frames: `frm?`, shown, not comparable.
A `# tolerance:`, `# capture:`, `# fit:` or `# frame:` line that stands in the files of one side only, or says another thing there than
in the other side's, judges nothing (D-170, D-171): its rows are marked `bar?`, and the whole is NOT COMPARABLE unless a row flags or
the option of that name says what holds. What such an option names is judged by the option alone; the files' word is not added to it.
Where both sides have n >= 9 (blik runs 15 a chunk), a statistical row's line ends with a two-sided Mann-Whitney
`p` (exact; `p~` the normal approximation when values tie), as Google Benchmark's compare.py shows it: a second
opinion beside the bar, never deciding (D-027: D-009 stays the rule).
Each statistical row says, before its `p`, the smallest drift it could have shown (C-10, the owner's bar of D-053: a 5 % drift caught 9
times in 10): `sees 6.3 %` means that a true drift of 6.3 % of A's median would be flagged with 90 % power at this n and
spread; `sees none` is a row under 5 runs a side, which flags nothing. No row can see 5 % itself, since the bar starts
there: a true drift of exactly 5 % is flagged about half the time. A PASS means "nothing above what the rows see".
The rules in full are in DESIGN 10, "The judge in words"; tests/second_judge.py is written from that text and must give
the same verdicts (C-2).
"""

import functools
import json
import math
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

from . import clean, results
from . import pagecache
from .probes import disturb, gpuload

PCT = 5.0
MS = 3.0
MIN_N = 5
CPU_PTS = 0.5  # idle CPU sits near 0 %: 5 % of it would flag any wobble
P_MIN_N = 9    # the p column's n on both sides (Google Benchmark: 9+ repetitions)
EXACT_N = 100   # the p column is exact up to this many runs a side; the work grows with their cube
FISHER_N = 5000  # Fisher's test is in whole numbers up to this many runs a side
FRAME_MIN = 0.01  # ms; no display is near it, and a value divided by far less is no number any more
SHARE_P = 0.05  # a frame metric's shares flag under this Fisher p (D-110)
Z90 = 1.2816     # the normal quantile of 90 % power (D-053)


def load_side(paths, given=()):
    """(data, invalid, versions, {metric: unit}, deterministic metrics, tolerance metrics) - the last two from
    the CSV header lines `# deterministic: a, b` and `# tolerance: a=1e-10, b=0.5%`. Six values, frozen (D-020): what
    holds of all five header lines is `what_holds`. `given`: the metrics the caller has a tolerance for, whatever the files say."""
    rows, det, tol = [], set(), {}
    for p in paths:
        header, r = results.load(p)
        rows += r
        det |= {m.strip() for m in header.get("deterministic", "").split(",") if m.strip()}
        _agreed(tol, parse_tolerance(header.get("tolerance", "")), "tolerance", given)
    data, invalid, versions = results.aggregate(rows)
    units = {r["metric"]: r.get("unit", "") for r in rows if r.get("unit")}
    return data, invalid, versions, units, det, tol


def _agreed(into, more, what, given=()):
    """Bars from one more place added to those of another; two for one metric are an error: the last one would hold without a word.
    Those the caller gave (`given`) are left out: the caller's word holds."""
    for metric, bar in more.items():
        if metric not in given and into.setdefault(metric, bar) != bar:
            raise ValueError(f"{what} for {metric!r}: two bars, {into[metric]} and {bar}; only one can hold (`--{what}` says which)")
    return into


def parse_tolerance(spec):
    """{metric: (kind, value)} from a CLI / header string `a=1e-10,b=0.5%`, a dict of such strings or numbers
    (a TOML inline table), or a dict already in that shape. `%` = rel (of A's median), else abs."""
    if not spec:
        return {}
    items = spec.items() if isinstance(spec, dict) else (kv.split("=", 1) for kv in spec.split(",") if kv.strip())
    out = {}
    for metric, v in items:
        metric = metric.strip()
        if isinstance(v, tuple):
            kind, value = v
        elif isinstance(v, str) and v.strip().endswith("%"):
            kind, value = "rel", float(v.strip()[:-1]) / 100
        else:
            kind, value = "abs", float(v)
        if kind not in ("abs", "rel") or not 0 <= value < math.inf:  # nan too: every comparison with it is false, so all passed
            raise ValueError(f"tolerance for {metric!r}: want a number or a percentage, got {v!r}")
        _agreed(out, {metric: (kind, value)}, "tolerance")
    return out


def over(x, bar, *of):
    """x > bar for numbers computed from the printed decimals `of`: a difference equal to the bar in decimals is not over
    it, whatever binary rounding made of it (208.0 -> 197.6 is exactly 5 %; it flagged before 0.3.0, C-2)."""
    return x - bar > 4 * math.ulp(max(abs(v) for v in of))


def within(va, vb, kind, value):
    """D-019: True when every value of both sides lies within the bar of every other (the span of the union
    is at most the bar); the bar is `value` (abs) or `value * |median(A)|` (rel)."""
    allv = list(va) + list(vb)
    bar = value if kind == "abs" else abs(statistics.median(va)) * value
    return not over(max(allv) - min(allv), bar, *allv)


def parse_capture(spec):
    """{capture metric: {dependent metrics}} from `cap: m1, m2; cap2: m3` (CLI, CSV header) or a dict of lists or
    comma strings (a TOML table). The capture metric is a probe's time per sample, recorded per run (D-025)."""
    if not spec:
        return {}
    if isinstance(spec, dict) and all(isinstance(ms, set) for ms in spec.values()):
        return {cap: set(ms) for cap, ms in spec.items()}  # already {metric: {metrics}}, one may have lost its last to the caller's word
    items = spec.items() if isinstance(spec, dict) else (part.split(":", 1) for part in spec.split(";") if part.strip())
    out = {}
    for cap, deps in items:
        deps = deps.split(",") if isinstance(deps, str) else deps
        names = {str(m).strip() for m in deps} - {""}
        if not str(cap).strip() or not names:
            raise ValueError(f"capture {spec!r}: want `capture_metric: dependent, dependent`")
        out.setdefault(str(cap).strip(), set()).update(names)
    return out


def _add_fit(out, metric, name, bar, conds=None):
    if metric in out and out[metric][0] != name:
        raise ValueError(f"fit: {metric} is declared under two fit metrics, {out[metric][0]} and {name}")
    if metric in out:  # the higher bar holds; the wider scope wins (no scope is every condition)
        old = out[metric]
        bar = max(bar, old[1])
        conds = None if conds is None or len(old) < 3 else old[2] | frozenset(conds)
    out[metric] = (name, bar) if conds is None else (name, bar, frozenset(conds))


def parse_fit(spec):
    """{screen-time metric: (fit metric, bar)} from `open_ncc_fit 0.95: open_t_image, next_t_image; ...` (CLI, CSV header) or a
    dict {"open_ncc_fit 0.95": [metrics]} (a TOML table) (C-6, D-133). An optional third part scopes the fit to conditions
    (D-135): `open_ncc_fit 0.95: open_t_image: first-run, warm`, or the TOML key `"open_ncc_fit 0.95: first-run, warm"`; such a
    metric maps to (fit metric, bar, frozenset of conditions), and its rows under other conditions are judged as without a
    fit. Strict: a bar that is not a positive number, no metric, or an empty condition list raises ValueError."""
    if not spec:
        return {}
    if isinstance(spec, dict) and all(isinstance(v, tuple) for v in spec.values()):
        return dict(spec)  # already {metric: (fit metric, bar[, conditions])}
    items = []  # (head, scope separator, scope, metrics)
    if isinstance(spec, dict):
        items = [(*str(k).partition(":"), v) for k, v in spec.items()]
    else:
        for part in spec.split(";"):
            if part.strip():
                head, _, rest = part.partition(":")
                metrics, sep, scope = rest.partition(":")
                items.append((head, sep, scope, metrics))
    out = {}
    for head, sep, scope, metrics in items:
        names = {str(m).strip() for m in (metrics.split(",") if isinstance(metrics, str) else metrics)} - {""}
        conds = {c.strip() for c in scope.split(",")} - {""} if sep else None
        name, _, bar = str(head).strip().rpartition(" ")
        try:
            bar = float(bar)
        except ValueError:
            bar = 0.0
        if not (name.strip() and bar > 0 and math.isfinite(bar) and names) or conds == set():
            raise ValueError(f"fit {spec!r}: want `fit_metric BAR: metric, metric[: condition, condition]`")
        for m in names:
            _add_fit(out, m, name.strip(), bar, conds)
    return out


def merge_fit(*specs):
    """Several fit declarations as one: the higher bar holds, the wider condition scope wins, two fit metrics for one screen
    time are a ValueError."""
    out = {}
    for spec in specs:
        for m, (name, bar, *conds) in parse_fit(spec).items():
            _add_fit(out, m, name, bar, conds[0] if conds else None)
    return out


def fit_for(fits, metric, cond):
    """(fit metric, bar) that guards `metric`'s rows under `cond`, or None: not declared, or declared for other conditions
    (D-135)."""
    f = fits.get(metric)
    if not f or (len(f) > 2 and cond not in f[2]):
        return None
    return f[0], f[1]


def under(fit, bar):
    """Is a fit under its bar? At the bar is not under; float noise is not a difference."""
    return over(bar - fit, 0.0, bar, fit)


def fit_text(r):
    """Why a row's picture is not trusted, for its line; "" for a row that is judged."""
    f = r.get("fit")
    if r["mark"] not in ("fit ", "fit?"):
        return ""
    if r["mark"] == "fit?":
        return f"  (fit: no {f['metric']} on a side, not judged)"
    return f"  ({f['metric']} A {f['a']:.3f} B {f['b']:.3f}, under {f['bar']:g}: not the right picture, not judged)"


def parse_frame(spec):
    """{metric: frame period in ms} from `17.33: m1, m2; 5.71: m3` (CLI, CSV header) or a dict {period: [metrics]}
    (a TOML table) (D-110). Strict: a period that is not a number of at least `FRAME_MIN`, or no metric, raises ValueError."""
    if not spec:
        return {}
    if isinstance(spec, dict) and all(isinstance(v, (int, float)) for v in spec.values()):
        if not all(FRAME_MIN <= v < math.inf for v in spec.values()):
            raise ValueError(f"frame {spec!r}: want a period in ms")
        return {str(m): float(v) for m, v in spec.items()}  # already {metric: period}
    items = spec.items() if isinstance(spec, dict) else (part.split(":", 1) for part in spec.split(";") if part.strip())
    out = {}
    for period, metrics in items:
        metrics = metrics.split(",") if isinstance(metrics, str) else metrics
        names = {str(m).strip() for m in metrics} - {""}
        try:
            ms = float(str(period).strip())
        except ValueError:
            ms = 0.0
        if not FRAME_MIN <= ms < math.inf or not names:
            raise ValueError(f"frame {spec!r}: want `period_ms: metric, metric`")
        _agreed(out, {m: ms for m in names}, "frame")
    return out


def frame_groups(values, period):
    """The pooled values by frame: each one's whole frames above the lowest, rounded, so a group that moved part of
    a frame stays its own group. [(low, high), ...] per frame that holds a value, in order (D-110)."""
    lo = min(values)
    by = {}
    for v in values:
        by.setdefault(math.floor((v - lo) / period + 0.5 + 1e-9), []).append(v)  # a half goes up, rounding or not
    return [(min(g), max(g)) for _, g in sorted(by.items())]


def fisher_p(a1, a2, b1, b2):
    """Fisher's exact test of a 2x2 table [[a1, a2], [b1, b2]], two-sided: the probability of every table with the
    same margins no likelier than this one (D-110). In whole numbers up to `FISHER_N` runs a side: each table's count is the one
    before times two factors, and only the sums are kept. Above, the same sum in logarithms, right to seven digits: the numbers would
    have as many digits as there are runs."""
    n1, c1, n = a1 + a2, a1 + b1, a1 + a2 + b1 + b2
    lo, hi = max(0, n1 + c1 - n), min(n1, c1)
    if max(n1, n - n1) > FISHER_N:
        lg = math.lgamma
        log = lambda k: -(lg(k + 1) + lg(c1 - k + 1) + lg(n1 - k + 1) + lg(n - c1 - n1 + k + 1))  # noqa: E731
        top, seen = log(min(hi, max(lo, (n1 + 1) * (c1 + 1) // (n + 2)))), log(a1)
        part = total = 0.0
        for k in range(lo, hi + 1):
            this = log(k)
            total += math.exp(this - top)
            part += math.exp(this - top) if this <= seen + 1e-7 else 0.0
        return part / total
    seen = math.comb(c1, a1) * math.comb(n - c1, n1 - a1)
    ways, part, total = math.comb(c1, lo) * math.comb(n - c1, n1 - lo), 0, 0
    for k in range(lo, hi + 1):
        total += ways
        part += ways if ways <= seen else 0
        ways = ways * (c1 - k) * (n1 - k) // ((k + 1) * (n - c1 - n1 + k + 1))
    return part / total


def what_holds(a_paths, b_paths, tolerance=None, capture=None, frame=None, fit=None, deterministic=()):
    """(what holds, {metric: (guard line, "A", "B" or "both")}): the one door for what the header lines say about how a metric is judged
    (D-170, D-171, D-174). The first is {guard: its declaration}, ready for `judge`: for a metric the caller's own word, else what the
    files of both sides say alike (several files of a side are one word; of two fit bars the higher). The second names the metrics on
    which the sides do not agree and the caller says nothing: one side alone has a word, or the two differ. Whoever made one side's file
    would say how the other is judged: a wide tolerance passes anything, a fit, a capture or a frame takes a row out, and one run is
    enough for a deterministic metric."""
    def roles(spec):  # {metric: whose capture time it needs}; None: it is a capture metric itself, and never flagged
        out = {}
        for cap, ms in parse_capture(spec).items():
            out.setdefault(cap, set()).add(None)
            for m in ms:
                out.setdefault(m, set()).add(cap)
        return {m: frozenset(r) for m, r in out.items()}

    def named(spec):
        return dict.fromkeys({m.strip() for m in (spec.split(",") if isinstance(spec, str) else spec)} - {""}, True)
    read = {"tolerance": parse_tolerance, "capture": roles, "frame": parse_frame, "fit": parse_fit, "deterministic": named}
    own = {g: read[g](v) for g, v in (("tolerance", tolerance), ("capture", capture), ("frame", frame), ("fit", fit), ("deterministic", deterministic))}
    sides = []
    for paths in (a_paths, b_paths):
        sides.append(said := {g: {} for g in read})
        for head in (results.load(p)[0] for p in paths):
            for g, f in read.items():
                for m, word in f(head.get(g, "")).items():
                    if m not in own[g]:
                        said[g].setdefault(m, {})[word] = True
    holds, apart = {g: {} for g in read}, {}
    for g in read:
        a, b = (side[g] for side in sides)
        for m in sorted(a.keys() | b.keys()):
            words = {**a.get(m, {}), **b.get(m, {})}
            if g in ("tolerance", "frame"):  # two bars are nobody's word, on one side or on two
                for bar in words:
                    _agreed(holds[g], {m: bar}, g)
            if a.get(m) != b.get(m):
                holds[g].pop(m, None)
                apart[m] = (g, "both" if m in a and m in b else "A" if m in a else "B")
            elif g == "fit":
                for bar in words:
                    _add_fit(holds[g], m, *bar)
            elif g == "capture":
                holds[g][m] = frozenset().union(*words)
            elif g == "deterministic":
                holds[g][m] = True
        holds[g].update(own[g])
    caps, mine = {}, own["capture"]
    for m, by in holds["capture"].items():
        for cap in by:
            if cap is None:
                caps.setdefault(m, set())
            elif m in mine or None in mine.get(cap, (None,)):  # the caller may say of a file's capture metric that it is none
                caps.setdefault(cap, set()).add(m)
    return {**holds, "capture": caps, "deterministic": set(holds["deterministic"])}, apart


def header_capture(paths, given=None):
    """The capture part of `what_holds` for the files of one side alone (a name of the public API)."""
    return what_holds(paths, paths, capture=given)[0]["capture"]


def u_counts(n1, n2):
    """How many orderings of n1 + n2 distinct values give each U = 0..n1*n2: the coefficients of the Gaussian
    binomial [n1 + n2 choose n1], built one factor (1 - q^(n2 + i)) / (1 - q^i) at a time, exact integers."""
    c = [1] + [0] * (n1 * n2 + n1)
    for i in range(1, n1 + 1):
        for k in range(len(c) - 1, n2 + i - 1, -1):   # times (1 - q^(n2 + i))
            c[k] -= c[k - n2 - i]
        for k in range(i, len(c)):                     # divided by (1 - q^i): exact
            c[k] += c[k - i]
    return c[:n1 * n2 + 1]


_u_counts = functools.lru_cache(16)(u_counts)  # one table for all rows of these numbers of runs


def mwu_p(va, vb):
    """(p, exact): the two-sided Mann-Whitney U test of two samples (T-013, D-027). Exact from `u_counts` when no value
    repeats and no side has more than `EXACT_N`; otherwise the normal approximation with the tie and continuity corrections
    (exact False)."""
    n1, n2 = len(va), len(vb)
    both = sorted(list(va) + list(vb))
    first, rank = {}, {}
    for i, v in enumerate(both):
        first.setdefault(v, i)
        rank[v] = (first[v] + i) / 2 + 1   # the mean rank of a tied group
    u1 = sum(rank[v] for v in va) - n1 * (n1 + 1) / 2
    ties = Counter(both)
    if len(ties) == len(both) and max(n1, n2) <= EXACT_N:
        c = _u_counts(min(n1, n2), max(n1, n2))
        return min(1.0, 2 * sum(c[:int(min(u1, n1 * n2 - u1)) + 1]) / sum(c)), True
    n = n1 + n2
    var = n1 * n2 / 12 * ((n + 1) - sum(t ** 3 - t for t in ties.values()) / (n * (n - 1)))
    if var <= 0:
        return 1.0, False   # every value equal
    z = max(abs(u1 - n1 * n2 / 2) - 0.5, 0) / math.sqrt(var)
    return min(1.0, math.erfc(z / math.sqrt(2))), False


def p_text(va, vb):
    """`  p 0.0041` (`p~` when values tie or a side has over `EXACT_N`) where both sides have n >= P_MIN_N, else ""."""
    if len(va) < P_MIN_N or len(vb) < P_MIN_N:
        return ""
    p, exact = mwu_p(va, vb)
    return f"  {'p ' if exact else 'p~'} {p:.2g}"


def tolerance_text(kind, value):
    return f"{value * 100:g} %" if kind == "rel" else f"{value:g}"


def is_time(metric, unit):
    """A time metric gets the ms floor: by its unit; by name only when the file has no unit."""
    if unit:
        return unit == "ms"
    return metric.endswith(("t_image", "t_map", "t_change", "_step")) or "ms" in metric


def spread(v):
    v = sorted(v)
    q = lambda f: v[min(len(v) - 1, round(f * (len(v) - 1)))]  # noqa: E731
    return statistics.median(v), q(0.75) - q(0.25), q(0.95)


SE_EXACT = 200  # runs a side: up to here `median_se` sums the binomial terms; above, their normal curve (0.5 % off at most)


def median_se(values):
    """The standard error of the median from the runs themselves (Maritz and Jarrett 1978): the spread the median would have
    over runs drawn again from these. No normal shape assumed; an even n takes the mean of its two middle places. Many runs take
    the normal curve for the binomial one: its terms no longer fit a float from 1030 on, and 400 runs took a second."""
    v, n = sorted(values), len(values)
    if n <= SE_EXACT:
        above = lambda m, i: sum(math.comb(n, k) * (i / n) ** k * (1 - i / n) ** (n - k) for k in range(m, n + 1))  # noqa: E731
    else:
        curve = statistics.NormalDist().cdf
        above = lambda m, i: i / n if i in (0, n) else curve((i - m + 0.5) / math.sqrt(i * (1 - i / n)))  # noqa: E731
    tail = [[above(m, i) for i in range(n + 1)] for m in {(n + 1) // 2, n // 2 + 1}]
    w = [sum(t[i + 1] - t[i] for t in tail) / len(tail) for i in range(n)]
    mean = sum(a * x for a, x in zip(w, v))
    return math.sqrt(sum(a * (x - mean) ** 2 for a, x in zip(w, v)))


def sees(va, vb, floor):
    """The smallest true drift, in % of A's median, that D-009's rule flags with 90 % power on runs like these (C-10): its bar
    plus 1.28 standard errors. The errors: of the two medians, and of the larger IQR where that is the bar (1.166 IQR /
    sqrt(n) for one IQR of normal runs, 0.83 of it for the larger of two; twice, in these runs and in the next ones). Held against the rule by simulation (journal 0176):
    flagged in 88 to 93 % of fresh pairs; in 76 to 85 % when the runs fall in two groups, which `frame` is for. None when
    A's median is 0."""
    (ma, iqa, _), (_mb, iqb, _) = spread(va), spread(vb)
    if not ma:
        return None
    bar, iqr = max(abs(ma) * PCT / 100, floor), max(iqa, iqb)
    unsure = math.sqrt(2) * 0.83 * 1.166 * iqr / math.sqrt(min(len(va), len(vb))) if iqr > bar else 0.0
    return 100 * (max(bar, iqr) + Z90 * math.hypot(median_se(va), median_se(vb), unsure)) / abs(ma)


def _moved(va, vb, floor):
    """D-009's two bars on two lists: (the medians differ by more than max(5 % of A's, floor), by more than the larger IQR)."""
    (ma, iqa, _), (mb, iqb, _) = spread(va), spread(vb)
    return over(abs(mb - ma), max(abs(ma) * PCT / 100, floor), ma, mb), over(abs(mb - ma), max(iqa, iqb), ma, mb, *va, *vb)


def judge(a, b, skip=(), deterministic=(), tolerance=None, capture=None, frame=None, fit=None, alone=None):
    """Every row of two `load_side` results under D-009 / D-013 / D-019, as data: {metric, contender, cond, va,
    vb, det, tol, skipped, enough, comparable, flagged, mark} plus ma / iqa / pa / mb / iqb / pb / d / pct when
    both sides have values, `busy` = ((runs over the bar, runs read) or None for A, the same for B) where a run had other work
    beside it (D-143), and `sees` on a statistical row (the smallest drift in % it would flag 9 times in 10, None when
    under 5 runs a side; C-10). `compare()` formats these lines, `parity` reads them per metric: one rule, in one
    place. `capture` ({capture metric: {screen-time metrics}}, D-025) adds `cap` = (median A, median B) to a
    dependent row and marks it `cap ` when they differ by more than 3 ms, `cap?` when a side lacks it.
    The monitors' metrics (`probes.disturb.NAMES`, D-026; `probes.gpuload.NAMES`, D-029) and the corpus's cached share
    (`pagecache.NAMES`, D-141) are always skipped.
    `fit` ({metric: (fit metric, bar[, conditions])}, D-133, D-135) marks a screen time `fit ` when its contender's median fit is
    under the bar (under a declared condition, or any when none is named) on a
    side, `fit?` when a side lacks it, and adds `fit` = {metric, bar, a, b}; it comes before the capture.
    `frame` ({metric: period ms}, D-110) judges a screen time that falls on values a display frame apart by its
    groups and their shares (`frm `, `frm?`; the row's `frame` holds them).
    Of a deterministic metric and a tolerance in the sides themselves only what both have holds (D-174).
    `alone` (`what_holds`, D-170, D-171): a metric of which the two sides' files do not say the same is not judged, `bar?`.
    `mark` is what the text shows: FLAG, `iqr ` (over the bar, inside the spread), skip, `det `, `tol `, `fit `, `fit?`, `cap `,
    `cap?`, `frm `, `frm?`, `n<5`, four spaces (comparable, no flag), `only A` / `only B`."""
    da, ua = a[0], (a[3] if len(a) > 3 else {})
    db, ub = b[0], (b[3] if len(b) > 3 else {})
    det = set(deterministic) | ((a[4] if len(a) > 4 else set()) & (b[4] if len(b) > 4 else set()))
    given = parse_tolerance(tolerance)  # the caller's own word holds over what the files say, which have to agree on the rest
    of = [side[5] if len(side) > 5 else {} for side in (a, b)]
    tol = _agreed(_agreed({}, of[0], "tolerance", given), of[1], "tolerance", given)
    tol = {**{m: bar for m, bar in tol.items() if m in of[0] and m in of[1]}, **given}
    cap_map = parse_capture(capture)
    frm, fits = parse_frame(frame), parse_fit(fit)
    # the capture time is the instrument's, the foreign cores the box's (D-026): shown, never flagged
    skip = set(skip) | disturb.NAMES | gpuload.NAMES | pagecache.NAMES
    alone = {m: g for m, g in (alone or {}).items() if m not in skip}
    skip |= set(cap_map)
    dep = {m: cap for cap, ms in cap_map.items() for m in ms}
    rows = []
    busy_a, busy_b = disturb.busy_runs(da), disturb.busy_runs(db)
    for metric in sorted(set(da) | set(db)):
        for key in sorted(set(da.get(metric, {})) | set(db.get(metric, {}))):
            va, vb = da.get(metric, {}).get(key, []), db.get(metric, {}).get(key, [])
            contender, cond = key
            r = {"metric": metric, "contender": contender, "cond": cond, "va": va, "vb": vb, "det": metric in det,
                 "tol": tol.get(metric), "skipped": metric in skip, "enough": False, "comparable": False, "flagged": False,
                 "mark": ""}
            if metric not in skip and (busy_a.get(key, (0,))[0] or busy_b.get(key, (0,))[0]):
                r["busy"] = (busy_a.get(key), busy_b.get(key))
            rows.append(r)
            if not va or not vb:
                r["mark"] = "only A" if va else "only B"
                continue
            ma, iqa, pa = spread(va)
            mb, iqb, pb = spread(vb)
            d = mb - ma
            pct = d / ma * 100 if ma else 0.0
            r.update(ma=ma, iqa=iqa, pa=pa, mb=mb, iqb=iqb, pb=pb, d=d, pct=pct)
            if metric in alone:
                r.update(alone=alone[metric], mark="bar?")
                continue
            if (guard := fit_for(fits, metric, cond)):
                name, bar = guard
                fa, fb = (statistics.median(v) if v else None for v in (da.get(name, {}).get(key), db.get(name, {}).get(key)))
                r["fit"] = {"metric": name, "bar": bar, "a": fa, "b": fb}
                if fa is None or fb is None or under(min(fa, fb), bar):
                    r["mark"] = "fit?" if fa is None or fb is None else "fit "
                    continue
            if metric in dep:
                ca, cb = da.get(dep[metric], {}).get(key, []), db.get(dep[metric], {}).get(key, [])
                r["cap"] = (statistics.median(ca), statistics.median(cb)) if ca and cb else None
                if r["cap"] is None or over(abs(r["cap"][1] - r["cap"][0]), MS, *r["cap"]):
                    r["mark"] = "cap?" if r["cap"] is None else "cap "
                    continue
            if metric in tol:
                flag = not within(va, vb, *tol[metric]) and metric not in skip
                r.update(det=False, enough=True, comparable=metric not in skip, flagged=flag,
                         mark="FLAG" if flag else ("skip" if metric in skip else "tol "))
                continue
            if metric in det:
                flag = len(set(va) | set(vb)) > 1 and metric not in skip
                r.update(enough=True, comparable=metric not in skip, flagged=flag,
                         mark="FLAG" if flag else ("skip" if metric in skip else "det "))
                continue
            floor = MS if is_time(metric, ua.get(metric, "")) and is_time(metric, ub.get(metric, "")) else (CPU_PTS if metric.endswith("_cpu") else 0.0)
            enough = len(va) >= MIN_N and len(vb) >= MIN_N
            groups = frame_groups(va + vb, frm[metric]) if metric in frm else []
            if len(groups) > 2:
                r.update(frame={"period": frm[metric], "groups": groups}, mark="frm?")
                continue
            if len(groups) == 2:
                r.update(enough=enough, comparable=enough and metric not in skip)
                r["frame"] = fr = {"period": frm[metric], "groups": groups, "na": [], "nb": [], "ga": [], "gb": [],
                                   "moved": []}
                for lo, hi in groups:
                    ga, gb = [v for v in va if lo <= v <= hi], [v for v in vb if lo <= v <= hi]
                    fr["na"].append(len(ga))
                    fr["nb"].append(len(gb))
                    fr["ga"].append(statistics.median(ga) if ga else None)
                    fr["gb"].append(statistics.median(gb) if gb else None)
                    if ga and gb:
                        fr["moved"].append(all(_moved(ga, gb, floor)))
                fr["p"] = fisher_p(fr["na"][0], fr["na"][1], fr["nb"][0], fr["nb"][1])
                flag = enough and metric not in skip and (any(fr["moved"]) or round(fr["p"], 12) < SHARE_P)
                r.update(flagged=flag, mark="FLAG" if flag else ("skip" if metric in skip else "frm " if enough else "n<5"))
                continue
            if metric not in skip:
                r["sees"] = sees(va, vb, floor) if enough else None
            past, outside = _moved(va, vb, floor)
            past = past and enough and metric not in skip
            flag = past and outside
            r.update(enough=enough, comparable=enough and metric not in skip, flagged=flag,
                     mark=("FLAG" if flag else "iqr " if past else "skip" if metric in skip else "    " if enough else "n<5"))
    return rows


def compare(a, b, controls, skip=(), deterministic=(), informal=False, tolerance=None, capture=None, frame=None, fit=None, alone=None):
    """(lines, invalid lines, control lines, flagged, comparable rows) of two `load_side` results."""
    ia, ib = a[1], b[1]
    lines, flagged, comparable, drift = [], 0, 0, {}
    for r in judge(a, b, skip, deterministic, tolerance, capture, frame, fit, alone):
        metric, viewer, cond, mark = r["metric"], r["contender"], r["cond"], r["mark"]
        if mark in ("only A", "only B"):
            lines.append(f"  {metric:18} {viewer:9} {cond:12} only on side {mark[-1]}")
            continue
        va, vb, ma, mb, d, pct = r["va"], r["vb"], r["ma"], r["mb"], r["d"], r["pct"]
        if informal:
            comparable += len(va) >= MIN_N and len(vb) >= MIN_N   # unda 2026-10-11: n = 3 rows were counted
            lines.append(f"info {metric:18} {viewer:9} {cond:12} A {ma:8.1f} ({min(va):.1f}-{max(va):.1f}, n {len(va):2}) "
                         f"B {mb:8.1f} ({min(vb):.1f}-{max(vb):.1f}, n {len(vb):2})  {d:+7.1f} {pct:+6.1f} %{fit_text(r)}{busy_text(r)}")
            continue
        flagged += r["flagged"]
        comparable += r["comparable"]
        if mark == "bar?":
            lines.append(f"{mark} {metric:18} {viewer:9} {cond:12} A {ma:14.10g} (n {len(va):2}) B {mb:14.10g} (n {len(vb):2})  {pct:+6.1f} % "
                         f"({alone_text(r['alone'])})")
            continue
        if r["tol"]:
            lines.append(f"{mark} {metric:18} {viewer:9} {cond:12} A {ma:14.10g} (n {len(va):2}) B {mb:14.10g} (n {len(vb):2})  "
                         f"{d:+.3g} (tolerance {tolerance_text(*r['tol'])}: every value within it of every other){busy_text(r)}")
            continue
        if r["det"]:
            lines.append(f"{mark} {metric:18} {viewer:9} {cond:12} A {ma:8.3f} (n {len(va):2}) B {mb:8.3f} (n {len(vb):2})  "
                         f"{d:+.3f} (deterministic: any difference flags"
                         + (f"; its runs differ: {min(va + vb):.6g} to {max(va + vb):.6g})" if len(set(va + vb)) > 1 and not d else ")"))
            continue
        if viewer in controls and r["enough"]:
            drift.setdefault(metric, []).append(pct)
        cap = r.get("cap", False)
        capt = ("" if cap is False else "  (capture: none on a side)" if cap is None else
                f"  (capture A {cap[0]:.1f} B {cap[1]:.1f} ms" + (": moved over 3 ms, not judged)" if mark == "cap " else ")"))
        capt += frame_text(r.get("frame")) + fit_text(r) + busy_text(r)
        lines.append(f"{mark} {metric:18} {viewer:9} {cond:12} A {ma:8.1f} (iqr {r['iqa']:6.1f}, p95 {r['pa']:8.1f}, n {len(va):2}) "
                     f"B {mb:8.1f} (iqr {r['iqb']:6.1f}, p95 {r['pb']:8.1f}, n {len(vb):2})  {d:+7.1f} {pct:+6.1f} %"
                     f"{sees_text(r)}{p_text(va, vb)}{capt}")
    inv = [f"  invalid rows: {k} A {ia.get(k, 0)} B {ib.get(k, 0)}" for k in sorted(set(ia) | set(ib))]
    ctl = [f"  control drift {m}: " + ", ".join(f"{p:+.1f} %" for p in ps) for m, ps in sorted(drift.items())]
    return lines, inv, ctl, flagged, comparable


def alone_text(alone):
    where = "says one thing in side A's files and another in side B's" if alone[1] == "both" else f"stands in side {alone[1]}'s file alone"
    return f"`# {alone[0]}:` {where}: not judged; `--{alone[0]}` says what holds"


def busy_text(r):
    """`  (busy: A 1 of 10, B none read)` for a row some of whose runs had other work beside them (D-143), else ""."""
    if "busy" not in r:
        return ""
    return "  (busy: " + ", ".join(f"{side} " + (f"{n[0]} of {n[1]}" if n else "none read") for side, n in zip("AB", r["busy"])) + ")"


def sees_text(r):
    """`  sees 6.3 %`, or `  sees none` for a row that can flag nothing (C-10); "" where no statistical bar applies."""
    if "sees" not in r:
        return ""
    return "  sees none" if r["sees"] is None else f"  sees {r['sees']:.1f} %"


def power_line(rows):
    """One line over the statistical rows of `judge`: what a PASS covers (C-10), or "" without such rows."""
    able = sorted(r["sees"] for r in rows if r.get("sees") is not None)
    none = sum(1 for r in rows if "sees" in r and r["sees"] is None)
    if not able and not none:
        return ""
    out = f"  a drift it would flag 9 times in 10: from {able[0]:.1f} % (best row), {statistics.median(able):.1f} % (middle), " \
          f"{able[-1]:.1f} % (worst), {len(able)} rows" if able else "  no row can flag a drift"
    return out + (f"; {none} rows see none (under {MIN_N} runs a side, or a median of 0)" if none else "")


def frame_text(fr):
    """A frame row's note (D-110): the groups' medians and runs per side, and the shares' Fisher p."""
    if not fr:
        return ""
    if "p" not in fr:
        return f"  (frame {fr['period']:g} ms: {len(fr['groups'])} groups, not judged)"
    med = lambda ms: "/".join("-" if m is None else f"{m:.1f}" for m in ms)  # noqa: E731
    return (f"  (frame {fr['period']:g} ms: groups A {med(fr['ga'])} B {med(fr['gb'])}, runs A {fr['na'][0]}+{fr['na'][1]} "
            f"B {fr['nb'][0]}+{fr['nb'][1]}, shares p {fr['p']:.2g}" +
            ("; a group moved" if any(fr["moved"]) else "") + ")")


def manifest_of(csv_path):
    """`<stem>.manifest.json` beside the CSV; for a converted `<stem>.long.csv` (`results.write_long`, unda's
    `bench.py --long`) the batch's own `<stem>.manifest.json` when the long one has none. A file that holds no JSON object
    is no manifest."""
    stem = str(Path(csv_path).with_suffix(""))
    for p in [Path(stem + ".manifest.json")] + ([Path(stem[:-5] + ".manifest.json")] if stem.endswith(".long") else []):
        if p.exists():
            doc = clean.parsed(p.read_text())
            return clean.lined(doc) if isinstance(doc, dict) else None
    return None


def flat(d, prefix=""):
    """The manifest as "a.b.c": value for the rig differences. `start` / `end` hold what changes during a run (times,
    load, temperatures) and are skipped, except their `cpu` block: the governor, energy preference, driver, boost and
    online CPUs are the rig (2026-10-14: performance against powersave never showed)."""
    out = {}
    for k, v in (d or {}).items():
        if k in ("start", "end") and isinstance(v, dict) and isinstance(v.get("cpu"), dict):
            out.update(flat(v["cpu"], f"{prefix}{k}.cpu."))
            continue
        if k in ("start", "end", "command", "log", "top_cpu_processes"):
            continue
        if isinstance(v, dict):
            out.update(flat(v, f"{prefix}{k}."))
        else:
            out[f"{prefix}{k}"] = json.dumps(v) if isinstance(v, list) else str(v)
    return out


BUILD_ID = re.compile(r"-g[0-9a-f]{7,}\b|\b[0-9a-f]{7,40}\b|\bv?\d+\.\d+\.\d+")


def box_json_of(csv_path, levels=6):
    """The nearest `out/box.json` above the CSV: a fetch puts the run's box record at `<dest>/out/box.json` and the
    results under `<dest>/<consumer>/...`."""
    for d in list(Path(csv_path).resolve().parents)[:levels]:
        if (d / "out" / "box.json").is_file():
            doc = clean.parsed((d / "out" / "box.json").read_text())
            return clean.lined(doc) if isinstance(doc, dict) else None
    return None


def build_of(paths, key=None):
    """(build, source) of one side, or (None, None): the CSV's `# KEY:` line when it names a commit or a version (a
    `dev` build does not), else the manifest's `tested.describe` when git or the fleet gave one,
    else `box.json`'s `tested_describe` (the payload's HEAD: a step that built another commit names it in its own log)."""
    p = paths[0]
    if key:
        v = results.load(p)[0].get(key)
        if v and BUILD_ID.search(v):
            return v, f"# {key}:"
    tested = (manifest_of(p) or {}).get("tested")
    d = tested.get("describe") if isinstance(tested, dict) else None
    if d and not str(d).startswith("?"):
        return d, "manifest tested.describe"
    d = (box_json_of(p) or {}).get("tested_describe")
    if d:
        return d, "box.json tested_describe (the payload's HEAD)"
    return None, None


def build_line(a_paths, b_paths, key=None):
    """`  build: A  ->  B` among the rig differences, `<- DIFFERENT BUILDS` when both are known and differ
    (2026-10-17: one night's 91b5d38 was compared with d98a083 as one build)."""
    (a, sa), (b, sb) = build_of(a_paths, key), build_of(b_paths, key)
    if a is None and b is None:
        return "  build: unknown on both sides" + ("" if key else " (--build-header KEY reads a CSV header line)"), False
    text = f"  build: {a or 'unknown'} ({sa or '-'})  ->  {b or 'unknown'} ({sb or '-'})"
    if a is None or b is None:
        return text + "  <- one side unknown", False
    if sa.startswith("box.json") or sb.startswith("box.json"):
        # The payload's HEAD proves nothing either way: two runs of 2026-10-17 built d98a083 and 91b5d38 from
        # their own archives under one payload (both read ade22d1), and 2026-10-16 read d98a083 for the same d98a083.
        return text + "  <- not judged: box.json names the payload's HEAD, not what a step built", False
    differ = a != b
    return text + ("  <- DIFFERENT BUILDS" if differ else ""), differ


def compiler_lines(a_paths, b_paths):
    """`  compilers: A  ->  B  <- DIFFERENT COMPILERS` for the tested binary and for each contender's build that both
    manifests name (D-157; 2026-11-16: a program built by rustc 1.100.0 was compared with one by 1.99.1, and nothing said so).
    A side that does not record them is not judged. -> (lines, whether any differs)."""
    def of(p):
        m = manifest_of(p) or {}
        every = {"tested": m.get("tested") or {}, **{f"build {k}": v for k, v in (m.get("builds") or {}).items()}}
        return {k: v["compilers"] for k, v in every.items() if isinstance(v, dict) and "compilers" in v}
    a, b = of(a_paths[0]), of(b_paths[0])
    out, differ = [], False
    for k in sorted(set(a) | set(b)):
        if a.get(k) == b.get(k):
            continue
        x, y = (("; ".join(s[k]) or "none named") if k in s else "not recorded" for s in (a, b))
        known = k in a and k in b
        differ |= known
        out.append(f"  compilers ({k}): {x}  ->  {y}  <- " + ("DIFFERENT COMPILERS" if known else "one side unknown"))
    return out, differ


def manifest_diff(a_paths, b_paths):
    ma, mb = manifest_of(a_paths[0]), manifest_of(b_paths[0])
    if not ma or not mb:
        return ["  (no manifest beside the " + ("A" if not ma else "B") + " results)"]
    fa, fb = flat(ma), flat(mb)
    return [f"  {k}: {fa.get(k, '-')}  ->  {fb.get(k, '-')}" for k in sorted(set(fa) | set(fb))
            if fa.get(k) != fb.get(k) and not k.endswith(".compilers")] or ["  none"]  # those have their own line


def selftest():
    import csv
    import random
    import tempfile
    rng = random.Random(7)
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for side, shift in (("a", 0.0), ("b", 0.0), ("c", 30.0)):
            p = Path(d) / f"{side}.csv"
            with open(p, "w", newline="") as fh:
                fh.write("# date: test\n")
                w = csv.writer(fh)
                w.writerow(results.FIELDS)
                for viewer, base in (("blik", 200.0), ("swayimg", 90.0)):
                    for run in range(10):
                        v = base + rng.gauss(0, 2) + (shift if viewer == "blik" else 0)
                        w.writerow([viewer, "1", "warm", "open_t_image", "ms", run, f"{v:.1f}", "yes", ""])
            paths.append(str(p))
        _, _, _, same, _ = compare(load_side([paths[0]]), load_side([paths[1]]), {"swayimg"})
        _, _, ctl, moved, _ = compare(load_side([paths[0]]), load_side([paths[2]]), {"swayimg"})
        assert same == 0, f"two draws of the same numbers flagged {same}"
        assert moved == 1, f"blik +30 ms not flagged once: {moved}"
        assert ctl and abs(float(ctl[0].split(": ")[1].split()[0])) < 5, ctl
    clean.say("compare selftest: ok (same numbers: 0 flags; blik +30 ms: 1 flag; control steady)")
    return 0


def report(a_paths, b_paths, controls=(), skip=(), deterministic=(), informal=False, tolerance=None, capture=None,
           build_header=None, frame=None, fit=None):
    """{status: PASS | FAIL | NOT COMPARABLE | INFORMAL, flagged, comparable, builds_differ, text}: one compare, as
    chunks.py records it and main() prints it."""
    controls, skip = set(controls), set(skip)
    holds, alone = what_holds(a_paths, b_paths, tolerance, capture, frame, fit, deterministic)
    cap, frm, fits = holds["capture"], holds["frame"], holds["fit"]
    own = parse_tolerance(tolerance)
    a, b = load_side(a_paths, own), load_side(b_paths, own)
    lines, inv, ctl, flagged, comparable = compare(a, b, controls, skip, informal=informal, alone=alone, **holds)
    unsaid = any(line.startswith("bar?") for line in lines)
    status = "INFORMAL" if informal else "FAIL" if flagged else "PASS" if comparable and not unsaid else "NOT COMPARABLE"
    out = [f"A: {clean.line(', '.join(Path(p).name for p in a_paths))}", f"B: {clean.line(', '.join(Path(p).name for p in b_paths))}",
           ("informal: medians with each side's min-max, nothing flagged (D-013)" if informal else
            f"threshold: over max({PCT:.0f} %, {MS:.0f} ms) for ms metrics, {PCT:.0f} % otherwise, AND over the larger IQR "
            f"(else `iqr`); flagged only with n >= {MIN_N} both sides; deterministic metrics: any difference; "
            f"tolerance metrics: every value within the bar of every other (D-019)" +
            (f"; screen times whose probe capture moved over {MS:.0f} ms: `cap `, not judged (D-025)" if cap else "") +
            ("; screen times whose contender's fit is under its bar: `fit `, not judged (D-133)" if fits else "") +
            (f"; frame metrics ({', '.join(sorted(frm))}): each frame group by the bar, the shares by Fisher's exact "
             f"p < {SHARE_P}, `frm ` (D-110)" if frm else "") +
            (f"; `p`: Mann-Whitney at n >= {P_MIN_N} both sides, shown only (D-027); `sees`: the smallest true drift the row "
             "would flag 9 times in 10 (C-10)" if not informal else ""))]
    if skip:
        out.append(f"never flagged (--skip): {', '.join(sorted(skip))}")
    out += [""] + lines
    out += ["", "controls (" + (", ".join(sorted(controls)) or "none given") + "):"] + (ctl or ["  none with n >= 5"])
    if inv:
        out += ["", "invalid rows:"] + inv
    build, differ = build_line(a_paths, b_paths, build_header)
    comp, comp_differ = compiler_lines(a_paths, b_paths)
    out += ["", "rig differences (manifests):", build] + comp + manifest_diff(a_paths, b_paths)
    if any("(busy: " in line for line in lines):
        out += ["", f"busy runs: {disturb.BUSY_WHY}"]
    rows = sum(1 for line in lines if "only on side" not in line)
    power = "" if informal else power_line(judge(a, b, skip, alone=alone, **holds))
    out += ["", f"{comparable} of {rows} rows comparable (n >= {MIN_N} both sides)"] + ([power.strip()] if power else [])
    out += [f"{flagged} flagged -> {status}"]
    if differ:
        out.append("two builds: a before / after compare of the code, not a rerun of one build")
    if comp_differ:
        out.append("two compilers: a difference may be the compiler's, not the code's")
    return {"status": status, "flagged": flagged, "comparable": comparable, "builds_differ": differ,
            "compilers_differ": comp_differ,
            "text": clean.lines(out) + "\n"}


@clean.verdict
def main(argv):
    if argv == ["--selftest"]:
        return selftest()
    controls = set()
    if "--controls" in argv:
        i = argv.index("--controls")
        controls = set(argv[i + 1].split(","))
        argv = argv[:i] + argv[i + 2:]
    skip = set()
    if "--skip" in argv:
        i = argv.index("--skip")
        skip = set(argv[i + 1].split(",")) - {""}
        argv = argv[:i] + argv[i + 2:]
    det = set()
    if "--deterministic" in argv:
        i = argv.index("--deterministic")
        det = set(argv[i + 1].split(",")) - {""}
        argv = argv[:i] + argv[i + 2:]
    tol = None
    if "--tolerance" in argv:
        i = argv.index("--tolerance")
        tol = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    cap = None
    if "--capture" in argv:
        i = argv.index("--capture")
        cap = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    frame = None
    if "--frame" in argv:
        i = argv.index("--frame")
        frame = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    fit = None
    if "--fit" in argv:
        i = argv.index("--fit")
        fit = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    key = None
    if "--build-header" in argv:
        i = argv.index("--build-header")
        key = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    informal = "--informal" in argv
    argv = [a for a in argv if a != "--informal"]
    if "--" not in argv:
        clean.say(__doc__)
        return 2
    i = argv.index("--")
    r = report(argv[:i], argv[i + 1:], controls, skip, det, informal, tol, cap, key, frame, fit)
    clean.say(r["text"], end="")
    return {"PASS": 0, "FAIL": 1, "NOT COMPARABLE": 3, "INFORMAL": 4}[r["status"]]


def verdict(a_paths, b_paths, controls=(), skip=(), deterministic=(), tolerance=None):
    """(flagged count, the full text); `report()` also says PASS / FAIL / NOT COMPARABLE / INFORMAL."""
    r = report(a_paths, b_paths, controls, skip, deterministic, tolerance=tolerance)
    return r["flagged"], r["text"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
