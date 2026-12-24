# SPDX-License-Identifier: GPL-3.0-or-later
"""C-2 (T-028): `compare.judge`, `parity.verdict`, `mwu_p` and `fisher_p` against tests/second_judge.py, which is
written from DESIGN 10's "The judge in words" in exact fractions: the same verdict on every one of 10,000 seeded
rows, and on a real parity run."""
import gzip
import os
import random
import shutil
import unittest

from bench_kit import compare, parity
from tests import common, second_judge as second
from tests.common import REPO, tmpdir

SEED = int(os.environ.get("BENCH_KIT_JUDGE_SEED", "20261217"))
ROWS = 10000
# the mark compare.py prints -> the second judge's words
WORDS = {"FLAG": "FLAG", "iqr ": "inside the spread", "    ": "same", "tol ": "same", "det ": "same", "skip": "skip",
         "cap ": "capture moved", "cap?": "no capture", "frm?": "many frames", "frm ": "same frames", "fit ": "wrong picture", "fit?": "no fit", "n<5": "few",
         "only A": "only A", "only B": "only B", "bar?": "unsaid"}
METRICS = (("open_t_image", "ms"), ("next_step", "ms"), ("idle_cpu", "%"), ("load_cpu", ""), ("rss", "kB"), ("wall", "s"),
           ("last_t_map", ""), ("decode_ms", ""), ("items", ""), ("energy", "J"), ("ratio", "x"), ("foreign_gpu_mean", "share"),
           ("capture_ms", "ms"), ("shown", "ratio"))
HEAD = "contender,version,condition,metric,unit,run,value,valid,note\n"


def tearDownModule():
    common.check_left()


def numbers(rng, metric):
    """Two sides' values for one row, as printed decimals: small n, ties, zeros, shifts at and around every bar."""
    if metric == "shown":  # a fit: the right picture, one at or beside the bar, a wrong one
        return *([f"{min(1, centre + rng.choice((0, 0, 0, -0.001, 0.001))):.3f}" for _ in range(rng.choice((1, 2, 5, 6, 9)))]
                 for centre in (rng.choice((1, 1, 1, 1, 0.95, 0.951, 0.949, 0.9, 0.3)) for _ in "ab")), 0
    places = rng.choice((0, 0, 1, 1, 2, 3))
    base = rng.choice((0, 0.2, 3, 20, 60, 60, 100, 100, 1000, -40))
    if rng.random() < 0.3:
        base = round(rng.uniform(0, 400), places)
    noise = rng.choice((0, 0, 0.1, 0.5, 1, 3, base * 0.02, base * 0.1))
    floor = 3 if metric in ("open_t_image", "next_step", "last_t_map", "decode_ms") else 0.5 if metric.endswith("_cpu") else 0
    bar = max(abs(base) * 0.05, floor)
    shift = rng.choice((0, 0, bar, bar, -bar, bar * 1.02, bar * 0.98, bar * 2, -bar * 3, noise))
    na, nb = (rng.choice((0, 1, 2, 4, 5, 5, 6, 7, 8, 9, 11, 12, 15, 18)) for _ in "ab")
    if metric in ("ratio", "energy"):
        shift, noise = rng.choice((0, 0, 0, 0.001, shift)), rng.choice((0, 0, 0, 0.001))
        places = 3
    step = rng.choice((5.71, 17.33)) if metric == "next_step" else 0
    share, frames = [rng.random(), rng.random()], rng.choice((1, 2, 2, 2, 3))

    def side(i, n, up):
        out = []
        for _ in range(n):
            k = sum(rng.random() < share[i] for _ in range(frames - 1)) if step else 0
            out.append(f"{base + up + k * step + rng.uniform(-noise, noise):.{places}f}")
        return out
    return side(0, na, 0), side(1, nb, shift), step


