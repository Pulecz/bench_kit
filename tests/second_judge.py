# SPDX-License-Identifier: GPL-3.0-or-later
"""C-2, T-028: a second judge, written from the text "The judge in words" in DESIGN 10 and not from `compare.py`.

It shares no code with the kit: its own CSV reader, exact fractions of the printed decimals in place of floats, and
other algorithms for the tests (pairs counted one by one for U, the Mann-Whitney recurrence or every ordering for its
distribution, whole-number weights for Fisher). `tests/test_judge.py` asks both judges the same 10,000 rows.

The weakness: the session that wrote it had read `compare.py`. The method is independent, the author is not.
"""
from fractions import Fraction
from functools import lru_cache
from itertools import combinations
from statistics import NormalDist

FOREIGN = {"foreign_own_l3_mean", "foreign_own_l3_peak", "foreign_other_l3_mean", "foreign_other_l3_peak",
           "ours_gpu_mean", "foreign_gpu_mean", "foreign_gpu_peak", "gpu_busy_mean", "unattributed_gpu_mean",
           "foreign_vram_mib", "gpu_vram_used_mib"}


class Side:
    """One side's CSV files, pooled."""

    def __init__(self, paths):
        self.values, self.empty, self.unit = {}, {}, {}
        self.capture, self.tolerance, self.frame, self.fit, self.fixed = {}, {}, {}, {}, set()
        for path in paths:
            names = None
            for line in open(path).read().splitlines():
                if line.startswith("#"):
                    key, _, rest = line[1:].partition(":")
                    self.declare(key.strip(), rest.strip())
                    continue
                cells = line.split(",")
                if names is None:
                    names = cells
                    continue
                r = dict(zip(names, cells))
                if r["unit"]:
                    self.unit[r["metric"]] = r["unit"]
                if r["condition"] == "calibrate":
                    continue
                key = (r["metric"], r["contender"], r["condition"])
                if r["valid"].strip().lower() in ("yes", "1", "true") and r["value"] != "":
                    self.values.setdefault(key, []).append(Fraction(r["value"]))
                else:
                    self.empty[key] = self.empty.get(key, 0) + 1

    def declare(self, key, rest):
        if key == "deterministic":
            self.fixed |= set(rest.replace(" ", "").split(","))
        elif key == "tolerance":
            for item in rest.replace(" ", "").split(","):
                metric, size = item.split("=")
                self.tolerance[metric] = (Fraction(size.rstrip("%")), size.endswith("%"))
        elif key == "fit":
            for part in rest.split(";"):
                head, metrics = part.split(":")
                name, bar = head.split()
                for m in metrics.split(","):
                    self.fit[m.strip()] = (name, max(Fraction(bar), self.fit.get(m.strip(), (name, 0))[1]))
        elif key in ("capture", "frame"):
            for part in rest.replace(" ", "").split(";"):
                head, metrics = part.split(":")
                for m in metrics.split(","):
                    if key == "capture":
                        self.capture[m] = head
                    else:
                        self.frame[m] = Fraction(head)


