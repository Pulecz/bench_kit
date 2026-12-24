# SPDX-License-Identifier: GPL-3.0-or-later
"""C-6 (T-032, D-071, D-133): a screen time of the wrong picture is shown untrusted by compare, parity and report."""
import io
import re
import shutil
import unittest
from contextlib import redirect_stdout

from bench_kit import compare, parity, report
from tests import common
from tests.common import tmpdir

SPEC = "open_ncc_fit 0.95: open_t_image"
HEAD = "contender,version,condition,metric,unit,run,value,valid,note\n"


def tearDownModule():
    common.check_left()


def csv(path, rows, head=""):
    """rows: {(contender, metric, unit): values}"""
    path.with_suffix(".manifest.json").write_text('{"kind": "cli"}')  # says what was measured
    path.write_text(head + HEAD + "".join(f"{c},1,warm,{m},{u},{i},{v},yes,\n" for (c, m, u), vs in rows.items() for i, v in enumerate(vs)))
    return str(path)


def line(text, who, metric="open_t_image"):
    return next(x for x in text.splitlines() if re.search(rf"{metric}\s+{who}\s", x))


class Fit(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        t = ("open_t_image", "ms")
        f = ("open_ncc_fit", "ratio")
        slow, fast = [300, 301, 302, 303, 304, 305], [100, 101, 102, 103, 104, 105]
        # every contender is three times faster on side B; only what it showed differs
        a = {("right", *t): slow, ("right", *f): [1.0] * 6, ("wrong", *t): slow, ("wrong", *f): [0.3] * 6, ("nofit", *t): slow,
             ("edge", *t): slow, ("edge", *f): [0.949, 0.949, 0.949, 0.951, 0.951, 0.951], ("half", *t): slow, ("half", *f): [1.0] * 6}
        b = {**{k: fast if k[1] == t[0] else v for k, v in a.items()}, ("half", *f): [0.9] * 6}
        self.a, self.b = csv(self.d / "a.csv", a), csv(self.d / "b.csv", b)
        self.ha, self.hb = csv(self.d / "ha.csv", a, f"# fit: {SPEC}\n"), csv(self.d / "hb.csv", b, f"# fit: {SPEC}\n")

    def test_compare(self):
        text = compare.report([self.a], [self.b], fit=SPEC)["text"]
        self.assertTrue(line(text, "right").startswith("FLAG"))
        self.assertTrue(line(text, "edge").startswith("FLAG"))  # a median at the bar is not under it
        self.assertTrue(line(text, "wrong").startswith("fit  "))
        self.assertIn("open_ncc_fit A 0.300 B 0.300, under 0.95: not the right picture, not judged", line(text, "wrong"))
        self.assertTrue(line(text, "half").startswith("fit  "))  # one wrong side is enough
        self.assertTrue(line(text, "nofit").startswith("fit?"))
        self.assertNotIn("picture", line(text, "right"))
        self.assertTrue(line(compare.report([self.a], [self.b])["text"], "wrong").startswith("FLAG"))  # not declared: as before
        self.assertEqual(compare.report([self.ha], [self.hb])["text"].replace("ha.csv", "a.csv").replace("hb.csv", "b.csv"), text)
        informal = compare.report([self.a], [self.b], fit=SPEC, informal=True)["text"]
        self.assertIn("not the right picture", line(informal, "wrong"))
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(compare.main([self.a, "--", self.b, "--fit", SPEC]), 1)
        self.assertEqual(out.getvalue(), text)

    def test_parity(self):
        per = parity.verdict([([self.ha], [self.hb])])
        m = per["open_t_image"]
        self.assertEqual({(e["contender"], e["reason"]) for e in m["excluded"]}, {("wrong", "fit"), ("half", "fit"), ("nofit", "fit?")})
        self.assertEqual({x.split()[0] for x in m["flagged"]}, {"right", "edge"})
        self.assertIn("fit wrong warm, pair 1 (open_ncc_fit A 0.300 / B 0.300, under 0.95)", parity.excluded_text(m["excluded"]))
        only = {("wrong", "open_t_image", "ms"): [300] * 6, ("wrong", "open_ncc_fit", "ratio"): [0.3] * 6}
        a = csv(self.d / "oa.csv", only)
        b = csv(self.d / "ob.csv", {**only, ("wrong", "open_t_image", "ms"): [100] * 6})
        self.assertEqual(parity.verdict([([a], [b])], fit=SPEC)["open_t_image"]["status"], "NOT COMPARABLE")  # neither PASS nor FAIL
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(parity.main([a, "--", b, "--fit", SPEC]), 3)
        self.assertIn("fit wrong warm", out.getvalue())

    def test_report(self):
        out = []
        data, _, _ = report.table([self.ha], ["open_t_image"], out=out.append)
        rows = {x.split(" | ")[0].strip("| "): x for x in out}
        self.assertIn("302.500 (untrusted: open_ncc_fit 0.300 < 0.95)", rows["wrong"])
        self.assertIn("302.500 (untrusted: no open_ncc_fit)", rows["nofit"])
        for who in ("right", "edge", "half"):
            self.assertNotIn("untrusted", rows[who])
        with redirect_stdout(io.StringIO()) as text:
            report.main([self.a, "--metrics", "open_t_image", "--fit", SPEC])
        self.assertEqual(text.getvalue().splitlines(), out)
        levers = []
        report.levers(data, [("wrong", "right"), ("edge", "right")], "open_t_image", "warm", levers.append, fit=SPEC)
        self.assertTrue(levers[0].endswith("wrong (untrusted: open_ncc_fit 0.300 < 0.95)"))
        self.assertNotIn("untrusted", levers[1])

    def test_declarations(self):
        want = {"a": ("fit", 0.95), "b": ("fit", 0.95), "c": ("other", 0.5)}
        self.assertEqual(compare.parse_fit("fit 0.95: a, b; other 0.5: c"), want)
        self.assertEqual(compare.parse_fit({"fit 0.95": ["a", "b"], "other 0.5": "c"}), want)
        self.assertEqual(compare.merge_fit("fit 0.9: a", "fit 0.95: a", "fit 0.5: a"), {"a": ("fit", 0.95)})  # the higher bar holds
        for bad in ("fit: a", "0.95: a", "fit 0.95:", "fit 0.95", "fit x: a", "fit -1: a", "fit nan: a"):
            with self.assertRaisesRegex(ValueError, "want `fit_metric BAR"):
                compare.parse_fit(bad)
        with self.assertRaisesRegex(ValueError, "two fit metrics"):
            compare.merge_fit("fit 0.95: a", "other 0.95: a")


SCOPED = "open_ncc_fit 0.95: open_t_image: warm"


def csv_cond(path, rows, head=""):
    """rows: {(contender, condition, metric, unit): values}"""
    path.with_suffix(".manifest.json").write_text('{"kind": "cli"}')  # says what was measured
    path.write_text(head + HEAD + "".join(f"{c},1,{k},{m},{u},{i},{v},yes,\n" for (c, k, m, u), vs in rows.items()
                                          for i, v in enumerate(vs)))
    return str(path)


class Scope(unittest.TestCase):
    """D-135 (T-172, blik's ask of 2026-12-18): a fit named for some conditions guards only those; a gallery batch shows a grid,
    so its fit is low by design and its open times are judged as before D-133."""
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        slow, fast = [300, 301, 302, 303, 304, 305], [100, 101, 102, 103, 104, 105]
        a = {}
        for who, fit in (("low", [0.3] * 6), ("good", [1.0] * 6), ("nofit", None)):
            for cond in ("warm", "gallery-warm"):
                a[(who, cond, "open_t_image", "ms")] = slow
                if fit:
                    a[(who, cond, "open_ncc_fit", "ratio")] = fit
        b = {k: fast if k[2] == "open_t_image" else v for k, v in a.items()}
        self.a = csv_cond(self.d / "a.csv", a, f"# fit: {SCOPED}\n")
        self.b = csv_cond(self.d / "b.csv", b, f"# fit: {SCOPED}\n")

    def test_judge(self):
        rows = {(r["contender"], r["cond"]): r["mark"]
                for r in compare.judge(*(results_of(p) for p in (self.a, self.b)), fit=compare.what_holds([self.a], [self.b])[0]["fit"])
                if r["metric"] == "open_t_image"}
        self.assertEqual(rows[("low", "warm")], "fit ")  # in scope: the wrong picture is not judged
        self.assertEqual(rows[("nofit", "warm")], "fit?")  # in scope: no fit is still untrusted (C-6 stays strict)
        for who in ("low", "good", "nofit"):
            self.assertNotIn(rows[(who, "gallery-warm")], ("fit ", "fit?"))  # out of scope: judged as before D-133
        self.assertNotIn(rows[("good", "warm")], ("fit ", "fit?"))

    def test_parity_and_report(self):
        m = parity.verdict([([self.a], [self.b])])["open_t_image"]
        self.assertEqual({(e["contender"], e["cond"], e["reason"]) for e in m["excluded"]},
                         {("low", "warm", "fit"), ("nofit", "warm", "fit?")})
        out = []
        report.table([self.a], ["open_t_image"], out=out.append)
        text = "\n".join(out)
        self.assertEqual(text.count("untrusted"), 2, text)  # low and nofit under warm only

    def test_declarations(self):
        self.assertEqual(compare.parse_fit("fit 0.95: a, b: warm, cold"),
                         {"a": ("fit", 0.95, frozenset({"warm", "cold"})), "b": ("fit", 0.95, frozenset({"warm", "cold"}))})
        self.assertEqual(compare.parse_fit({"fit 0.95: warm": ["a"]}), {"a": ("fit", 0.95, frozenset({"warm"}))})  # TOML
        self.assertEqual(compare.merge_fit("fit 0.9: a: warm", "fit 0.95: a: cold"), {"a": ("fit", 0.95, frozenset({"warm", "cold"}))})
        self.assertEqual(compare.merge_fit("fit 0.9: a: warm", "fit 0.5: a"), {"a": ("fit", 0.9)})  # no scope is every condition
        self.assertEqual(compare.fit_for(compare.parse_fit("fit 0.95: a: warm"), "a", "cold"), None)
        self.assertEqual(compare.fit_for(compare.parse_fit("fit 0.95: a: warm"), "a", "warm"), ("fit", 0.95))
        for bad in ("fit 0.95: a:", "fit 0.95: a: ,"):
            with self.assertRaisesRegex(ValueError, "want `fit_metric BAR"):
                compare.parse_fit(bad)


def results_of(path):
    return compare.load_side([path])


if __name__ == "__main__":
    unittest.main()