def write_pair(rng, d, i, rows):
    """One pair of CSVs with `rows` verdict rows and random declarations -> (a paths, b paths, skip)."""
    heads, text = [], [[], []]
    if rng.random() < 0.6:
        heads.append("# capture: capture_ms: open_t_image, last_t_map\n")
    if rng.random() < 0.6:
        heads.append(f"# fit: shown {rng.choice(('0.95', '0.95', '0.9'))}: open_t_image, decode_ms\n")
    if rng.random() < 0.6:
        heads.append("# deterministic: ratio\n")
    if rng.random() < 0.6:
        heads.append(f"# tolerance: energy={rng.choice(('0.001', '0.5%', '0', '2'))}\n")
    period = rng.choice((5.71, 17.33))
    if rng.random() < 0.7:
        heads.append(f"# frame: {period}: next_step\n")
    skip = ["rss"] if rng.random() < 0.3 else []
    for k in range(rows):
        metric, unit = METRICS[k % len(METRICS)]
        who, cond = f"c{k // len(METRICS) // 2}", ("warm", "cold", "calibrate")[(k // len(METRICS)) % 2 if rng.random() < 0.97 else 2]
        for side, values in zip(text, numbers(rng, metric)[:2]):
            for run, v in enumerate(values):
                ok = rng.random()
                side.append(f"{who},1,{cond},{metric},{unit},{run},{'' if ok > 0.995 else v},{'no' if ok < 0.01 else 'yes'},\n")
    paths = []
    other = [h.replace(": open_t_image, ", ": ") if rng.random() < 0.05 else h for h in heads if rng.random() > 0.05]  # now and then side B says less
    for name, lines, said in zip("ab", text, rng.sample((heads, other), 2)):
        rng.shuffle(lines)
        paths.append(d / f"{i}{name}.csv")
        paths[-1].write_text("".join(said) + HEAD + "".join(lines))
    return [paths[0]], [paths[1]], skip


def both_judges(a, b, skip):
    """Every row of a pair by both judges: [(key, compare.py's row in the second judge's words, the second's row)]."""
    holds, alone = compare.what_holds(a, b)
    first = {(r["metric"], r["contender"], r["cond"]): r
             for r in compare.judge(compare.load_side(a), compare.load_side(b), skip, alone=alone, **holds)}
    other = second.judge(second.Side(a), second.Side(b), skip)
    assert set(first) == set(other), set(first) ^ set(other)
    return [(k, {"verdict": WORDS[r["mark"]], "flagged": r["flagged"], "comparable": r["comparable"], "na": len(r["va"]),
                 "nb": len(r["vb"])}, {x: other[k][x] for x in ("verdict", "flagged", "comparable", "na", "nb")}, r)
            for k, r in sorted(first.items())]


class SecondJudge(unittest.TestCase):
    def test_ten_thousand_rows(self):
        rng, d, seen, words, wrong = random.Random(SEED), tmpdir(), 0, {}, []
        try:
            pairs, i = [], 0
            while seen < ROWS:
                a, b, skip = write_pair(rng, d, i, 52)
                pairs.append((a, b, skip))
                i += 1
                for key, mine, other, r in both_judges(a, b, skip):
                    seen += 1
                    words[mine["verdict"]] = words.get(mine["verdict"], 0) + 1
                    if mine != other:
                        wrong.append(f"pair {i - 1} {key}: compare.py {mine}, the second judge {other}; A {r['va']} B {r['vb']}")
            for k in range(0, len(pairs) - 2, 3):  # parity over three pairs at a time, the options of the first
                group = [(a, b) for a, b, _ in pairs[k:k + 3]]
                per = parity.verdict(group, skip=pairs[k][2])
                statuses, whole = second.parity(group, skip=pairs[k][2])
                if ({m: v["status"] for m, v in per.items()}, parity.status(per)) != (statuses, whole):
                    wrong.append(f"pairs {k}-{k + 2}: parity {parity.status(per)} against {whole}: "
                                 + str({m: (v['status'], statuses.get(m)) for m, v in per.items() if v["status"] != statuses.get(m)}))
            self.assertEqual(wrong[:5], [], f"{len(wrong)} of {seen} rows differ (seed {SEED})")
            few = {w: n for w, n in words.items() if n < 25}
            self.assertEqual((set(WORDS.values()) - set(words), few), (set(), {}), "a verdict the cases do not reach")
        finally:
            shutil.rmtree(d)

    def test_medians_iqrs_and_p95(self):
        rng = random.Random(SEED)
        for n in list(range(1, 45)) * 5:
            text = [f"{rng.uniform(-50, 400):.{rng.choice((0, 1, 3))}f}" for _ in range(n)]
            v = [second.Fraction(t) for t in text]
            for got, want in zip(compare.spread([float(t) for t in text]),
                                 (second.median(v), second.iqr(v), second.at_rank(v, second.Fraction(19, 20)))):
                self.assertAlmostEqual(got, float(want), places=9, msg=f"n {n}: {text}")

    def test_the_tests_p_values(self):
        rng = random.Random(SEED)
        for case in range(600):
            na, nb = rng.randint(1, 18), rng.randint(1, 18)
            places = rng.choice((0, 1, 6))
            a, b = ([f"{rng.gauss(20 + up, 3):.{places}f}" for _ in range(n)] for n, up in ((na, 0), (nb, rng.choice((0, 1, 4)))))
            p, exact = compare.mwu_p([float(x) for x in a], [float(x) for x in b])
            want, want_exact = second.mann_whitney([second.Fraction(x) for x in a], [second.Fraction(x) for x in b])
            self.assertEqual(exact, want_exact, (a, b))
            self.assertAlmostEqual(p, want, places=9, msg=f"{a} {b}")
            if exact and na + nb <= 12 and case % 3 == 0:  # no formula at all: every ordering
                self.assertAlmostEqual(p, second.mann_whitney_by_hand([float(x) for x in a], [float(x) for x in b]), places=12)
            t = [rng.randint(0, 9) for _ in range(4)]
            if sum(t):
                self.assertAlmostEqual(compare.fisher_p(*t), float(second.fisher(*t)), places=9, msg=str(t))

    def test_a_real_parity_run(self):
        """Parity run 2 (2026-10-12): the verdicts in DESIGN 10's table, by both judges."""
        d = tmpdir()
        try:
            files = {}
            names = {f"{c} {side}" for c in ("rel", "g80", "gallery") for side in "AB"}
            for part in gzip.decompress((REPO / "tests" / "fixtures" / "parity2.csv.gz").read_bytes()).decode().split("== ")[1:]:
                name, _, text = part.partition("\n")
                self.assertIn(name, names)  # a file name out of a fixture is not taken on trust
                files[name] = d / (name.replace(" ", "-") + ".csv")
                files[name].write_text(text)
            pairs = [([files[f"{c} A"]], [files[f"{c} B"]]) for c in ("rel", "g80", "gallery")]
            skip = ("open_ncc_fit", "idle_vram_dev_delta")
            rows = 0
            for a, b in pairs:
                for key, mine, other, _ in both_judges(a, b, skip):
                    self.assertEqual(mine, other, key)
                    rows += 1
            self.assertGreater(rows, 300)
            statuses, whole = second.parity(pairs, skip)
            self.assertEqual({m: v["status"] for m, v in parity.verdict(pairs, skip).items()}, statuses)
            self.assertEqual(whole, "FAIL")
            table = {"idle_cpu": "PASS", "idle_gtt": "PASS", "idle_vram": "PASS", "idle_rss": "FAIL", "next_t_image": "FAIL",
                     "open_t_image": "FAIL", "open_t_map": "FAIL", "open_t_change": "FAIL", "probe_delta_internal": "PASS",
                     "open_ncc_fit": "SKIP", "idle_vram_dev_delta": "SKIP", "blik_decode_ms": "PASS"}
            self.assertEqual({m: statuses[m] for m in table}, table)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