def median(values):
    v = sorted(values)
    return (v[(len(v) - 1) // 2] + v[len(v) // 2]) / 2


def at_rank(values, share):
    v = sorted(values)
    position = share * (len(v) - 1)
    down = position.numerator // position.denominator
    rest = position - down
    up = rest > Fraction(1, 2) or (rest == Fraction(1, 2) and down % 2 == 1)
    return v[down + up]


def iqr(values):
    return at_rank(values, Fraction(3, 4)) - at_rank(values, Fraction(1, 4))


def floor_of(metric, unit):
    if unit == "ms" or (not unit and (metric.endswith(("t_image", "t_map", "t_change", "_step")) or "ms" in metric)):
        return Fraction(3)
    return Fraction(1, 2) if metric.endswith("_cpu") else Fraction(0)


def moved(a, b, floor):
    """(over the first bar, over the larger IQR) for two lists."""
    shift = abs(median(b) - median(a))
    return shift > max(abs(median(a)) / 20, floor), shift > max(iqr(a), iqr(b))


def fisher(a_low, a_high, b_low, b_high):
    """Two-sided Fisher p as a fraction: of all ways to deal the runs to the sides, the tables no likelier than this."""
    low, high, side_a = a_low + b_low, a_high + b_high, a_low + a_high

    def ways(k):  # A gets k of the low runs
        return choose(low, k) * choose(high, side_a - k)
    table = [ways(k) for k in range(side_a + 1)]
    return Fraction(sum(w for w in table if w <= ways(a_low)), sum(table))


@lru_cache(None)
def choose(n, k):
    if k < 0 or k > n:
        return 0
    return 1 if k in (0, n) else choose(n - 1, k - 1) + choose(n - 1, k)


def disputed(a, b, skip=()):
    """The metrics of which the two sides' files do not say the same."""
    def word(side, m):
        return [d.get(m) for d in (side.tolerance, side.frame, side.fit, side.capture)] + [m in side.capture.values(), m in side.fixed]
    measured = {key[0] for side in (a, b) for d in (side.values, side.empty) for key in d}
    return {m for m in measured - set(skip) - FOREIGN if word(a, m) != word(b, m)}


def judge(a, b, skip=()):
    """Two `Side`s -> {(metric, contender, condition): {verdict, flagged, comparable, na, nb}}."""
    apart = disputed(a, b, skip)
    skip = set(skip) | FOREIGN | set(a.capture.values()) & set(b.capture.values())
    capture, frame = {**a.capture, **b.capture}, {**a.frame, **b.frame}
    tolerance, fixed = {**a.tolerance, **b.tolerance}, a.fixed | b.fixed
    fit = {m: max(side.fit[m] for side in (a, b) if m in side.fit) for m in set(a.fit) | set(b.fit)}
    out = {}
    for key in set(a.values) | set(b.values):
        metric, who, cond = key
        va, vb = a.values.get(key), b.values.get(key)
        r = out[key] = {"flagged": False, "comparable": False, "na": len(va or ()), "nb": len(vb or ())}

        def say(verdict, judged=True, r=r, skipped=metric in skip):
            r["comparable"] = judged and not skipped
            r["flagged"] = verdict == "FLAG" and not skipped
            r["verdict"] = "skip" if skipped and (judged or verdict == "few") else verdict
        if not va or not vb:
            say("only A" if va else "only B", False)
            continue
        if metric in apart:
            say("unsaid", False)
            continue
        if metric in fit:
            shown = [side.values.get((fit[metric][0], who, cond)) for side in (a, b)]
            if not all(shown):
                say("no fit", False)
                continue
            if min(map(median, shown)) < fit[metric][1]:
                say("wrong picture", False)
                continue
        if metric in capture:
            ca, cb = a.values.get((capture[metric], who, cond)), b.values.get((capture[metric], who, cond))
            if not ca or not cb:
                say("no capture", False)
                continue
            if abs(median(ca) - median(cb)) > 3:
                say("capture moved", False)
                continue
        if metric in tolerance:
            size, percent = tolerance[metric]
            bar = abs(median(va)) * size / 100 if percent else size
            say("FLAG" if max(va + vb) - min(va + vb) > bar else "same")
            continue
        if metric in fixed:
            say("same" if len(set(va + vb)) == 1 else "FLAG")
            continue
        floor = min(floor_of(metric, side.unit.get(metric, "")) for side in (a, b))
        enough = min(len(va), len(vb)) >= 5
        if metric in frame:
            low = min(va + vb)
            number = [int((v - low) / frame[metric] + Fraction(1, 2)) for v in va + vb]
            if len(set(number)) > 2:
                say("many frames", False)
                continue
            if len(set(number)) == 2:
                if not enough:
                    say("few", False)
                    continue
                last = max(number)
                a0 = [v for v, k in zip(va, number) if k != last]
                a1 = [v for v, k in zip(va, number) if k == last]
                b0 = [v for v, k in zip(vb, number[len(va):]) if k != last]
                b1 = [v for v, k in zip(vb, number[len(va):]) if k == last]
                shifted = any(x and y and all(moved(x, y, floor)) for x, y in ((a0, b0), (a1, b1)))
                say("FLAG" if shifted or fisher(len(a0), len(a1), len(b0), len(b1)) < Fraction(1, 20) else "same frames")
                continue
        if not enough:
            say("few", False)
            continue
        over, outside = moved(va, vb, floor)
        say("FLAG" if over and outside else "inside the spread" if over else "same")
    return out


def parity(pairs, skip=()):
    """[(a_paths, b_paths)] -> ({metric: status}, the whole)."""
    flagged, comparable, seen, named, apart, judged = set(), set(), set(), set(skip) | FOREIGN, set(), set()
    for a_paths, b_paths in pairs:
        a, b = Side(a_paths), Side(b_paths)
        skipped = named | set(a.capture.values()) & set(b.capture.values())
        apart |= disputed(a, b, skip)
        for (metric, _, _), r in judge(a, b, skip).items():
            if r["verdict"] in ("only A", "only B") and metric in skipped:
                continue
            seen.add(metric)
            judged |= {metric} - skipped
            flagged |= {metric} if r["flagged"] else set()
            comparable |= {metric} if r["comparable"] else set()
        missing = {key[0] for key in set(a.empty) | set(b.empty)
                   if key[0] not in skipped and key not in a.values and key not in b.values}
        seen |= missing
        judged |= missing
    per = {m: "SKIP" if m in named else "FAIL" if m in flagged else "NOT COMPARABLE" if m in apart else "SKIP" if m not in judged
           else "PASS" if m in comparable else "NOT COMPARABLE" for m in seen | apart}
    said = set(per.values()) - {"SKIP"}
    return per, "FAIL" if "FAIL" in said else "PASS" if said == {"PASS"} else "NOT COMPARABLE"


def u_of(va, vb):
    """The smaller U: pairs won by a side, a tied pair a half to each."""
    won = sum(Fraction(1) if x > y else Fraction(1, 2) if x == y else Fraction(0) for x in va for y in vb)
    return min(won, len(va) * len(vb) - won)


@lru_cache(None)
def orderings(u, m, n):
    """Orderings of m and n distinct values with U = u (Mann and Whitney's recurrence: whose value is the largest)."""
    if u < 0:
        return 0
    if m == 0 or n == 0:
        return int(u == 0)
    return orderings(u - n, m - 1, n) + orderings(u, m, n - 1)


def mann_whitney(va, vb):
    """(p, exact)."""
    m, n, u = len(va), len(vb), u_of(va, vb)
    pool = list(va) + list(vb)
    if len(set(pool)) == len(pool) and max(m, n) <= 100:
        low = sum(orderings(k, m, n) for k in range(int(u) + 1))
        return min(1.0, float(2 * Fraction(low, choose(m + n, m)))), True
    total = m + n
    ties = sum(pool.count(v) ** 3 - pool.count(v) for v in set(pool))
    variance = Fraction(m * n, 12) * (total + 1 - Fraction(ties, total * (total - 1)))
    if variance == 0:
        return 1.0, False
    z = max(Fraction(m * n, 2) - u - Fraction(1, 2), 0) / Fraction(float(variance) ** 0.5)
    return min(1.0, 2 * NormalDist().cdf(-float(z))), False


def mann_whitney_by_hand(va, vb):
    """The exact p with no formula: every way to deal the pooled distinct values to the sides."""
    pool, u = list(va) + list(vb), u_of(va, vb)
    hits = every = 0
    for pick in combinations(range(len(pool)), len(va)):
        every += 1
        chosen = set(pick)
        won = sum(pool[i] > pool[j] for i in pick for j in range(len(pool)) if j not in chosen)
        hits += won <= u
    return min(1.0, 2 * hits / every)
