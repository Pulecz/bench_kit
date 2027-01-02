# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit's tests (make test). Synthetic data only; the headless-sway test needs sway, wev and
xkbcli, and is skipped without them (or with BENCH_KIT_NO_GUI=1)."""
import contextlib
import datetime as dt
import gc
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from unittest import mock
from pathlib import Path

from bench_kit import chunks, compare, manifest, preflight, procfs, profiles, results, rig
from bench_kit.probes import procstat, window
from tests import common
from tests.common import MARKS, REPO, tmpdir


def tearDownModule():
    common.check_left()


class Compare(unittest.TestCase):
    def test_selftest(self):
        self.assertEqual(compare.selftest(), 0)

    @staticmethod
    def write(path, rows):
        """rows: (contender, metric, unit, [values]) -> one long CSV."""
        with open(path, "w") as fh:
            fh.write(",".join(results.FIELDS) + "\n")
            for contender, metric, unit, values in rows:
                for i, v in enumerate(values):
                    fh.write(f"{contender},1,warm,{metric},{unit},{i},{v},yes,\n")

    def test_shift_inside_the_spread_is_not_flagged(self):
        # blik's 2026-10-09 rel-AvB: swayimg's next image moved 6.1 ms with an IQR of 7.1 / 6.2 (D-009)
        d = tmpdir()
        try:
            wide_a = [38, 40, 44, 47, 50, 41, 45, 39, 48, 44]
            wide_b = [v - 6 for v in wide_a]
            self.write(d / "a.csv", [("swayimg", "next_t_image", "ms", wide_a), ("blik", "open_t_image", "ms", [200, 201, 199, 200, 202, 198])])
            self.write(d / "b.csv", [("swayimg", "next_t_image", "ms", wide_b), ("blik", "open_t_image", "ms", [230, 231, 229, 230, 232, 228])])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")], ["swayimg"])
            self.assertEqual((r["status"], r["flagged"], r["comparable"]), ("FAIL", 1, 2))
            self.assertIn("iqr  next_t_image", r["text"])
            self.assertIn("FLAG open_t_image", r["text"])
        finally:
            shutil.rmtree(d)

    def test_each_row_says_the_smallest_drift_it_could_show(self):
        """C-10 (D-053): the stated drift is flagged about 9 times in 10 by the rule itself, on runs drawn anew."""
        import random
        rnd = random.Random(10)
        # the error of a median: 1.2533 sigma / sqrt(n) for normal runs, known in closed form
        for n in (5, 10, 25):
            ses = [compare.median_se([rnd.gauss(0, 1) for _ in range(n)]) for _ in range(400)]
            self.assertAlmostEqual(sum(ses) / len(ses), 1.2533 / n ** 0.5, delta=0.25 / n ** 0.5)
        self.assertEqual(compare.median_se([7, 7, 7, 7, 7]), 0.0)
        hit = tried = 0
        for _ in range(400):
            a, b = ([rnd.gauss(100, 3) for _ in range(15)] for _ in range(2))
            sees = compare.sees(a, b, 0.0)
            a2 = [rnd.gauss(100, 3) for _ in range(15)]
            hit += all(compare._moved(a2, [rnd.gauss(100 + sees, 3) for _ in range(15)], 0.0))
            tried += 1
        self.assertTrue(0.82 <= hit / tried <= 0.97, hit / tried)
        d = tmpdir()
        try:
            self.write(d / "a.csv", [("x", "wall_s", "s", [10, 10.1, 9.9, 10, 10.2]), ("y", "wall_s", "s", [10, 11, 12])])
            r = compare.report([str(d / "a.csv")], [str(d / "a.csv")])
            lines = [ln for ln in r["text"].splitlines() if " wall_s " in ln]
            self.assertRegex(lines[0], r" x .*  sees [5-9]\.\d %$")
            self.assertRegex(lines[1], r" y .*  sees none$")     # three runs a side: it can flag nothing
            self.assertIn("1 rows see none", r["text"])
        finally:
            shutil.rmtree(d)

    def test_build_difference_is_marked(self):
        """D-079: each side's build heads the rig differences; a `# KEY:` line first (a `dev` one names
        no build), then the manifest's tested.describe, then the nearest out/box.json; the compare still runs."""
        d = tmpdir()
        try:
            same = [("webapp", "ttfb_ms", "ms", [10, 11, 10, 12, 11, 10])]
            for side in ("a", "b"):
                (d / side / "out").mkdir(parents=True)
                (d / side / "webapp" / "results").mkdir(parents=True)
                self.write(d / side / "webapp" / "results" / "m.csv", same)
            a, b = [str(d / "a" / "webapp" / "results" / "m.csv")], [str(d / "b" / "webapp" / "results" / "m.csv")]
            r = compare.report(a, b)
            self.assertIn("build: unknown on both sides", r["text"])
            self.assertFalse(r["builds_differ"])
            # box.json: the payload's HEAD, the same on both sides
            for side in ("a", "b"):
                (d / side / "out" / "box.json").write_text(json.dumps({"tested_describe": "v0.2.0-790-gade22d1"}))
            r = compare.report(a, b)
            self.assertIn("build: v0.2.0-790-gade22d1 (box.json tested_describe (the payload's HEAD))", r["text"])
            self.assertIn("<- not judged: box.json names the payload's HEAD", r["text"])
            self.assertFalse(r["builds_differ"])
            # one side's manifest against the other's box.json: not judged either (the old notebook, 2026-10-17)
            (d / "a" / "webapp" / "results" / "m.manifest.json").write_text(
                json.dumps({"tested": {"describe": "v0.2.0-781-gd98a083"}}))
            r = compare.report(a, b)
            self.assertIn("<- not judged", r["text"])
            self.assertNotIn("DIFFERENT BUILDS", r["text"])
            # the manifest wins over box.json, and two builds are marked while the compare still judges
            for side, desc in (("a", "v0.2.0-781-gd98a083"), ("b", "v0.2.0-788-g91b5d38")):
                (d / side / "webapp" / "results" / "m.manifest.json").write_text(json.dumps({"tested": {"describe": desc}}))
            r = compare.report(a, b)
            self.assertTrue(r["builds_differ"])
            self.assertIn("v0.2.0-781-gd98a083 (manifest tested.describe)  ->  v0.2.0-788-g91b5d38 (manifest tested.describe)"
                          "  <- DIFFERENT BUILDS", r["text"])
            self.assertEqual(r["status"], "PASS")
            # a `# webapp:` header line naming a build comes first; a `dev` one is passed over
            for side, line in (("a", "webapp dev (catalog schema v12)"),
                               ("b", "webapp v0.2.0-800-gfadc64d (catalog schema v12)")):
                p = d / side / "webapp" / "results" / "m.csv"
                p.write_text(f"# webapp: {line}\n" + p.read_text())
            r = compare.report(a, b, build_header="webapp")
            self.assertIn("v0.2.0-781-gd98a083 (manifest tested.describe)  ->  webapp v0.2.0-800-gfadc64d (catalog schema v12) "
                          "(# webapp:)  <- DIFFERENT BUILDS", r["text"])
            self.assertEqual(compare.main(a + ["--", *b, "--build-header", "webapp"]), 0)
        finally:
            shutil.rmtree(d)

    def test_too_few_runs_is_not_comparable(self):
        # blik's parity-gallery, 3 vs 5 runs, said PASS without comparing a row
        d = tmpdir()
        try:
            self.write(d / "a.csv", [("blik", "gallery_t_image", "ms", [341, 340, 342])])
            self.write(d / "b.csv", [("blik", "gallery_t_image", "ms", [178, 177, 179, 180, 176])])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")], ["swayimg"])
            self.assertEqual((r["status"], r["flagged"], r["comparable"]), ("NOT COMPARABLE", 0, 0))
            self.assertEqual(compare.main([str(d / "a.csv"), "--", str(d / "b.csv")]), 3)
        finally:
            shutil.rmtree(d)

    def test_informal_for_few_runs(self):
        # unda's batch 1 (n = 3) against batch 2 (n = 5): medians with min-max, never PASS or FAIL (D-013)
        d = tmpdir()
        try:
            self.write(d / "a.csv", [("unda", "m1_ms", "ms", [100, 104, 98])])
            self.write(d / "b.csv", [("unda", "m1_ms", "ms", [80, 82, 79, 81, 80])])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")], informal=True)
            self.assertEqual((r["status"], r["flagged"]), ("INFORMAL", 0))
            self.assertIn("98.0-104.0", r["text"])
            self.assertEqual(r["comparable"], 0)   # n = 3 on A: shown, not comparable (unda's handoff 2026-10-11)
            self.assertIn("0 of 1 rows comparable", r["text"])
            self.assertIn("(no manifest beside the A results)", r["text"])
            # a converted batch: x.long.csv finds x.manifest.json (unda's batch 1)
            (d / "x.manifest.json").write_text('{"kernel": "k1"}')
            self.assertEqual(compare.manifest_of(d / "x.long.csv"), {"kernel": "k1"})
            self.assertIsNone(compare.manifest_of(d / "y.long.csv"))
            self.assertEqual(compare.main([str(d / "a.csv"), "--", str(d / "b.csv"), "--informal"]), 4)
        finally:
            shutil.rmtree(d)

    def test_deterministic_metric_from_one_run(self):
        # bag's compression ratio: one true value for a fixed input and flags (D-013)
        d = tmpdir()
        try:
            self.write(d / "a.csv", [("xz", "ratio_pct", "pct", [13.698])])
            self.write(d / "b.csv", [("xz", "ratio_pct", "pct", [13.698])])
            self.write(d / "c.csv", [("xz", "ratio_pct", "pct", [13.701])])
            same = compare.report([str(d / "a.csv")], [str(d / "b.csv")], deterministic=["ratio_pct"])
            moved = compare.report([str(d / "a.csv")], [str(d / "c.csv")], deterministic=["ratio_pct"])
            self.assertEqual((same["status"], moved["status"], moved["flagged"]), ("PASS", "FAIL", 1))
            # the same through a CSV header line
            (d / "h.csv").write_text("# deterministic: ratio_pct\n" + (d / "c.csv").read_text())
            (d / "g.csv").write_text("# deterministic: ratio_pct\n" + (d / "a.csv").read_text())
            self.assertEqual(compare.report([str(d / "g.csv")], [str(d / "h.csv")])["status"], "FAIL")
            self.assertEqual(compare.report([str(d / "a.csv")], [str(d / "h.csv")])["status"], "NOT COMPARABLE")  # one side's word (D-174)
            self.assertIn("controls (none given)", same["text"])
        finally:
            shutil.rmtree(d)

    def test_a_bar_that_would_be_lost_is_refused(self):
        """Of two `# tolerance:` lines the second replaced the first, whose metrics then passed by the general bar."""
        head, d = ",".join(results.FIELDS) + "\n", Path(self.enterContext(tempfile.TemporaryDirectory(prefix="bk-bar-")))
        row = "a,1,warm,m,ms,1,5,yes,\n"
        for i, text in enumerate(("# tolerance: m=1\n# tolerance: k=1\n" + head + row, "# Tolerance: m=1\n" + head + row, head + row + "# tolerance: m=1\n" + row,
                                  "# deterministic: m\n" + head + row + "# deterministic: k\n" + row)):
            (d / f"{i}.csv").write_text(text)
            with self.assertRaisesRegex(ValueError, "has to stand once"):
                results.load(d / f"{i}.csv")
        (d / "good.csv").write_text("# tolerance: m=1, k=2%\n# note: a\n# note: b\n# tolerance of the box: 3\n" + head + row)
        self.assertEqual((results.load(d / "good.csv")[0]["tolerance"], len(results.load(d / "good.csv")[1])), ("m=1, k=2%", 1))

    def test_mann_whitney_p_is_shown_never_decides(self):
        # T-013, D-027: the exact distribution and the standard table's critical values
        self.assertEqual(compare.u_counts(3, 3), [1, 1, 2, 3, 3, 3, 3, 2, 1, 1])
        for n, crit in ((9, 17), (10, 23)):  # two-sided alpha 0.05: U <= crit rejects, crit + 1 does not
            c = compare.u_counts(n, n)
            self.assertLessEqual(2 * sum(c[:crit + 1]) / sum(c), 0.05)
            self.assertGreater(2 * sum(c[:crit + 2]) / sum(c), 0.05)
        self.assertEqual(compare.mwu_p(range(9), range(10, 19)), (2 / 48620, True))  # separated: 2 / C(18, 9)
        self.assertEqual(compare.mwu_p([5] * 9, [5] * 9), (1.0, False))
        self.assertFalse(compare.mwu_p([1, 2, 2, 3, 4, 5, 6, 7, 8], list(range(2, 11)))[1])  # ties: the approximation
        d = tmpdir()
        try:
            a9, b9 = [100 + i / 10 for i in range(9)], [101 + i / 10 for i in range(9)]  # +1 %: p tiny, under the bar
            self.write(d / "a.csv", [("x", "open_t_image", "ms", a9), ("y", "open_t_image", "ms", a9[:8])])
            self.write(d / "b.csv", [("x", "open_t_image", "ms", b9), ("y", "open_t_image", "ms", b9[:8])])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")])
            line = lambda who: next(x for x in r["text"].splitlines() if f" {who} " in x and "open_t_image" in x)  # noqa: E731
            self.assertTrue(line("x").rstrip().endswith("p  4.1e-05"), line("x"))
            self.assertNotIn(" p ", line("y"))  # n = 8: no p
            self.assertEqual((r["status"], r["flagged"]), ("PASS", 0))  # p never flags (D-009 stays the rule)
        finally:
            shutil.rmtree(d)

    def test_frame_metric_judges_groups_and_shares(self):
        # D-110 (music_player:B-26): one build, two batches on the AMD desktop at 57.7 Hz; m4_search's runs on two values a
        # frame apart, only the share moved (unda's numbers). A move of every run, or of a group's value, still flags.
        from bench_kit import parity
        self.assertAlmostEqual(compare.fisher_p(4, 1, 1, 4), 52 / 252)
        self.assertAlmostEqual(compare.fisher_p(5, 0, 0, 5), 2 / 252)
        self.assertEqual(compare.fisher_p(3, 2, 3, 2), 1.0)
        d = tmpdir()
        try:
            a = [22.2, 23.1, 23.4, 23.7, 36.9]
            cases = {"share": [22.9, 35.5, 37.3, 37.7, 38.0],        # 4+1 against 1+4: p 0.21
                     "all": [37.5, 37.9, 38.3, 38.8, 39.0],          # every run in the later frame: 4+1 against 0+5, p 0.048
                     "group": [28.4, 28.9, 29.1, 29.6, 42.2],        # same shares, each value 5.5 ms later
                     "one": [26.6, 27.0, 27.5, 27.8, 28.4],          # 4 ms, inside a frame: one group, the bar
                     "three": [22.9, 23.5, 37.3, 38.0, 55.0]}        # three groups: not judged
            self.write(d / "a.csv", [("unda", "m4_search", "ms", a), ("one", "m4_search", "ms", [22.2, 23.1, 23.4, 23.7, 24.0])])
            for name, b in cases.items():
                self.write(d / f"{name}.csv", [("unda" if name != "one" else "one", "m4_search", "ms", b)])
            line = lambda text, who: next(x for x in text.splitlines() if " m4_search " in x and f" {who} " in x)  # noqa: E731
            run = lambda name: compare.report([str(d / "a.csv")], [str(d / f"{name}.csv")], frame="17.33: m4_search")  # noqa: E731
            r = run("share")
            self.assertEqual((r["status"], r["flagged"]), ("PASS", 0))
            self.assertTrue(line(r["text"], "unda").startswith("frm "), line(r["text"], "unda"))
            self.assertIn("groups A 23.2/36.9 B 22.9/37.5, runs A 4+1 B 1+4, shares p 0.21", line(r["text"], "unda"))
            self.assertTrue(compare.report([str(d / "a.csv")], [str(d / "share.csv")])["flagged"])  # without --frame
            r = run("all")
            self.assertTrue(line(r["text"], "unda").startswith("FLAG"), line(r["text"], "unda"))
            self.assertIn("runs A 4+1 B 0+5", line(r["text"], "unda"))
            r = run("group")
            self.assertTrue(line(r["text"], "unda").startswith("FLAG"), line(r["text"], "unda"))
            self.assertIn("a group moved", line(r["text"], "unda"))
            r = run("one")
            self.assertTrue(line(r["text"], "one").startswith("FLAG"))  # +4.1 ms, one group: the bar as before
            self.assertNotIn("frame 17.33", line(r["text"], "one"))
            r = run("three")
            self.assertTrue(line(r["text"], "unda").startswith("frm?"), line(r["text"], "unda"))
            self.assertEqual(r["status"], "NOT COMPARABLE")
            for n in ("a", "share", "all", "three"):  # the header form, and parity reads it too
                (d / f"h{n}.csv").write_text("# frame: 17.33: m4_search\n" + (d / f"{n}.csv").read_text())
            self.assertEqual(compare.report([str(d / "ha.csv")], [str(d / "hshare.csv")])["status"], "PASS")
            self.assertEqual(compare.main([str(d / "a.csv"), "--", str(d / "share.csv"), "--frame", "17.33:m4_search"]), 0)
            per = parity.verdict([([str(d / "ha.csv")], [str(d / "hall.csv")])])
            self.assertEqual(per["m4_search"]["status"], "FAIL")
            per = parity.verdict([([str(d / "ha.csv")], [str(d / "hthree.csv")])])
            self.assertEqual([e["reason"] for e in per["m4_search"]["excluded"] if e["contender"] == "unda"],
                             ["frm?"])  # named, never dropped (C-3)
            for bad in ("x: m4_search", "0: m4_search", "17.33:", "-5: a"):
                with self.assertRaises(ValueError):
                    compare.parse_frame(bad)
        finally:
            shutil.rmtree(d)

    def test_capture_guard(self):
        # blik journal 0122: DP-1 captures 12-14 ms one day, 17-18 the next, and screen times followed (D-025)
        from bench_kit import parity
        from bench_kit.probes import region  # noqa: F401  (numpy; the probe's helper below)
        d = tmpdir()
        try:
            ok = [100, 101, 99, 100, 102, 98]
            late = [v + 20 for v in ok]
            self.write(d / "a.csv", [("blik", "next_t_image", "ms", ok), ("blik", "probe_capture_ms", "ms", [12, 12, 13, 12, 12, 13]),
                                     ("feh", "next_t_image", "ms", ok), ("feh", "probe_capture_ms", "ms", [12] * 6),
                                     ("qview", "next_t_image", "ms", ok), ("blik", "blik_t_window", "ms", [10] * 6)])
            self.write(d / "b.csv", [("blik", "next_t_image", "ms", late), ("blik", "probe_capture_ms", "ms", [18] * 6),
                                     ("feh", "next_t_image", "ms", late), ("feh", "probe_capture_ms", "ms", [13] * 6),
                                     ("qview", "next_t_image", "ms", ok), ("blik", "blik_t_window", "ms", [10] * 6)])
            a, b, spec = [str(d / "a.csv")], [str(d / "b.csv")], "probe_capture_ms: next_t_image"
            line = lambda text, who: next(x for x in text.splitlines() if " next_t_image " in x and f" {who} " in x)  # noqa: E731
            text = compare.report(a, b, capture=spec)["text"]
            self.assertTrue(line(text, "blik").startswith("cap "))  # 12 -> 18 ms: not judged
            self.assertIn("capture A 12.0 B 18.0 ms: moved over 3 ms, not judged", line(text, "blik"))
            self.assertTrue(line(text, "feh").startswith("FLAG"))  # 12 -> 13 ms held: judged, +20 ms flagged
            self.assertTrue(line(text, "qview").startswith("cap?"))  # no capture metric on either side
            self.assertTrue(line(compare.report(a, b)["text"], "blik").startswith("FLAG"))  # without the guard
            self.assertEqual(compare.main(a + ["--"] + b + ["--capture", spec]), 1)
            for n in ("a", "b"):  # the header form
                (d / f"h{n}.csv").write_text(f"# capture: {spec}\n" + (d / f"{n}.csv").read_text())
            self.assertTrue(line(compare.report([str(d / "ha.csv")], [str(d / "hb.csv")])["text"], "blik").startswith("cap "))
            self.write(d / "pa.csv", [("blik", "next_t_image", "ms", ok), ("blik", "probe_capture_ms", "ms", [12] * 6)])
            self.write(d / "pb.csv", [("blik", "next_t_image", "ms", late), ("blik", "probe_capture_ms", "ms", [18] * 6)])
            per = parity.verdict([([str(d / "pa.csv")], [str(d / "pb.csv")])], capture={"probe_capture_ms": ["next_t_image"]})
            self.assertEqual(per["next_t_image"]["status"], "NOT COMPARABLE")  # never FAIL on a moved capture
            self.assertEqual(per["probe_capture_ms"]["status"], "SKIP")  # the instrument: shown, never flagged
            # the matrix key
            (d / "fake.py").write_text("import shutil, sys\ntag = sys.argv[sys.argv.index('--tag') + 1]\n"
                                       f"shutil.copy('{d}/p' + tag[-1].lower() + '.csv', f'{d}/res/2026-test-{{tag}}.csv')\n")
            (d / "res").mkdir()
            (d / "m.toml").write_text(f'[t]\ncommand = ["{sys.executable}", "-I", "{d / "fake.py"}"]\nchecks = false\n'
                                      '[[t.chunk]]\nid = "A"\n[[t.chunk]]\nid = "B"\n'
                                      '[[t.chunk]]\nid = "guarded"\ncompare = { a = ["A"], b = ["B"], capture = { probe_capture_ms = ["next_t_image"] } }\n'
                                      '[[t.chunk]]\nid = "bare"\ncompare = { a = ["A"], b = ["B"] }\n')
            chunks.main(["--matrix", str(d / "m.toml"), "--results", str(d / "res"), "--run", "t", "--keep-going"])
            st = json.loads((d / "res" / "t.state.json").read_text())
            self.assertEqual((st["chunks"]["guarded"]["result"], st["chunks"]["bare"]["result"]), ("NOT COMPARABLE", "FAIL"))
            with self.assertRaises(ValueError):
                compare.parse_capture("probe_capture_ms:")
        finally:
            shutil.rmtree(d)

    def test_region_off_output_never_hangs(self):
        # T-071 (exarch, 2026-10-15): grim waits forever on a powered-off output; the probe must fail, not hang
        try:
            from bench_kit.probes import region
        except ImportError as e:
            self.skipTest(f"numpy: {e}")
        d = tmpdir()
        try:
            (d / "bin").mkdir()
            outs = [{"name": "eDP-1", "active": True, "power": False, "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}},
                    {"name": "HDMI-A-1", "active": True, "power": True, "rect": {"x": 1920, "y": 0, "width": 2560, "height": 1600}}]
            for tool, body in (("grim", "#!/bin/sh\nexec sleep 30\n"),
                               ("swaymsg", f"#!/bin/sh\necho '{json.dumps(outs)}'\n")):
                fd = os.open(d / "bin" / tool, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755)
                with os.fdopen(fd, "w") as fh:
                    fh.write(body)
            env = {**os.environ, "PATH": f"{d / 'bin'}{os.pathsep}{os.environ['PATH']}", "SWAYSOCK": str(d / "s")}
            t0 = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "powered off"):
                region.grab((0, 0, 4, 4), env, timeout=0.3)
            self.assertLess(time.monotonic() - t0, 2.0)
            self.assertEqual(region.output_off((10, 10, 4, 4), env), "eDP-1")
            self.assertIsNone(region.output_off((2000, 10, 4, 4), env))  # the powered one
            p = region.RegionProbe((10, 10, 4, 4), env)
            p.start()
            p.join(5)
            self.assertFalse(p.is_alive())
            self.assertIn("eDP-1 is powered off", str(p.error))
        finally:
            shutil.rmtree(d)

    def test_region_capture_ms(self):
        try:
            from bench_kit.probes import region
        except ImportError as e:
            self.skipTest(f"numpy: {e}")
        p = region.RegionProbe((0, 0, 1, 1))
        self.assertIsNone(p.capture_ms())
        p.samples = [(1.0, 0.012, 0, 0, None), (2.0, 0.018, 0, 0, None), (3.0, 0.014, 0, 0, None), (9.0, 0.050, 0, 0, None)]
        self.assertAlmostEqual(p.capture_ms(0.5, 3.5), 14.0)
        self.assertAlmostEqual(p.capture_ms(1.5, 9.5), 18.0)

    def test_tolerance_metrics(self):
        # a solver workbench's final energies: equal to 5e-12 across schemes, never bit-identical (D-019)
        d = tmpdir()
        try:
            e = 30.3547061313
            self.write(d / "a.csv", [("gp", "final_energy", "E", [e]), ("xz", "ratio_pct", "pct", [13.698])])
            self.write(d / "b.csv", [("gp", "final_energy", "E", [e + 4e-12]), ("xz", "ratio_pct", "pct", [13.70])])
            self.write(d / "c.csv", [("gp", "final_energy", "E", [e + 2e-10]), ("xz", "ratio_pct", "pct", [13.80])])
            tol = {"final_energy": "1e-10", "ratio_pct": "0.5%"}
            same = compare.report([str(d / "a.csv")], [str(d / "b.csv")], tolerance=tol)
            moved = compare.report([str(d / "a.csv")], [str(d / "c.csv")], tolerance=tol)
            self.assertEqual((same["status"], same["comparable"], moved["status"], moved["flagged"]), ("PASS", 2, "FAIL", 2))
            self.assertIn("tol  final_energy", same["text"])
            self.assertIn("(tolerance 0.5 %", same["text"])
            self.assertTrue(compare.within([e], [e + 4e-12], "abs", 1e-10))
            self.assertFalse(compare.within([13.698], [13.80], "rel", 0.005))
            self.assertEqual(compare.parse_tolerance("a=1e-10, b=0.5%"), {"a": ("abs", 1e-10), "b": ("rel", 0.005)})
            # the same through a header line of both CSVs (in one alone it judges nothing, D-170), and on the CLI
            for name in "ac":
                (d / f"h{name}.csv").write_text("# tolerance: final_energy=1e-10\n" + (d / f"{name}.csv").read_text())
            self.assertEqual(compare.report([str(d / "ha.csv")], [str(d / "hc.csv")])["flagged"], 1)
            self.assertEqual(compare.main([str(d / "a.csv"), "--", str(d / "c.csv"), "--tolerance", "final_energy=1e-9"]), 0)
            self.assertEqual(compare.main([str(d / "a.csv"), "--", str(d / "c.csv"), "--tolerance", "final_energy=1e-10"]), 1)
            # a matrix compare chunk with the key
            (d / "fake.py").write_text("import sys\ntag = sys.argv[sys.argv.index('--tag') + 1]\n"
                                       "v = 30.0 + (2e-10 if tag.endswith('B') else 0.0)\n"
                                       f"open(f'{d}/2026-test-{{tag}}.csv', 'w').write('contender,version,condition,metric,unit,run,value,valid,note\\n'"
                                       " f'gp,1,L,final_energy,E,1,{v!r},yes,\\n')\n")
            (d / "m.toml").write_text(f'[t]\ncommand = ["{sys.executable}", "-I", "{d / "fake.py"}"]\nchecks = false\n'
                                      '[[t.chunk]]\nid = "A"\n[[t.chunk]]\nid = "B"\n'
                                      '[[t.chunk]]\nid = "tight"\ncompare = { a = ["A"], b = ["B"], tolerance = { final_energy = "1e-10" } }\non_fail = "mark"\n'
                                      '[[t.chunk]]\nid = "loose"\ncompare = { a = ["A"], b = ["B"], tolerance = { final_energy = "1e-9" } }\n')
            chunks.main(["--matrix", str(d / "m.toml"), "--results", str(d), "--run", "t", "--keep-going"])
            st = json.loads((d / "t.state.json").read_text())
            self.assertEqual((st["chunks"]["tight"]["result"], st["chunks"]["loose"]["result"], len(st["marks"])), ("FAIL", "PASS", 1))
        finally:
            shutil.rmtree(d)

    def test_time_metric_by_unit_gets_the_ms_floor(self):
        # blik's placement run: blik_t_event_loop 5 -> 3 ms was flagged with no 3 ms floor
        d = tmpdir()
        try:
            self.write(d / "a.csv", [("blik", "blik_t_event_loop", "ms", [5, 5, 5, 5, 5, 5])])
            self.write(d / "b.csv", [("blik", "blik_t_event_loop", "ms", [3, 3, 3, 3, 3, 3])])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")], ["swayimg"])
            self.assertEqual((r["status"], r["flagged"]), ("PASS", 0))
            self.assertTrue(compare.is_time("open_t_image", ""))
            self.assertFalse(compare.is_time("idle_rss", "kB"))
        finally:
            shutil.rmtree(d)

    def test_skip_shows_but_never_flags(self):
        # blik's parity compares: open_ncc_fit moves 0.9 -> 1.0 between rigs by nature (journal 0102)
        d = tmpdir()
        try:
            for side, fit in (("a", 0.9), ("b", 1.0)):
                with open(d / f"{side}.csv", "w") as fh:
                    fh.write(",".join(results.FIELDS) + "\n")
                    for i in range(6):
                        fh.write(f"blik,1,warm,open_ncc_fit,ratio,{i},{fit},yes,\n")
                        fh.write(f"blik,1,warm,open_t_image,ms,{i},{200 + i % 2},yes,\n")
            a, b = [str(d / "a.csv")], [str(d / "b.csv")]
            self.assertEqual(compare.verdict(a, b, ["swayimg"])[0], 1)
            n, text = compare.verdict(a, b, ["swayimg"], ["open_ncc_fit"])
            self.assertEqual(n, 0)
            self.assertIn("skip open_ncc_fit", text)
            self.assertIn("never flagged (--skip): open_ncc_fit", text)
        finally:
            shutil.rmtree(d)


class KillByProof(unittest.TestCase):
    def test_only_the_tokened_process_dies(self):
        d = tmpdir()
        r = rig.Rig("kittest-kill", d / "scratch")
        env = r.env_for("victim")
        ours = subprocess.Popen(["sleep", "60"], env=env)
        decoy = subprocess.Popen(["sleep", "60"])  # same name, no token: the owner's
        try:
            time.sleep(0.2)
            self.assertEqual(r.our_pids(), [ours.pid])
            self.assertEqual(rig.kill_pids(r.our_pids()), [])
            ours.wait(3)
            self.assertIsNone(decoy.poll(), "the decoy (same name, no token) must survive")
        finally:
            decoy.kill()
            decoy.wait()
            shutil.rmtree(d)

    def test_guard_finds_kills_by_name_in_code_not_comments(self):
        d = tmpdir()
        try:
            # built from pieces, so this file itself passes the guard that `make test` runs over tests/
            pk, ka, pg = "p" + "kill", "kill" + "all", "p" + "grep"
            (d / "bad.sh").write_text(f"{pk} -x foot\n")
            (d / "bad.py").write_text(f"subprocess.run(['{ka}', 'feh'])\n")
            (d / "bad2.sh").write_text(f"kill $({pg} imv)\n")
            (d / "ok.py").write_text(f"# never {pk}: see the rule\nos.killpg(pid, 15)\n")
            r = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "no_kill_by_name.py"), str(d)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("3 kills by name", r.stdout)
            r = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "no_kill_by_name.py"), str(REPO / "bench_kit"), str(REPO / "tools")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout)
        finally:
            shutil.rmtree(d)


class Profiles(unittest.TestCase):
    def test_kit_profiles_load_and_bad_ones_fail(self):
        u, b = profiles.load("unda"), profiles.load("blik")
        self.assertEqual((u.publish, u.driver, u.reserve, u.audio), ("local", "other", [0, 0], True))
        self.assertEqual((b.publish, b.driver, b.reserve), ("gated", "unpinned", "owner"))
        d = tmpdir()
        try:
            (d / "x.toml").write_text('gui = true\nwindows = 2\n')
            with self.assertRaises(SystemExit):
                profiles.load(str(d / "x.toml"))
            (d / "y.toml").write_text('driver = "fast"\n')
            with self.assertRaises(SystemExit):
                profiles.load(str(d / "y.toml"))
        finally:
            shutil.rmtree(d)

    def test_pinning_is_read_back(self):
        d = tmpdir()
        r = rig.Rig("kittest-pin", d / "scratch")
        try:
            p = r.spawn_contender(["sleep", "5"], r.env_for("sleeper"), no_net=False)
            want = r.contender_cpus() or set(range(os.cpu_count()))
            self.assertEqual(os.sched_getaffinity(p.pid), want)
            other = set(range(os.cpu_count())) - want or {0}
            with self.assertRaises(RuntimeError):
                rig.check_pinned(p.pid, other)
            r.stop_contender(p)
        finally:
            shutil.rmtree(d)

    def test_contender_log_is_not_left_open(self):
        # hw_streamdeck's handoff 2026-10-24: log_path= left the parent's handle open until gc.
        d = tmpdir()
        r = rig.Rig("kittest-log", d / "scratch")
        log = d / "contender.log"
        try:
            # Recorded, not raised: a ResourceWarning comes from the file's finalizer, where an error is only
            # printed.
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always", ResourceWarning)
                for _ in range(3):
                    p = r.spawn_contender(["sh", "-c", "echo out; echo err >&2"], r.env_for("echo"), no_net=False,
                                          log_path=log)
                    p.wait(timeout=10)
                    r.stop_contender(p)
                    gc.collect()
            self.assertEqual([str(w.message) for w in seen if issubclass(w.category, ResourceWarning)], [])
            self.assertEqual(log.read_text().splitlines().count("out"), 3)
            self.assertEqual(log.read_text().splitlines().count("err"), 3)
            fds = set()
            for f in os.listdir("/proc/self/fd"):
                try:
                    fds.add(os.readlink(f"/proc/self/fd/{f}"))
                except OSError:   # the listing's own descriptor, gone by now
                    pass
            self.assertNotIn(str(log), fds)
        finally:
            shutil.rmtree(d)

    def test_watched_owner_paths_name_dirs_not_files(self):
        d = tmpdir()
        r = rig.Rig("kittest-watch", d / "scratch")
        r.home = d / "home"
        conf = r.home / ".config" / "player"
        conf.mkdir(parents=True)
        (conf / "secret-name.conf").write_text("a\n")
        try:
            r.up(dbus=False, watch=[".config/player"])
            (conf / "secret-name.conf").write_text("changed\n")
            with self.assertRaises(RuntimeError) as cm:
                r.down(quiet=True)
            self.assertIn(".config/player", str(cm.exception))
            self.assertNotIn("secret-name", str(cm.exception))
        finally:
            r.down(quiet=True, check=False)
            shutil.rmtree(d)

    def test_watch_snapshot_survives_json(self):
        """unda handoff 2026-10-09: `up` writes the snapshot with json.dumps, `down` reads it back; the
        read-back must equal a fresh snapshot of unchanged files, or every path reads as changed."""
        d = tmpdir()
        conf = d / ".config" / "player"
        conf.mkdir(parents=True)
        (conf / "a.conf").write_text("a\n")
        (conf / "b.conf").write_text("b\n")
        try:
            before = json.loads(json.dumps(rig.watch_snapshot([".config/player"], d)))
            self.assertEqual(rig.watch_diff(before, rig.watch_snapshot([".config/player"], d)), [])
            (conf / "b.conf").write_text("changed\n")
            changed = rig.watch_diff(before, rig.watch_snapshot([".config/player"], d))
            self.assertEqual(changed, [".config/player"])
        finally:
            shutil.rmtree(d)

    def test_driver_other_moves_the_driver_off_the_contender_cpus(self):
        d = tmpdir()
        r = rig.Rig("kittest-drv", d / "scratch", profile="unda")
        before = os.sched_getaffinity(0)
        try:
            r.up(dbus=False, audio=False, gui=False)
            drv, mine = r.driver_cpus(), r.contender_cpus()
            if mine:  # a single-L3 machine has nothing to split
                self.assertEqual(os.sched_getaffinity(0), drv)
                self.assertFalse(drv & mine)
        finally:
            os.sched_setaffinity(0, before)
            r.down(quiet=True, check=False)
            shutil.rmtree(d)

    def test_a_projects_daemon_is_ours(self):
        d = tmpdir()
        r = rig.Rig("kittest-daemon", d / "scratch")
        try:
            r.up(dbus=False)
            e = r.start_daemon("sleeper", ["sleep", "60"])
            self.assertTrue(r.alive(e))
            self.assertEqual(r.down(quiet=True), 0)
            self.assertTrue(rig.gone(e["pid"]))
        finally:
            r.down(quiet=True, check=False)
            shutil.rmtree(d)


class Probes(unittest.TestCase):
    def test_cmd_probe(self):
        # bag's tests (its bench/tests/test_bench.py::Measure)
        from bench_kit.probes import cmd
        d = tmpdir()
        try:
            r = cmd.run(["sh", "-c", "echo boom >&2; exit 7"], errfile=d / "err")
            self.assertEqual((r.rc, r.err), (7, "boom"))
            r = cmd.run([sys.executable, "-c", "import time\nt=time.time()\nwhile time.time()-t<0.6: pass"])
            self.assertEqual(r.rc, 0)
            self.assertGreater(r.cpu_pct, 50)
            self.assertGreater(r.maxrss_kib, 1000)
            self.assertGreater(r.wall_s, 0.55)
        finally:
            shutil.rmtree(d)

    DAEMON = ("import os, time\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n        time.sleep(4)\n"
              "    os._exit(0)\nos.wait()\n")  # spike S11's daemonizing child: a new session and a double fork

    @staticmethod
    def stop_ours(escaped):
        """The escaped processes hold this run's token in their environ: proven ours (D-002), stopped by pid."""
        for _comm, pid in escaped or ():
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass

    def test_cmd_reports_an_escaped_child(self):
        # T-064 (D-058): S11 lost 5 of 5 daemonizing children on every box; now each is named, never lost
        from bench_kit.probes import cmd
        seen = []
        try:
            for _ in range(5):
                r = cmd.run([sys.executable, "-I", "-S", "-c", self.DAEMON])
                seen.append(r.escaped)
            self.assertEqual([len(e) for e in seen], [1, 1, 1, 1, 1])
            self.assertEqual(len({e[0][1] for e in seen}), 5)  # five different processes, each by its own run's token
            self.assertEqual(cmd.run(["true"]).escaped, [])
        finally:
            for e in seen:
                self.stop_ours(e)

    # exarch's case (T-140, D-116, S20): a daemon whose environment no longer holds the token (OpenSSH's ControlPersist
    # master overwrites it for its title); here the daemon zeroes its own environment block in place (stat fields 50 and
    # 51 are where /proc/PID/environ reads), then waits on a FIFO
    CLEARED = ("import ctypes, os, sys\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n"
               "        f = open('/proc/self/stat').read().rsplit(')', 1)[1].split()\n"
               "        ctypes.memset(int(f[47]), 0, int(f[48]) - int(f[47]))\n"
               "        open(sys.argv[1]).read()\n        os._exit(0)\n    os._exit(0)\nos.wait()\n")
    # an orphan that ends before the command does: its parent exits at once, it exits at once, and the command waits
    # until the orphan is a zombie of the driver (reparented there by the subreaper) before it exits itself
    ORPHAN = ("import os, sys\nr, w = os.pipe()\nif os.fork() == 0:\n    pid = os.fork()\n    if pid == 0:\n"
              "        os._exit(0)\n    os.write(w, str(pid).encode())\n    os._exit(0)\nos.wait()\n"
              "pid = int(os.read(r, 32))\nwhile True:\n    try:\n"
              "        st = open(f'/proc/{pid}/stat').read()\n    except OSError:\n        break\n"
              "    if st[st.rindex(')') + 2] == 'Z':\n        break\n")

    def test_cmd_finds_a_child_whose_environ_lost_the_token(self):
        from bench_kit.probes import cmd
        d = tmpdir()
        fifo = d / "release"
        os.mkfifo(fifo)
        try:
            r = cmd.run([sys.executable, "-I", "-S", "-c", self.CLEARED, str(fifo)])
            self.assertEqual(r.rc, 0)
            self.assertEqual(len(r.escaped), 1, r.escaped)
            pid = r.escaped[0][1]
            self.assertNotIn(cmd.TOKEN.encode(), Path(f"/proc/{pid}/environ").read_bytes())  # the token check is blind
            ppid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
            self.assertEqual(ppid, os.getpid())  # reparented here, so ours (D-002)
            self.assertFalse(cmd._subreaper())  # the bit only for the launch
            with open(fifo, "w") as fh:  # the daemon reads to EOF and ends: its reaper thread takes it
                fh.write("go")
            cmd.REAPERS[pid].join(30)
            self.assertFalse(cmd.REAPERS[pid].is_alive())
            self.assertFalse(Path(f"/proc/{pid}").exists())  # reaped by its own pid, no zombie
        finally:
            try:  # a failure above left the daemon waiting on the FIFO: an empty write end lets it read EOF and end
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass  # no reader waits (ENXIO): nothing left
            shutil.rmtree(d)

    def test_cmd_reaps_an_orphan_that_ended_and_reports_none(self):
        from bench_kit.probes import cmd
        before = cmd.own_children()
        r = cmd.run([sys.executable, "-I", "-S", "-c", self.ORPHAN])
        self.assertEqual((r.rc, r.escaped), (0, []))
        self.assertEqual(cmd.own_children() - before, set())  # the zombie was reaped at once

    def test_cmd_refuses_a_second_launch_while_one_runs(self):
        # the subreaper bit is the process's: a launch from another thread would see the first one's children
        import threading
        from bench_kit.probes import cmd
        d = tmpdir()
        up, go = d / "up", d / "go"
        os.mkfifo(up)
        os.mkfifo(go)
        got = {}
        t = threading.Thread(target=lambda: got.update(r=cmd.run(["sh", "-c", f"echo up > {up}; cat {go} >/dev/null"])))
        try:
            t.start()
            with open(up) as fh:  # the event: the first launch's command is running
                fh.read()
            with self.assertRaisesRegex(RuntimeError, "another launch is running in this process"):
                cmd.run(["true"])
            with open(go, "w") as fh:
                fh.write("go")
            t.join(30)
            self.assertEqual((got["r"].rc, got["r"].escaped), (0, []))
            self.assertEqual(cmd.run(["true"]).rc, 0)  # free again after the first one ended
        finally:
            shutil.rmtree(d)

    def test_cmd_keeps_a_subreaper_bit_it_found_set(self):
        from bench_kit.probes import cmd
        cmd._subreaper(True)
        try:
            self.assertEqual(cmd.run(["true"]).rc, 0)
            self.assertTrue(cmd._subreaper())
        finally:
            cmd._subreaper(False)

    def test_cmd_floor(self):
        # T-064 (D-053): the box's launch cost on the probe's own path; a sleep's wall is X plus about that
        from bench_kit.probes import cmd
        fl = cmd.floor(10)
        self.assertEqual(fl["n"], 10)
        self.assertTrue(0 < fl["wall_ms"] < 50, fl)
        walls = sorted(cmd.run(["sleep", "0.05"]).wall_s * 1000 for _ in range(5))
        self.assertLess(abs(walls[2] - 50 - fl["wall_ms"]), 10, (walls, fl))  # loose here: a busy desktop; S11 judges
        with self.assertRaises(ValueError):
            cmd.floor(0)

    def test_cmd_peak_rss_is_the_commands_own(self):
        """D-048, spike S10 (exarch's handoff 2026-10-14): a command forked from the driver read the driver's RSS."""
        from bench_kit.probes import cmd
        hog = bytearray(100 << 20)
        hog[::4096] = b"x" * len(hog[::4096])  # the driver holds 100 MiB, as a bench that loaded its data would
        alloc = ("import sys\nb = bytearray(150 << 20)\nb[::4096] = b'x' * len(b[::4096])\n"
                 "sys.stderr.write([l.split()[1] for l in open('/proc/self/status') if l.startswith('VmHWM')][0])\n")
        d = tmpdir()
        try:
            self.assertLess(cmd.run(["true"]).maxrss_kib, 4096)  # was the driver's 100+ MiB
            r = cmd.run([sys.executable, "-I", "-S", "-c", alloc], errfile=d / "err")
            own = int(r.err)  # the child's own high-water mark, read by itself: the truth
            self.assertLess(abs(r.maxrss_kib - own), own * 0.01, (r.maxrss_kib, own))
            self.assertEqual(cmd.run(["sh", "-c", "kill -TERM $$"]).rc, -15)  # the command's signal, not time's 143
            with self.assertRaises(FileNotFoundError):
                cmd.run(["bench-kit-no-such-command"])
            old = os.environ.get("BENCH_KIT_GNU_TIME")
            os.environ["BENCH_KIT_GNU_TIME"] = str(d / "no-time")
            try:
                with self.assertRaisesRegex(RuntimeError, "package `time`"):
                    cmd.run(["true"])
            finally:
                if old is None:
                    os.environ.pop("BENCH_KIT_GNU_TIME")
                else:
                    os.environ["BENCH_KIT_GNU_TIME"] = old
        finally:
            del hog
            shutil.rmtree(d)

    def test_threads_window_and_mappings(self):
        from bench_kit.probes import threads
        p = subprocess.Popen([sys.executable, "-c", "import time\nt=time.time()\nwhile time.time()-t<3: pass"])
        try:
            time.sleep(0.2)
            # against the kernel's own run time, never a fixed share: at load 36 the loop got 45 % of a core (2026-12-23)
            ran = lambda: (int(Path(f"/proc/{p.pid}/schedstat").read_text().split()[0]) / 1e9, time.monotonic())  # noqa: E731
            cpu, at = ran()
            rows = threads.window(procstat.Tree(p.pid), 0.6)
            cpu, at = (now - then for now, then in zip(ran(), (cpu, at)))
            self.assertGreater(rows[0][1], 5)
            self.assertAlmostEqual(rows[0][1], cpu / at * 100, delta=10)
            m = threads.mappings([p.pid])
            self.assertGreater(m["total_kib"], 1000)
            self.assertGreaterEqual(m["threads"], 1)
        finally:
            p.kill()
            p.wait()

    def test_pty_resize_reaches_the_program_and_the_screen(self):
        # T-007: unda's bench did this by hand (tui_wake.py), the screen's half included
        pp = self.pty()
        child = ("import os, signal, time\n"
                 "def draw(*_):\n"
                 "    c, r = os.get_terminal_size()\n"
                 "    os.write(1, b'\\x1b[2J\\x1b[H' + b'size %dx%d' % (c, r) + b'\\x1b[%d;%dHX' % (r, c))\n"
                 "signal.signal(signal.SIGWINCH, draw)\n"
                 "draw()\n"
                 "while True: time.sleep(10)\n")
        p = pp.PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=10, cols=60)
        try:
            first = p.wait_text("size 60x10", timeout=10)
            self.assertIsNotNone(first, p.text())
            for rows, cols in ((14, 90), (6, 30)):  # larger, then smaller
                at = p.resize(rows, cols)
                seen = p.wait(lambda s: s.has(f"size {cols}x{rows}") and s.text().endswith("X"), timeout=5, after=at)
                self.assertIsNotNone(seen, p.text())
                self.assertGreater(seen, at)
                self.assertGreater(at, first)
                lines = p.text().split("\n")
                self.assertEqual((len(lines), {len(ln) for ln in lines}), (rows, {cols}))  # the X in the last cell, not wrapped
                self.assertEqual((p.rows, p.cols), (rows, cols))
        finally:
            p.close()

    def test_pty_answers_emacs_terminal_queries(self):
        # D-083: DA2 and XTVERSION went unanswered (Emacs waits 2 s), and OSC 10
        # got an `11;` reply that reached Emacs as keys. Each reply must arrive whole, nothing else with it.
        try:
            from bench_kit.probes.ptyprobe import PtyProbe
        except ImportError as e:
            self.skipTest(f"pyte missing: {e}")
        child = ("import os, select, sys, time, tty\ntty.setraw(0)\n"
                 "os.write(1, b'\\x1b[>0c\\x1b[>0q\\x1b]10;?\\x1b\\\\')\n"
                 "want = (b'\\x1b[>41;377;0c', b'\\x1bP>|XTerm(377)\\x1b\\\\', b'\\x1b]10;rgb:ffff/ffff/ffff\\x1b\\\\')\n"
                 "got, end = b'', time.monotonic() + 5\n"
                 "while not all(w in got for w in want) and time.monotonic() < end:\n"
                 "    if select.select([0], [], [], 0.1)[0]:\n        got += os.read(0, 1024)\n"
                 "n = sum(w in got for w in want)\n"
                 "os.write(1, b'\\r\\nreplies %d of 3, extra %d\\r\\n' % (n, len(got) - sum(len(w) for w in want if w in got)))\n"
                 "time.sleep(5)\n")
        p = PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=10, cols=60)
        try:
            self.assertIsNotNone(p.wait_text("replies 3 of 3, extra 0", timeout=10), p.text())
        finally:
            p.close()

    def pty(self):
        try:
            from bench_kit.probes import ptyprobe
        except ImportError as e:
            self.skipTest(f"pyte missing: {e}")
        return ptyprobe

    def test_pty_child_gets_the_probe_term(self):
        # unda's handoff 2026-11-28 (D-111): the child got the caller's TERM, `dumb` under fleet; four TUIs drew
        # nothing. From TERM=dumb and from no TERM the child reads ptyprobe.TERM, the caller's env stays as it was,
        # and the screen still reads 256-colour SGR (`38;5;8`, ratatui's DarkGray). pyte 0.8.2 stores index 8 as
        # 7f7f7f; the handoff's 808080 is index 244.
        pp = self.pty()
        from pyte.graphics import FG_BG_256
        from bench_kit import manifest
        self.assertEqual(manifest.PROBE_FACTS["ptyprobe"]["term"], pp.TERM)
        self.assertEqual(manifest.probes_record(["ptyprobe"])[0]["term"], "xterm-256color")
        child = ("import os, time\nos.write(1, ('TERM=%s \\x1b[38;5;8mG\\x1b[0m end\\r\\n' "
                 "% os.environ.get('TERM', 'unset')).encode())\ntime.sleep(5)\n")
        for env in (dict(os.environ, TERM="dumb"), {k: v for k, v in os.environ.items() if k != "TERM"}):
            before = dict(env)
            p = pp.PtyProbe([sys.executable, "-I", "-c", child], env, rows=10, cols=60)
            try:
                line = f"TERM={pp.TERM} G end"
                self.assertIsNotNone(p.wait_text(line, timeout=10), p.text())
                self.assertEqual(p.term, "xterm-256color")
                with p.lock:
                    self.assertEqual(p.screen.buffer[0][len(f"TERM={pp.TERM} ")].fg, FG_BG_256[8])
            finally:
                p.close()
            self.assertEqual(env, before)

    def test_pty_renders_past_a_private_csi_r(self):
        # unda's handoff 2026-11-17 (D-104): kew's library view sends `CSI ? Pm r`; pyte 0.8.2 raised TypeError in
        # set_margins(private=True), the renderer died and every later wait timed out.
        pp = self.pty()
        child = "import sys, time\nsys.stdout.write('\\x1b[?1r\\x1b[?1;2rpast the private r\\r\\n'); sys.stdout.flush()\ntime.sleep(5)\n"
        p = pp.PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=10, cols=60)
        try:
            self.assertIsNotNone(p.wait_text("past the private r", timeout=10), p.text())
            self.assertIsNone(p.error)
        finally:
            p.close()

    def test_pty_drops_a_dcs_string(self):
        # unda's handoff 2026-11-19 (D-107): kew's sixel cover is a DCS string; pyte 0.8.2 drew its payload as text.
        pp = self.pty()
        child = ("import sys, time\nw = sys.stdout.buffer.write\n"
                 "w(b'\\x1bPq#0;2;0;0;0#0!10~\\x1b\\\\')\n"  # ended by ST, ESC backslash
                 "w(b'\\x1bPq!5~\\x07')\n"  # by BEL
                 "w(b'\\xc2\\x90q!7~\\xc2\\x9c')\n"  # C1 DCS and C1 ST, UTF-8 encoded
                 "w(b'after the image \\xc3\\xa9\\r\\n'); sys.stdout.flush()\ntime.sleep(5)\n")
        p = pp.PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=10, cols=60)
        try:
            self.assertIsNotNone(p.wait_text("after the image \u00e9", timeout=10), p.text())
            self.assertNotIn("~", p.text())
            self.assertEqual(p.dcs_strings, 3)
            self.assertIsNone(p.error)
        finally:
            p.close()

    def test_pty_dcs_skip_across_chunks(self):
        # D-107: the DCS state and a trailing ESC carry across chunks; CAN aborts; an ESC that is not ST ends the
        # string and starts its own sequence; a UTF-8 0x90 continuation byte is text, not C1.
        pp = self.pty()
        screen = pp._Screen(20, 3)
        stream = pp._Stream(screen)
        for chunk in (b"ab\x1b", b"Pq!9~", b"~~\x1b", b"\\cd", b"\x1bPq!3~\x18ef", b"\x1bPq!4~\x1b[3;1Hz"):
            stream.feed(chunk)
        self.assertEqual([line.rstrip() for line in screen.display], ["abcdef", "", "z"])
        self.assertEqual(stream.dcs_strings, 3)
        screen = pp._Screen(20, 1)
        stream = pp._Stream(screen)
        stream.feed("\u0450 x".encode())  # U+0450 is d1 90 in UTF-8
        self.assertEqual(screen.display[0].rstrip(), "\u0450 x")
        self.assertEqual(stream.dcs_strings, 0)

    def test_pty_scrolls_on_csi_s_and_t(self):
        # D-117: bubbletea v2 scrolls its region by `CSI Pn S`, which pyte 0.8.2 ignored,
        # so the moved rows stayed stale on the probe's screen.
        pp = self.pty()

        def rows(feed, lines=4):
            screen = pp._Screen(8, lines)
            stream = pp._Stream(screen)
            stream.feed(b"a\r\nb\r\nc\r\nd" + feed)
            return [line.rstrip() for line in screen.display], (screen.cursor.y, screen.cursor.x)

        self.assertEqual(rows(b"\x1b[1;3r\x1b[2;2H\x1b[1S"), (["b", "c", "", "d"], (1, 1)))  # inside the margins
        self.assertEqual(rows(b"\x1b[2;4r\x1b[1T"), (["a", "", "b", "c"], (0, 0)))  # set_margins homes the cursor
        self.assertEqual(rows(b"\x1b[S"), (["b", "c", "d", ""], (3, 1)))  # no margins, Pn absent: 1; cursor kept
        self.assertEqual(rows(b"\x1b[0S")[0], ["b", "c", "d", ""])  # Pn 0: 1
        self.assertEqual(rows(b"\x1b[2T")[0], ["", "", "a", "b"])
        self.assertEqual(rows(b"\x1b[9S")[0], ["", "", "", ""])  # more than the region: all blank
        self.assertEqual(rows(b"\x1b[?1;1;0S")[0], ["a", "b", "c", "d"])  # XTerm's graphics query, not a scroll
        self.assertEqual(rows(b"\x1b[>0T")[0], ["a", "b", "c", "d"])  # XTerm's title-mode reset, not a scroll
        self.assertEqual(rows(b"\x1b[1;1;1;1;4T")[0], ["a", "b", "c", "d"])  # XTerm's mouse highlight, not a scroll
        screen = pp._Screen(8, 4)
        stream = pp._Stream(screen)
        cache = pp._Rows(screen)
        stream.feed(b"a\r\nb\r\nc\r\nd")
        cache.refresh()
        stream.feed(b"\x1b[2S")
        self.assertEqual([r.rstrip() for r in cache.refresh()], ["c", "d", "", ""])  # the moved rows are marked dirty

    def test_pty_drops_the_csi_forms_pyte_cannot_parse(self):
        # D-117: pyte 0.8.2 ends a CSI at `=` or `<` and draws the rest as text (bubbletea
        # v2's kitty keyboard `CSI = 0;1 u` left `0;1u` on the status row, Textual's exit `CSI < u` a `u`); it reads
        # modifyOtherKeys' `CSI > 4;2 m` as SGR underline.
        pp = self.pty()
        screen = pp._Screen(30, 2)
        stream = pp._Stream(screen)
        for chunk in (b"x\x1b[=0", b";1uy\x1b[=1;1u", b"\x1b[<u", b"z\x1b[?u\x1b[>25u\x1b[>4;2m\x1b[>4m",
                      b"w\x1b", b"[", b"<1u\xc2\x9b=1uv\x1b[?2026$p\x1b[3", b"1mR\x1b[0m"):
            stream.feed(chunk)
        self.assertEqual(screen.display[0].rstrip(), "xyzwvR")
        self.assertFalse(any(screen.buffer[0][x].underscore for x in range(5)))  # modifyOtherKeys set no SGR
        self.assertEqual(screen.buffer[0][5].fg, "red")  # a CSI cut between chunks still reaches pyte
        self.assertEqual((screen.cursor.y, screen.cursor.x), (0, 6))

    def test_pty_renders_kitty_keyboard_and_scroll_from_a_program(self):
        # D-117 through the probe's threads: a child sends what bubbletea v2 sends at start and in a scrolled pane
        pp = self.pty()
        child = ("import sys, time\nw = sys.stdout.buffer.write\n"
                 "w(b'\\x1b[=0;1u\\x1b[=1;1u\\x1b[>4;2m\\x1b[2J\\x1b[H')\n"
                 "w(b'one\\r\\ntwo\\r\\nthree\\r\\nfour\\r\\nstatus: ready')\n"
                 "w(b'\\x1b[1;4r\\x1b[2S\\x1b[r\\x1b[3;1Hfive\\x1b[4;1Hsix'); sys.stdout.flush()\ntime.sleep(5)\n")
        p = pp.PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=6, cols=40)
        try:
            self.assertIsNotNone(p.wait_text("six", timeout=10), p.text())
            self.assertEqual([r.rstrip() for r in p.text().splitlines()[:5]],
                             ["three", "four", "five", "six", "status: ready"])
            self.assertIsNone(p.error)
        finally:
            p.close()

    def _pty_reads_as_libvterm(self, name):
        """A byte log in tests/fixtures shows the same 30 rows as libvterm at every checkpoint of its
        `.screens.json` (tests/fixtures/bubbletea_s4_screens.py), fed in chunks that cut sequences. Returns the end."""
        pp = self.pty()
        here = Path(__file__).resolve().parent / "fixtures"
        data = (here / f"{name}.log").read_bytes()
        want = json.loads((here / f"{name}.screens.json").read_text())
        self.assertEqual((len(data), want["checkpoints"][-1][0]), (want["bytes"], len(data)))
        for size in (997, 64, 1):
            screen = pp._Screen(want["cols"], want["rows"])
            stream = pp._Stream(screen)
            at = 0
            for offset, digest in want["checkpoints"]:
                part = data[at:offset]
                for i in range(0, len(part), size):
                    stream.feed(part[i:i + size])
                at = offset
                rows = [row.rstrip() for row in screen.display]
                self.assertEqual(hashlib.sha256("\n".join(rows).encode()).hexdigest(), digest,
                                 f"chunks of {size}, byte {offset}:\n" + "\n".join(rows))
            self.assertEqual(rows, want["end"])
            self.assertEqual(stream.held, "")
        return rows

    def test_pty_reads_a_bubbletea_v2_log_as_libvterm_does(self):
        # D-117: a byte log of a terminal build tool (bubbletea v2.0.8, its run view scrolling a build log by `CSI Pn S`,
        # kitty keyboard and modifyOtherKeys at start; tests/fixtures/bubbletea_s4_capture.py). 0.2.58 differed at
        # 25 of its first 40 checkpoints (before each scroll and every 1024th byte; 0.2.60 added the status-row ones).
        self._pty_reads_as_libvterm("bubbletea_s4")

    def test_pty_reads_bubbletea_v2_tab_moves_as_libvterm_does(self):
        # D-118: the same tool's second log: the status row moves back a tab stop by `CSI Z`, which
        # pyte 0.8.2 ignored, so the name was drawn after the old one (`selected filbnfo-viewer`).
        rows = self._pty_reads_as_libvterm("bubbletea_s4_cbt")
        self.assertEqual(rows[29], "S4 run | 3 of 9 done | selected nfo-viewer")

    def test_pty_moves_by_tab_stops_repeats_and_goes_to_a_column(self):
        # D-118: CBT `CSI Pn Z`, CHT `CSI Pn I`, REP `CSI Pn b`, HPA `CSI Pn \x60` and DECST8C `CSI ? 5 W`, which
        # bubbletea v2's renderer sends when they are shorter and pyte 0.8.2 ignored.
        pp = self.pty()

        def run(feed, cols=40, lines=2):
            screen = pp._Screen(cols, lines)
            pp._Stream(screen).feed(feed)
            return [line.rstrip() for line in screen.display], screen.cursor.x

        self.assertEqual(run(b"\x1b[1;37H\x1b[Z")[1], 32)  # back one stop
        self.assertEqual(run(b"\x1b[1;37H\x1b[0Z")[1], 32)  # Pn 0: 1
        self.assertEqual(run(b"\x1b[1;37H\x1b[2Z")[1], 24)
        self.assertEqual(run(b"\x1b[1;6H\x1b[Z")[1], 0)  # no stop to the left: the first column
        self.assertEqual(run(b"\x1b[3g\x1b[1;21H\x1bH\x1b[1;31H\x1b[Z")[1], 20)  # the screen's own stops (TBC, HTS)
        self.assertEqual(run(b"\x1b[1;37H\x1b[Zname")[0][0], " " * 32 + "name")  # drawn at the stop, not at 37
        self.assertEqual(run(b"\x1b[I")[1], 8)  # forward one stop
        self.assertEqual(run(b"\x1b[1;9H\x1b[2I")[1], 24)
        self.assertEqual(run(b"\x1b[9I")[1], 39)  # past the last stop: the last column
        self.assertEqual(run(b"ab\x1b[3b"), (["abbbb", ""], 5))  # REP
        self.assertEqual(run(b"ab\x1b[b")[0][0], "abb")  # Pn absent: 1
        self.assertEqual(run("\u4e2d\x1b[b".encode())[0][0], "\u4e2d\u4e2d")  # a wide character
        self.assertEqual(run(b"\x1b[2b"), (["", ""], 0))  # nothing drawn yet: nothing
        self.assertEqual(run(b"abcdef\x1b[4b", cols=8)[0], ["abcdefff", "ff"])  # wraps as drawn text does
        self.assertEqual(run(b"\x1b[1;5H\x1b[12`x"), (["           x", ""], 12))  # HPA
        self.assertEqual(run(b"\x1b[1;5H\x1b[0`")[1], 0)
        self.assertEqual(run(b"\x1b[99`")[1], 39)
        self.assertEqual(run(b"\x1b[3g\x1b[?5W\t")[1], 8)  # DECST8C: every 8 columns again
        self.assertEqual(run(b"\x1b[3g\x1b[5W\t")[1], 39)  # CTC (not private) left alone: no stops

    def test_pty_row_cache_follows_random_feeds(self):
        # D-108: the cache rebuilds only the rows pyte marked dirty; after every feed it must equal every row rebuilt,
        # and pyte's display where display does not raise. Spike S19 ran 5000 feeds on the AMD desktop; this is the guard.
        pp = self.pty()
        import random
        ops = [
            lambda r: b"\x1b[%d;%dH\x1b[%dm%s" % (r.randint(1, 12), r.randint(1, 40), r.choice((0, 1, 7, 31)),
                                                  r.choice((b"ab", b"word", "\u4e2d\u6587".encode(), b"\tq\bz"))),
            lambda r: b"\x1b[%dK" % r.randint(0, 2),
            lambda r: b"\x1b[%dJ" % r.randint(0, 2),
            lambda r: b"\x1b[12;1H\n\n",  # a scroll at the bottom
            lambda r: b"\x1b[1;1H\x1bM",  # reverse index at the top
            lambda r: b"\x1b[%d;1H\x1b[%d%s" % (r.randint(1, 12), r.randint(1, 3), r.choice((b"L", b"M"))),
            lambda r: b"\x1b[%d;%dH\x1b[%d%s" % (r.randint(1, 12), r.randint(1, 40), r.randint(1, 4),
                                                  r.choice((b"@", b"P", b"X"))),
            lambda r: b"\x1b[3;9r\x1b[9;1H\n\n\x1b[r",  # a scroll inside margins
            lambda r: r.choice((b"\x1b[?5h", b"\x1b[?5l", b"\x1b[?3h", b"\x1b[?3l", b"\x1bc")),
            lambda r: (b"\x1b[%d;%dr" % (r.randint(1, 5), r.randint(6, 12)) if r.random() < 0.5 else b"")
            + b"\x1b[%d%s\x1b[r" % (r.randint(0, 4), r.choice((b"S", b"T"))),  # D-117: a scroll up or down
            lambda r: b"\x1b[%d;%dH%s\x1b[%d%s" % (r.randint(1, 12), r.randint(1, 40),
                                                  r.choice((b"q", "\u4e2d".encode(), b"")), r.randint(0, 3),
                                                  r.choice((b"b", b"Z", b"I", b"`"))),  # D-118: REP and tab moves
        ]
        rng = random.Random(108)
        screen = pp._Screen(40, 12)
        stream = pp._Stream(screen)
        rows = pp._Rows(screen)
        hit = [0] * len(ops)
        for i in range(1500):
            k = rng.choices(range(len(ops)), [30, 4, 2, 4, 3, 6, 10, 3, 2, 4, 4])[0]
            hit[k] += 1
            stream.feed(ops[k](rng))
            got = list(rows.refresh())
            fresh = [pp._row_text(screen, y) for y in range(screen.lines)]
            self.assertEqual(got, fresh, f"feed {i}, op {k}")
            try:
                self.assertEqual(got, screen.display, f"feed {i}, op {k}")
            except IndexError:  # pyte's own gap: a wide character's stub left alone (spike S19)
                pass
            want = [tuple((c.fg, c.bg, c.bold, c.reverse, c.italics) for c in (screen.buffer[y][x]
                    for x in range(screen.columns))) for y in range(screen.lines)]
            self.assertEqual([rows.attrs_of(y) for y in range(screen.lines)], want, f"feed {i}, op {k}")
        self.assertTrue(all(hit), hit)

    def test_pty_an_orphaned_wide_stub_is_a_blank(self):
        # Spike S19: CSI P at a wide character leaves its stub cell ("") first in the row; pyte 0.8.2's display reads
        # "char[0]" of it and raises IndexError, which reached a wait through has(). The row cache shows a blank.
        pp = self.pty()
        screen = pp._Screen(10, 1)
        pp._Stream(screen).feed("\u4e2dab".encode() + b"\x1b[1;1H\x1b[P")
        self.assertEqual(pp._Rows(screen).refresh()[0], " ab" + " " * 7)

    def test_pty_stamps_a_chunk_read_during_a_check(self):
        # D-108 (unda's handoff 2026-11-19, unda T-174): at 263x47 a whole-screen check held the GIL about 4 ms, and
        # an event read during it was stamped when the check ended. The child stamps its own write of each event,
        # 0.2 ms after a noise chunk that starts a check; the probe's stamp must follow the write within 1 ms.
        pp = self.pty()
        child = ("import os, sys, time, tty\ntty.setcbreak(0)\n"
                 "def w(b):\n    while b:\n        b = b[os.write(1, b):]\n"
                 "line = b'Album Track Artist Library Queue ' * 9\n"
                 "w(b'\\x1b[2J' + b''.join(b'\\x1b[%d;1H\\x1b[3%dm%s\\x1b[0m' % (y + 1, y % 7 + 1, line[:262])"
                 " for y in range(47)) + b'\\x1b[1;1HREADY')\n"
                 "with open(sys.argv[1], 'w') as f:\n"
                 "    for k in range(6):\n"
                 "        os.read(0, 1)\n"
                 "        time.sleep(0.005)  # the program's pace: the probe's first check after the key ends first\n"
                 "        w(b'\\x1b[46;1H\\x1b[32mnoise %d\\x1b[0m' % k)\n"
                 "        gap = time.perf_counter() + 0.0002\n"
                 "        while time.perf_counter() < gap:\n            pass\n"
                 "        at = time.monotonic_ns()\n"
                 "        w(b'\\x1b[11;1H\\x1b[7m EVENT-%05d \\x1b[0m' % k)\n"
                 "        f.write('%d %d\\n' % (k, at)); f.flush()\n"
                 "    w(b'\\x1b[1;1HSTAMPED')  # the last event is on the screen before its stamp is in the file\n"
                 "    os.read(0, 1)\n")
        with tempfile.TemporaryDirectory() as d:
            stamps = Path(d) / "stamps"
            p = pp.PtyProbe([sys.executable, "-I", "-c", child, str(stamps)], dict(os.environ), rows=47, cols=263)
            got = {}
            try:
                self.assertIsNotNone(p.wait_text("READY", 10), p.text()[:300])
                with p.lock:  # a caller may hold the lock around has() (unda's bench does): reentrant
                    self.assertTrue(p.has("READY"))
                for k in range(6):
                    before = p.snapshot_lines("EVENT-")
                    sent = p.send(b"x")
                    got[k] = (p.wait_text(f"EVENT-{k:05d}", 5, after=sent) if k % 2 == 0
                              else p.wait_lines_change("EVENT-", before, 5, after=sent))
                self.assertIsNotNone(p.wait_text("STAMPED", 10), p.text()[:300])
            finally:
                p.close()
            wrote = dict(map(int, line.split()) for line in stamps.read_text().splitlines())
        self.assertNotIn(None, got.values(), got)
        for kind in (0, 1):
            delays = sorted(got[k] - wrote[k] for k in got if k % 2 == kind)
            self.assertLess(delays[1], 1_000_000, f"{'wait_text' if kind == 0 else 'wait_lines_change'}: {delays} ns")

    def test_pty_a_render_error_raises_at_once(self):
        # D-104: a parser error ends the renderer visibly; a wait raises RenderError naming it, never times out.
        pp = self.pty()
        child = "import sys, time\nsys.stdout.write('x'); sys.stdout.flush()\ntime.sleep(5)\n"
        # held through the wait: the child's 'x' reaches draw after the constructor returned
        with mock.patch.object(pp._Screen, "draw", side_effect=ValueError("a pyte gap")):
            p = pp.PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=10, cols=60)
            try:
                t0 = time.monotonic()
                with self.assertRaisesRegex(pp.RenderError, "ValueError: a pyte gap"):
                    p.wait_text("never on screen", timeout=30)
                self.assertLess(time.monotonic() - t0, 4)  # the error, not the child's 5 s exit or the timeout
                with self.assertRaises(pp.RenderError):
                    p.wait_quiet(0.2, 30)
            finally:
                p.close()

    def test_pty_wait_exit_and_wait_quiet(self):
        # pittacium's handoff 2026-11-19 (D-106): a wait for the program's exit on a pidfd; wait_quiet on the render
        # condition; close() signals nothing once the program was reaped.
        pp = self.pty()
        child = ("import sys, time\nfor i in range(20):\n    sys.stdout.write('tick %d\\r\\n' % i); sys.stdout.flush()"
                 "; time.sleep(0.05)\nsys.stdout.write('last tick\\r\\n'); sys.stdout.flush()\ntime.sleep(2)\nsys.exit(3)\n")
        p = pp.PtyProbe([sys.executable, "-I", "-c", child], dict(os.environ), rows=30, cols=60)
        try:
            self.assertFalse(p.wait_quiet(0.5, timeout=0.3))  # ticks every 50 ms: no 0.5 s window fits
            self.assertTrue(p.wait_quiet(0.5, timeout=10))
            self.assertTrue(p.has("last tick"), p.text())  # the quiet window began after the last output
            self.assertFalse(p.wait_exit(0))
            self.assertTrue(p.wait_exit(10))
            self.assertEqual(os.waitstatus_to_exitcode(p.status), 3)
            self.assertTrue(p.wait_exit(0))
        finally:
            with mock.patch.object(pp.os, "killpg", side_effect=AssertionError("signalled a reaped pid")):
                p.close()

    def test_pty_child_dies_with_its_harness(self):
        # pittacium's handoff 2026-11-19 (D-105): a harness stopped by SIGKILL (or `timeout`) never reaches close();
        # the child gets SIGKILL from PR_SET_PDEATHSIG, unless die_with_parent=False. The child ignores SIGHUP (as
        # pittacium's traced pitta did): the harness's death closes the pty master, and a plain `sleep` would die of
        # that hangup either way, so neither case would prove the parent-death signal (journal 0131).
        self.pty()
        for die in (True, False):
            harness = (f"import os, signal, sys\nsys.path.insert(0, {str(REPO)!r})\n"
                       "from bench_kit.probes.ptyprobe import PtyProbe\n"
                       "p = PtyProbe(['sh', '-c', 'trap \"\" HUP; echo ready; exec sleep 60'], dict(os.environ),"
                       f" rows=5, cols=20, die_with_parent={die})\n"
                       "assert p.wait_text('ready', 10), p.text()\n"  # the trap is set before the harness dies
                       "print(p.pid, flush=True)\nsignal.pause()\n")
            h = subprocess.Popen([sys.executable, "-I", "-c", harness], stdout=subprocess.PIPE, text=True)
            try:
                child = int(h.stdout.readline())
                fd = os.pidfd_open(child)
            finally:
                h.kill()
                h.wait()
                h.stdout.close()
            try:
                import select
                import signal
                if die:
                    self.assertTrue(select.select([fd], [], [], 10)[0], "the child outlived its harness")
                else:
                    # an absence has no event: a bounded look, long past the moment the signal would have come
                    self.assertFalse(select.select([fd], [], [], 0.5)[0], "die_with_parent=False still killed it")
                    signal.pidfd_send_signal(fd, signal.SIGKILL)  # the pid this test recorded, by its pidfd only
                    self.assertTrue(select.select([fd], [], [], 10)[0])
            finally:
                os.close(fd)

    def test_sinktap_hears_a_tone(self):
        from bench_kit.probes import sinktap
        if os.environ.get("BENCH_KIT_NO_AUDIO"):
            self.skipTest("BENCH_KIT_NO_AUDIO set")
        missing = [t for t in ("pipewire", "wireplumber", "pipewire-pulse", "pw-play") if not shutil.which(t)]
        if missing or not sinktap.built():
            self.skipTest(f"needs {', '.join(missing) or 'the sinktap binary (make sinktap)'}")
        import math
        import wave
        d = tmpdir()
        r = rig.Rig("kittest-tap", d / "scratch")
        try:
            r.up(dbus=True, audio=True)
            tap = sinktap.Tap(r.env_for("tap"))
            self.assertTrue(tap.ready.is_set(), "sinktap never said ready")
            tone = d / "tone.wav"
            with wave.open(str(tone), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(48000)
                w.writeframes(b"".join(int(12000 * math.sin(2 * math.pi * 440 * i / 48000)).to_bytes(2, "little", signed=True)
                                       for i in range(24000)))
            t0 = time.monotonic_ns()
            subprocess.run(["pw-play", "--target", "bench_sink", str(tone)], env=r.env_for("player"), timeout=10, check=True)
            end = time.monotonic() + 3
            while tap.first("sound", t0) is None and time.monotonic() < end:
                time.sleep(0.05)
            tap.stop()
            self.assertIsNotNone(tap.first("sound", t0), "no sound stamp for a 0.5 s tone")
        finally:
            r.down(quiet=True, check=False)
            shutil.rmtree(d, ignore_errors=True)


class ProcStat(unittest.TestCase):
    def test_busy_child_counts(self):
        p = subprocess.Popen([sys.executable, "-c", "import time\nt=time.time()\nwhile time.time()-t<3: pass"])
        try:
            time.sleep(0.2)
            tree = procstat.Tree(p.pid)
            a = tree.sample()
            time.sleep(1.0)
            b = tree.sample()
            self.assertGreater(procstat.cpu_pct(a, b), 60)
            self.assertGreater(b.rss_kib, 1000)
        finally:
            p.kill()
            p.wait()


class Results(unittest.TestCase):
    def test_round_trip_and_viewer_alias(self):
        d = tmpdir()
        try:
            w = results.Writer(d / "x.csv", {"date": "test"})
            w.row(contender="a", version="1", condition="warm", metric="open_ms", unit="ms", run=1, value=10, valid="yes")
            w.row(contender="a", version="1", condition="warm", metric="open_ms", unit="ms", run=2, value="", valid="no")
            w.close()
            h, rows = results.load(d / "x.csv")
            data, invalid, _ = results.aggregate(rows)
            self.assertEqual(h["date"], "test")
            self.assertEqual(data["open_ms"][("a", "warm")], [10.0])
            self.assertEqual(invalid[("open_ms", "a", "warm")], 1)
            (d / "old.csv").write_text("viewer,version,condition,metric,unit,run,value,valid,note\nb,1,warm,m,ms,1,5,yes,\n")
            self.assertEqual(results.load(d / "old.csv")[1][0]["contender"], "b")
        finally:
            shutil.rmtree(d)


class Wide(unittest.TestCase):
    def test_from_wide_and_write_long(self):
        # unda's wide CSV: one row per run, one column per metric
        d = tmpdir()
        try:
            (d / "w.csv").write_text("# batch: 1\nbatch,run,first_run,contender,m1_ms,m6_cpu_pct,valid,note\n"
                                     "1,0,yes,unda-tui,120,0.4,yes,\n1,1,no,unda-tui,100,,yes,\n1,1,no,rmpc,90,0.2,no,crashed\n")
            header, rows = results.from_wide(d / "w.csv", {"m1_ms": "ms", "m6_cpu_pct": "pct"},
                                             condition=lambda r: "first-run" if r["first_run"] == "yes" else "warm")
            self.assertEqual((header["batch"], len(rows)), ("1", 6))
            self.assertEqual({(r["metric"], r["unit"]) for r in rows}, {("m1_ms", "ms"), ("m6_cpu_pct", "pct")})
            results.write_long(rows, d / "long.csv", {"from": "w.csv"})
            data, invalid, _ = results.aggregate(results.load(d / "long.csv")[1])
            self.assertEqual(data["m1_ms"][("unda-tui", "warm")], [100.0])
            self.assertEqual(invalid[("m6_cpu_pct", "unda-tui", "warm")], 1)  # the empty cell
            self.assertEqual(invalid[("m1_ms", "rmpc", "warm")], 1)          # valid = no
            with self.assertRaises(SystemExit):
                results.write_long(rows, d / "long.csv")
        finally:
            shutil.rmtree(d)

    def test_report_table(self):
        from bench_kit import report
        d = tmpdir()
        try:
            Compare.write(d / "r.csv", [("xz", "pack_s", "s", [30.0, 31.0, 29.0]), ("zstd", "pack_s", "s", [10.0, 11.0, 12.0])])
            out = []
            data, _, _ = report.table([d / "r.csv"], out=out.append)
            self.assertIn("| xz | warm | 3 | 30.000 |", out)
            report.levers(data, [("zstd", "xz")], "pack_s", "warm", out=out.append)
            self.assertIn("- zstd vs xz on warm: pack_s -19.000 (x0.37)", out)
            with self.assertRaises(SystemExit):
                report.table([d / "none-*.csv"], out=out.append)
        finally:
            shutil.rmtree(d)

    def test_report_renames_old_metric_names(self):
        """archive_tool handoff 2026-10-31, item 2: a consumer's CSVs from before cmdbench report with the new ones;
        a factor scales a value into the new name's unit, and two units left on one name exit."""
        from bench_kit import report
        d = tmpdir()
        try:
            Compare.write(d / "old.csv", [("xz", "pack_s", "s", [30.0, 31.0, 29.0]), ("xz", "peak_rss_mb", "MB", [2.0, 2.0, 2.0])])
            Compare.write(d / "new.csv", [("zstd", "wall_s", "s", [10.0, 11.0, 12.0]), ("zstd", "peak_rss_kib", "kB", [900.0] * 3)])
            out = []
            data, _, _ = report.table([d / "old.csv", d / "new.csv"], out=out.append,
                                      rename={"pack_s": "wall_s", "peak_rss_mb": ("peak_rss_kib", 1000.0)})
            self.assertEqual(sorted(data), ["peak_rss_kib", "wall_s"])
            self.assertIn("| xz | warm | 3 | 2000.000 | 30.000 |", out)
            with self.assertRaises(SystemExit):  # MB beside kB without a factor
                report.table([d / "old.csv", d / "new.csv"], out=out.append, rename={"peak_rss_mb": "peak_rss_kib"})
            out.clear()
            self.assertEqual(report.main([str(d / "old.csv"), str(d / "new.csv"), "--rename", "pack_s=wall_s,peak_rss_mb=peak_rss_kib:1000"]), 0)
        finally:
            shutil.rmtree(d)


class Parity(unittest.TestCase):
    """O-1 / D-015: twins judged per metric, strictly; the D-011 banner in report."""

    @staticmethod
    def twins(d):
        """A.csv (display) and B.csv (headless): open holds for both contenders, next moves for swayimg
        only, open_ncc_fit differs (rig-bound), gallery has 3 runs."""
        hold = [200.0, 201.0, 199.0, 200.0, 202.0, 198.0]
        Compare.write(d / "A.csv", [("blik", "open_t_image", "ms", hold), ("swayimg", "open_t_image", "ms", hold),
                                    ("blik", "next_t_image", "ms", [30.0, 31.0, 29.0, 30.0, 32.0, 28.0]),
                                    ("swayimg", "next_t_image", "ms", [90.0, 91.0, 89.0, 90.0, 92.0, 88.0]),
                                    ("blik", "open_ncc_fit", "", [0.9] * 6), ("blik", "gallery_t", "ms", [500.0, 510.0, 490.0])])
        Compare.write(d / "B.csv", [("blik", "open_t_image", "ms", hold), ("swayimg", "open_t_image", "ms", hold),
                                    ("blik", "next_t_image", "ms", [30.0, 31.0, 29.0, 30.0, 32.0, 28.0]),
                                    ("swayimg", "next_t_image", "ms", [120.0, 121.0, 119.0, 120.0, 122.0, 118.0]),
                                    ("blik", "open_ncc_fit", "", [1.0] * 6), ("blik", "gallery_t", "ms", [500.0, 510.0, 490.0])])
        for side in ("A", "B"):  # a run-0 row (n = 1) beside the warm ones: n must still read 6
            with open(d / f"{side}.csv", "a") as fh:
                fh.write("blik,1,first-run,open_t_image,ms,0,205.0,yes,\n")
        return [str(d / "A.csv")], [str(d / "B.csv")]

    def test_per_metric_strict(self):
        from bench_kit import parity
        d = tmpdir()
        try:
            a, b = self.twins(d)
            per = parity.verdict([(a, b)], skip={"open_ncc_fit"})
            self.assertEqual({m: v["status"] for m, v in per.items()},
                             {"open_t_image": "PASS", "next_t_image": "FAIL", "open_ncc_fit": "SKIP", "gallery_t": "NOT COMPARABLE"})
            self.assertEqual(per["next_t_image"]["flagged"], ["swayimg warm 90.0 -> 120.0 (+33.3 %)"])
            self.assertEqual((per["open_t_image"]["n_a"], per["gallery_t"]["n_b"]), (6, 3))
            self.assertEqual(parity.status(per), "FAIL")
            self.assertEqual(parity.status({k: v for k, v in per.items() if k != "next_t_image"}), "NOT COMPARABLE")
            self.assertEqual(parity.status({k: v for k, v in per.items() if k in ("open_t_image", "open_ncc_fit")}), "PASS")
            self.assertEqual(parity.main(a + ["--"] + b + ["--skip", "open_ncc_fit", "--write", str(d / "out")]), 1)
            doc = json.loads((d / "out" / "parity.json").read_text())
            self.assertEqual(doc["metrics"]["open_t_image"]["status"], "PASS")
            md = (d / "out" / "parity.verdict.md").read_text()
            self.assertIn("| next_t_image | FAIL | 6 | 6 | swayimg warm 90.0 -> 120.0 (+33.3 %) |", md)
            self.assertIn("FLAG next_t_image", md)
            self.assertEqual(parity.main(a + ["--"] + b), 1)
            self.assertEqual(parity.main(a + ["--"] + b + ["--", "x"]), 2)
            # blik 2026-10-11: `A1 -- B1 A2 -- B2 A3 -- B3` pooled B1 with A2; manifests name the rig, so refuse
            for n, kind in (("A", "display"), ("B", "headless")):
                (d / f"{n}.manifest.json").write_text(json.dumps({"rig": {"kind": kind}}))
            for n in ("A2", "A3", "B2", "B3"):
                shutil.copy(d / f"{n[0]}.csv", d / f"{n}.csv")
                shutil.copy(d / f"{n[0]}.manifest.json", d / f"{n}.manifest.json")
            p = lambda n: str(d / f"{n}.csv")  # noqa: E731
            wrong = [p("A"), "--", p("B"), p("A2"), "--", p("B2"), p("A3"), "--", p("B3")]
            self.assertEqual(parity.main(wrong), 2)
            with self.assertRaises(ValueError):
                parity.verdict([([p("A")], [p("B"), p("A2")])])
            right = [p("A"), "--", p("B"), "--", p("A2"), "--", p("B2"), "--", p("A3"), "--", p("B3")]
            self.assertEqual(parity.main(right), 1)
        finally:
            shutil.rmtree(d)

    def test_tolerance_metric_in_a_twin(self):
        # a solver's energy on both rigs: one value each, judged within a bar (D-019), counted as comparable
        from bench_kit import parity
        d = tmpdir()
        try:
            Compare.write(d / "A.csv", [("gp", "final_energy", "E", [30.0])])
            Compare.write(d / "B.csv", [("gp", "final_energy", "E", [30.0 + 5e-12])])
            a, b = [str(d / "A.csv")], [str(d / "B.csv")]
            per = parity.verdict([(a, b)], tolerance={"final_energy": "1e-10"})
            self.assertEqual((per["final_energy"]["status"], per["final_energy"]["n_a"], per["final_energy"]["n_b"]), ("PASS", 1, 1))
            self.assertEqual(parity.verdict([(a, b)], tolerance="final_energy=1e-12")["final_energy"]["status"], "FAIL")
            self.assertEqual(parity.verdict([(a, b)])["final_energy"]["status"], "NOT COMPARABLE")
            self.assertEqual(parity.main(a + ["--"] + b + ["--tolerance", "final_energy=1e-10"]), 0)
        finally:
            shutil.rmtree(d)

    def test_every_excluded_row_is_named(self):
        # C-3 (T-029): 2026-10-13 the table hid blik's `cap ` rows and pqiv's empty next_t_image; each reason is named
        from bench_kit import parity
        d = tmpdir()
        try:
            hold = [200.0, 201.0, 199.0, 200.0, 202.0, 198.0]
            Compare.write(d / "A.csv", [("blik", "open_t_image", "ms", hold), ("blik", "probe_capture_ms", "ms", [6.0] * 6),
                                        ("swayimg", "open_t_image", "ms", hold), ("swayimg", "probe_capture_ms", "ms", [6.0] * 6),
                                        ("blik", "next_t_image", "ms", hold), ("qview", "next_t_image", "ms", [30.0] * 3),
                                        ("feh", "next_t_image", "ms", hold)])
            Compare.write(d / "B.csv", [("blik", "open_t_image", "ms", hold), ("blik", "probe_capture_ms", "ms", [10.0] * 6),
                                        ("swayimg", "open_t_image", "ms", hold),
                                        ("blik", "next_t_image", "ms", hold), ("qview", "next_t_image", "ms", [30.0] * 3),
                                        ("imv", "next_t_image", "ms", hold)])
            for side, who in (("A", ("pqiv",)), ("B", ("pqiv", "feh"))):  # rows with an empty value, as pqiv's next
                with open(d / f"{side}.csv", "a") as fh:
                    fh.writelines(f"{c},1,warm,next_t_image,ms,{i},,yes,\n" for c in who for i in range(6))
            a, b = [str(d / "A.csv")], [str(d / "B.csv")]
            per = parity.verdict([(a, b)], capture="probe_capture_ms:open_t_image")
            got = lambda m: {(e["contender"], e["reason"], e["detail"]) for e in per[m]["excluded"]}  # noqa: E731
            self.assertEqual(got("open_t_image"), {("blik", "cap", "A 6.0 / B 10.0 ms"),
                                                   ("swayimg", "cap?", "a side has no capture time")})
            self.assertEqual(got("next_t_image"), {("qview", "n<5", "3/3"),
                                                   ("feh", "only A", "6 rows without a value on side B"),
                                                   ("imv", "only B", ""),
                                                   ("pqiv", "MISSING", "no value on either side: A 6, B 6 rows empty or invalid")})
            self.assertEqual((per["open_t_image"]["status"], per["next_t_image"]["status"]), ("NOT COMPARABLE", "PASS"))
            line = [x for x in parity.table(per) if x.startswith("| next_t_image ")][0]
            for text in ("MISSING pqiv warm, pair 1", "only A feh warm, pair 1 (6 rows without a value on side B)",
                         "only B imv warm, pair 1", "n<5 warm: qview 3/3 (pair 1)"):
                self.assertIn(text, line)
            self.assertEqual(parity.main(a + ["--"] + b + ["--capture", "probe_capture_ms:open_t_image", "--write", str(d / "o")]), 3)
            doc = json.loads((d / "o" / "parity.json").read_text())
            self.assertIn({"pair": 1, "contender": "pqiv", "cond": "warm", "reason": "MISSING",
                           "detail": "no value on either side: A 6, B 6 rows empty or invalid"},
                          doc["metrics"]["next_t_image"]["excluded"])
            # a metric whose every row is empty still appears, NOT COMPARABLE, never silently gone
            with open(d / "A.csv", "a") as fh:
                fh.writelines(f"blik,1,warm,idle_rss,kB,{i},,yes,\n" for i in range(6))
            per = parity.verdict([(a, b)], capture="probe_capture_ms:open_t_image")
            self.assertEqual((per["idle_rss"]["status"], [e["reason"] for e in per["idle_rss"]["excluded"]]),
                             ("NOT COMPARABLE", ["MISSING"]))
        finally:
            shutil.rmtree(d)

    def test_report_banner_for_a_gated_headless_run(self):
        from bench_kit import parity, report
        d = tmpdir()
        try:
            a, b = self.twins(d)
            (d / "B.manifest.json").write_text(json.dumps({"rig": {"kind": "headless"}}))  # blik's shape, no profile
            (d / "A.manifest.json").write_text(json.dumps({"rig": {"kind": "display"}}))
            out = []
            report.table(b, out=out.append)
            self.assertTrue(out[0].startswith("NOT PUBLISHABLE (D-011 gate, O-1 open): headless run under a gated profile (B.csv); "
                                              "no parity PASS for: gallery_t, next_t_image, open_ncc_fit, open_t_image"), out[0])
            out = []
            report.table(a, out=out.append)
            self.assertTrue(out[0].startswith("| contender |"), out[0])
            per = parity.verdict([(a, b)], skip={"open_ncc_fit"})
            parity.write(per, [(a, b)], {"open_ncc_fit"}, ["t"], d / "v")
            out = []
            report.table(b, metrics=["open_t_image", "next_t_image"], out=out.append, parity=d / "v" / "parity.json")
            self.assertIn("no parity PASS for: next_t_image", out[0])
            out = []
            report.table(b, metrics=["open_t_image"], out=out.append, parity=d / "v" / "parity.json")
            self.assertTrue(out[0].startswith("publishable: headless run with a parity PASS"), out[0])
            (d / "B.manifest.json").write_text(json.dumps({"rig": {"kind": "headless"}, "profile": {"name": "unda", "publish": "local"}}))
            out = []
            report.table(b, out=out.append)
            self.assertTrue(out[0].startswith("| contender |"), out[0])
        finally:
            shutil.rmtree(d)


class CliHalf(unittest.TestCase):
    def test_redaction_and_kind_cli(self):
        d = tmpdir()
        try:
            (d / "bin").write_text("")
            home = os.environ["HOME"]
            s, _ = manifest.static("t", REPO, tested=d / "bin", host="box", driver=__file__, kind="cli",
                                   argv=["bag", "--corpus", "/home/user/private", "--out=/home/user/private/a", f"{home}/media"],
                                   redact={"/home/user/private": "corpus:real", str(d): "scratch"},
                                   extra={"common": ["--data", str(d / "data")]})
            self.assertEqual(s["command"], ["bag", "--corpus", "<corpus:real>", "--out=<corpus:real>/a", "~/media"])
            self.assertEqual(s["kind"], "cli")
            self.assertIn("not recorded", s["graphics"])
            # the map and HOME -> ~ reach every string, not only the command (a solver workbench's handoff 2026-10-10, D-016)
            self.assertEqual(s["tested"]["binary"], "<scratch>/bin")
            self.assertEqual(s["common"], ["--data", "<scratch>/data"])
            self.assertEqual(s["host"], "box")
            self.assertEqual(s["driver"]["sha256"], hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
            if (REPO / ".git").exists():  # a fleet payload is `git archive`: no .git, so no head to read (2026-10-15)
                self.assertEqual(s["driver"]["repo"]["head"],
                                 subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True,
                                                text=True).stdout.strip())
            self.assertTrue(s["driver"]["path"].endswith("tests/test_kit.py"))
            self.assertEqual(manifest.static("t", REPO, host=False)[0]["host"], "not recorded")
        finally:
            shutil.rmtree(d)

    def test_corpus_pick_within_a_budget(self):
        from bench_kit import corpus
        d = tmpdir()
        try:
            src = d / "src"
            src.mkdir()
            for i, kb in enumerate((400, 300, 300, 200)):
                (src / f"f{i}").write_bytes(b"x" * kb * 1000)
            picked = corpus.pick(src, lambda p: True, 0.8)
            self.assertEqual([str(r) for _p, r in picked], ["f0", "f1"])
            spec = {"s": (src, lambda p: True, 0.8)}
            info = corpus.build(d / "out", "c1", spec, out=lambda *_: None)
            self.assertEqual((info["files"], info["bytes"]), (2, 700_000))
            # archive_tool handoff 2026-10-31, item 3: the corpus holds the picked files only, the record says whose
            self.assertEqual(sorted(p.name for p in (d / "out" / "c1").rglob("*") if p.is_file()), ["f0", "f1"])
            self.assertEqual(json.loads((d / "out" / "c1.json").read_text())["made_by"], "bench_kit.corpus")
            corpus.build(d / "out", "c1", spec, out=lambda *_: None)  # a kit-made corpus is replaced
            (d / "out" / "old").mkdir()
            (d / "out" / "old" / corpus.MARK).write_text("made by bench_kit.corpus\n")  # 0.2.48's corpus
            corpus.build(d / "out", "old", spec, out=lambda *_: None)
            self.assertFalse((d / "out" / "old" / corpus.MARK).exists())
            (d / "out" / "foreign").mkdir()
            with self.assertRaises(SystemExit):
                corpus.build(d / "out", "foreign", spec, out=lambda *_: None)
            self.assertTrue((d / "out" / "foreign").is_dir())
        finally:
            shutil.rmtree(d)

    def test_corpus_builds_in_tar_name_order(self):
        """archive_tool handoff 2026-10-31, item 5: every file is created in per-directory name order, depth first
        (`tar --sort=name`), the top level too; the record carries the listing's order hash."""
        from bench_kit import corpus
        d = tmpdir()
        try:
            for label in ("b", "a-b", "a"):
                (d / label / "x").mkdir(parents=True)
                (d / label / "x" / "1").write_text(label)
                (d / label / "y").write_text(label)
            made = []
            real = shutil.copyfile
            with mock.patch("bench_kit.corpus.shutil.copyfile", side_effect=lambda s, t: (made.append(Path(t)), real(s, t))[1]):
                info = corpus.build(d / "out", "c", {lab: (d / lab, lambda p: True, 0) for lab in ("b", "a-b", "a")},
                                    out=lambda *_: None)
            self.assertTrue(made)
            self.assertEqual([p.relative_to(d / "out" / "c").as_posix() for p in made],
                             ["a/x/1", "a/y", "a-b/x/1", "a-b/y", "b/x/1", "b/y"])
            self.assertEqual(info["order_sha256"], corpus.order(d / "out" / "c"))
            self.assertTrue(info["order_sha256"].startswith("sha256:"))
        finally:
            shutil.rmtree(d)

    def test_cmdbench_rows_and_invalid_runs(self):
        from bench_kit import cmdbench
        d = tmpdir()
        try:
            (d / "corpus").mkdir()
            (d / "corpus" / "a").write_text("abc")
            cs = [cmdbench.Contender("ok", lambda w, c: ["cp", "-r", str(c), str(w / "copy")], "cp 1"),
                  cmdbench.Contender("bad", lambda w, c: ["sh", "-c", "echo nope >&2; exit 3"], "sh 1")]
            path = cmdbench.run(cs, d / "corpus", "tiny", 2, d / "res" / "x.csv", REPO, log=lambda *_: None)
            _h, rows = results.load(path)
            data, invalid, _ = results.aggregate(rows)
            self.assertEqual(len(data["wall_s"][("ok", "tiny")]), 2)
            self.assertEqual(invalid[("wall_s", "bad", "tiny")], 2)
            self.assertIn("exit 3: nope", next(r["note"] for r in rows if r["contender"] == "bad"))
            doc = json.loads(Path(str(path.with_suffix("")) + ".manifest.json").read_text())
            self.assertEqual((doc["corpus"]["label"], doc["kind"]), ("tiny", "cli"))
            h, _rows = results.load(path)
            self.assertEqual(h["floor_n"], "10")  # T-064: the launch floor in the header
            self.assertGreater(float(h["true_floor_wall_ms"]), 0)
        finally:
            shutil.rmtree(d)

    def disk_dir(self):
        """A temp dir on a real file system: the suite's own are on /tmp, a tmpfs, whose files are nothing but memory."""
        d = Path(tempfile.mkdtemp(prefix="bench-kit-test-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, d)
        if subprocess.run(["stat", "-f", "-c", "%T", str(d)], capture_output=True, text=True).stdout.strip() in ("tmpfs", "ramfs"):
            self.skipTest("/var/tmp is a tmpfs here")
        return d

    @unittest.skipUnless(shutil.which("fincore"), "needs util-linux's fincore")
    def test_a_corpus_leaves_the_page_cache_and_comes_back(self):
        from bench_kit import pagecache
        d = self.disk_dir()
        (d / "c" / "sub").mkdir(parents=True)
        (d / "c" / "big").write_bytes(os.urandom(8 << 20))  # just written: dirty pages, which DONTNEED alone keeps
        (d / "c" / "sub" / "two words").write_bytes(b"x" * 5000)
        (d / "c" / "empty").write_bytes(b"")
        (d / "c" / "link").symlink_to(d / "c" / "big")
        self.assertGreater(pagecache.cached_pct(d / "c"), 99)
        self.assertEqual(pagecache.evict(d / "c"), 3)
        self.assertLess(pagecache.put(d / "c", "cold")[0], 1)
        (d / "c" / "big").read_bytes()
        self.assertGreater(pagecache.cached_pct(d / "c"), 99)
        self.assertEqual(pagecache.put(d / "c", "cold"), (0.0, None))
        (d / "c" / "big").read_bytes()
        real, tries = pagecache.evict, []
        with mock.patch.object(pagecache, "evict", lambda root: tries.append(root) or len(tries) > 2 and real(root)):  # two that do nothing
            self.assertEqual((pagecache.put(d / "c", "cold"), len(tries)), ((0.0, None), 3))
        self.assertEqual(pagecache.put(d / "c", "warm"), (100.0, None))
        self.assertIsNone(pagecache.cached_pct(d / "c" / "empty"))
        t = tmpdir()
        self.addCleanup(shutil.rmtree, t)
        (t / "a").write_bytes(b"x" * 9000)
        if subprocess.run(["stat", "-f", "-c", "%T", str(t)], capture_output=True, text=True).stdout.strip() == "tmpfs":
            pct, why = pagecache.put(t, "cold")
            self.assertEqual(pct, 100.0)
            self.assertRegex(why, r"^not cold: 100.0 % .* \(on tmpfs\)$")
        with self.assertRaises(ValueError):
            pagecache.put(t, "lukewarm")

    @unittest.skipUnless(shutil.which("fincore"), "needs util-linux's fincore")
    def test_cmdbench_makes_every_launch_cold_or_warm_and_records_the_share(self):
        from bench_kit import cmdbench, pagecache
        d = self.disk_dir()
        (d / "corpus").mkdir()
        (d / "corpus" / "a").write_bytes(b"x" * 3_000_000)
        cs = [cmdbench.Contender("cat", lambda w, c: ["cat", str(c / "a")], "cat 1")]
        kw = {"log": lambda *_: None, "monitor": False, "floor_n": 0}
        for state, want in (("cold", 0.0), ("warm", 100.0)):  # each launch reads the file, so the second is cold by eviction only
            path = cmdbench.run(cs, d / "corpus", "tiny", 2, d / "res" / f"{state}.csv", REPO, cache=state, **kw)
            head, rows = results.load(path)
            self.assertEqual(head["corpus_cache"], state)
            got = [(float(r["value"]), r["valid"]) for r in rows if r["metric"] == pagecache.METRIC]
            self.assertEqual(got, [(want, "yes")] * 2, state)
        path = cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "none.csv", REPO, **kw)
        head, rows = results.load(path)
        self.assertNotIn("corpus_cache", head)
        self.assertFalse([r for r in rows if r["metric"] == pagecache.METRIC])
        rep = compare.report([str(d / "res" / "cold.csv")], [str(d / "res" / "warm.csv")])  # 0 against 100: shown, not judged
        self.assertTrue(next(x for x in rep["text"].splitlines() if pagecache.METRIC in x).startswith("skip"))
        with mock.patch.object(pagecache, "evict", lambda root: 0):  # an eviction that does nothing makes no cold run
            path = cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "bad.csv", REPO, cache="cold", **kw)
        rows = results.load(path)[1]
        self.assertEqual({r["valid"] for r in rows}, {"no"})
        self.assertRegex(rows[0]["note"], r"not cold: (100|9\d)\.\d %")  # under memory pressure the kernel takes back a page by itself
        with self.assertRaises(SystemExit):
            cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "x.csv", REPO, cache="hot", **kw)

    def test_cmdbench_keeps_the_callers_manifest_fields(self):
        """archive_tool handoff 2026-10-31, item 1: a caller's `extra` joins cmdbench's corpus field; a key named like
        cmdbench's own exits before anything runs."""
        from bench_kit import cmdbench
        d = tmpdir()
        try:
            (d / "corpus").mkdir()
            (d / "corpus" / "a").write_text("abc")
            cs = [cmdbench.Contender("ok", lambda w, c: ["true"], "true 1")]
            path = cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "x.csv", REPO, log=lambda *_: None,
                                monitor=False, floor_n=0, extra={"tool_versions": {"xz": "5.8"}})
            doc = json.loads(Path(str(path.with_suffix("")) + ".manifest.json").read_text())
            self.assertEqual((doc["tool_versions"], doc["corpus"]["label"]), ({"xz": "5.8"}, "tiny"))
            with self.assertRaises(SystemExit):
                cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "y.csv", REPO, log=lambda *_: None,
                             monitor=False, floor_n=0, extra={"corpus": "mine"})
            self.assertFalse((d / "res" / "y.csv").exists())
        finally:
            shutil.rmtree(d)

    def test_cmdbench_escaped_child_invalidates_its_rows(self):
        # T-064: a launch that left a daemon behind is never a valid number; the note names it
        from bench_kit import cmdbench
        d = tmpdir()
        escaped = []
        try:
            (d / "corpus").mkdir()
            (d / "corpus" / "a").write_text("abc")
            cs = [cmdbench.Contender("daemon", lambda w, c: [sys.executable, "-I", "-S", "-c", Probes.DAEMON], "1")]
            path = cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "x.csv", REPO, log=lambda *_: None, floor_n=0)
            h, rows = results.load(path)
            self.assertNotIn("true_floor_wall_ms", h)  # floor_n=0 leaves it out
            esc = [r for r in rows if r["metric"] == "escaped_procs"]
            self.assertEqual([r["value"] for r in esc], ["1"])
            self.assertEqual({r["valid"] for r in rows}, {"no"})
            note = rows[0]["note"]
            self.assertIn("1 processes outlived the command", note)
            escaped = [(None, int(note.rsplit("(", 1)[1].rstrip(")")))]
        finally:
            Probes.stop_ours(escaped)
            shutil.rmtree(d)

    def test_contenders_check_by_name_ignores_the_benchs_own(self):
        d = tmpdir()
        prog = d / "kitzzsleep"
        shutil.copy("/usr/bin/sleep", prog)
        owner = subprocess.Popen([str(prog), "30"])
        ours = None
        try:
            time.sleep(0.2)
            self.assertEqual(preflight.running({"kitzzsleep"}), ["kitzzsleep"])
            owner.kill()
            owner.wait()
            ours = subprocess.Popen([str(prog), "30"], env=dict(os.environ, BENCH_KIT_RT="/tmp/bench-kit-test"))
            time.sleep(0.2)
            self.assertEqual(preflight.running({"kitzzsleep"}), [])
        finally:
            for p in (owner, ours):
                if p and p.poll() is None:
                    p.kill()
                    p.wait()
            shutil.rmtree(d)

    def test_a_skipped_chunk_runs_again(self):
        from bench_kit import preflight
        d = tmpdir()
        prog = d / "kitzzsleep"
        shutil.copy("/usr/bin/sleep", prog)
        real, real_kernel = preflight.governors, preflight.kernel_installed
        preflight.governors = lambda: ["performance"]  # only the contender check is under test, not this host's governor
        preflight.kernel_installed = lambda: ("test", True)  # nor its kernel (a box between update and reboot)
        try:
            (d / "fake.py").write_text("import sys\ntag = sys.argv[sys.argv.index('--tag') + 1]\n"
                                       f"open(f'{d}/2026-test-{{tag}}.csv', 'w').write('contender,version,condition,metric,unit,run,value,valid,note\\n')\n")
            (d / "m.toml").write_text(f'[t]\ncommand = ["{sys.executable}", "-I", "{d / "fake.py"}"]\n'
                                      f'checks = {{ contenders = ["kitzzsleep"], load_limit = 999, hog_limit = 99 }}\n'
                                      '[[t.chunk]]\nid = "A"\n')
            blocker = subprocess.Popen([str(prog), "30"])
            time.sleep(0.2)
            chunks.main(["--matrix", str(d / "m.toml"), "--results", str(d), "--run", "t", "--keep-going", "--max-wait-min", "0"])
            blocker.kill()
            blocker.wait()
            self.assertEqual(json.loads((d / "t.state.json").read_text())["chunks"]["A"]["result"], "skipped")
            chunks.main(["--matrix", str(d / "m.toml"), "--results", str(d), "--run", "t", "--keep-going"])
            self.assertEqual(json.loads((d / "t.state.json").read_text())["chunks"]["A"]["result"], "done")
        finally:
            preflight.governors, preflight.kernel_installed = real, real_kernel
            shutil.rmtree(d)


class Thermal(unittest.TestCase):
    """probes.thermal on a stubbed sysfs root (journal 0069)."""

    def sysfs(self, cpus, hwmon, throttle=None):
        root = tmpdir()
        self.addCleanup(shutil.rmtree, root)
        for i, (cur, top) in enumerate(cpus):
            c = root / f"devices/system/cpu/cpu{i}/cpufreq"
            c.mkdir(parents=True)
            (c / "scaling_cur_freq").write_text(f"{cur}\n")
            (c / "cpuinfo_max_freq").write_text(f"{top}\n")
            if throttle:
                tt = root / f"devices/system/cpu/cpu{i}/thermal_throttle"
                tt.mkdir()
                (tt / "core_throttle_count").write_text(f"{throttle[0][i]}\n")
                (tt / "package_throttle_count").write_text(f"{throttle[1]}\n")
        for n, (name, temps) in enumerate(hwmon):
            h = root / f"class/hwmon/hwmon{n}"
            h.mkdir(parents=True)
            (h / "name").write_text(name + "\n")
            for k, (label, milli) in enumerate(temps, 1):
                (h / f"temp{k}_input").write_text(f"{milli}\n")
                if label:
                    (h / f"temp{k}_label").write_text(label + "\n")
        return root

    def test_intel_package_wins_over_cores_and_other_chips(self):
        from bench_kit.probes import thermal
        root = self.sysfs([(800000, 3000000), (2400000, 3000000), (1200000, 3100000)],
                          [("nvme", [("Composite", 70000)]),
                           ("coretemp", [("Core 0", 61000), ("Package id 0", 64000), ("Core 1", 66000)])],
                          throttle=([3, 4, 5], 7))
        self.assertEqual(thermal.read(root), {"clock_mhz_min": 800, "clock_mhz_median": 1200, "clock_mhz_max": 2400,
                                              "clock_max_mhz": 3100, "temp_c": 64.0,
                                              "temp_sensor": "coretemp/Package id 0",
                                              "core_throttle": 12, "package_throttle": 7})

    def test_no_package_label_takes_the_hottest_core_amd_takes_tctl(self):
        from bench_kit.probes import thermal
        braswell = self.sysfs([(480000, 2080000)], [("coretemp", [("Core 0", 50000), ("Core 1", 53000)])])
        self.assertEqual(thermal.package_temp(braswell), (53.0, "coretemp/Core 1"))
        amd = self.sysfs([(3000000, 5000000)], [("amdgpu", [("edge", 40000)]),
                                                 ("k10temp", [("Tccd1", 48000), ("Tctl", 57500)])])
        self.assertEqual(thermal.package_temp(amd), (57.5, "k10temp/Tctl"))
        self.assertNotIn("core_throttle", thermal.read(amd))  # AMD offers no counters: left out, not 0

    def test_a_box_with_nothing_readable_reads_empty(self):
        from bench_kit.probes import thermal
        root = tmpdir()
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual(thermal.read(root), {})
        self.assertEqual(thermal.text(thermal.window([{}, {}])), "thermal: nothing readable")
        self.assertEqual(thermal.window([]), {})

    def test_the_window_keeps_ends_peak_lowest_clock_and_throttle_growth(self):
        from bench_kit.probes import thermal
        rs = [{"temp_c": 50.0, "clock_mhz_median": 3000, "core_throttle": 2, "package_throttle": 1},
              {"temp_c": 81.0, "clock_mhz_median": 1800, "core_throttle": 9, "package_throttle": 4},
              {"temp_c": 70.0, "clock_mhz_median": 2900, "core_throttle": 9, "package_throttle": 4}]
        w = thermal.window(rs)
        self.assertEqual((w["temp_c_peak"], w["clock_mhz_median_min"], w["core_throttle_delta"],
                          w["package_throttle_delta"], w["samples"]), (81.0, 1800, 7, 3, 3))
        self.assertIn("temp 50 -> 70 C (peak 81)", thermal.text(w))
        # D-080: inferred time throttled where a box has no counters (the old notebook): hot, slow, both, times the interval
        rs = [{"temp_c": t, "clock_mhz_median": c, "clock_max_mhz": 2800} for t, c in
              ((40.0, 400), (86.0, 2600), (90.0, 1300), (88.0, 1200), (70.0, 2500))]
        w = thermal.window(rs, every=2.0)
        self.assertEqual((w["hot_s"], w["clock_low_s"], w["hot_clock_low_s"]), (6.0, 6.0, 4.0))
        self.assertIn("6 s at >= 85 C, 6 s under half clock (4 s both)", thermal.text(w))
        self.assertNotIn("hot_s", thermal.window([{"clock_mhz_median": 1}]))  # no temperature: left out, not 0
        root = self.sysfs([(1000000, 2000000)], [("coretemp", [("Package id 0", 45000)])])
        (root / "proc").mkdir()
        (root / "proc" / "stat").write_text("cpu  100 0 50 1000 10 0 0 0 0 0\ncpu0 100 0 50 1000 10 0 0 0 0 0\n")
        m = thermal.Monitor(every=0.05, root=root, proc=root / "proc").start()
        deadline = time.monotonic() + 10
        while len(m._readings) < 3 and time.monotonic() < deadline:  # the event: three samples taken
            time.sleep(0.01)
        w = m.stop()
        self.assertGreaterEqual(w["samples"], 3)
        self.assertEqual((w["start"]["temp_c"], w["end"]["clock_mhz_median"]), (45.0, 1000))
        self.assertEqual((w["start"]["jiffies_busy"], w["start"]["jiffies_total"], w["start"]["cpus"]), (150, 1160, 1))
        self.assertEqual(w["load_s"], 0)  # the stat file never moved: no sample under load
        self.assertIn("0 s under load", thermal.text(w))

    def test_a_trimmed_clock_shows_under_load(self):
        # T-098 (journal 0072): one box's room half trimmed to about 2.2 GHz, its cool half held about 2.8, and both read
        # "0 s under half clock"; the fastest core's clock over the samples under load tells them apart
        from bench_kit.probes import thermal

        def half(base):
            rs, busy, total = [], 0, 0
            for i in range(25):  # 5 idle seconds, then 20 with 3.8 of 4 cores busy
                loaded = i >= 5
                busy, total = busy + (380 if loaded else 4), total + 400
                clock = base + ((i - 5) % 5) * 20 if loaded else 1400
                rs.append({"clock_mhz_median": clock - 50 if loaded else 400, "clock_mhz_max": clock,
                           "clock_max_mhz": 3100, "temp_c": 80.0, "jiffies_busy": busy, "jiffies_total": total,
                           "cpus": 4})
            return thermal.window(rs)
        room, cool = half(2200), half(2800)
        # the old reading cannot tell them apart: only the idle seconds are under half clock, in both halves
        self.assertEqual((room["clock_low_s"], cool["clock_low_s"]), (5.0, 5.0))
        self.assertEqual((room["load_s"], room["clock_mhz_load_median"], room["clock_mhz_load_p10"]), (20, 2240, 2200))
        self.assertEqual((cool["load_s"], cool["clock_mhz_load_median"], cool["clock_mhz_load_p10"]), (20, 2840, 2800))
        self.assertIn("under load 20 s: fastest core median 2240 MHz, p10 2200", thermal.text(room))
        self.assertIn("under load 20 s: fastest core median 2840 MHz, p10 2800", thermal.text(cool))
        self.assertEqual([thermal._p10(list(range(n))) for n in (1, 10, 11, 20)], [0, 0, 1, 1])
        old = [{"clock_mhz_median": 1000, "clock_mhz_max": 2000, "clock_max_mhz": 3100}] * 3  # a record from before T-098
        self.assertNotIn("load_s", thermal.window(old))
        self.assertNotIn("under load", thermal.text(thermal.window(old)))


class Sweep(unittest.TestCase):
    SPACE = {"eps": ["1e-4", "2e-8"], "depth": [2, 3, 4]}

    def test_points_ids_argv_strict(self):
        from bench_kit import sweep
        ps = sweep.points(self.SPACE)
        self.assertEqual(len(ps), 6)
        self.assertEqual([sweep.ident(p) for p in ps][:4],
                         ["eps=1e-4,depth=2", "eps=1e-4,depth=3", "eps=1e-4,depth=4", "eps=2e-8,depth=2"])
        self.assertEqual(sweep.argv(["solver", "--eps", "{eps}", "--multilevel", "11,{depth}"], ps[5]),
                         ["solver", "--eps", "2e-8", "--multilevel", "11,4"])
        self.assertEqual(sweep.argv(["cp", "{corpus}", "{work}/o{n}"], {"n": 1}, {"work": "/w", "corpus": "/c"}),
                         ["cp", "/c", "/w/o1"])                                   # extra names may go unused
        with self.assertRaises(ValueError):
            sweep.argv(["solver", "{eps}", "{depth}", "{kappa}"], ps[0])          # not a parameter
        with self.assertRaises(ValueError):
            sweep.argv(["solver", "{eps}"], ps[0])                                # depth swept, never used
        with self.assertRaises(ValueError):
            sweep.points({"eps": []})
        self.assertEqual(list(sweep.record(self.SPACE)), [sweep.ident(p) for p in ps])
        self.assertEqual(sweep.parse_space(["eps=1e-4,2e-8", "d=2"]), {"eps": ["1e-4", "2e-8"], "d": ["2"]})
        self.assertEqual(sweep.main(["eps=1,2", "--", "x", "{eps}"]), 0)
        self.assertEqual(sweep.main(["eps=1,2"]), 2)

    def test_cmdbench_runs_a_sweep(self):
        from bench_kit import cmdbench, sweep
        d = tmpdir()
        try:
            (d / "corpus").mkdir()
            (d / "corpus" / "a").write_text("abc")
            space = {"n": [1, 2]}
            cs = sweep.contenders(["cp", "-r", "{corpus}", "{work}/copy-{n}"], space, version=lambda p: f"cp {p['n']}")
            self.assertEqual([c.id for c in cs], ["n=1", "n=2"])
            path = cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "x.csv", REPO, log=lambda *_: None, sweep=space)
            _h, rows = results.load(path)
            data, invalid, versions = results.aggregate(rows)
            self.assertEqual(sorted(k[0] for k in data["wall_s"]), ["n=1", "n=2"])
            self.assertEqual((dict(invalid), versions["n=2"]), ({}, "cp 2"))
            doc = json.loads(Path(str(path.with_suffix("")) + ".manifest.json").read_text())
            self.assertEqual(doc["sweep"], {"n=1": {"n": 1}, "n=2": {"n": 2}})
        finally:
            shutil.rmtree(d)

    def test_a_point_fills_the_environment_as_it_fills_argv(self):
        # T-054: the parameter reaches the child through its environment, and the manifest names it
        from bench_kit import cmdbench, sweep
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        (d / "corpus").mkdir()
        (d / "corpus" / "a").write_text("abc")
        said, space = {}, {"kv": ["f16", "q8_0"]}

        def verify(c, work, corpus):
            said[c.id] = (work / "said").read_text().split()
            return True, "", {}
        cs = sweep.contenders(["sh", "-c", 'echo "$KV $AT $KEPT" > said'], space, verify=verify,
                              env={"KV": "{kv}", "AT": "{work}/x"})
        path = cmdbench.run(cs, d / "corpus", "tiny", 1, d / "res" / "x.csv", REPO, log=lambda *_: None, sweep=space, floor_n=0,
                            env={**os.environ, "KEPT": "yes"}, monitor=False)
        self.assertEqual({k: (v[0], Path(v[1]).name, v[2]) for k, v in said.items()},
                         {"kv=f16": ("f16", "x", "yes"), "kv=q8_0": ("q8_0", "x", "yes")})
        doc = json.loads(Path(str(path.with_suffix("")) + ".manifest.json").read_text())
        self.assertEqual(doc["contender_env"], {"kv=f16": {"KV": "f16", "AT": "{work}/x"}, "kv=q8_0": {"KV": "q8_0", "AT": "{work}/x"}})
        with self.assertRaises(ValueError):
            sweep.fill(["x"], {"KV": "{kv}"}, {"kv": 1, "n": 2})   # n swept, never used
        with self.assertRaises(ValueError):
            sweep.fill(["x", "{kv}"], {"N": "{n}"}, {"kv": 1})     # n is no parameter
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sweep.main(["kv=f16,q8_0", "--env", "KV={kv}", "--", "serve"]), 0)
        self.assertEqual(out.getvalue().splitlines(), ["kv=f16\tKV=f16 serve", "kv=q8_0\tKV=q8_0 serve"])

    def test_before_runs_ahead_of_each_launch_of_its_own_contender_untimed(self):
        # T-056: reeve evicted in the verify hook of whichever contender came before; now the contender says it itself
        from bench_kit import cmdbench
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        (d / "corpus").mkdir()
        (d / "corpus" / "a").write_text("abc")
        order = d / "order"
        order.write_text("")

        def note(what):
            with open(order, "a") as f:
                f.write(what + "\n")

        def before(c, work, corpus):
            note(f"before {c.id}")
            time.sleep(0.5)
        cs = [cmdbench.Contender(i, lambda w, c, i=i: ["sh", "-c", f"echo ran {i} >> {order}"], "1", before=b)
              for i, b in (("a", None), ("b", before))]
        path = cmdbench.run(cs, d / "corpus", "tiny", 2, d / "res" / "x.csv", REPO, log=lambda *_: None, floor_n=0, monitor=False)
        self.assertEqual(order.read_text().splitlines(), ["ran a", "before b", "ran b"] * 2)
        head, rows = results.load(path)
        self.assertEqual(head["before"], "b")
        self.assertLess(max(float(r["value"]) for r in rows if r["metric"] == "wall_s"), 0.5)


class Api(unittest.TestCase):
    def test_every_listed_name_imports(self):
        import importlib
        import bench_kit
        for mod, names in bench_kit.API.items():
            try:
                m = importlib.import_module(f"bench_kit.{mod}")
            except ImportError as e:  # an optional dependency (pyte, numpy, evdev)
                self.assertIn(mod, ("probes.ptyprobe", "probes.region", "uinput"), e)
                continue
            for n in names:
                self.assertTrue(hasattr(m, n), f"bench_kit.{mod}.{n} is listed in API but missing")

    def test_rig_log_carries_the_time(self):
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rig.log("up")
        self.assertRegex(buf.getvalue(), re.compile(r"^rig: \d\d:\d\d:\d\d up\n$"))

    def test_require_in_0x_wants_the_same_minor(self):
        import bench_kit
        major, minor, _patch = (int(x) for x in bench_kit.__version__.split("."))
        bench_kit.require(f"{major}.{minor}")
        with self.assertRaises(SystemExit):
            bench_kit.require(f"{major}.{minor + 1}")
        if minor:
            with self.assertRaises(SystemExit):
                bench_kit.require(f"{major}.{minor - 1}")

    def test_shapes_a_consumer_unpacks(self):
        """a solver workbench's handoff 2026-10-10 (D-020): a consumer unpacks these; a changed shape of an API name is a new
        name or the minor (D-014), never a patch - 0.2.5 grew load_side from five to six and broke its report."""
        import dataclasses
        from bench_kit.probes import cmd
        d = tmpdir()
        try:
            w = results.Writer(d / "s.csv", {"date": "test", "tolerance": "open_ms=1"})
            w.row(contender="a", version="1", condition="warm", metric="open_ms", unit="ms", run=1, value=10, valid="yes")
            w.row(contender="b", version="1", condition="warm", metric="open_ms", unit="ms", run=1, value=11, valid="yes")
            w.close()
            loaded = results.load(d / "s.csv")
            self.assertEqual(len(loaded), 2)                                   # header, rows
            self.assertEqual(len(results.aggregate(loaded[1])), 3)             # data, invalid, versions
            side = compare.load_side([d / "s.csv"])
            self.assertEqual(len(side), 6)                                     # + units, deterministic, tolerance
            self.assertEqual(len(manifest.static("t", REPO)), 2)               # doc, packages
            keys = {"metric", "contender", "cond", "va", "vb", "det", "tol", "skipped", "enough", "comparable", "flagged",
                    "mark", "ma", "iqa", "pa", "mb", "iqb", "pb", "d", "pct"}  # the last eight when both sides have values
            rows = compare.judge(side, side)
            self.assertEqual({r["contender"] for r in rows}, {"a", "b"})
            for r in rows:
                self.assertEqual(set(r), keys, r["contender"])
            # D-058: `escaped` appended with a default (0.2.19); every consumer reads Result by attribute,
            # and the first six keep their order for a positional construction
            self.assertEqual(tuple(f.name for f in dataclasses.fields(cmd.Result)),
                             ("wall_s", "cpu_pct", "maxrss_kib", "peak_tree_kib", "rc", "err", "escaped"))
        finally:
            shutil.rmtree(d)


class Left(unittest.TestCase):
    def test_another_sessions_rig_is_not_the_suites_leftover(self):
        # 2026-12-22: hs2tool's rig came up during the suite and six modules failed on its dir
        from bench_kit import marker
        marks, uid = tmpdir(), os.getuid()
        dirs = [marks, Path(tempfile.gettempdir()) / f"bench-kit-kittest-other-{uid}"]
        try:
            with mock.patch.object(common, "OWNER_MARKS", marks), \
                    mock.patch.object(common, "TMP_BEFORE", common.TMP_BEFORE | {marks.name}):
                common.check_left(0)
                dirs[1].mkdir()
                with self.assertRaisesRegex(AssertionError, "bench-kit-kittest-other"):
                    common.check_left(0)  # no mark: the suite's own
                with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(marks)}):
                    p = marker.put("timed", "kittest-other", "rig up", name="rig-kittest-other")
                common.check_left(0)
                p.write_text(json.dumps({**json.loads(p.read_text()), "start_time": 1}))
                with self.assertRaisesRegex(AssertionError, "bench-kit-kittest-other"):
                    common.check_left(0)  # its holder is gone
        finally:
            for d in dirs:
                shutil.rmtree(d, ignore_errors=True)


class Marker(unittest.TestCase):
    """D-022: a mark for every check; others see it, stale ones go, the caller's own and its project's are skipped."""

    def setUp(self):
        for f in MARKS.glob("*.json"):
            f.unlink()

    def sleeper(self):
        """Another session's process: a `sleep` orphaned at once (not this test's descendant), stopped by the pid
        recorded at its start, never by name."""
        pid = int(subprocess.run(["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True).stdout)
        self.addCleanup(self.stop, pid)
        return pid

    @staticmethod
    def stop(pid):
        from bench_kit import marker
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            return
        end = time.monotonic() + 3
        while marker.start_time(pid) is not None and time.monotonic() < end:
            time.sleep(0.02)

    def test_put_live_stale_and_skips(self):
        from bench_kit import marker
        s = self.sleeper()
        path = marker.put("timed", "other", "a batch", pid=s, eta="12:00")
        self.assertEqual([m["what"] for m in marker.live()], ["a batch"])
        self.assertEqual(marker.live(project="other"), [])  # a project's own mark: never waited on
        self.assertEqual(marker.status(marker.live()), marker.TIMED)
        self.assertIn("timed other since", marker.describe(marker.live()[0]))
        with marker.hold("busy", "me", "a build"):  # held by this process: never waited on by it
            self.assertEqual(len(marker.live()), 1)
            self.assertEqual(len(list(MARKS.glob("*.json"))), 2)
        self.assertEqual(len(list(MARKS.glob("*.json"))), 1)
        s2 = self.sleeper()
        marker.put("busy", "gone", "x", pid=s2)
        self.stop(s2)
        gone = []
        self.assertEqual(len(marker.live(stale=gone)), 1)  # the dead pid's mark is removed and reported
        self.assertEqual(len(gone), 1)
        doc = json.loads(path.read_text())
        doc["start_time"] -= 1  # the same pid, another process: stale
        path.write_text(json.dumps(doc))
        self.assertEqual(marker.live(), [])
        with self.assertRaises(ValueError):
            marker.put("idle", "p", "x")

    def test_busy_refuses_beside_a_timed_run(self):
        from bench_kit import marker
        s = self.sleeper()
        marker.put("timed", "other", "a batch", pid=s)
        self.assertEqual(marker.busy_main(["--", "true"]), marker.TIMED)
        out = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "marker.py")], capture_output=True, text=True)
        self.assertEqual(out.returncode, 3)
        self.assertIn("a batch", out.stdout)
        self.stop(s)
        seen = MARKS.parent / f"{MARKS.name}-seen.txt"
        self.addCleanup(lambda: seen.unlink(missing_ok=True))
        code = "import os, sys; open(sys.argv[1], 'w').write(' '.join(sorted(os.listdir(sys.argv[2]))))"
        self.assertEqual(marker.busy_main(["--project", "kit", "--", sys.executable, "-I", "-c", code, str(seen), str(MARKS)]), 0)
        self.assertRegex(seen.read_text(), r"^busy-kit-\d+\.json$")  # held while the command ran; the stale one gone
        self.assertEqual(marker.busy_main(["--", "sh", "-c", "exit 7"]), 7)
        self.assertEqual(list(MARKS.glob("*.json")), [])
        self.assertEqual(marker.busy_main(["true"]), 2)

    def test_busy_names_the_callers_own_rig(self):
        # unda's handoff 2026-11-18: the rig's mark is held by its dbus-daemon, no ancestor of the caller; busy.py
        # still refuses (a build would disturb a run in that rig), and says a check inside the rig needs no busy.py.
        from bench_kit import marker
        s = self.sleeper()
        try:
            marker.put("timed", "unda", "rig up (dbus, audio)", pid=s, name="rig-unda")
            err = io.StringIO()
            with mock.patch.object(sys, "stderr", err):
                self.assertEqual(marker.busy_main(["--project", "unda", "--", "true"]), marker.TIMED)
            self.assertIn("unda's own rig", err.getvalue())
            err = io.StringIO()
            with mock.patch.object(sys, "stderr", err):
                self.assertEqual(marker.busy_main(["--project", "blik", "--", "true"]), marker.TIMED)
            self.assertNotIn("own rig", err.getvalue())
            self.assertIn("ask the owner", err.getvalue())
        finally:
            self.stop(s)

    def test_a_plan_mark_holds_between_runs(self):
        # D-034 (blik, 2026-10-12): a session's plan is on between its runs; exit 5; busy.py refuses; until ends it
        from bench_kit import marker
        s = self.sleeper()
        path = marker.put("plan", "other", "S2 parts A-B", pid=s, until=time.time() + 600)
        self.assertEqual(marker.status(marker.live()), marker.PLAN)
        self.assertIn("until", marker.describe(marker.live()[0]))
        out = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "marker.py")], capture_output=True, text=True)
        self.assertEqual(out.returncode, 5)
        self.assertIn("a bench plan is on", out.stdout)
        self.assertEqual(marker.busy_main(["--", "true"]), marker.PLAN)
        marker.put("timed", "other", "a run", pid=s, name="timed-other-run")
        self.assertEqual(marker.status(marker.live()), marker.TIMED)  # a live run outranks the plan
        doc = json.loads(path.read_text())
        doc["until"] = time.time() - 1  # past its --until: stale, whatever its pid
        path.write_text(json.dumps(doc))
        gone = []
        self.assertEqual([m["kind"] for m in marker.live(stale=gone)], ["timed"])
        self.assertEqual(gone, [path.name])
        self.stop(s)
        # this session's own plan: held by an ancestor, so never waited on by its own checks
        self.assertEqual(marker.plan_main(["--start", "a test plan", "--project", "kit-test"]), 0)
        self.assertEqual(len(list(MARKS.glob("plan-kit-test-*.json"))), 1)
        self.assertEqual(marker.live(), [])
        self.assertEqual(marker.busy_main(["--", "true"]), 0)
        self.assertEqual(marker.plan_main(["--end", "--project", "kit-test"]), 0)
        self.assertEqual(marker.plan_main(["--end", "--project", "kit-test"]), 1)
        self.assertEqual(list(MARKS.glob("*.json")), [])
        nine = time.mktime((2026, 10, 12, 9, 0, 0, 0, 0, -1))
        self.assertEqual(marker.until_ts("10:30", now=nine), nine + 5400)
        self.assertEqual(marker.until_ts("08:00", now=nine), nine - 3600 + 86400)
        with self.assertRaises(ValueError):
            marker.until_ts("25:00")

    def test_a_chunk_waits_out_another_projects_mark(self):
        from bench_kit import marker
        s = self.sleeper()
        marker.put("busy", "other", "cargo build --release", pid=s)
        row = next(r for r in preflight.run(marks="mine") if r.name == "marks")
        self.assertFalse(row.ok)
        self.assertIn("cargo build --release", row.msg)
        self.assertTrue(next(r for r in preflight.run(marks="other") if r.name == "marks").ok)
        self.assertFalse(any(r.name == "marks" for r in preflight.run()))
        old, chunks.POLL_S = chunks.POLL_S, 0.05
        try:
            ok, why = chunks.checks_ok({"marks": "mine", "load_limit": 99.0, "hog_limit": 99.0}, 0.003)
        finally:
            chunks.POLL_S = old
        self.assertFalse(ok)
        self.assertIn("cargo build --release", why)
        self.assertGreater(preflight.busy_cores(0.2), -0.01)

    def test_chunks_cmdbench_and_rig_hold_marks(self):
        from bench_kit import cmdbench, marker
        d = tmpdir()
        try:
            probe = d / "probe.py"
            probe.write_text("import json, os, sys\nd = os.environ['BENCH_KIT_MARK_DIR']\n"
                             "docs = [json.load(open(os.path.join(d, f))) for f in sorted(os.listdir(d))]\n"
                             "open(sys.argv[1], 'w').write(json.dumps([m['kind'] + ' ' + m['project'] for m in docs]))\n")
            (d / "m.toml").write_text(f'project = "mine"\n[t]\nnote = "x"\ncommand = ["{sys.executable}", "-I", "{probe}", '
                                      f'"{d / "seen.json"}"]\nchecks = false\n[[t.chunk]]\nid = "A"\n')
            self.assertEqual(chunks.main(["--matrix", str(d / "m.toml"), "--results", str(d / "res"), "--run", "t"]), 0)
            self.assertEqual(json.loads((d / "seen.json").read_text()), ["timed mine"])
            (d / "corpus").mkdir()
            (d / "corpus" / "f").write_text("x")
            c = cmdbench.Contender("c", lambda work, corpus: [sys.executable, "-I", str(probe), str(d / "seen2.json")], "1")
            cmdbench.run([c], d / "corpus", "tiny", 1, d / "res" / "x.csv", REPO, log=lambda *_: None)
            self.assertEqual(json.loads((d / "seen2.json").read_text()), ["timed cmdbench"])
            self.assertEqual(list(MARKS.glob("*.json")), [])
            r = rig.Rig("kittest-mark", d / "scratch")
            r.up(dbus=True)
            try:
                doc = json.loads((MARKS / "rig-kittest-mark.json").read_text())
                self.assertEqual((doc["kind"], doc["project"]), ("timed", "kittest-mark"))
                self.assertTrue(marker.is_live(doc))
                self.assertEqual(doc["pid"], r.state()["procs"][0]["pid"])  # held by the rig's daemon, not the caller
            finally:
                r.down(quiet=True)
            self.assertFalse((MARKS / "rig-kittest-mark.json").exists())
        finally:
            shutil.rmtree(d)


class Queue(unittest.TestCase):
    """D-023: steps in series, each in its own session, going on after a failure, one mark for the queue."""

    def setUp(self):
        for f in MARKS.glob("*.json"):
            f.unlink()

    def write(self, d, steps, name="q"):
        (d / "q.toml").write_text(f'[queue]\nname = "{name}"\nlog = "{d / "log"}"\n' + "".join(
            "[[step]]\n" + "".join(f"{k} = {json.dumps(v) if not isinstance(v, dict) else '{ ' + ', '.join(f'{a} = {b}' for a, b in v.items()) + ' }'}\n"
                                    for k, v in s.items()) for s in steps))
        return d / "q.toml"

    def services(self, d, *running, stuck="", dead=""):
        """A stand-in systemctl first on PATH, its services as files in `d`/on: `stuck` ignores a stop, `dead` a start."""
        (d / "on").mkdir()
        for s in running:
            (d / "on" / s).touch()
        fd = os.open(d / "systemctl", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755)
        with os.fdopen(fd, "w") as fh:
            fh.write(f"""#!/bin/sh
[ "$1" = --no-ask-password ] && shift || exit 9
v=$1; shift; echo "$v $*" >> "{d}/calls"
case $v in
  is-active) for u; do [ -e "{d}/on/$u" ] && echo active || echo inactive; done; exit 3 ;;
  stop) for u; do [ "$u" = "{stuck}" ] || rm -f "{d}/on/$u"; done; [ -z "{stuck}" ] || {{ echo "Access denied" >&2; exit 4; }} ;;
  start) for u; do [ "$u" = "{dead}" ] || : > "{d}/on/$u"; done; [ -z "{dead}" ] || {{ echo "it broke" >&2; exit 1; }} ;;
esac
""")
        p = mock.patch.dict(os.environ, {"PATH": f"{d}:{os.environ['PATH']}"})
        p.start()
        self.addCleanup(p.stop)

    def quiet(self, d, steps):
        q = self.write(d, steps)
        q.write_text(q.read_text().replace("[[step]]", 'quiet_services = ["gate.socket", "model.service", "off.service"]\n[[step]]', 1))
        return q

    def on(self, d):
        return sorted(p.name for p in (d / "on").iterdir())

    def test_services_are_quiet_while_it_runs(self):
        # T-196: what ran is stopped before the first step and started again after the last, whatever the steps did; what was off stays off
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        self.services(d, "gate.socket", "model.service", "other.service")
        q = self.quiet(d, [{"name": "looks", "dir": ".", "argv": ["sh", "-c", "ls on > seen; exit 3"]}])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(queue.main([str(q), "--dry-run"]), 0)
        self.assertIn("stopped while it runs, when they run: gate.socket, model.service, off.service", out.getvalue())
        self.assertFalse((d / "calls").exists())  # a dry run asks nothing
        self.assertEqual(queue.main([str(q)]), 1)
        self.assertEqual(((d / "seen").read_text(), self.on(d)), ("other.service\n", ["gate.socket", "model.service", "other.service"]))
        self.assertIn("stop gate.socket model.service\n", (d / "calls").read_text())  # in one call: a socket starts its service again
        self.assertEqual(json.loads((d / "log" / "summary.json").read_text())["quiet_services"],
                         {"asked": ["gate.socket", "model.service", "off.service"], "stopped": ["gate.socket", "model.service"], "not_back": []})
        self.assertIn("running again: gate.socket, model.service", (d / "log" / "series.log").read_text())

    def test_services_come_back_after_a_stop(self):
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        self.services(d, "gate.socket", "model.service")
        q = self.quiet(d, [{"name": "long", "dir": ".", "argv": ["sh", "-c", f"ls on > seen; kill -TERM {os.getpid()}; sleep 60"]},
                           {"name": "next", "dir": ".", "argv": ["sh", "-c", ": > ran"]}])
        self.assertEqual(queue.main([str(q)]), 1)
        self.assertEqual(((d / "seen").read_text(), (d / "ran").exists(), self.on(d)), ("", False, ["gate.socket", "model.service"]))

    def test_a_service_that_will_not_stop_stops_the_queue(self):
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        self.services(d, "gate.socket", "model.service", stuck="model.service")
        q = self.quiet(d, [{"name": "a", "dir": ".", "argv": ["sh", "-c", ": > ran"]}, {"name": "b", "dir": ".", "argv": ["sh", "-c", ": > ran"], "always": True}])
        self.assertEqual(queue.main([str(q)]), 1)
        self.assertEqual(((d / "ran").exists(), self.on(d)), (False, ["gate.socket", "model.service"]))  # and the other one runs again
        self.assertEqual([r["note"] for r in json.loads((d / "log" / "summary.json").read_text())["steps"]], ["not started: model.service did not stop"] * 2)
        self.assertIn("still running: model.service (Access denied)", (d / "log" / "series.log").read_text())

    def test_a_service_that_does_not_come_back_is_said(self):
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        self.services(d, "gate.socket", "model.service", dead="model.service")
        self.assertEqual(queue.main([str(self.quiet(d, [{"name": "a", "dir": ".", "argv": ["true"]}]))]), 1)
        self.assertEqual(self.on(d), ["gate.socket"])
        self.assertIn("NOT RUNNING: model.service (it broke): start it by hand", (d / "log" / "series.log").read_text())
        self.assertEqual(json.loads((d / "log" / "summary.json").read_text())["quiet_services"]["not_back"], ["model.service"])

    def test_quiet_services_are_unit_names(self):
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        for bad in ('"a.service"', "[1]", '["ollama"]', '["--all.service"]', '["a b.service"]', '["a.service\\n"]', '["/a.service"]'):
            (d / "q.toml").write_text(f'[queue]\nname = "q"\nlog = "log"\nquiet_services = {bad}\n[[step]]\nname = "s"\ndir = "."\nargv = ["true"]\n')
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "want a list of systemd units"):
                queue.load(d / "q.toml")

    def test_steps_in_series_after_a_failure(self):
        from bench_kit import queue
        d = tmpdir()
        try:
            probe = ("import json, os, sys; m = os.environ['BENCH_KIT_MARK_DIR']; "
                     "open('marks.json', 'w').write(json.dumps([json.load(open(os.path.join(m, f)))['project'] for f in os.listdir(m)])); "
                     "open('out.txt', 'w').write('x')")
            q = self.write(d, [{"name": "fails", "dir": ".", "argv": ["sh", "-c", "exit 3"]},
                               {"name": "probe", "dir": ".", "argv": [sys.executable, "-I", "-c", probe], "outputs": ["*.txt"]}])
            self.assertEqual(queue.main([str(q), "--dry-run"]), 0)
            self.assertEqual(queue.main([str(q)]), 1)
            s = json.loads((d / "log" / "summary.json").read_text())
            self.assertEqual([r["rc"] for r in s["steps"]], [3, 0])
            self.assertEqual(s["steps"][1]["outputs"], ["out.txt"])
            self.assertEqual(json.loads((d / "marks.json").read_text()), ["queue-q"])  # the queue's mark, live during the run
            self.assertEqual(list(MARKS.glob("*.json")), [])
            series = (d / "log" / "series.log").read_text()
            self.assertIn("start fails", series)
            self.assertIn("end fails rc=3", series)
            self.assertIn("series end", series)
            self.assertEqual(len((d / "log" / "pids").read_text().splitlines()), 2)
            self.assertTrue((d / "log" / "probe.log").exists())
        finally:
            shutil.rmtree(d)

    def test_a_night_names_the_asks_it_serves(self):
        # D-086 (llm_vibecoding_standard's handoff 2026-10-20): a night names each ask it serves as `<repo>:B-n`; the
        # kit has no benchmark id of its own
        from bench_kit import queue
        d = tmpdir()
        try:
            q = self.write(d, [{"name": "one", "dir": ".", "argv": ["true"]}])
            base = q.read_text()
            q.write_text(base.replace("[[step]]", 'serves = ["webapp:B-9", "solver:B-12"]\n[[step]]', 1))
            self.assertEqual(queue.load(q)["serves"], ["webapp:B-9", "solver:B-12"])
            self.assertEqual(queue.main([str(q)]), 0)
            self.assertEqual(json.loads((d / "log" / "summary.json").read_text())["serves"], ["webapp:B-9", "solver:B-12"])
            self.assertIn("serves webapp:B-9, solver:B-12", (d / "log" / "series.log").read_text())
            for bad in ('"webapp:B-9"', '["B-9"]', '["webapp:B-0"]', '["webapp:b-9"]', '["Webapp:B-9"]', '[9]',
                        '["webapp:B-9x"]'):
                q.write_text(base.replace("[[step]]", f"serves = {bad}\n[[step]]", 1))
                with self.assertRaises(ValueError, msg=bad):
                    queue.load(q)
            q.write_text(base)
            self.assertEqual(queue.load(q)["serves"], [])  # older nights name none
        finally:
            shutil.rmtree(d)

    def test_the_window_is_the_next_one_and_midnight_is_no_edge(self):
        # T-026, D-156: soft_at and stop_at are times of day; the night may cross midnight
        import datetime
        from bench_kit import queue

        def at(day, hhmm):
            return datetime.datetime(2026, 12, day, int(hhmm[:2]), int(hhmm[3:])).timestamp()

        def window(soft, stop, now):
            return queue.window({"soft_at": soft, "stop_at": stop}, now)
        for soft, stop, now, want in (
                ("14:00", "15:00", at(5, "08:00"), (at(5, "14:00"), at(5, "15:00"))),
                ("14:00", "15:00", at(5, "14:30"), (at(5, "14:00"), at(5, "15:00"))),     # between them: nothing more starts
                ("06:00", "07:00", at(5, "23:00"), (at(6, "06:00"), at(6, "07:00"))),     # over midnight
                ("23:30", "00:30", at(5, "20:00"), (at(5, "23:30"), at(6, "00:30"))),     # midnight between the two
                ("23:30", "00:30", at(6, "00:10"), (at(5, "23:30"), at(6, "00:30"))),
                (None, "07:00", at(5, "23:00"), (None, at(6, "07:00"))),
                ("06:00", None, at(5, "23:00"), (at(6, "06:00"), None)),
                (None, None, at(5, "23:00"), (None, None))):
            self.assertEqual(window(soft, stop, now), want, (soft, stop, now))
        for soft, stop in (("14:00", "15:00"), ("15:00", None)):
            with self.assertRaisesRegex(ValueError, "today's has passed"):   # started late: never tomorrow's window
                window(soft, stop, at(5, "15:10"))

    def test_the_window_skips_a_step_that_cannot_end_by_soft_at(self):
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        f = self.write(d, [{"name": "short", "dir": ".", "argv": ["true"], "minutes": 1},
                           {"name": "too-long", "dir": ".", "argv": ["touch", "never"], "minutes": 90},
                           {"name": "service", "dir": ".", "argv": ["true"], "always": True}])
        text = f.read_text().replace("[[step]]", 'soft_at = "14:00"\nstop_at = "15:00"\n[[step]]', 1)
        f.write_text(text)
        now = time.time()
        with mock.patch.object(queue, "window", lambda q, now_=None: (now + 3600, now + 7200)):
            self.assertEqual(queue.run(queue.load(f)), 1)
        s = json.loads((d / "log" / "summary.json").read_text())
        steps = {r["name"]: r for r in s["steps"]}
        self.assertEqual((steps["short"]["rc"], steps["short"]["note"], steps["service"]["rc"]), (0, "", 0))
        self.assertIsNone(steps["too-long"]["rc"])
        self.assertRegex(steps["too-long"]["note"], "^not started: about 90 min from .* would end after soft_at 14:00$")
        self.assertFalse((d / "never").exists())
        self.assertEqual((s["window"]["soft_at"], s["window"]["stop_at"]), ("14:00", "15:00"))
        for good, bad, why in (('"14:00"', '"25:00"', "time of day"), ('"14:00"', '"7:00"', "time of day"),
                               ('"15:00"', "15", "time of day"), ("minutes = 90", "minutes = 0", "over 0"),
                               ("minutes = 90\n", "", "needs `minutes`")):
            self.assertIn(good, text)
            f.write_text(text.replace(good, bad))
            with self.assertRaisesRegex(ValueError, why, msg=bad):
                queue.load(f)

    def stopped_at(self, script, **patches):
        # a queue whose stop_at comes 3 s after its start, with `script` as the step then running
        from bench_kit import queue
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        f = self.write(d, [{"name": "long", "dir": ".", "argv": ["sh", "-c", script]},
                           {"name": "after", "dir": ".", "argv": ["touch", "never"]},
                           {"name": "service", "dir": ".", "argv": ["true"], "always": True}])
        f.write_text(f.read_text().replace("[[step]]", 'stop_at = "15:00"\n[[step]]', 1))
        stop = time.time() + 3
        with mock.patch.object(queue, "window", lambda q, now=None: (None, stop)), \
                mock.patch.object(queue.preflight, "busy_cores", lambda secs: 0.0), mock.patch.multiple(queue, **patches):
            self.assertEqual(queue.run(queue.load(f)), 1)
        steps = {r["name"]: r for r in json.loads((d / "log" / "summary.json").read_text())["steps"]}
        self.assertEqual(steps["long"]["note"], "stopped at stop_at 15:00")
        self.assertEqual((steps["after"]["rc"], steps["after"]["note"]), (None, "not started: past stop_at 15:00"))
        self.assertEqual((steps["service"]["rc"], steps["service"]["note"]), (0, ""))
        self.assertFalse((d / "never").exists())
        return d, steps["long"]["rc"]

    def test_the_step_running_at_stop_at_is_stopped_in_order(self):
        d, rc = self.stopped_at("trap 'echo asked > asked; kill $!; exit 0' TERM; sleep 60 & wait", STOP_STEP_S=60)
        self.assertEqual((rc, (d / "asked").read_text()), (0, "asked\n"))
        self.assertIn("stop long: stop_at 15:00", (d / "log" / "series.log").read_text())

    def test_a_step_that_ignores_the_stop_is_killed_with_its_group(self):
        d, rc = self.stopped_at("trap '' TERM; echo $$ > pid; sleep 60 & wait", STOP_STEP_S=0.3)
        self.assertEqual(rc, -9)
        self.assertEqual([p for p in Path("/proc").glob("[0-9]*/stat") if self.group(p) == int((d / "pid").read_text())], [])

    @staticmethod
    def group(stat):
        try:
            return int(procfs.text(stat).rsplit(")", 1)[1].split()[2])
        except OSError:
            return 0

    def test_dry_run_warns_on_a_missing_outputs_dir(self):
        # T-069: a night lost every timed step to a bench/results that did not exist; the dry-run passed
        from bench_kit import queue
        d = tmpdir()
        try:
            (d / "here").mkdir()
            step = {"name": "timed", "dir": ".", "argv": ["true"], "outputs": ["bench/results/*.csv"]}
            w = queue.warnings(queue.load(self.write(d, [step])))
            self.assertEqual(len(w), 1)
            self.assertIn("bench/results does not exist", w[0])
            mk = {"name": "mk", "dir": ".", "argv": ["mkdir", "-p", "bench/results"]}
            self.assertEqual(queue.warnings(queue.load(self.write(d, [mk, step]))), [])
            (d / "bench" / "results").mkdir(parents=True)
            self.assertEqual(queue.warnings(queue.load(self.write(d, [step]))), [])
            self.assertEqual(queue.main([str(self.write(d, [step])), "--dry-run"]), 0)  # a warning never refuses
            # the queue makes its own log dir and its parents first (2026-10-17)
            q = d / "q2.toml"
            q.write_text(f'[queue]\nname = "q2"\nlog = "{d / "res" / "queue"}"\n[[step]]\nname = "t"\ndir = "."\n'
                         'argv = ["true"]\noutputs = ["res/x.*"]\n')
            self.assertEqual(queue.warnings(queue.load(q)), [])
        finally:
            shutil.rmtree(d)

    def test_an_outputs_pattern_stays_inside_the_steps_dir(self):
        # T-156: 2026-12-06 an absolute pattern raised in Path.glob after a 3 h 09 min step, its end line lost
        from bench_kit import queue
        d = tmpdir()
        try:
            for g in ("/tmp/x.log", "../x/*.csv", "a/../../x", "~/x.log", ""):
                q = self.write(d, [{"name": "long", "dir": ".", "argv": ["true"], "outputs": ["ok/*.csv", g]}])
                with self.assertRaisesRegex(ValueError, "'long': outputs " + re.escape(repr(g)), msg=g):
                    queue.load(q)
                with mock.patch("sys.stderr", io.StringIO()):
                    self.assertEqual(queue.main([str(q), "--dry-run"]), 2)
            self.assertFalse((d / "log").exists())
        finally:
            shutil.rmtree(d)

    def test_a_script_that_does_not_parse_is_refused(self):
        # T-131: 2026-11-16 an apostrophe in a quoted refusal text stopped two runs on both boxes, rc 2 from sh
        from bench_kit import queue
        d = tmpdir()
        try:
            bad = "[ -e x ] || { echo 'the box's check failed'; exit 3; }; touch ran"
            for argv in (["sh", "-c", bad], ["bash", "-c", bad], ["/bin/sh", "-ec", bad]):
                q = self.write(d, [{"name": "fine", "dir": ".", "argv": ["sh", "-c", "touch ran; echo \"it's\""]},
                                   {"name": "quoted", "dir": ".", "argv": argv}])
                with mock.patch("sys.stderr", io.StringIO()) as err:
                    self.assertEqual((queue.main([str(q), "--dry-run"]), queue.main([str(q)])), (2, 2), argv)
                self.assertIn("problem: quoted: its script does not parse: ", err.getvalue())
                self.assertNotIn("problem: fine", err.getvalue())
            self.assertFalse((d / "ran").exists())  # parsing runs nothing
        finally:
            shutil.rmtree(d)

    def test_log_is_relative_to_where_the_queue_starts(self):
        # D-030 (2026-10-12): `dir` resolves from the queue file, a relative `log` from the current directory
        from bench_kit import queue
        d, here = tmpdir(), os.getcwd()
        try:
            (d / "sub").mkdir()
            (d / "sub" / "q.toml").write_text('[queue]\nname = "q"\nlog = "logs"\n[[step]]\nname = "s"\ndir = ".."\nargv = ["true"]\n')
            os.chdir(d)
            q = queue.load("sub/q.toml")
            self.assertEqual(q["log"], (d / "logs").resolve())
            self.assertEqual(q["steps"][0]["dir"], d.resolve())
        finally:
            os.chdir(here)
            shutil.rmtree(d)

    def test_quiet_waits_on_load1_too(self):
        # T-094 (journal 0068): blik's preflight refused on "1-minute load above 2" right after a step on a box whose
        # busy cores were already under the bar; `quiet.load1` holds the start until the load average falls too
        from bench_kit import queue
        d = tmpdir()
        old = queue.POLL_S, queue.SAMPLE_S
        try:
            queue.POLL_S, queue.SAMPLE_S = 0.01, 0.01
            loads = iter([3.0, 2.5, 1.5])
            with mock.patch.object(queue.preflight, "busy_cores", return_value=0.0), \
                    mock.patch.object(queue, "load1", side_effect=lambda: next(loads, 1.5)) as l1:
                q = self.write(d, [{"name": "held", "dir": ".", "argv": ["true"],
                                    "quiet": {"cores": 1, "load1": 2, "wait_min": 5}}])
                self.assertEqual(queue.main([str(q)]), 0)
            self.assertGreaterEqual(l1.call_count, 3)  # two looks over the bar, then under it (and the start line's)
            s = json.loads((d / "log" / "summary.json").read_text())
            self.assertEqual((s["steps"][0]["rc"], s["steps"][0]["note"]), (0, ""))
            shutil.rmtree(d / "log")
            with mock.patch.object(queue.preflight, "busy_cores", return_value=0.0), \
                    mock.patch.object(queue, "load1", return_value=3.0):
                q = self.write(d, [{"name": "skipped", "dir": ".", "argv": ["true"],
                                    "quiet": {"cores": 1, "load1": 2, "wait_min": 0.001}},
                                   {"name": "next", "dir": ".", "argv": ["true"]}])
                self.assertEqual(queue.main([str(q)]), 1)
            s = json.loads((d / "log" / "summary.json").read_text())
            self.assertEqual(s["steps"][0]["note"], "not started: 0.00 busy cores, load1 3.00, not under 1 and 2 in 0.001 min")
            self.assertEqual((s["steps"][0]["rc"], s["steps"][1]["rc"]), (None, 0))
            with mock.patch("sys.stdout", io.StringIO()) as out:
                self.assertEqual(queue.main([str(q), "--dry-run"]), 0)
            self.assertIn("[quiet: under 1 cores and load1 2, up to 0.001 min]", out.getvalue())
            for bad in ({"cores": 1, "load1": -1, "wait_min": 1}, {"cores": 1, "load1": "true", "wait_min": 1},
                        {"cores": 1, "load5": 2, "wait_min": 1}, {"load1": 2, "wait_min": 1}):
                q = self.write(d, [{"name": "bad", "dir": ".", "argv": ["true"], "quiet": bad}])
                with self.assertRaisesRegex(ValueError, "optional load1", msg=bad):
                    queue.load(q)
        finally:
            queue.POLL_S, queue.SAMPLE_S = old
            shutil.rmtree(d)

    def test_requires_is_kept_for_fleet_preflight_and_checked(self):
        # T-083: the queue keeps a step's `requires` for `fleet preflight`; it never checks them itself
        from bench_kit import queue
        d = tmpdir()
        try:
            head = f'[queue]\nname = "q"\nlog = "{d / "log"}"\n[[step]]\nname = "s"\ndir = "."\nargv = ["true"]\n'
            (d / "q.toml").write_text(head + 'requires = { bins = ["magick"], paths = { packs = "~/packs" } }\n')
            self.assertEqual(queue.load(d / "q.toml")["steps"][0]["requires"],
                             {"bins": ["magick"], "paths": {"packs": "~/packs"}})
            for bad in ('{ colours = ["red"] }', '{ bins = "magick" }', '{ paths = ["~/packs"] }', '{ python = [""] }',
                        "{ }"):
                (d / "q.toml").write_text(head + f"requires = {bad}\n")
                with self.assertRaisesRegex(ValueError, r"step 's': requires = ", msg=bad):
                    queue.load(d / "q.toml")
        finally:
            shutil.rmtree(d)

    def test_quiet_wait_bad_file_and_sigterm(self):
        from bench_kit import marker, queue
        d = tmpdir()
        try:
            old, queue.SAMPLE_S = queue.SAMPLE_S, 0.1
            try:
                q = self.write(d, [{"name": "never", "dir": ".", "argv": ["true"], "quiet": {"cores": 0, "wait_min": 0}},
                                   {"name": "next", "dir": ".", "argv": ["true"]}])
                self.assertEqual(queue.main([str(q)]), 1)
            finally:
                queue.SAMPLE_S = old
            s = json.loads((d / "log" / "summary.json").read_text())
            self.assertIn("not started", s["steps"][0]["note"])
            self.assertEqual(s["steps"][1]["rc"], 0)
            (d / "bad.toml").write_text('[queue]\nname = "b"\nlog = "x"\n[[step]]\nname = "s"\ndir = "."\nargv = ["true"]\nretry = 2\n')
            self.assertEqual(queue.main([str(d / "bad.toml"), "--dry-run"]), 2)
            q = self.write(d, [{"name": "nodir", "dir": "missing", "argv": ["true"]}], name="b")
            self.assertEqual(queue.main([str(q), "--dry-run"]), 2)
            shutil.rmtree(d / "log")
            q = self.write(d, [{"name": "long", "dir": ".", "argv": ["sleep", "30"]}, {"name": "after", "dir": ".", "argv": ["true"]}], name="s")
            p = subprocess.Popen([sys.executable, "-I", str(REPO / "tools" / "queue.py"), str(q)])
            try:
                end = time.monotonic() + 10
                while not (d / "log" / "pids").exists() and time.monotonic() < end:
                    time.sleep(0.05)
                time.sleep(0.3)
                p.send_signal(15)  # the queue this test started, by its recorded pid
                self.assertEqual(p.wait(15), 1)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            s = json.loads((d / "log" / "summary.json").read_text())
            self.assertEqual(s["steps"][0]["note"], "stopped by signal 15")
            self.assertEqual(s["steps"][1]["note"], "not started: the queue was stopped")
            step_pid = int((d / "log" / "pids").read_text().split()[-1])
            self.assertIsNone(marker.start_time(step_pid))  # the step's group was stopped
            self.assertEqual(list(MARKS.glob("*.json")), [])
        finally:
            shutil.rmtree(d)


    def test_always_step_and_alongside_after_a_stop(self):
        # D-072 (ollama_vulkan_research, 2026-10-16): the step that restarts ollama.service runs even after a stop, and
        # amdgpu_top runs beside every step, stopped by its recorded pid
        from bench_kit import marker, queue
        d = tmpdir()
        try:
            tick = "import time\nwhile True:\n    print('tick', flush=True)\n    time.sleep(0.05)\n"
            steps = [{"name": "long", "dir": ".", "argv": ["sleep", "30"]}, {"name": "after", "dir": ".", "argv": ["true"]},
                     {"name": "restore", "dir": ".", "argv": ["sh", "-c", "echo back > restored"], "always": True}]
            q = self.write(d, steps, name="a")
            q.write_text(q.read_text().replace("[[step]]", f"alongside = {json.dumps([sys.executable, '-I', '-c', tick])}\n[[step]]", 1))
            self.assertEqual(queue.load(q)["alongside"][0], sys.executable)
            p = subprocess.Popen([sys.executable, "-I", str(REPO / "tools" / "queue.py"), str(q)])
            try:
                end = time.monotonic() + 10
                while "long " not in ((d / "log" / "pids").read_text() if (d / "log" / "pids").exists() else "") \
                        and time.monotonic() < end:
                    time.sleep(0.05)
                time.sleep(0.5)
                p.send_signal(15)  # the queue this test started, by its recorded pid
                self.assertEqual(p.wait(20), 1)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            s = json.loads((d / "log" / "summary.json").read_text())
            by = {r["name"]: r for r in s["steps"]}
            self.assertEqual(by["long"]["note"], "stopped by signal 15")
            self.assertEqual(by["after"]["note"], "not started: the queue was stopped")
            self.assertEqual((by["restore"]["rc"], by["restore"]["note"]), (0, "started after the stop (always)"))
            self.assertEqual((d / "restored").read_text(), "back\n")
            for name in ("long", "restore"):
                self.assertIn("gpu", by[name])
                self.assertEqual(by[name]["alongside"]["file"], f"{name}.alongside")
            self.assertEqual(by["long"]["alongside"]["rc"], -15)  # still running at the step's end: stopped by its pid
            self.assertIn("tick", (d / "log" / "long.alongside").read_text())
            pids = [ln.split() for ln in (d / "log" / "pids").read_text().splitlines()]
            self.assertEqual([x[2] for x in pids], ["long:alongside", "long", "restore:alongside", "restore"])
            for x in pids:
                self.assertIsNone(marker.start_time(int(x[3])))  # nothing the queue started outlives it
            self.assertIn("alongside every step:", (d / "log" / "series.log").read_text())
            # strict: an empty alongside, a missing one, a non-bool always
            for bad in ("alongside = []\n", 'alongside = ["no-such-binary-x9"]\n'):
                (d / "b.toml").write_text('[queue]\nname = "b"\nlog = "x"\n' + bad + '[[step]]\nname = "s"\ndir = "."\nargv = ["true"]\n')
                self.assertEqual(queue.main([str(d / "b.toml"), "--dry-run"]), 2)
            (d / "b.toml").write_text('[queue]\nname = "b"\nlog = "x"\n[[step]]\nname = "s"\ndir = "."\nargv = ["true"]\nalways = "yes"\n')
            self.assertEqual(queue.main([str(d / "b.toml"), "--dry-run"]), 2)
        finally:
            shutil.rmtree(d)

class Manifest(unittest.TestCase):
    def test_write(self):
        d = tmpdir()
        try:
            s, pk = manifest.static("test", REPO, files=[REPO / "VERSION"], argv=["x"], contenders={"c": "c 1"}, extra={"rig": "none"})
            m = manifest.write(d / "r.csv", s, pk, manifest.capture("start"), manifest.capture("end"))
            s2, _ = manifest.static("test", REPO, profile=profiles.load("unda"))
            self.assertIn("PipeWire graph", next(p["note"] for p in s2["probes"] if p["name"] == "sinktap"))
            self.assertEqual(s2["profile"]["publish"], "local")
            doc = json.loads(m.read_text())
            for k in ("bench_kit", "kernel", "graphics", "tested", "packages_sha256", "start", "end", "rig", "cpu_affinity"):
                self.assertIn(k, doc)
            self.assertEqual(rig.parse_cpus(doc["cpu_affinity"]["driver"]), os.sched_getaffinity(0))
            self.assertEqual(rig.format_cpus(rig.parse_cpus("0-7,16-23,30")), "0-7,16-23,30")
            self.assertNotIn("UUID=", doc["kernel"]["cmdline"])
            self.assertTrue((d / "r.packages.txt").exists())
            # a solver workbench's handoff 2026-10-10: no package list beside the CSV, no process names, on request
            m2 = manifest.write(d / "q.csv", s, pk, manifest.capture("start", processes=False), manifest.capture("end"), packages=False)
            doc2 = json.loads(m2.read_text())
            self.assertFalse((d / "q.packages.txt").exists())
            self.assertEqual(len(doc2["packages_sha256"]), 64)
            self.assertEqual(doc2["start"]["top_cpu_processes"], "not recorded")
            self.assertIsInstance(doc2["end"]["top_cpu_processes"], list)
        finally:
            shutil.rmtree(d)

    @staticmethod
    def elf(path, **sections):
        """A 64-bit ELF file with nothing in it but these sections (`_comment` is `.comment`)."""
        import struct
        names = {k.replace("_", "."): v for k, v in sections.items()}
        text, body, table = b"\0", b"", [(0, 0, 0, 0, 0, 0)]
        for name, data in [*names.items(), (".shstrtab", None)]:
            at = len(text)
            text += name.encode() + b"\0"
            data = text if data is None else data
            table.append((at, 1, 0, 0, 64 + len(body), len(data)))
            body += data
        head = bytearray(64)
        head[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<Q", head, 0x28, 64 + len(body))
        struct.pack_into("<3H", head, 0x3A, 64, len(table), len(table) - 1)
        Path(path).write_bytes(bytes(head) + body + b"".join(struct.pack("<2I4Q", *r) + bytes(24) for r in table))
        return Path(path)

    def test_a_binary_names_its_compilers(self):
        # T-132, D-157
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        rust = b"\0GCC: (GNU) 16.2.1 20260810\0rustc version 1.100.0 (abc 2026-11-01)\0GCC: (GNU) 16.2.1 20260810\0"
        self.assertEqual(manifest.compilers(self.elf(d / "r", _comment=rust)),
                         ["GCC: (GNU) 16.2.1 20260810", "rustc version 1.100.0 (abc 2026-11-01)"])
        go = b"\xff Go buildinf:\x08\x02".ljust(32, b"\0") + b"\x08go1.27.1" + b"\x03mod"
        self.assertEqual(manifest.compilers(self.elf(d / "g", _go_buildinfo=go)), ["go1.27.1"])
        self.assertEqual(manifest.compilers(self.elf(d / "n", _text=b"x")), [])
        (d / "script").write_text("#!/bin/sh\n")
        (d / "cut").write_bytes((d / "r").read_bytes()[:80])
        self.assertEqual([manifest.compilers(d / n) for n in ("script", "cut", "missing")], [[], [], []])
        if shutil.which("readelf"):  # a real one, against binutils
            exe = Path(sys.executable).resolve()
            said = subprocess.run(["readelf", "-p", ".comment", str(exe)], capture_output=True, text=True).stdout
            self.assertEqual(manifest.compilers(exe), sorted({ln.split("]", 1)[1].strip() for ln in said.splitlines() if "]" in ln}))

    def test_a_build_per_contender_and_compare_names_other_compilers(self):
        # T-143, D-157: two builds of one program in one run, each named; two runs whose compilers differ are marked
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        gcc = b"GCC: (GNU) 16.2.1\0"
        old = self.elf(d / "old", _comment=gcc + b"rustc version 1.99.1\0")
        new = self.elf(d / "new", _comment=gcc + b"rustc version 1.100.0\0")
        kw = {"kind": "cli", "contenders": {"old": "1", "new": "2"}}
        doc, _ = manifest.static("t", REPO, tested=old, builds={"old": old, "new": {"binary": new, "describe": "v2-1-gabc1234",
                                                                                   "version_argv": ["echo", "two"]}}, **kw)
        self.assertEqual({k: (b["binary_sha256"], b["version"], b.get("describe"), b["compilers"][1]) for k, b in doc["builds"].items()},
                         {"old": (hashlib.sha256(old.read_bytes()).hexdigest(), doc["builds"]["old"]["version"], None, "rustc version 1.99.1"),
                          "new": (hashlib.sha256(new.read_bytes()).hexdigest(), "two", "v2-1-gabc1234", "rustc version 1.100.0")})
        self.assertEqual(doc["tested"]["compilers"], ["GCC: (GNU) 16.2.1", "rustc version 1.99.1"])
        with self.assertRaisesRegex(ValueError, "builds name gone"):
            manifest.static("t", REPO, builds={"gone": old}, **kw)
        with self.assertRaisesRegex(ValueError, "needs its `binary`"):
            manifest.static("t", REPO, builds={"old": {"describe": "x"}}, **kw)
        doc2, _ = manifest.static("t", REPO, tested=new, builds={"old": old, "new": new}, **kw)
        older = {k: v for k, v in doc.items() if k != "builds"} | {"tested": {"describe": "v1"}}   # before 0.4.4
        for name, m in (("a", doc), ("b", doc2), ("c", older)):
            w = results.Writer(d / f"{name}.csv", {})
            for i in range(5):
                w.row(contender="old", version="1", condition="x", metric="wall_s", unit="s", run=i + 1, value=1, valid="yes")
            w.fh.close()
            (d / f"{name}.manifest.json").write_text(json.dumps(m))
        r = compare.report([str(d / "a.csv")], [str(d / "b.csv")])
        self.assertIn("  compilers (tested): GCC: (GNU) 16.2.1; rustc version 1.99.1  ->  GCC: (GNU) 16.2.1; rustc version 1.100.0"
                      "  <- DIFFERENT COMPILERS", r["text"])
        self.assertEqual(r["text"].count("DIFFERENT COMPILERS"), 1)     # the contenders' own builds are the same two
        self.assertTrue(r["compilers_differ"])
        self.assertIn("a difference may be the compiler's", r["text"])
        r = compare.report([str(d / "a.csv")], [str(d / "c.csv")])
        self.assertIn("->  not recorded  <- one side unknown", r["text"])
        self.assertFalse(r["compilers_differ"])
        self.assertNotIn("compilers", compare.report([str(d / "a.csv")], [str(d / "a.csv")])["text"])

    def test_the_diff_of_two_rigs_names_a_changed_package(self):
        # T-020, blik's handoff 2026-10-11: named packages by version, and what differs between two runs' rigs
        listed = "mesa 1:26.2.4-1\nwlroots0.20 0.20.1-1\nlinux-firmware-amdgpu 20261201-1\ngtk4 1:4.22-1\nfoot 1.27-1\n"
        g = manifest.graphics(listed)
        self.assertEqual(g["packages"], {
            "mesa": "mesa 1:26.2.4-1", "wlroots0.20": "wlroots0.20 0.20.1-1", "linux-firmware-amdgpu": "linux-firmware-amdgpu 20261201-1",
            "gtk4": "gtk4 1:4.22-1", **dict.fromkeys(("vulkan-radeon", "vulkan-icd-loader", "libdrm", "sway", "xorg-xwayland"), "not installed")})
        for card in g["gpus"]:
            self.assertEqual({"vbios", "boot_vga"} - set(card), set())
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        for name, mesa, aom, foot in (("a", "26.2.4", "3.15.1", 25), ("b", "26.2.5", "3.15.2", 61)):
            (d / f"{name}.manifest.json").write_text(json.dumps({
                "kernel": {"running": "7.3.9"}, "graphics": {"packages": {"mesa": f"mesa {mesa}"}, "gpus": [{"card": "card1", "vbios": "113-X"}],
                                                             "open_windows": {"count": foot, "by_app_id": {"foot": foot}}},
                "start": {"time": name}, "command": [name]}))
            # two boxes' lists: the first line names its machine and is no package
            (d / f"{name}.packages.txt").write_text(f"# pacman -Q of the measuring machine, host: {name}\nmesa {mesa}\naom {aom}\nfoot 1.27\n")
        a, b = str(d / "a.manifest.json"), str(d / "b.manifest.json")
        self.assertEqual(manifest.diff(a, b), [
            "graphics.open_windows.by_app_id.foot: 25 -> 61", "graphics.open_windows.count: 25 -> 61",
            "graphics.packages.mesa: mesa 26.2.4 -> mesa 26.2.5", "other packages changed: 1", "  aom: 3.15.1 -> 3.15.2"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual([manifest.main(["--diff", a, a]), manifest.main(["--diff", a]), manifest.main(["--diff", a, a + "x"])], [0, 2, 2])
        self.assertTrue(out.getvalue().startswith("no difference\n"))
        (d / "b.packages.txt").unlink()
        self.assertIn("b.manifest.json has no .packages.txt", manifest.diff(a, b)[-1])

    def test_packages_list_names_the_measuring_machine(self):
        # exarch's handoff 2026-12-02 (D-119): a file named for one box held another's list
        d = tmpdir()
        try:
            real = Path("/etc/hostname").read_text().strip() if Path("/etc/hostname").exists() else os.uname().nodename
            for host, stem, want in (("box-a", "label", "host: box-a;"), (None, "own", f"host: {real};"),
                                     (False, "hidden", "host not recorded;")):
                s, pk = manifest.static("test", REPO, host=host)
                m = manifest.write(d / f"{stem}.csv", s, pk, manifest.capture("start"), manifest.capture("end"))
                doc = json.loads(m.read_text())
                lines = (d / f"{stem}.packages.txt").read_text().splitlines()
                self.assertTrue(lines[0].startswith("# pacman -Q of the measuring machine"), lines[0])
                self.assertIn(want, lines[0])
                self.assertEqual(lines[0], manifest.packages_header(doc["host"]))
                # the count and the sha256 cover the plain list below the line, as before 0.2.61
                self.assertEqual(lines[1:], pk.splitlines())
                self.assertEqual(doc["packages_count"], len(lines) - 1)
                self.assertEqual(doc["packages_sha256"], hashlib.sha256("\n".join(lines[1:]).encode()).hexdigest())
                if host is False:
                    self.assertNotIn(real, lines[0])
            # never a name exarch's own `<stem>.target-packages.txt` beside it could take
            self.assertEqual(sorted(p.name for p in d.glob("*packages*")),
                             ["hidden.packages.txt", "label.packages.txt", "own.packages.txt"])
        finally:
            shutil.rmtree(d)


class Preflight(unittest.TestCase):
    def test_rows(self):
        names = {r.name for r in preflight.run(contenders=["no-such-program-xyz"])}
        self.assertTrue({"kernel", "governor", "load", "hogs", "contenders"} <= names)
        self.assertNotIn("uptime", names)  # a display run's check only

    def test_uptime_warns_past_a_day_or_with_swap(self):
        # D-032 (blik T-061): DP-1's screen times grow with uptime; a warning, never a refusal
        d = tmpdir()
        try:
            (d / "uptime").write_text("93600.50 1000.00\n")
            (d / "meminfo").write_text("MemTotal: 100 kB\nSwapTotal:  8388604 kB\nSwapFree:   8286204 kB\n")
            h, swap = preflight.uptime_swap(d / "uptime", d / "meminfo")
            self.assertEqual((round(h, 2), swap), (26.0, 100))
        finally:
            shutil.rmtree(d)
        self.assertTrue(preflight.uptime_check(2.5, 0).ok)
        row = preflight.uptime_check(26.0, 0)
        self.assertEqual((row.ok, row.level), (False, "warn"))
        self.assertFalse(preflight.uptime_check(2.5, 1).ok)
        self.assertTrue(preflight.uptime_check(26.0, 0, limit_h=48).ok)
        self.assertTrue(preflight.passed([row]))  # a warning never stops a batch


class CoreKinds(unittest.TestCase):
    def test_a_hybrid_cpus_two_lists_and_no_list_elsewhere(self):
        # T-118, D-142: an Intel notebook's own lists, on a synthetic /sys/devices
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        self.assertEqual(rig.core_kinds(d), {})
        for name, cpus in (("cpu_core", "0-3\n"), ("cpu_atom", "4-11\n")):
            (d / name).mkdir()
            self.assertEqual(rig.core_kinds(d), {})  # one list alone tells no kinds apart
            (d / name / "cpus").write_text(cpus)
        got = rig.core_kinds(d)
        self.assertEqual(got, {"P": {0, 1, 2, 3}, "E": set(range(4, 12))})
        with mock.patch.object(rig, "core_kinds", lambda: got):
            self.assertEqual(manifest.cpu_affinity()["core_kinds"], {"P": "0-3", "E": "4-11"})
        with mock.patch.object(rig, "core_kinds", dict):
            self.assertEqual(manifest.cpu_affinity()["core_kinds"], "one kind")


class SwayConfig(unittest.TestCase):
    def test_the_border_a_config_sets_its_includes_read_in_place(self):
        from bench_kit.probes import window
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        (d / "conf.d").mkdir()
        c = d / "config"
        for text, want in (("", None), ("# default_border none\nset $x 1\n", None), ("default_border pixel 2\n", "pixel 2"),
                           ("default_border none\n  default_border  normal   3\n", "normal 3"),
                           ("default_border none\ninclude conf.d/*\n", "pixel 5"),
                           ("include conf.d/*\ndefault_border none\n", "none"),
                           ("default_border none\ninclude no-such-dir/*\n", "none")):
            (d / "conf.d" / "a.conf").write_text("default_border pixel 4\n")
            (d / "conf.d" / "b.conf").write_text("include sub/one\n")
            (d / "conf.d" / "sub").mkdir(exist_ok=True)
            (d / "conf.d" / "sub" / "one").write_text("default_border pixel 5\n")
            c.write_text(text)
            self.assertEqual(window.config_border(c), want, text)
        for text in ("default_border $b\n", "include $dir/x\n"):
            c.write_text(text)
            with self.assertRaisesRegex(ValueError, "sway variable"):
                window.config_border(c)


class VkLayers(unittest.TestCase):
    """T-106, D-139: the rig turns the box's implicit Vulkan layers off, by each manifest's own switch, and says which."""

    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        self.fake = self.d / "layers"
        self.fake.mkdir()

    def layer(self, file, *layers):
        one = [{"name": n, "type": "GLOBAL", **({"disable_environment": s} if s else {})} for n, s in layers]
        (self.fake / file).write_text(json.dumps({"file_format_version": "1.0.0",
                                                  **({"layer": one[0]} if len(one) == 1 else {"layers": one})}))

    def test_env_for_switches_each_layer_off_but_mesas_and_the_manifest_names_them(self):
        self.layer("a.json", ("VK_LAYER_X_overlay", {"DISABLE_X": "1"}))
        self.layer("b.json", ("VK_LAYER_Y_one", {"DISABLE_Y_1": "yes"}), ("VK_LAYER_Y_two", {"DISABLE_Y_2": "1"}))
        self.layer("m.json", ("VK_LAYER_MESA_device_select", {"NODEVICE_SELECT": "1"}))
        self.layer("n.json", ("VK_LAYER_Z_no_switch", None))
        (self.fake / "broken.json").write_text("{")
        r = rig.Rig("kittest-vk", self.d / "scratch")
        r.scratch.mkdir(parents=True)
        (r.scratch / rig.SENTINEL).write_text("")
        with mock.patch.dict(os.environ, {"VK_IMPLICIT_LAYER_PATH": str(self.fake), "DISABLE_X": "0", "ENABLE_X": "1"}):
            env = r.env_for("x", fresh=True)
        self.assertEqual({k: env.get(k) for k in ("DISABLE_X", "DISABLE_Y_1", "DISABLE_Y_2", "NODEVICE_SELECT")},
                         {"DISABLE_X": "1", "DISABLE_Y_1": "yes", "DISABLE_Y_2": "1", "NODEVICE_SELECT": None})
        want = {"off": {"VK_LAYER_X_overlay": "DISABLE_X=1", "VK_LAYER_Y_one": "DISABLE_Y_1=yes",
                        "VK_LAYER_Y_two": "DISABLE_Y_2=1"}, "kept": ["VK_LAYER_MESA_device_select"],
                "skipped by the loader": ["VK_LAYER_Z_no_switch"], "unreadable": ["broken.json"]}
        self.assertEqual(r.vk_layers, want)
        manifest.write(self.d / "a.csv", {"host": "h"}, "", {}, manifest.capture("end", rig=r), packages=False, rig=r)
        doc = json.loads((self.d / "a.manifest.json").read_text())
        self.assertEqual((doc["rig_vulkan_layers"], doc["end"]["rig_vulkan_layers"]), (want, want))

    def test_the_directories_are_the_loaders(self):
        from bench_kit import vklayers
        sub = "vulkan/implicit_layer.d"
        got = [str(p) for p in vklayers.dirs({"HOME": "/h", "XDG_DATA_DIRS": "/d1:/d2:/d1", "VK_ADD_IMPLICIT_LAYER_PATH": "/more"})]
        self.assertEqual(got, ["/more", f"/h/.config/{sub}", f"/etc/xdg/{sub}", f"/etc/{sub}", f"/h/.local/share/{sub}",
                               f"/d1/{sub}", f"/d2/{sub}"])
        self.assertIn(f"/usr/share/{sub}", [str(p) for p in vklayers.dirs({"HOME": "/h"})])
        self.assertEqual([str(p) for p in vklayers.dirs({"HOME": "/h", "VK_IMPLICIT_LAYER_PATH": "/a:/b"})], ["/a", "/b"])

    @unittest.skipUnless(shutil.which("vulkaninfo"), "needs vulkaninfo")
    def test_the_loader_loads_none_of_them(self):
        """What the loader itself says it loads, under env_for's environment: no library of a layer the record calls off."""
        from bench_kit import vklayers
        r = rig.Rig("kittest-vk", self.d / "scratch")
        r.scratch.mkdir(parents=True)
        (r.scratch / rig.SENTINEL).write_text("")
        env = r.env_for("x", fresh=True)
        if not r.vk_layers["off"]:
            self.skipTest("this box has no implicit Vulkan layer but Mesa's")

        libs = set()
        for f in [f for d in vklayers.dirs(env) if d.is_dir() for f in d.glob("*.json")]:
            doc = json.loads(f.read_text())
            libs |= {Path(x["library_path"]).name for x in doc.get("layers") or [doc["layer"]] if x["name"] in r.vk_layers["off"]}

        def loaded(e):
            err = subprocess.run(["vulkaninfo", "--summary"], env={**e, "VK_LOADER_DEBUG": "layer"}, capture_output=True,
                                 text=True, timeout=30).stderr
            got = {Path(x).name for x in re.findall(r"Loading layer library (\S+)", err)}
            self.assertTrue(got, "the loader names no layer library at all, not even Mesa's: its text changed")
            return got & libs
        bare = {k: v for k, v in env.items() if f"{k}={v}" not in " ".join(r.vk_layers["off"].values()).split()}
        self.assertEqual(loaded(env), set())
        if not loaded(bare):
            self.skipTest("no layer here loads without its enable variable: the first half proved nothing new")


class DeadSway(unittest.TestCase):
    """A sway that is gone is an error, not "no window": a rig stopped from outside read as a program that shows nothing (T-188)."""

    def answer(self, out, rc=0, err=""):
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        (d / "out").write_text(out)
        (d / "swaymsg").write_text(f"#!/bin/sh\ncat '{d}/out'\necho '{err}' >&2\nexit {rc}\n")
        (d / "swaymsg").chmod(0o755)
        return {"PATH": f"{d}:{os.environ['PATH']}"}

    def test_no_answer_raises(self):
        for env in (self.answer("", 1, "Unable to connect to /gone.sock"), self.answer(""), self.answer('{"nodes": ['), self.answer("[]"), self.answer("{}")):
            for ask in (lambda: window.find(1, env), lambda: window.windows(env), lambda: window.focused_pid(env),
                        lambda: window.wait_window(1, 5, env)):
                with self.assertRaises(window.NoAnswer):
                    ask()
        with self.assertRaisesRegex(window.NoAnswer, r"swaymsg exit 1\): .*Unable to connect to /gone.sock"):
            window.tree(self.answer("", 1, "Unable to connect to /gone.sock"))

    def test_an_empty_screen_is_an_answer(self):
        env = self.answer('{"type": "root", "nodes": [], "floating_nodes": []}')
        self.assertEqual((window.find(1, env), window.windows(env), window.focused_pid(env), window.wait_window(1, 0.05, env)), (None, [], None, None))


class SameName(unittest.TestCase):
    """Two runs with one rig name: on 2026-12-23 a try of ours took a sibling's live rig for a leftover and killed what it measured."""
    NAME = "kittest-same"
    DRIVER = """import sys
sys.path.insert(0, sys.argv[1])
from bench_kit import rig
r = rig.Rig("kittest-same", sys.argv[2], force=True)
try:
    r.up(dbus=True, audio=False, gui=False)
    print("up", flush=True)
    sys.stdin.read()
finally:
    if sys.argv[3] == "down":
        r.down()
"""

    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        self.addCleanup(lambda: rig.Rig(self.NAME, self.d / "a").down(quiet=True))

    def driver(self, scratch, end="down"):
        """A bench of its own process that has brought the rig up; it ends when its input is closed."""
        p = subprocess.Popen([sys.executable, "-I", "-c", self.DRIVER, str(REPO), str(self.d / scratch), end], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (p.stdin.close(), p.wait(20), p.stdout.close()))
        while (line := p.stdout.readline()) and line != "up\n":
            pass
        self.assertEqual(line, "up\n")
        return p

    def second(self, scratch):
        return rig.Rig(self.NAME, self.d / scratch, force=True)

    def refused(self, r, why):
        before = sorted(r.our_pids())
        self.assertTrue(before)
        with self.assertRaisesRegex(SystemExit, f"kittest-same is up for another run .*{why}"):
            r.up(dbus=True, audio=False, gui=False)
        self.assertEqual((r.down(), sorted(r.our_pids())), (0, before))  # a `finally: down()` after the refusal

    def test_a_live_rig_is_left_alone(self):
        first = self.driver("a")
        self.refused(self.second("b"), f"pid {first.pid} ")
        self.refused(self.second("a"), f"pid {first.pid} ")  # the same scratch: the same bench started twice
        b, again = self.second("b"), self.second("a")
        have = sorted(b.our_pids())
        self.assertEqual((b.down(), again.down(quiet=True), sorted(b.our_pids())), (0, 0, have))  # a `down` before any `up`
        self.assertEqual(b.env_for("x")["XDG_RUNTIME_DIR"], str(b.scratch / "no-runtime-dir"))
        first.stdin.close()
        self.assertEqual((first.wait(20), b.our_pids()), (0, []))
        b.up(dbus=True, audio=False, gui=False)
        self.assertEqual(b.env_for("x")["XDG_RUNTIME_DIR"], str(b.rt))
        self.assertEqual(b.down(quiet=True), 0)

    def test_what_a_dead_run_left_is_cleared(self):
        first = self.driver("a", "leave")
        first.stdin.close()
        first.wait(20)
        b = self.second("b")
        left = b.our_pids()
        self.assertTrue(left)
        b.up(dbus=True, audio=False, gui=False)
        self.assertFalse(set(left) & set(b.our_pids()))
        self.assertEqual(b.down(quiet=True), 0)

    def test_a_rig_from_the_command_line_stays(self):
        cli = lambda cmd, scratch: subprocess.run([sys.executable, "-I", str(REPO / "tools/rig.py"), cmd, "--project", self.NAME, "--scratch", str(self.d / scratch),  # noqa: E731
                                                   "--force"], capture_output=True, text=True, timeout=60)
        self.assertEqual(cli("up", "a").returncode, 0)
        self.refused(self.second("b"), "by `rig.py up`")
        self.assertNotEqual(cli("up", "b").returncode, 0)
        self.assertEqual((cli("down", "b").returncode, bool(self.second("b").our_pids())), (0, True))
        a = self.second("a")
        have = sorted(a.our_pids())
        a.up(dbus=True, audio=False, gui=False)  # a bench joins the rig of its own scratch
        self.assertEqual(sorted(a.our_pids()), have)
        self.assertEqual((cli("down", "a").returncode, a.our_pids()), (0, []))

    def test_by_hand_a_live_run_can_be_ended(self):
        self.driver("a", "leave")
        a = self.second("a")
        self.assertTrue(a.our_pids())
        r = subprocess.run([sys.executable, "-I", str(REPO / "tools/rig.py"), "down", "--project", self.NAME, "--scratch", str(self.d / "a")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, a.our_pids()), (0, []))

    def test_who_joins_a_rig_nobody_holds_holds_it(self):
        first = self.driver("a", "leave")
        first.stdin.close()
        first.wait(20)
        joined = self.driver("a", "leave")  # the same bench again: it takes the daemons over
        self.refused(self.second("b"), f"pid {joined.pid} ")
        self.refused(self.second("a"), f"pid {joined.pid} ")

    def test_two_starts_in_one_moment(self):
        b, others, real = self.second("b"), [], rig.loadcheck.refuse_above

        def meanwhile(*args):  # b has looked for another run, and is not up yet
            others.append(self.driver("a"))
            return real(*args)
        with mock.patch.object(rig.loadcheck, "refuse_above", meanwhile):
            with self.assertRaisesRegex(SystemExit, "kittest-same is up for another run .*pid [0-9]+ "):
                b.up(dbus=True, audio=False, gui=False)
        have = b.our_pids()
        self.assertEqual((len(others), b.down(), bool(have), b.our_pids()), (1, 0, True, have))

    def test_a_child_joins_its_parents_rig(self):
        a = self.second("a")
        a.up(dbus=True, audio=False, gui=False)
        have = sorted(a.our_pids())
        child = self.driver("a", "leave")
        child.stdin.close()
        self.assertEqual((child.wait(20), sorted(a.our_pids())), (0, have))
        self.assertEqual(a.down(quiet=True), 0)


class Beside(unittest.TestCase):
    """T-214 (blik's handoff of 2026-12-31): a program that runs its suites side by side, each with a rig of its own, had one refused for
    the others' load. The rigs started below BENCH_KIT_OURS are not someone else's."""
    BURN = "import os, sys\nos.sched_setaffinity(0, eval(sys.argv[1]))\nprint(os.getpid(), flush=True)\nwhile True: pass"
    SUITE = """import subprocess, sys
sys.path.insert(0, sys.argv[1])
from bench_kit import rig
r = rig.Rig(sys.argv[2], sys.argv[3], force=True)
try:
    r.up(dbus=True, audio=False, gui=False)
    out = open(sys.argv[4], "w")
    subprocess.run(["setsid", "-f", sys.executable, "-I", "-c", sys.argv[5], sys.argv[6]], env=r.env_for("x"), stdout=out, check=True)
    print("up", flush=True)
    sys.stdin.read()
finally:
    r.down()
"""

    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        self.own = rig.Rig("kittest-beside", self.d / "own", force=True)
        self.addCleanup(lambda: self.own.down(quiet=True))
        cpus = sorted(self.own.contender_cpus() or os.sched_getaffinity(0))
        self.at = [repr({c}) for c in cpus[:4]]

    def number(self, path):
        self.assertTrue(rig.wait_for(lambda: path.exists() and path.read_text().strip(), 10))
        return int(path.read_text())

    def suite(self, name, k):
        """A test suite beside this one: its rig, and a program in it that left its tree and keeps one CPU busy. -> that program's pid."""
        p = subprocess.Popen([sys.executable, "-I", "-c", self.SUITE, str(REPO), name, str(self.d / name), str(self.d / f"{name}.pid"), self.BURN,
                              self.at[k]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (p.stdin.close(), p.wait(20), p.stdout.close()))
        while (line := p.stdout.readline()) and line != "up\n":
            pass
        self.assertEqual(line, "up\n")
        return self.number(self.d / f"{name}.pid")

    def test_the_callers_rigs_are_told_from_a_stranger(self):
        if len(self.at) < 4:
            self.skipTest("fewer than four CPUs")
        mine = [self.suite("kittest-beside-1", 0), self.suite("kittest-beside-2", 1)]
        with open(self.d / "stranger.pid", "w") as out:  # started by nobody: no rig, no parent here
            subprocess.run(["setsid", "-f", sys.executable, "-I", "-c", self.BURN, self.at[2]], stdout=out, check=True)
        stranger = self.number(self.d / "stranger.pid")
        self.addCleanup(lambda: rig.kill_pids([stranger]))
        found = rig.rigs_below(os.getpid())
        self.assertTrue(set(mine) < set(found), (mine, found))
        self.assertGreaterEqual(len(found), 5)  # this process, and for each rig its bus and its program
        self.assertNotIn(stranger, found)
        self.assertEqual(set(found) & set(rig.rigs_below(stranger)), set())
        load = {}
        for ours in ("", str(os.getpid())):
            with mock.patch.dict(os.environ, {rig.OURS: ours}):
                self.own.up(dbus=False)
                self.own.down(quiet=True)
                load[bool(ours)] = self.own.load["before"]
        self.assertNotIn("ours_own_l3", load[False])
        said = loadcheck_text(load[True])
        self.assertGreater(load[True]["ours_own_l3"], 0.5, said)  # two CPUs, on a box that may be busy with other things
        self.assertGreater(load[True]["foreign_own_l3"], 0.3, said)  # the stranger's
        self.assertIn("the caller's own other rigs: ", said)

    def test_someone_elses_rig_is_not_ours(self):
        burner = self.suite("kittest-beside-3", 3)
        above = subprocess.Popen(["sleep", "20"])  # the rig was started by this process, and not by anything below that one
        self.addCleanup(lambda: (above.kill(), above.wait()))
        self.assertEqual(rig.rigs_below(above.pid), [above.pid])
        self.assertIn(burner, rig.rigs_below(os.getpid()))

    def test_a_process_that_is_not_above_is_refused(self):
        other = subprocess.Popen(["sleep", "20"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        for bad in (str(other.pid), "1", "0", "-1", "x", "\u0661", f"{os.getpid()} "):
            with self.subTest(bad), mock.patch.dict(os.environ, {rig.OURS: bad}):
                with self.assertRaisesRegex(SystemExit, "is no process that started this one"):
                    self.own.up(dbus=False)
                self.assertIsNone(self.own._beside(strict=False))  # a `down` goes on without it
        with mock.patch.dict(os.environ, {rig.OURS: str(os.getppid())}), mock.patch.object(rig, "comm", lambda pid: "systemd"):
            with self.assertRaises(SystemExit):  # the session's own: below it runs everything
                self.own.up(dbus=False)
        self.assertFalse(self.own.rt.exists())


def loadcheck_text(chk):
    from bench_kit import loadcheck
    return loadcheck.text(chk)


class Isolation(unittest.TestCase):
    """C-20 (T-046): the rig reads its claims back from every contender; a claim that does not hold stops the child."""

    def setUp(self):
        self.d = tmpdir()
        self.r = rig.Rig("kittest-iso", self.d / "scratch")
        self.r.scratch.mkdir(parents=True)
        (self.r.scratch / rig.SENTINEL).write_text("")

    def tearDown(self):
        shutil.rmtree(self.d)

    def need_no_net(self):
        if subprocess.run([*rig.NO_NET, "true"], capture_output=True).returncode:
            self.skipTest("no unprivileged user namespaces here (unshare --user --net), or no ip / setpriv")

    def spawn(self, argv=("sleep", "20"), env=None, **kw):
        p = self.r.spawn_contender(list(argv), env or self.r.env_for("x", fresh=True), **kw)
        self.addCleanup(self.r.stop_contender, p)
        return p

    def refused(self, want, **kw):
        """The claim is refused by name and the child is gone."""
        started, real = [], subprocess.Popen

        def popen(*a, **k):
            started.append(real(*a, **k))
            return started[-1]
        env = kw.pop("env", None) or self.r.env_for("x", fresh=True)
        with mock.patch.object(rig.subprocess, "Popen", popen), self.assertRaisesRegex(RuntimeError, want):
            self.r.spawn_contender(["sleep", "20"], env, **kw)
        self.assertIsNotNone(started[0].poll(), "the refused child still runs")

    def test_every_claim_is_read_back_and_recorded(self):
        self.need_no_net()
        for _ in range(2):
            self.spawn()
        self.spawn(env=self.r.env_for("x"))
        got = self.r.isolation
        cpus = self.r.contender_cpus()
        self.assertEqual(got, {"checked": 3, "network": {"loopback only": 3},
                               "home": {"in the scratch, emptied for this run": 2, "in the scratch, used before": 1},
                               "cpus": {rig.format_cpus(cpus) if cpus else "all, as asked": 3}})
        manifest.write(self.d / "a.csv", {"host": "h"}, "", {}, manifest.capture("end", rig=self.r), packages=False, rig=self.r)
        doc = json.loads((self.d / "a.manifest.json").read_text())
        self.assertEqual((doc["rig_isolation"], doc["end"]["rig_isolation"]), (got, got))
        manifest.write(self.d / "b.csv", {"host": "h"}, "", {}, {}, packages=False, rig=rig.Rig("kittest-iso", self.d / "scratch"))
        self.assertIn("no contender was read back", (self.d / "b.manifest.json").read_text())

    def test_the_network_is_out_of_reach(self):
        # the truth from outside: a server on this box's loopback and a name lookup, tried from inside
        self.need_no_net()
        with socket.create_server(("127.0.0.1", 0)) as srv:
            port = srv.getsockname()[1]
            probe = (f"import socket\nfor what in (lambda: socket.create_connection(('127.0.0.1', {port}), 5), "
                     "lambda: socket.create_connection(('192.0.2.1', 80), 5)):\n"
                     "    try:\n        what()\n        print('REACHED')\n    except OSError as e:\n        print(e.__class__.__name__)\n")
            for no_net, want in ((True, ["ConnectionRefusedError", "OSError"]), (False, ["REACHED"])):
                log = self.d / f"{no_net}.log"
                code = probe if no_net else probe.replace(", lambda: socket.create_connection(('192.0.2.1', 80), 5)", ",")
                p = self.spawn([sys.executable, "-I", "-c", code], no_net=no_net, log_path=log)
                self.assertEqual(p.wait(timeout=20), 0)
                self.assertEqual(log.read_text().split(), want)

    def test_a_shared_network_is_refused(self):
        with mock.patch.object(rig, "NO_NET", ["env"]), mock.patch.object(rig.Rig.check_contender, "__defaults__", (True, True, 0.2)):
            self.refused("shares the box's network")
        self.spawn(no_net=False)  # asked for: recorded, not refused
        self.assertEqual(self.r.isolation["network"], {"the box's, as asked": 1})

    def test_a_program_that_has_not_started_is_waited_for(self):
        """T-213 (ds's handoff of 2026-12-31): on a busy box NO_NET took longer than the two seconds, and the error said that the
        program shares the box's network. Held back here until the check has looked 200 times, past its own wait."""
        self.need_no_net()
        gate, looks, real = self.d / "gate", [], getattr(rig, "_to_come", None)
        os.mkfifo(gate)

        def look(pid):
            looks.append(pid)
            if len(looks) == 200:
                gate.write_text("go\n")
            return real(pid)
        held = ["sh", "-c", 'read go < "$0"; exec "$@"', str(gate), *rig.NO_NET]
        with mock.patch.object(rig, "NO_NET", held), mock.patch.object(rig.Rig.check_contender, "__defaults__", (True, True, 0.05)):
            with mock.patch.object(rig, "_to_come", look, create=True):
                self.spawn()
            self.assertEqual((len(looks) >= 200, self.r.isolation["network"]), (True, {"loopback only": 1}))
            with mock.patch.dict(rig.Rig.check_contender.__kwdefaults__, start=0.05):  # one that never comes that far is named as that
                self.refused("has not started its program after 0.05 s: it is still at `sh`")
        self.assertEqual(self.r.isolation["network"], {"loopback only": 1})

    def test_a_start_is_never_taken_for_a_running_program(self):
        """`Popen` without a `preexec_fn`, as ds starts its programs, returns while the command line is still empty: 8 of 200 starts were
        taken for a program that runs in the caller's network."""
        self.need_no_net()
        mine = os.readlink("/proc/self/ns/net")
        for _ in range(100):
            p = subprocess.Popen([*rig.NO_NET, "true"])
            try:
                while rig._to_come(p.pid):
                    pass
                with contextlib.suppress(OSError):  # it has ended
                    self.assertNotEqual(os.readlink(f"/proc/{p.pid}/ns/net"), mine)
            finally:
                p.wait()
        p = subprocess.Popen(["sleep", "20"])
        try:
            self.r.check_contender(p.pid, no_net=False, private_home=False, cpus=os.sched_getaffinity(0))
            read = rig.Path.read_bytes
            with mock.patch.object(rig.Path, "read_bytes", lambda path: b"" if path.name == "cmdline" else read(path)):
                self.assertEqual(rig._to_come(p.pid), "at the start of its first program")
        finally:
            p.kill()
            p.wait()

    def test_a_fork_is_judged_when_its_program_runs(self):
        # a project's own fork (a pty's child): until it starts something it shows the caller's network, HOME and CPUs
        r, w = os.pipe()
        pid = os.fork()
        if not pid:
            try:
                os.close(w)
                if os.read(r, 1) == b"x":
                    os.execvpe("sleep", ["sleep", "20"], {"PATH": os.environ["PATH"]})
            finally:
                os._exit(3)
        os.close(r)
        try:
            self.assertIn("forked", rig._to_come(pid))
            with self.assertRaisesRegex(RuntimeError, f"pid {pid} has not started its program after 0.05 s: it is still forked"):
                self.r.check_contender(pid, no_net=False, private_home=False, cpus=os.sched_getaffinity(0), start=0.05)
            os.write(w, b"x")
            self.r.check_contender(pid, no_net=False, private_home=False, cpus=os.sched_getaffinity(0))
            self.assertIsNone(rig._to_come(pid))
        finally:
            os.close(w)
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        pid = os.fork()
        if not pid:
            os._exit(3)
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
        self.assertIsNone(rig._to_come(pid), "one that ended without a program is not waited for")
        os.waitpid(pid, 0)

    def test_a_route_out_is_refused(self):
        self.need_no_net()
        with mock.patch.object(rig, "_off_loopback", lambda pid: ["eth0"]):
            self.refused("has a route through eth0")

    def test_a_home_outside_the_scratch_is_refused(self):
        env = self.r.env_for("x", fresh=True)
        self.refused("HOME outside the rig's scratch", env={**env, "HOME": str(self.d)}, no_net=False)
        self.refused("XDG_CONFIG_HOME outside", env={**env, "XDG_CONFIG_HOME": str(self.d / "c")}, no_net=False)
        with mock.patch.object(rig.Rig.check_contender, "__defaults__", (True, True, 0.2)):
            self.refused("not started with this rig's environment", env={"PATH": os.environ["PATH"]}, no_net=False)
        self.spawn(env={"PATH": os.environ["PATH"]}, no_net=False, private_home=False)
        self.assertEqual(self.r.isolation["home"], {"the caller's, as asked": 1})

    def test_an_environment_that_ends_early_is_read_again(self):
        """A good program was stopped: its environment was read while it started the next one, and the text ended behind the token."""
        real, cut = rig._environ, []

        def environ(pid):
            env = real(pid)
            if cut or rig.TOKEN not in env:
                return env
            cut.append(pid)
            return {rig.TOKEN: env[rig.TOKEN]}
        with mock.patch.object(rig, "_environ", environ):
            self.spawn(no_net=False)
        self.assertEqual((len(cut), self.r.isolation["home"]), (1, {"in the scratch, emptied for this run": 1}))
        with mock.patch.object(rig.Rig.check_contender, "__defaults__", (True, True, 0.2)):  # one that has none is refused, after the wait
            self.refused("has no HOME", env={"PATH": os.environ["PATH"], rig.TOKEN: str(self.r.rt)}, no_net=False)

    def test_other_cpus_are_refused(self):
        here = os.sched_getaffinity(0)
        if len(here) < 2:
            self.skipTest("one CPU")
        with mock.patch.object(rig.Rig, "contender_cpus", lambda self: None), \
                mock.patch.object(rig.Rig.check_contender, "__defaults__", (True, True, 0.2)):
            os.sched_setaffinity(0, {min(here)})  # the child inherits one CPU where the rig promises all
            try:
                self.refused("runs on CPUs", no_net=False)
            finally:
                os.sched_setaffinity(0, here)

    def test_the_callers_cpus(self):
        # D-136 (T-173, blik's ask of 2026-12-18): a bench that pins its contenders to its own set checks against that set
        here = sorted(os.sched_getaffinity(0))
        if len(here) < 2:
            self.skipTest("one CPU")
        own = {here[-1]}
        with mock.patch.object(rig.Rig, "contender_cpus", lambda self: {here[0]}):
            p = subprocess.Popen(["sleep", "20"], preexec_fn=lambda: os.sched_setaffinity(0, own))
            try:
                with self.assertRaisesRegex(RuntimeError, "runs on CPUs"):
                    self.r.check_contender(p.pid, no_net=False, private_home=False, wait=0.2)
                self.r.check_contender(p.pid, no_net=False, private_home=False, wait=0.2, cpus=own)
                self.assertEqual(self.r.isolation["cpus"].get(f"{here[-1]}, the caller's"), 1)
                with self.assertRaisesRegex(RuntimeError, "runs on CPUs"):
                    self.r.check_contender(p.pid, no_net=False, private_home=False, wait=0.2, cpus={here[0]})
            finally:
                p.kill()
                p.wait(timeout=10)

    def test_a_home_that_was_not_emptied_is_refused(self):
        home = Path(self.r.env_for("x", fresh=True)["HOME"])
        (home / ".config" / "state").write_text("the last run's")
        self.assertFalse((Path(self.r.env_for("x", fresh=True)["HOME"]) / ".config" / "state").exists())
        with mock.patch.object(rig.shutil, "rmtree", lambda *a, **k: None), self.assertRaisesRegex(RuntimeError, "is not empty"):
            self.r.env_for("x", fresh=True)

    def test_a_contender_gone_at_once_proves_nothing(self):
        p = self.spawn(["true"], no_net=False)
        p.wait(timeout=10)
        before = dict(self.r.isolation["network"])
        self.r.check_contender(p.pid, no_net=False)  # reaped: the pid is gone
        self.assertEqual(self.r.isolation["network"].get("gone before it was read", 0),
                         before.get("gone before it was read", 0) + 1)

    def test_a_projects_own_pty_child(self):
        # unda and blik put NO_NET before their own PtyProbe or Popen: the same check by pid, right after the fork
        self.need_no_net()
        try:
            from bench_kit.probes import ptyprobe
        except ImportError as e:
            self.skipTest(str(e))
        probe = ptyprobe.PtyProbe([*rig.NO_NET, "sleep", "20"], self.r.env_for("x", fresh=True),
                                  child_cpus=self.r.contender_cpus())
        try:
            self.r.check_contender(probe.pid)
            self.assertEqual(self.r.isolation["network"], {"loopback only": 1})
        finally:
            probe.close()


class Crosscheck(unittest.TestCase):
    """C-1 (T-027): a real queue and a real chunked run read 0 mismatches; every kind of forged fact is named."""

    def forged(self, src, name, change):
        """A copy of the dir `src` with `change(copy)` applied -> the checker's mismatches on `copy/name`."""
        from bench_kit import crosscheck
        d = tmpdir()
        try:
            shutil.copytree(src, d / "c")  # copy2: the mtimes stay
            change(d / "c")
            return crosscheck.check(d / "c" / name).bad
        finally:
            shutil.rmtree(d)

    @staticmethod
    def sub(name, old, new, count=1):
        def change(d):
            t = (d / name).read_text()
            out = re.sub(old, new, t, count=count, flags=re.M)
            assert out != t, (name, old)
            (d / name).write_text(out)
        return change

    def test_a_queue(self):
        from bench_kit import crosscheck, queue
        d = tmpdir()
        try:
            (d / "q.toml").write_text(
                f'[queue]\nname = "q"\nlog = "{d / "log"}"\n'
                '[[step]]\nname = "writes"\ndir = "."\nargv = ["sh", "-c", "echo x > out.txt"]\noutputs = ["*.txt"]\n'
                '[[step]]\nname = "fails"\ndir = "."\nargv = ["sh", "-c", "exit 3"]\n'
                '[[step]]\nname = "waits"\ndir = "."\nargv = ["true"]\nquiet = { cores = 0, wait_min = 0 }\n')
            with mock.patch.object(queue, "SAMPLE_S", 0.05):
                self.assertEqual(queue.main([str(d / "q.toml")]), 1)
                first = crosscheck.check(d / "log")
                self.assertEqual((first.bad, first.unchecked), ([], []))
                self.assertGreaterEqual(first.compared, 19)
                self.assertEqual(queue.main([str(d / "q.toml")]), 1)  # the same log dir again: the last series is read
            self.assertEqual(crosscheck.check(d / "log").bad, [])
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(crosscheck.main([str(d / "log")]), 0)
            log = "series.log"
            last = r"(?![\s\S]*^.*series start)"  # a place in the last series
            for what, change, want in (
                    ("a start stamp", self.sub(log, r"^\d{4}(-\S+ \S+ start writes)" + last, r"1999\1"), "writes: start"),
                    ("an rc", self.sub(log, r"(end fails rc=)3" + last, r"\g<1>0"), "fails: rc: 3 against 0"),
                    ("a lost end line", self.sub(log, r"^.* end fails .*\n" + last, ""), "fails: rc: 3 against None"),
                    ("the seconds waited", self.sub(log, r"(start writes .*waited )\d+" + last, r"\g<1>77"), "writes: seconds waited"),
                    ("a step only in the log", self.sub(log, r"^(\S+ \S+) end writes " + last, r"\1 end ghost "), "'ghost'"),
                    ("why it was skipped", self.sub(log, r"(skip waits: ).*" + last, r"\1because"), "waits: why it was skipped"),
                    ("the series' end", self.sub(log, r"^.* series end\n" + last, ""), "series end"),
                    ("a lost pid", self.sub("pids", r"^\S+ \S+ fails \d+\n(?![\s\S]* fails )", ""), "against the last lines of pids"),
                    ("a pid after its step", self.sub("pids", r"^\d{4}(\S+ \S+ writes \d+)(?![\s\S]* writes )", r"2999\1"), "the pid's stamp"),
                    ("a pid before its step", self.sub("pids", r"^\d{4}(\S+ \S+ writes \d+)(?![\s\S]* writes )", r"1999\1"), "the pid's stamp"),
                    ("a step run that the summary skips", self.sub(log, r"^(\S+ \S+) skip waits: .*" + last, r"\1 end waits rc=0"),
                     "never started has a start or end line"),
                    ("no series", self.sub(log, "series start", "series begin", 0), "holds no series")):
                with self.subTest(what):
                    bad = self.forged(d / "log", ".", change)
                    self.assertTrue(any(want in b for b in bad), bad)

            def slow_start(c):  # a busy box: the monitors took 9 s, the program started after them (2026-12-23: over 2 s, a false alarm)
                doc = json.loads((c / "summary.json").read_text())
                step = next(s for s in doc["steps"] if s["name"] == "writes")
                was, step["start"] = step["start"], str(dt.datetime.fromisoformat(step["start"]) - dt.timedelta(seconds=9))
                (c / "summary.json").write_text(json.dumps(doc))
                self.sub(log, rf"^{was}( start writes )" + last, rf"{step['start']}\1")(c)
            self.assertEqual(self.forged(d / "log", ".", slow_start), [])
            now = (d / "out.txt").stat().st_mtime
            for at, want in ((now - 3600, "before the run"), (now + 3600, "after the run")):
                os.utime(d / "out.txt", (at, at))
                self.assertTrue(any(want in b for b in crosscheck.check(d / "log").bad), want)
            (d / "out.txt").unlink()
            gone = crosscheck.check(d / "log")
            self.assertEqual((gone.bad, len(gone.unchecked)), ([], 1))  # said, never counted as agreement
            self.assertEqual(crosscheck.main([str(d)]), 2)
        finally:
            shutil.rmtree(d)

    def test_a_chunked_run(self):
        from bench_kit import crosscheck
        d = tmpdir()
        try:
            res = d / "res"
            res.mkdir()
            (d / "fake.py").write_text(
                "import json, sys, time\nnow = lambda: time.strftime('%Y-%m-%dT%H:%M:%S%z')\n"
                "stem = f'{sys.argv[1]}/2026-test-' + sys.argv[sys.argv.index('--tag') + 1]; start = now()\n"
                "open(stem + '.csv', 'w').write('contender,version,condition,metric,unit,run,value,valid,note\\na,1,w,m,ms,1,5,yes,\\n')\n"
                "json.dump({'start': {'time': start}, 'end': {'time': now()}}, open(stem + '.manifest.json', 'w'))\n")
            (d / "m.toml").write_text(
                f'[t]\nnote = "test"\ncommand = ["{sys.executable}", "-I", "{d / "fake.py"}"]\nchecks = false\n'
                f'[[t.chunk]]\nid = "A"\nargs = ["{res}"]\n[[t.chunk]]\nid = "broken"\nargs = ["/nowhere"]\n')
            with mock.patch("sys.stdout", io.StringIO()):
                chunks.main(["--matrix", str(d / "m.toml"), "--results", str(res), "--run", "t", "--keep-going"])
            f = crosscheck.check(res / "t.state.json")
            self.assertEqual((f.bad, f.unchecked), ([], []))
            csv = next(res.glob("*.csv"))
            self.assertNotIn("/", os.path.relpath(csv, res))

            def age(name, seconds):
                def change(c):
                    at = (c / name).stat().st_mtime + seconds
                    os.utime(c / name, (at, at))
                return change

            def moved(c):  # the state holds the original's path: point it at the copy
                self.sub("t.state.json", re.escape(str(csv)), str(c / csv.name))(c)

            for what, change, want in (
                    ("the result", self.sub("t.verdict.md", r"( A: )done", r"\1FAILED"), "t/A: result"),
                    ("the minutes", self.sub("t.verdict.md", r"( A: done in )[\d.]+", r"\g<1>77"), "t/A: minutes"),
                    ("the time", self.sub("t.verdict.md", r"^- \d{4}(-\S+ \S+ A: )", r"- 1999\1"), "t/A: finished"),
                    ("a chunk only in the verdict", self.sub("t.verdict.md", r"( )A: done", r"\1ghost: done"), "'ghost'"),
                    ("an old CSV", lambda c: (moved(c), age(csv.name, -7200)(c)), "before the run"),
                    ("a manifest of another run", lambda c: (moved(c), self.sub(csv.stem + ".manifest.json", r"20\d\d-", "1999-", 0)(c)),
                     "has start 1999"),
                    ("a late CSV, no manifest", lambda c: (moved(c), age(csv.name, 7200)(c), (c / (csv.stem + ".manifest.json")).unlink()),
                     "after the run")):
                with self.subTest(what):
                    bad = self.forged(res, "t.state.json", change)
                    self.assertTrue(any(want in b for b in bad), bad)
            age(csv.name, 7200)(res)  # written again later (a copy, a git operation): the manifest still places the run
            f = crosscheck.check(res / "t.state.json")
            self.assertEqual((f.bad, len(f.unchecked)), ([], 1))
        finally:
            shutil.rmtree(d)


class Cites(unittest.TestCase):
    """C-12 (T-038): tools/cites.py on a small repo of its own; each broken text is refused by name."""

    GOOD = ("# 0170 - x\n\n## Result\nThe row reads PASS, from `docs/evidence/a.txt`.\n\n```from docs/evidence/a.txt\n"
            "n 30  median 5.2\n```\n\n## Plan\nNothing is judged here.\n\n```\nPASS in code is no verdict\n```\n")
    ROW = "| C-1 | what | **PASS** (0.3.0, journal 0170) | why | how | bar |\n| C-4 | what | 30 | why | how | bar |\n"

    def run_on(self, entry=GOOD, readme=ROW, name="0170-x.md"):
        d = tmpdir()
        try:
            (d / "docs" / "journal").mkdir(parents=True)
            (d / "docs" / "evidence").mkdir()
            (d / "docs" / "evidence" / "a.txt").write_text("head\nn 30   median 5.2\n")
            (d / "docs" / "journal" / name).write_text(entry.replace("x\n", "x, C-1\n", 1))
            (d / "docs" / "journal" / "0100-old.md").write_text("# 0100\nIt reads PASS.\n")
            (d / "README.md").write_text(readme)
            r = subprocess.run([sys.executable, "-I", str(REPO / "tools" / "cites.py"), str(d)], capture_output=True, text=True)
            return r.returncode, r.stdout
        finally:
            shutil.rmtree(d)

    def test_a_traced_verdict_passes(self):
        rc, out = self.run_on()
        self.assertEqual((rc, out), (0, "cites: 1 entries from 0160 on, 1 quoted blocks checked, 0 with their file gone, "
                                        "0 verdicts without a source\n"))
        rc, out = self.run_on(self.GOOD.replace("docs/evidence/a.txt", "~/no/such/file.txt"))
        self.assertEqual((rc, "1 with their file gone" in out), (0, True), out)

    def test_each_broken_text_is_named(self):
        bare = "# 0170 - x\n\n## Result\nIt reads {}.\n"
        for what, kw, want in (
                ("PASS", {"entry": bare.format("PASS")}, "'Result' says PASS"),
                ("FAIL", {"entry": bare.format("FAIL")}, "'Result' says FAIL"),
                ("NOT COMPARABLE", {"entry": bare.format("NOT COMPARABLE")}, "says NOT COMPARABLE"),
                ("a path that is no output", {"entry": bare.format("PASS, see `bench_kit/compare.py`")}, "says PASS"),
                ("the source in another section", {"entry": bare.format("PASS") + "\n## Files\n`a.csv`\n"}, "'Result' says PASS"),
                ("an altered number", {"entry": self.GOOD.replace("median 5.2", "median 5.1")}, "'n 30  median 5.1', which is not a line"),
                ("a PASS row without an entry", {"readme": self.ROW.replace(", journal 0170", "")}, "C-1 reads PASS and names no"),
                ("a PASS row with a missing entry", {"readme": self.ROW.replace("0170", "0171")}, "C-1 reads PASS and names no"),
                ("an entry about another row", {"readme": self.ROW.replace("| C-1 |", "| C-2 |")}, "does not name C-2")):
            with self.subTest(what):
                rc, out = self.run_on(**kw)
                self.assertEqual((rc, want in out), (1, True), out)


class Chunks(unittest.TestCase):
    def test_run_compare_mark_and_keep_going(self):
        d = tmpdir()
        try:
            fake = d / "fake_bench.py"
            fake.write_text(
                "import sys, random\n"
                "tag = sys.argv[sys.argv.index('--tag') + 1]; shift = float(sys.argv[1])\n"
                "if shift < 0: sys.exit(5)\n"
                "rng = random.Random(1); n = int(sys.argv[3]) if sys.argv[3].isdigit() else 8\n"
                "with open(f'{sys.argv[2]}/2026-test-{tag}.csv', 'w') as fh:\n"
                "    fh.write('contender,version,condition,metric,unit,run,value,valid,note\\n')\n"
                "    for i in range(n):\n"
                "        fh.write(f'blik,1,warm,open_t_image,ms,{i},{200 + shift + rng.gauss(0, 1):.1f},yes,\\n')\n"
                "        fh.write(f'swayimg,1,warm,open_t_image,ms,{i},{90 + rng.gauss(0, 1):.1f},yes,\\n')\n")
            res = d / "results"
            res.mkdir()
            (d / "matrix.toml").write_text(f'''
[t]
note = "test"
command = ["{sys.executable}", "-I", "{fake}"]
checks = false
[[t.chunk]]
id = "A"
args = ["0", "{res}"]
[[t.chunk]]
id = "B"
args = ["40", "{res}"]
[[t.chunk]]
id = "broken"
args = ["-1", "{res}"]
[[t.chunk]]
id = "AvB"
compare = {{ a = ["A"], b = ["B"], controls = ["swayimg"] }}
on_fail = "mark"
[[t.chunk]]
id = "short"
args = ["0", "{res}", "3"]
[[t.chunk]]
id = "AvShort"
compare = {{ a = ["A"], b = ["short"], controls = ["swayimg"] }}
on_fail = "mark"
''')
            rc = chunks.main(["--matrix", str(d / "matrix.toml"), "--results", str(res), "--run", "t", "--keep-going"])
            st = json.loads((res / "t.state.json").read_text())
            self.assertEqual(st["chunks"]["A"]["result"], "done")
            self.assertEqual(st["chunks"]["broken"]["result"], "FAILED")
            self.assertEqual(st["chunks"]["AvB"]["result"], "FAIL")
            # 8 runs against 3: no row comparable, never a PASS, and it marks (D-009)
            self.assertEqual(st["chunks"]["AvShort"]["result"], "NOT COMPARABLE")
            self.assertEqual(len(st["marks"]), 2)
            self.assertNotEqual(rc, 0)
            self.assertIn("AvB: FAIL", (res / "t.verdict.md").read_text())
        finally:
            shutil.rmtree(d)

    def test_relative_results_dir(self):
        # blik runs `chunks.main(..., results="bench/results")` from its repo root; a relative CSV path
        # crashed the runner after the first chunk of the 2026-10-09 night.
        d = tmpdir()
        here = os.getcwd()
        try:
            (d / "fake_bench.py").write_text(
                "import sys\ntag = sys.argv[sys.argv.index('--tag') + 1]\n"
                "open(f'results/2026-test-{tag}.csv', 'w').write('contender,version,condition,metric,unit,run,value,valid,note\\n')\n")
            (d / "results").mkdir()
            (d / "matrix.toml").write_text(f'[t]\ncommand = ["{sys.executable}", "-I", "fake_bench.py"]\nchecks = false\n'
                                           '[[t.chunk]]\nid = "A"\n[[t.chunk]]\nid = "B"\n')
            os.chdir(d)
            rc = chunks.main(["--matrix", "matrix.toml", "--results", "results", "--run", "t", "--keep-going"])
            st = json.loads((d / "results" / "t.state.json").read_text())
            self.assertEqual(rc, 0)
            self.assertEqual(st["chunks"]["B"]["csv"], ["results/2026-test-t-B.csv"])
        finally:
            os.chdir(here)
            shutil.rmtree(d)


class RegionHold(unittest.TestCase):
    """hold() stops the grim calls and returns only once the one in flight is done; resume() restarts
    them. A fake grab stands in for grim, so this runs without a display (numpy is still needed)."""

    def test_hold_waits_for_the_capture_in_flight(self):
        try:
            from bench_kit.probes import region
        except ImportError as e:
            self.skipTest(f"numpy missing: {e}")
        import numpy as np
        calls = []

        def fake_grab(reg, env=None):
            t0 = time.monotonic()
            calls.append(t0)
            time.sleep(0.02)
            return np.zeros((4, 4), dtype=np.float32), t0, time.monotonic()

        real, real_off = region.grab, region.output_off
        region.grab = fake_grab
        # no display: on a fleet box with its screen off, the real check found the output off and the probe never ran
        # (the old notebook, 2026-10-30, the suite under `--display off`)
        region.output_off = lambda reg, env=None: None
        try:
            p = region.RegionProbe((0, 0, 4, 4))
            self.assertFalse(p.hold(timeout=0.05))  # not started: no confirmation
            p.resume()
            p.start()
            time.sleep(0.1)
            self.assertTrue(p.hold())
            t_hold = time.monotonic()
            n = len(calls)
            self.assertLess(t_hold - calls[-1], 0.1)  # the last call began before the hold returned
            self.assertGreaterEqual(t_hold - calls[-1], 0.02 - 0.005)  # and had finished (20 ms long)
            time.sleep(0.1)
            self.assertEqual(len(calls), n)  # none while held
            self.assertEqual(len(p.snapshot()), n)
            p.resume()
            time.sleep(0.1)
            self.assertGreater(len(calls), n)
            self.assertIsNone(p.error)
            p.stop.set()
            p.join(1)
        finally:
            region.grab, region.output_off = real, real_off

    def failing(self, bad, off=lambda: None):
        """A started probe over a fake grab whose calls numbered in `bad` time out: (probe, the calls' times, undo)."""
        try:
            from bench_kit.probes import region
        except ImportError as e:
            self.skipTest(f"numpy missing: {e}")
        import numpy as np
        calls = []

        def fake_grab(reg, env=None):
            t0 = time.monotonic()
            calls.append(t0)
            time.sleep(0.002)
            if len(calls) in bad:
                raise RuntimeError(f"grim gave no frame (call {len(calls)})")
            return np.zeros((4, 4), dtype=np.float32), t0, time.monotonic()
        real = region.grab, region.output_off, region.RETRY_S
        region.grab, region.output_off, region.RETRY_S = fake_grab, lambda reg, env=None: off(), 0.1

        def undo():
            p.stop.set()
            p.join(2)
            region.grab, region.output_off, region.RETRY_S = real
        p = region.RegionProbe((0, 0, 4, 4))
        p.start()
        return p, calls, undo

    def until(self, what, timeout=5.0):
        end = time.monotonic() + timeout
        while not what() and time.monotonic() < end:
            time.sleep(0.001)
        self.assertTrue(what())

    def test_one_failed_capture_is_tried_again(self):
        # T-129: blik's benches of 2026-11-14 lost whole batches to one grim timeout
        p, calls, undo = self.failing({3})
        try:
            self.until(lambda: len(p.snapshot()) >= 4)
            self.assertIsNone(p.error)
            self.assertGreaterEqual(calls[3] - calls[2], 0.1)  # RETRY_S later, not at once
            self.assertEqual([f[2] for f in p.failures], ["grim gave no frame (call 3)"])
            hole = p.snapshot()[2]
            self.assertGreaterEqual(hole[1], 0.1)  # the sample behind the hole says how long nothing looked
            self.assertTrue(calls[2] < hole[0] < calls[3])
            self.assertLess(p.snapshot()[3][1], 0.1)
            self.assertEqual(len(p.failed(calls[2], calls[3])), 1)
            self.assertEqual((p.failed(t1=calls[1]), p.failed(t0=calls[4])), ([], []))
        finally:
            undo()

    def test_a_second_failure_costs_its_window_only(self):
        p, calls, undo = self.failing({3, 4})
        try:
            self.until(lambda: p.error)
            self.assertIn("call 4", str(p.error))
            n = len(calls)
            self.assertTrue(p.is_alive())
            self.assertTrue(p.hold())  # it answers: no capture is in flight
            self.assertEqual(len(calls), n)
            self.assertIn("call 4", str(p.error))  # still this window's, for the driver to read after its run
            p.resume()
            self.assertIsNone(p.error)
            self.until(lambda: len(p.snapshot()) >= 4)
            self.assertEqual(len(p.failures), 2)
            self.assertLess(p.snapshot()[2][1], 0.1)  # the new window starts without the old one's hole
        finally:
            undo()

    def test_an_output_switched_off_ends_it(self):
        states = iter([None])
        p, calls, undo = self.failing({2, 3}, off=lambda: next(states, "DP-1"))
        try:
            p.join(5)
            self.assertFalse(p.is_alive())
            p.resume()
            self.assertIn("DP-1 is powered off", str(p.error))
        finally:
            undo()


class Reserve(unittest.TestCase):
    """T-130 (D-120): the rig's reserve read from the box's sway, and the refusal of one that leaves no window."""

    def fake_sway(self, d, outs, wss):
        (d / "bin").mkdir()
        body = ("#!/bin/sh\ncase \"$2\" in\n"
                f"  get_outputs) echo '{json.dumps(outs)}' ;;\n"
                f"  get_workspaces) echo '{json.dumps(wss)}' ;;\n"
                "  *) echo \"fake swaymsg: $*\" >&2; exit 2 ;;\nesac\n")
        fd = os.open(d / "bin" / "swaymsg", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o755)
        with os.fdopen(fd, "w") as fh:
            fh.write(body)
        return {"PATH": f"{d / 'bin'}{os.pathsep}{os.environ['PATH']}", "SWAYSOCK": str(d / "s")}

    def test_an_unlaid_workspace_reserves_nothing(self):
        # a box's dark bare session, read 2026-12-10: DP-1 powered off from the start, its workspace never laid out
        d = tmpdir()
        try:
            out = {"name": "DP-1", "active": True, "power": False, "rect": {"x": 0, "y": 0, "width": 2560, "height": 1600}}
            ws = {"name": "1", "output": "DP-1", "visible": True, "rect": {"x": 0, "y": 0, "width": 0, "height": 0}}
            with mock.patch.dict(os.environ, self.fake_sway(d, [out], [ws])):
                self.assertEqual(rig.owner_reserved(), (0, 0))  # 0.2.61: (0, 1600)
        finally:
            shutil.rmtree(d)

    def test_a_bar_still_reserves_its_height(self):
        # the workstation's DP-1 (2026-10-08): a 24 px bar at the bottom
        d = tmpdir()
        try:
            out = {"name": "DP-1", "active": True, "power": True, "rect": {"x": 0, "y": 0, "width": 3440, "height": 1440}}
            ws = {"name": "1", "output": "DP-1", "visible": True, "rect": {"x": 0, "y": 0, "width": 3440, "height": 1416}}
            with mock.patch.dict(os.environ, self.fake_sway(d, [out], [ws])):
                self.assertEqual(rig.owner_reserved(), (0, 24))
        finally:
            shutil.rmtree(d)

    def test_mode_size(self):
        for mode, size in (("2560x1600@57.731Hz", (2560, 1600)), ("3440x1440@175Hz", (3440, 1440)),
                           ("1920x1080", (1920, 1080)), ("1920x1080@60", (1920, 1080))):
            self.assertEqual(rig.mode_size(mode), size, mode)
        for bad in ("", "2560", "2560x", "x1600", "2560x1600@", "2560x1600@fastHz", "0x1600", "2560 x 1600"):
            with self.assertRaises(ValueError, msg=bad):
                rig.mode_size(bad)

    def test_a_reserve_leaving_no_window_is_refused(self):
        mode = "2560x1600@57.731Hz"
        for top, bottom in ((0, 1600), (0, 1541), (1600, 0), (800, 800), (-1, 0), (0, -24)):
            with self.assertRaisesRegex(ValueError, "T-130", msg=(top, bottom)):
                rig.check_reserve(mode, top, bottom)
        for top, bottom in ((0, 0), (0, 24), (0, 1540)):
            rig.check_reserve(mode, top, bottom)  # no error


@unittest.skipIf(os.environ.get("BENCH_KIT_NO_GUI") or not all(shutil.which(t) for t in ("sway", "wev", "xkbcli")),
                 "needs sway, wev and xkbcli")
class Headless(unittest.TestCase):
    def test_up_refuses_a_reserve_leaving_no_window(self):
        # T-130: refused before sway starts; nothing of the rig is left
        d = tmpdir()
        r = rig.Rig("kittest-rsv", d / "scratch")
        try:
            with self.assertRaisesRegex(ValueError, "leaves 0 px"):
                r.up(gui=True, dbus=False, mode="2560x1600@57.731Hz", reserve=(0, 1600))
            self.assertIsNone(r.state())
            self.assertFalse(r.sway_pids())
            self.assertFalse(r.our_pids())
        finally:
            r.down(quiet=True, check=False)
            shutil.rmtree(d, ignore_errors=True)

    def test_up_keys_down(self):
        from bench_kit.probes import window
        from bench_kit.vkbd import VirtualKeyboard
        d = tmpdir()
        r = rig.Rig("kittest-gui", d / "scratch")
        try:
            st = r.up(gui=True)
            self.assertTrue(st["gui"]["x11"].startswith(":"), st["gui"])
            denv = r.driver_env()
            kb = VirtualKeyboard(denv)
            out = open(d / "wev.out", "w")
            p = r.spawn_contender(["stdbuf", "-oL", "wev"], r.env_for("wev", fresh=True), no_net=False, stdout=out, stderr=subprocess.STDOUT)
            n = window.wait_window(p.pid, 10, denv)
            self.assertIsNotNone(n)
            self.assertTrue(window.focus(n["pid"], denv))
            time.sleep(0.3)
            for k in ("Right", "t", "shift+n"):
                kb.tap(k)
                time.sleep(0.1)
            time.sleep(0.4)
            kb.close()
            r.stop_contender(p)
            out.close()
            lines = (d / "wev.out").read_text().splitlines()
            pressed = [lines[i + 1].split("sym:")[1].split()[0] for i, l in enumerate(lines[:-1]) if "(pressed)" in l and "sym:" in lines[i + 1]]
            self.assertEqual([s for s in pressed if s != "Shift_L"], ["Right", "t", "N"])
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)

    def test_no_titlebar_takes_it_off_and_gives_the_owners_border_back(self):
        # T-021, D-140: a sway whose config sets no default_border, as the owner's; sway tells the value only by the
        # border of a window made under it, so each reading maps one
        from bench_kit.probes import window
        d = tmpdir()
        r = rig.Rig("kittest-ttl", d / "scratch")
        (d / "conf").mkdir()
        conf = (rig.CONF / "sway-bench.conf").read_text()
        self.assertIn("\ndefault_border none\n", conf)
        (d / "conf" / "sway-bench.conf").write_text(conf.replace("\ndefault_border none\n", "\n"))
        try:
            with mock.patch.object(rig, "CONF", d / "conf"):
                r.up(gui=True, dbus=False)
            denv, said = r.driver_env(), []

            def border():
                p = r.spawn_contender(["wev"], r.env_for("wev", fresh=True), no_net=False)
                try:
                    self.assertIsNotNone(window.wait_window(p.pid, 10, denv), "wev mapped no window")
                    # until sway has laid it out (16 ms here) a window reads `none` and width 0 whatever it will have
                    n = rig.wait_for(lambda: next((w for w in [window.find(p.pid, denv)] if w and w["current_border_width"]), None), 5)
                    self.assertTrue(n, "sway never laid the window out")
                    return n["border"], n["current_border_width"]
                finally:
                    r.stop_contender(p)
            before = border()
            self.assertEqual(before[0], "normal")
            with window.no_titlebar(denv, log=said.append) as back:
                self.assertEqual((back, border()[0]), ("normal", "none"))
            self.assertEqual(border(), before)
            with self.assertRaises(KeyboardInterrupt), window.no_titlebar(denv, back="pixel 3", log=said.append):
                raise KeyboardInterrupt  # a batch stopped halfway
            self.assertEqual(border(), ("pixel", 3))
            self.assertIn("swaymsg default_border pixel 3", said[2])  # what to run after a kill, told before anything
            with self.assertRaisesRegex(RuntimeError, "default_border nonsense failed"):
                with window.no_titlebar(denv, back="nonsense", log=said.append):
                    pass
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)

    def test_photon_probe_reads_the_test_clients_frames(self):
        # T-114, D-095: the probe's own check, 1 key per X; the bar's timing is the fleet's run, not this test's
        import importlib.util  # by path: tools/ on sys.path would shadow the stdlib's queue with tools/queue.py
        spec = importlib.util.spec_from_file_location(
            "photon_check", Path(__file__).resolve().parent.parent / "tools" / "photon_check.py")
        photon_check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(photon_check)
        d = tmpdir()
        try:
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = photon_check.main([str(d / "out"), "--n", "1"])
            text = buf.getvalue()
            self.assertIn(rc, (0, 1), text)
            meta = json.loads((d / "out" / "meta.json").read_text())
            self.assertEqual((meta["clock_client"], meta["clock_probe"]), (1, 1), text)
            self.assertIs(meta["checks"][2][0], True, text)  # complete, in order, monotonic
            self.assertIsNone(meta["checks"][1][0], text)  # X = 0 against 1 is not judged at n = 1
            self.assertGreaterEqual(meta["probe_frames"], 5, text)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_pointer_moves_and_clicks(self):
        # blik 2026-10-12: `wlrctl pointer` lost every click in the rig (a device per call); one pointer for the
        # whole run reaches the client (D-028)
        from bench_kit.probes import window
        from bench_kit.vkbd import VirtualPointer
        d = tmpdir()
        r = rig.Rig("kittest-ptr", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            denv = r.driver_env()
            ptr = VirtualPointer(denv)
            w, h = ptr.size
            out = open(d / "wev.out", "w")
            p = r.spawn_contender(["stdbuf", "-oL", "wev"], r.env_for("wev", fresh=True), no_net=False, stdout=out, stderr=subprocess.STDOUT)
            n = window.wait_window(p.pid, 10, denv)
            self.assertIsNotNone(n)
            self.assertTrue(window.focus(n["pid"], denv))
            time.sleep(0.3)
            for x in (w // 2 - 100, w // 2):
                ptr.move_to(x, h // 2)
                time.sleep(0.1)
            ptr.click()
            time.sleep(0.4)
            with self.assertRaises(ValueError):
                ptr.move_to(w + 1, 0)
            ptr.close()
            r.stop_contender(p)
            out.close()
            lines = [l for l in (d / "wev.out").read_text().splitlines() if "wl_pointer" in l]
            text = "\n".join(lines)
            xs = [float(l.split("x, y: ")[1].split(",")[0]) for l in lines if "] motion:" in l]  # surface-local
            self.assertGreaterEqual(len(xs), 2, text)
            self.assertAlmostEqual(xs[-1] - xs[-2], 100, delta=1, msg=text)
            self.assertTrue(any("272" in l and "pressed" in l for l in lines), text)
            self.assertTrue(any("272" in l and "released" in l for l in lines), text)
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)

    def test_pointer_nudges_by_part_of_a_pixel(self):
        # blik's handoff 2026-12-22 (its T-448, T-487; D-138): `move_to` lands on whole pixels and sway drops a motion
        # to the pixel the pointer is on, so nothing could send a motion that crosses no pixel. A refused nudge sends
        # nothing. Each wait is on wev's own line for the event.
        from bench_kit.probes import window
        from bench_kit.vkbd import VirtualPointer
        d = tmpdir()
        r = rig.Rig("kittest-nudge", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            denv = r.driver_env()
            ptr = VirtualPointer(denv)
            w, h = ptr.size
            with self.assertRaises(ValueError):
                ptr.nudge(0.25, 0)  # no move_to yet
            out = open(d / "wev.out", "w")
            p = r.spawn_contender(["stdbuf", "-oL", "wev"], r.env_for("wev", fresh=True), no_net=False, stdout=out, stderr=subprocess.STDOUT)
            n = window.wait_window(p.pid, 10, denv)
            self.assertIsNotNone(n)
            self.assertTrue(window.focus(n["pid"], denv))

            def told(what):
                return [l for l in (d / "wev.out").read_text().splitlines() if f"wl_pointer] {what}:" in l]

            def spots():  # surface-local, in 1/256 px (wl_fixed; wev prints six decimals)
                return [tuple(round(float(v) * 256) for v in l.split("x, y: ")[1].split(",")[:2]) for l in told("motion")]

            def after(k):
                self.assertTrue(rig.wait_for(lambda: len(spots()) >= k, 5), told("motion"))
                return spots()[k - 1]

            # sway lists the window before wev has its pointer's enter (test_pointer_drags_and_always_releases)
            self.assertTrue(rig.wait_for(lambda: told("enter"), 5))
            x, y = w // 2 - 50, h // 2
            ptr.move_to(x, y)
            x0, y0 = after(1)
            ptr.nudge(0.25, 0)
            self.assertEqual(after(2), (x0 + 64, y0))
            ptr.nudge(0, -0.5)  # from where the last nudge left it
            self.assertEqual(after(3), (x0 + 64, y0 - 128))
            ptr.move_to(x, y)
            self.assertEqual(after(4), (x0, y0))
            for bad in ((0, 0), (0.001, -0.001), (w, 0), (0, -h)):
                with self.assertRaises(ValueError):
                    ptr.nudge(*bad)
            ptr.nudge(1 / 256, 0)  # the smallest step, and the next motion told after the refused ones
            self.assertEqual(after(5), (x0 + 1, y0))
            ptr.close()
            r.stop_contender(p)
            out.close()
            self.assertEqual(len(spots()), 5, told("motion"))
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)

    def test_pointer_drags_and_always_releases(self):
        # unda's handoff 2026-11-28 (music_player T-258, D-112): `click` sent press and release with no motion
        # between, so egui never saw a drag. A drag is a press, one motion_absolute and frame per step with the
        # button down, then the release; a caller raising inside `held` still sends the release; a drag with an
        # end outside the layout sends nothing. Each wait is on wev's own line for the event, never a fixed sleep.
        from bench_kit.probes import window
        from bench_kit.vkbd import VirtualPointer
        d = tmpdir()
        r = rig.Rig("kittest-drag", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            denv = r.driver_env()
            ptr = VirtualPointer(denv)
            w, h = ptr.size
            out = open(d / "wev.out", "w")
            p = r.spawn_contender(["stdbuf", "-oL", "wev"], r.env_for("wev", fresh=True), no_net=False, stdout=out, stderr=subprocess.STDOUT)
            n = window.wait_window(p.pid, 10, denv)
            self.assertIsNotNone(n)
            self.assertTrue(window.focus(n["pid"], denv))

            def events():
                return [l for l in (d / "wev.out").read_text().splitlines()
                        if "wl_pointer" in l and ("] motion:" in l or "] button:" in l)]

            def released(k):
                return lambda: sum("released" in l for l in events()) >= k

            # sway lists the window before wev has its pointer's enter; a move in that gap is told as the enter's position
            # and never as a motion (2026-12-17: one more millisecond in spawn_contender hit it 6 times of 6)
            self.assertTrue(rig.wait_for(lambda: any("wl_pointer] enter:" in l for l in (d / "wev.out").read_text().splitlines()), 5))
            x0, y = w // 2 - 50, h // 2
            ptr.move_to(x0 - 10, y)
            self.assertTrue(rig.wait_for(lambda: any("] motion:" in l for l in events()), 5), events())
            ptr.drag(x0, y, x0 + 100, y, steps=10, gap=0.01)
            self.assertTrue(rig.wait_for(released(1), 5), "\n".join(events()))
            with self.assertRaises(RuntimeError):
                with ptr.held("left"):
                    ptr.move_to(x0 + 50, y)
                    raise RuntimeError("the caller's error")
            self.assertTrue(rig.wait_for(released(2), 5), "\n".join(events()))
            with self.assertRaises(ValueError):
                with ptr.held("left"):
                    with ptr.held("left"):
                        pass
            self.assertTrue(rig.wait_for(released(3), 5), "\n".join(events()))
            for bad in ((0, 0, w + 1, 0), (-1, 0, 10, 10)):
                with self.assertRaises(ValueError):
                    ptr.drag(*bad)
            ptr.move_to(x0, y)  # a last motion after the refused drags, so their absence shows in order
            self.assertTrue(rig.wait_for(lambda: len(events()) and "] motion:" in events()[-1]
                                         and sum("released" in l for l in events()) == 3, 5), events())
            ptr.close()
            r.stop_contender(p)
            out.close()
            ev = events()
            text = "\n".join(ev)
            kinds = ["press" if "pressed" in l else "release" if "released" in l else "motion" for l in ev]
            self.assertEqual(kinds.count("press"), 3, text)
            self.assertEqual(kinds.count("release"), 3, text)
            a, b = kinds.index("press"), kinds.index("release")
            xs = [float(l.split("x, y: ")[1].split(",")[0]) for l in ev[a + 1:b]]  # surface-local
            self.assertEqual(kinds[a + 1:b], ["motion"] * 10, text)
            self.assertEqual(xs, sorted(xs), text)
            self.assertAlmostEqual(xs[-1] - xs[0], 90, delta=1, msg=text)
            self.assertIn("motion", kinds[b + 1:kinds.index("release", b + 1)], text)  # held across a move_to
            self.assertEqual(kinds[-1], "motion", text)  # the refused drags sent no press
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)

    def test_pointer_scrolls_with_ctrl_held(self):
        # blik 2026-10-16 (its strip view, T-085): scroll notches and Ctrl+scroll through the rig's own devices (D-074)
        from bench_kit.probes import window
        from bench_kit.vkbd import VirtualKeyboard, VirtualPointer
        d = tmpdir()
        r = rig.Rig("kittest-scroll", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            denv = r.driver_env()
            kb, ptr = VirtualKeyboard(denv), VirtualPointer(denv)
            w, h = ptr.size
            out = open(d / "wev.out", "w")
            p = r.spawn_contender(["stdbuf", "-oL", "wev"], r.env_for("wev", fresh=True), no_net=False, stdout=out, stderr=subprocess.STDOUT)
            n = window.wait_window(p.pid, 10, denv)
            self.assertIsNotNone(n)
            self.assertTrue(window.focus(n["pid"], denv))
            time.sleep(0.3)
            ptr.move_to(w // 2, h // 2)
            time.sleep(0.1)
            ptr.scroll(2)
            time.sleep(0.2)
            with kb.held("ctrl"):
                time.sleep(0.1)
                ptr.scroll(-1)
                time.sleep(0.1)
            time.sleep(0.4)
            with self.assertRaises(ValueError):
                ptr.scroll(0)
            ptr.close()
            kb.close()
            r.stop_contender(p)
            out.close()
            text = (d / "wev.out").read_text()
            # wl_pointer v8 clients get value120 (120 per notch), older ones axis_discrete (1 per notch)
            steps = [int(l.rsplit(":", 1)[1]) // (120 if "value120" in l else 1) for l in text.splitlines()
                     if ("discrete:" in l or "value120:" in l) and "axis: 0" in l]
            self.assertEqual(steps, [1, 1, -1], text)
            seq = [("ctrl" if "depressed: 00000004" in l else "none" if "depressed: 00000000" in l else "notch")
                   for l in text.splitlines() if "depressed:" in l or "discrete:" in l or "value120:" in l]
            i = seq.index("ctrl")
            self.assertEqual(seq[i:i + 3], ["ctrl", "notch", "none"], text)  # Control held across the Ctrl notch only
            self.assertNotIn("ctrl", seq[:seq.index("notch")])
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)

    def test_region_probe_holds_on_the_headless_output(self):
        try:
            from bench_kit.probes import region
        except ImportError as e:
            self.skipTest(f"numpy missing: {e}")
        d = tmpdir()
        r = rig.Rig("kittest-hold", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            p = region.RegionProbe((100, 100, 96, 96), r.driver_env())
            p.start()
            deadline = time.monotonic() + 5
            while len(p.snapshot()) < 3 and time.monotonic() < deadline and p.error is None:
                time.sleep(0.01)
            self.assertIsNone(p.error)
            self.assertGreaterEqual(len(p.snapshot()), 3)
            self.assertTrue(p.hold())
            n = len(p.snapshot())
            time.sleep(0.3)
            self.assertEqual(len(p.snapshot()), n)
            p.resume()
            time.sleep(0.3)
            self.assertGreater(len(p.snapshot()), n)
            p.stop.set()
            p.join(1)
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(left, 0)


class Browserbench(unittest.TestCase):
    """T-080 (D-067): the browser tool's pure parts, tested without a browser (its drivers need playwright /
    websockets, fetched only under `uv run --script`)."""

    def test_before_run_hook_per_page_and_its_failure(self):
        # D-073 (2026-10-16): a command before every run of one page, untimed; one that fails makes
        # that run's rows invalid, never the batch
        from bench_kit import browserbench as b
        d = tmpdir()

        class Fake:
            version, navs = "fake 1", []

            def run(self, url, collect, timeout):
                Fake.navs.append(url)
                return {"supported": ["navigation"], "ttfb": 1.0, "dcl": 2.0, "load": 3.0, "marks": {}}, 4.0

            def close(self):
                pass

        old = b.DRIVERS
        b.DRIVERS = {"chromium": Fake}
        try:
            hook = f"echo restart; echo x >> {d / 'n'}; test $(wc -l < {d / 'n'}) -ne 2"  # the second call fails
            b.main(["--page", "warm=http://w/", "--page", "cold=http://c/", "--before-run", f"cold={hook}",
                    "--engines", "chromium", "--runs", "3", "--out", str(d / "r.csv"), "--no-monitor", "--repo", str(REPO)])
            self.assertEqual(len((d / "n").read_text().splitlines()), 3)  # once per run of the cold page only
            self.assertEqual(Fake.navs.count("http://w/"), 3)
            self.assertEqual(Fake.navs.count("http://c/"), 2)  # run 2's hook failed: no navigation
            h, got = results.load(d / "r.csv")
            self.assertEqual(h["before_run"], "cold")
            ttfb = {(r["condition"], r["run"]): (r["valid"], r["note"]) for r in got if r["metric"] == "ttfb_ms"}
            self.assertEqual(ttfb[("cold", "2")], ("no", "--before-run exited 1"))
            self.assertEqual(ttfb[("cold", "3")], ("yes", ""))
            self.assertEqual(ttfb[("warm", "2")], ("yes", ""))
            self.assertIn("restart", (d / "r.csv.before-run.log").read_text())
            for bad in (["nopage=true"], ["cold=true", "cold=false"], ["cold= "]):
                with self.assertRaises(SystemExit):
                    b._hooks(bad, ["warm", "cold"])
        finally:
            b.DRIVERS = old
            shutil.rmtree(d)

    def test_rows_from_a_collected_page(self):
        from bench_kit import browserbench as b
        chrome = {"supported": ["navigation", "paint", "longtask", "largest-contentful-paint"], "early": True,
                  "ttfb": 100.4, "dcl": 120.2, "load": 150.9, "fcp": 130.0, "lcp": 131.0, "longtask_max": 42.0,
                  "marks": {"ready": 125.5, "late": None}}
        got = {m: (unit, val, valid, note) for m, unit, val, valid, note in b.rows("chromium", chrome, ["ready", "late"], 88.8)}
        self.assertEqual(got["ttfb_ms"], ("ms", 100.4, True, ""))
        self.assertEqual(got["response_end_ms"][1:3], ("", False))  # an engine that gave none: invalid, never 0
        self.assertIn("frame time", got["fcp_ms"][3])
        self.assertEqual(got["longtask_max_ms"][1:3], (42.0, True))
        self.assertEqual(got["mark:ready"][1:3], (125.5, True))
        self.assertEqual(got["mark:late"][1:3], ("", False))  # a mark that never came
        self.assertEqual(got["nav_wall_ms"][1], 88.8)
        # Firefox: no Long Tasks API, and a missing clock is an invalid row, never 0 (S14)
        ff = {"supported": ["navigation", "paint"], "early": True, "ttfb": 101.0, "response_end": 102.0, "dcl": None, "load": 160.0,
              "fcp": 128.0, "lcp": None, "longtask_max": None, "marks": {}}
        gff = {m: (val, valid, note) for m, _u, val, valid, note in b.rows("firefox", ff, [], 7.0)}
        self.assertEqual(gff["longtask_max_ms"], ("", False, "not available: firefox has no Long Tasks API"))
        self.assertEqual(gff["dcl_ms"][:2], ("", False))
        # T-128: Firefox gave 1 to 9 ms for pages whose last byte came at 1,500; Chromium's is right
        self.assertEqual(gff["response_end_ms"][:2], ("", False))
        self.assertIn("first part", gff["response_end_ms"][2])
        self.assertEqual(gff["ttfb_ms"][:2], (101.0, True))
        cend = [r for r in b.rows("chromium", {**chrome, "response_end": 1504.0}, [], 1.0) if r[0] == "response_end_ms"]
        self.assertEqual(cend, [("response_end_ms", "ms", 1504.0, True, "")])
        self.assertEqual(gff["lcp_ms"][:2], ("", False))

    def test_redacted_page_stays_out_of_manifest_and_notes(self):
        # D-081 (2026-10-18): a page whose address holds a private id;
        # the manifest and a failed run's note must not carry it, the rows still say "picture"
        from bench_kit import browserbench as b
        d = tmpdir()

        class Fake:
            version, calls = "fake 1", 0

            def run(self, url, collect, timeout):
                Fake.calls += 1
                if "/media/" in url and Fake.calls == 2:
                    raise TimeoutError(f'Page.goto: Timeout navigating to "{url}" (path /media/912345)')
                return {"supported": ["navigation"], "ttfb": 1.0, "response_end": 5.0, "dcl": 6.0, "load": 7.0,
                        "marks": {}}, 8.0

            def close(self):
                pass

        old = b.DRIVERS
        b.DRIVERS = {"chromium": Fake}
        try:
            b.main(["--page", "tags=http://h:1/tags", "--page", "picture=http://h:1/media/912345",
                    "--redact-page", "picture", "--engines", "chromium", "--runs", "2", "--out", str(d / "r.csv"),
                    "--no-monitor", "--repo", str(REPO)])
            text = "".join(p.read_text() for p in d.iterdir() if p.is_file())
            self.assertNotIn("912345", text)
            m = json.loads((d / "r.manifest.json").read_text())
            self.assertEqual(m["pages"], {"tags": "http://h:1/tags", "picture": "<redacted>"})
            _h, got = results.load(d / "r.csv")
            failed = [r for r in got if r["condition"] == "picture" and r["valid"] == "no"]
            self.assertIn("TimeoutError: its text is left out, it can hold a page's address", {r["note"] for r in failed})
            ends = {r["condition"] for r in got if r["metric"] == "response_end_ms" and r["valid"] == "yes"}
            self.assertEqual(ends, {"tags", "picture"})
            with self.assertRaises(SystemExit):
                b.main(["--page", "tags=http://h:1/tags", "--redact-page", "nosuch", "--engines", "chromium",
                        "--out", str(d / "x.csv"), "--no-monitor", "--repo", str(REPO)])
        finally:
            b.DRIVERS = old
            shutil.rmtree(d)

    def test_marks_asked_per_page(self):
        # 2026-10-16: a grid mark asked on every page made each non-grid page wait the whole timeout
        from bench_kit import browserbench
        m = browserbench._marks(["ready", "grid@videos,images"], ["videos", "images", "tags"])
        self.assertEqual(m, {"videos": ["ready", "grid"], "images": ["ready", "grid"], "tags": ["ready"]})
        for bad in ("grid@nosuch", "@videos", "grid@"):
            with self.assertRaises(SystemExit):
                browserbench._marks([bad], ["videos"])

    def test_collect_js_names_the_marks(self):
        from bench_kit import browserbench as b
        js = b.collect_js(["app-islands-ready", "app-grid-filled"], 5000)
        self.assertIn("app-islands-ready", js)
        self.assertIn("app-grid-filled", js)
        self.assertIn("5000", js)
        self.assertRaises(SystemExit, b._pages, ["noequalsign"])
        self.assertEqual(b._pages(["home=http://127.0.0.1:9/x"]), [("home", "http://127.0.0.1:9/x")])


class Disturb(unittest.TestCase):
    """D-026: foreign busy cores per L3 domain while a run is measured; recorded and shown, never deciding."""

    STAT = ("cpu  9 0 9 9 0 0 0 0 0 0\ncpu0 100 5 20 900 7 3 2 1 0 0\ncpu1 10 0 5 980 1 0 0 0 0 0\n"
            "intr 1 2 3\nctxt 4\n")

    def test_foreign_share_math(self):
        from bench_kit.probes import disturb
        hz = disturb.HZ
        self.assertEqual(disturb.cpu_busy(self.STAT), {0: 100 + 5 + 20 + 3 + 2 + 1, 1: 15})  # idle, iowait out
        self.assertEqual(disturb.foreign([0, 0], [3 * hz, hz], [0, 0], [hz, 2 * hz], 2.0), [1.0, 0.0])  # ours out, floor 0
        self.assertEqual(disturb.split(90, {0: 2, 1: 1}, 5, {5: 1}), {0: 60.0, 1: 30.0})  # by where the threads ran
        self.assertEqual(disturb.split(40, {0: 0}, 5, {5: 1}), {1: 40})                    # no thread moved: its last cpu
        R = disturb.Reading
        # own domain 0, other 1; one second of 4 foreign cores inside ten quiet ones (S2: a burst a mean hides)
        ticks = [R(float(i), (sum(4 * hz for j in range(i) if j == 5), 0), (0, 0)) for i in range(11)]
        v = disturb.summarize(ticks[0], ticks[-1], ticks, [0], [1])
        self.assertEqual(v, {"foreign_own_l3_mean": 0.4, "foreign_own_l3_peak": 4.0,
                             "foreign_other_l3_mean": 0.0, "foreign_other_l3_peak": 0.0})
        short = disturb.summarize(R(0.0, (0, 0), (0, 0)), R(0.5, (hz, 0), (0, 0)), [], [0], [])
        self.assertEqual(short, {"foreign_own_l3_mean": 2.0, "foreign_own_l3_peak": 2.0})  # no whole tick: peak = mean
        # T-060: one foreign core on the sibling is in both figures; one on another core only in the domain's
        on = disturb.summarize(R(0.0, (0,), (0,), (0, 0)), R(2.0, (3 * hz,), (hz,), (2 * hz, 0)), [], [0], [])
        self.assertEqual((on["foreign_own_l3_mean"], on["foreign_sibling_mean"]), (1.0, 1.0))
        off = disturb.summarize(R(0.0, (0,), (0,), (0, 0)), R(2.0, (3 * hz,), (hz,), (hz, hz)), [], [0], [])
        self.assertEqual((off["foreign_own_l3_mean"], off["foreign_sibling_mean"]), (1.0, 0.0))  # ours ran on the sibling
        self.assertIn("on the siblings 1.00 mean", disturb.text(on))
        self.assertEqual(disturb.siblings(range(os.cpu_count())), set())  # whole cores have no sibling outside the set
        # T-070: a 1 ms window (the old notebook's mkdir step read 6.24 cores on 4 cpus) gives no number at all
        self.assertEqual(disturb.summarize(R(0.0, (0, 0), (0, 0)), R(0.001, (2, 0), (0, 0)), [], [0], []), {})
        old = disturb.ccds
        disturb.ccds = lambda: {}
        try:
            self.assertEqual(disturb.domains(), [set(disturb.cpu_busy())])  # one domain of every cpu
            m = disturb.Monitor(cpus={0})
            self.assertEqual((m.own_doms, m.other_doms), ([0], []))
            self.assertIn("other l3 none", m.describe())
        finally:
            disturb.ccds = old

    def test_reaped_time_is_counted_once(self):
        # 2026-10-11 (journal 0018): 0.2.7 counted a reaped child twice, once while it ran and again in
        # its reaper's cutime, so a foreign core beside a gp_bench run read 0.47 and our own child read as foreign
        from bench_kit.probes import disturb
        dom_of = {0: 0, 8: 1}

        def ours(state, kept):
            out = dict(kept)
            for *_rest, attr in state.values():
                for d, x in attr.items():
                    out[d] = out.get(d, 0) + x
            return [round(out.get(d, 0), 6) for d in (0, 1)]

        def run(*readings):
            state, kept, seen = {}, {}, []
            for now in readings:
                state, k = disturb.account(state, now, dom_of)
                for d, x in k.items():
                    kept[d] = kept.get(d, 0) + x
                seen.append(ours(state, kept))
            return [[b - a for a, b in zip(x, y)] for x, y in zip(seen, seen[1:])]

        # python (10, on cpu 8) runs a child (11, pinned to cpu 0): seen at 50 and 150, reaped at 170
        P = lambda kids, moved=0: (100, kids, 1, 8, {1: moved})  # noqa: E731
        d = run({10: P(0), 11: (50, 0, 10, 0, {0: 50})}, {10: P(0), 11: (150, 0, 10, 0, {0: 100})}, {10: P(170)})
        self.assertEqual(d, [[100, 0], [20, 0]])  # the tail only, on the child's domain (0.2.7: +170 on domain 1)
        # a grandchild through a vanished parent: python -> timeout (11) -> sh (12); both reaped, 30 ticks of tail
        d = run({10: P(0), 11: (1, 0, 10, 0, {0: 1}), 12: (300, 0, 11, 0, {0: 300})}, {10: P(331)})
        self.assertEqual(d, [[30, 0]])
        # a child that left our tree and was reaped elsewhere keeps what it used while ours; nothing goes negative
        d = run({10: P(0), 11: (50, 0, 10, 0, {0: 50})}, {10: P(0)})
        self.assertEqual(d, [[0, 0]])
        # a child born and reaped between two readings, never seen: its reaper's domain
        d = run({10: P(0)}, {10: P(40)})
        self.assertEqual(d, [[0, 40]])
        # blik 2026-10-11: a child seen before it used a tick (a 27 ms launch that fails), then reaped; 0.2.8 divided
        # by its zero ticks. Its tail goes to its own domain; with no tail nothing moves
        d = run({10: P(0), 11: (0, 0, 10, 0, {})}, {10: P(2)})
        self.assertEqual(d, [[2, 0]])
        d = run({10: P(0), 11: (0, 0, 10, 0, {})}, {10: P(0)})
        self.assertEqual(d, [[0, 0]])

    def test_ours_is_not_foreign_and_a_hog_outside_is(self):
        # Our busy child (a grandchild under timeout; a cmd.run), reaped inside the window, is counted as ours once; a
        # foreign loop on the same domain is counted as foreign, beside our launch too. The reaper (this thread) runs on
        # that domain, where 0.2.7's second count landed: there the foreign core beside the launch read about 0.
        # T-146: every window is held against the truth of that same window, never against a quiet one beside it, so
        # what other sessions do does not matter. Ours: the kernel's own count for this process and its reaped
        # children. The hog: two monitors read at once, one of them told that the hog is ours; they differ by the hog.
        import resource
        from bench_kit.probes import cmd, disturb
        mine = os.sched_getaffinity(0)
        dom = next((d for d in disturb.domains() if len(d & mine) >= 4), None)
        if dom is None:
            self.skipTest("needs 4 CPUs of ours on one L3 domain")  # a small notebook: 2 cores (2026-10-17)
        cpu, cpu2, *rest = sorted(dom & mine, reverse=True)
        pin = lambda c: f"import os, time; os.sched_setaffinity(0, {{{c}}})\n"  # noqa: E731
        loop = [sys.executable, "-I", "-c", pin(cpu) + "while True: pass"]
        busy = [sys.executable, "-I", "-c", pin(cpu) + "t = time.time()\nwhile time.time() - t < 2.2: pass"]

        def ours():
            return sum(r.ru_utime + r.ru_stime for r in map(resource.getrusage, (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))

        def ticks(pid):
            return sum(int(x) for x in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]) / disturb.HZ

        got = {}

        def window(name, fn, hog=None, told=None):
            """Cores over one window: [counted as ours, the truth] and, with a hog, [counted as foreign, the truth]."""
            a, t0 = m.mark(), ours()
            h0, b = (ticks(hog), told.mark()) if hog else (0, None)
            fn()
            h1, b1 = (ticks(hog), told.mark()) if hog else (0, None)
            a1, t1 = m.mark(), ours()
            secs = a1.t - a.t
            got[name] = [round(x / secs, 3) for x in (sum(a1.own[d] - a.own[d] for d in m.own_doms) / disturb.HZ, t1 - t0)]
            if hog:
                got[name + " hog"] = [round(m.window(a, a1)["foreign_own_l3_mean"] - told.window(b, b1)["foreign_own_l3_mean"], 3),
                                      round((h1 - h0) / (b1.t - b.t), 3)]

        os.sched_setaffinity(0, set(rest))
        try:
            with disturb.Monitor(cpus={cpu}) as m:
                window("grandchild", lambda: subprocess.run(["timeout", "2.2"] + loop))
                window("launch", lambda: cmd.run(busy))
                # another session's hog: orphaned at once, not our descendant; stopped by the pid it printed
                line = " ".join(f"'{x}'" for x in [sys.executable, "-I", "-c", pin(cpu2) + "while True: pass"])
                pid = int(subprocess.run(["sh", "-c", f"{line} >/dev/null 2>&1 & echo $!"], capture_output=True,
                                         text=True).stdout)
                try:
                    self.assertNotIn(pid, disturb.tree([os.getpid()]))
                    with disturb.Monitor(roots=[os.getpid(), pid], cpus={cpu}) as told:
                        window("beside", lambda: time.sleep(2.2), pid, told)
                        window("beside a launch", lambda: cmd.run(busy), pid, told)
                finally:
                    os.kill(pid, 9)
                self.assertLess(m.cost_ms(), 10.0)  # S2's budget
        finally:
            os.sched_setaffinity(0, mine)
        for name, (read, truth) in got.items():
            self.assertLess(abs(read - truth), 0.15, (name, got))
        # the truths are not all 0: the loops did run (a core shared with others' work gives less than a whole one)
        self.assertTrue(all(got[n][1] > 0.2 for n in ("grandchild", "launch", "beside hog", "beside a launch hog")), got)

    def test_a_busy_run_is_marked_and_changes_no_verdict(self):
        # D-143: over 1.5 foreign cores on its own L3; at 1.5 not
        from bench_kit import loadcheck, parity, report
        from bench_kit.probes import disturb
        self.assertEqual((disturb.BUSY_BAR, loadcheck.BAR), (1.5, 1.5))
        d = tmpdir()
        self.addCleanup(shutil.rmtree, d)
        wall = {"a": [1.0] * 6, "b": [1.0] * 6, "slow": [2.0] * 6}
        quiet, loud = [0.1, 1.5, 0.0, 0.2, 0.1, 0.3], [0.1, 1.51, 9.0, 0.2, 0.1, 0.3]

        def write(name, side, own):
            Compare.write(d / name, [("x", "wall_s", "s", wall[side])] + ([("x", "foreign_own_l3_mean", "cores", own)] if own else []))
            return [str(d / name)]
        plain = [compare.report(write("a0.csv", "a", None), write(f"{s}0.csv", s, None)) for s in ("b", "slow")]
        marked = [compare.report(write("a1.csv", "a", quiet), write(f"{s}1.csv", s, loud)) for s in ("b", "slow")]
        self.assertEqual([(r["status"], r["flagged"]) for r in marked], [("PASS", 0), ("FAIL", 1)])
        self.assertEqual([(r["status"], r["flagged"], r["comparable"]) for r in marked],
                         [(r["status"], r["flagged"], r["comparable"]) for r in plain])

        def row(r):
            return next(x for x in r["text"].splitlines() if " wall_s " in x)
        self.assertTrue(row(marked[1]).endswith("  (busy: A 0 of 6, B 2 of 6)"), row(marked[1]))
        self.assertIn("busy runs: over 1.5 foreign cores", marked[1]["text"])
        self.assertNotIn("(busy", next(x for x in marked[1]["text"].splitlines() if "foreign_own_l3_mean" in x))
        self.assertNotIn("busy", plain[1]["text"])
        half = compare.report([str(d / "a0.csv")], [str(d / "b1.csv")])  # a side without the monitor
        self.assertIn("(busy: A none read, B 2 of 6)", row(half))
        none = compare.report([str(d / "a1.csv")], [str(d / "a1.csv")])
        self.assertNotIn("busy", none["text"])
        per = parity.verdict([([str(d / "a1.csv")], [str(d / "slow1.csv")])])
        self.assertEqual(per["wall_s"]["status"], "FAIL")
        self.assertIn("(busy: A 0 of 6, B 2 of 6)", per["wall_s"]["flagged"][0])
        out = []
        report.table([str(d / "b1.csv")], out=out.append)
        self.assertIn("- busy: x warm: 2 of 6 run(s)", out)
        out.clear()
        report.table([str(d / "a1.csv")], out=out.append)
        self.assertFalse([x for x in out if "busy" in x])
        vals = {"foreign_own_l3_mean": 1.6, "foreign_own_l3_peak": 2.0}
        self.assertTrue(disturb.text(vals).endswith("; BUSY, over 1.5 own"))
        self.assertNotIn("BUSY", disturb.text({**vals, "foreign_own_l3_mean": 1.5}))

    def test_cmdbench_chunks_queue_and_compare_record_it(self):
        from bench_kit import cmdbench, parity, queue
        from bench_kit.probes import disturb
        names = {m for m, _ in disturb.METRICS}
        d = tmpdir()
        try:
            (d / "corpus").mkdir()
            (d / "corpus" / "a").write_text("abc")
            # a launch long enough for /proc/stat's ticks (T-070: under 0.1 s there is no value)
            c = cmdbench.Contender("ok", lambda w, corpus: ["sleep", "0.15"], "1")
            h, rows = results.load(cmdbench.run([c], d / "corpus", "tiny", 2, d / "on.csv", REPO, log=lambda *_: None))
            got = {r["metric"] for r in rows} & names
            self.assertTrue({"foreign_own_l3_mean", "foreign_own_l3_peak"} <= got)
            self.assertEqual(len([r for r in rows if r["metric"] == "foreign_own_l3_mean"]), 2)  # per launch
            self.assertIn("own l3", h["monitor"])
            _h, rows = results.load(cmdbench.run([c], d / "corpus", "tiny", 1, d / "off.csv", REPO, log=lambda *_: None,
                                                 monitor=False))
            self.assertEqual({r["metric"] for r in rows} & names, set())
            short = cmdbench.Contender("short", lambda w, corpus: ["true"], "1")
            _h, rows = results.load(cmdbench.run([short], d / "corpus", "tiny", 1, d / "short.csv", REPO,
                                                 log=lambda *_: None, floor_n=0))
            self.assertEqual({r["metric"] for r in rows} & names, set())  # T-070: a 1 ms launch has no foreign value
            # compare and parity: shown, never flagged, even when they moved
            Compare.write(d / "a.csv", [("x", "foreign_own_l3_mean", "cores", [0.1] * 6), ("x", "wall_s", "s", [1.0] * 6)])
            Compare.write(d / "b.csv", [("x", "foreign_own_l3_mean", "cores", [9.0] * 6), ("x", "wall_s", "s", [1.0] * 6)])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")])
            self.assertEqual((r["status"], r["flagged"]), ("PASS", 0))
            self.assertTrue(next(x for x in r["text"].splitlines() if "foreign_own_l3_mean" in x).startswith("skip"))
            per = parity.verdict([([str(d / "a.csv")], [str(d / "b.csv")])])
            self.assertEqual(per["foreign_own_l3_mean"]["status"], "SKIP")
            # a chunk's state and verdict line, long enough for /proc/stat's ticks (T-070: under 0.1 s, no value)
            (d / "fake.py").write_text("import sys, time\ntime.sleep(0.15)\ntag = sys.argv[sys.argv.index('--tag') + 1]\n"
                                       f"open(f'{d}/2026-test-{{tag}}.csv', 'w').write('contender,version,condition,metric,unit,run,value,valid,note\\n')\n")
            (d / "m.toml").write_text(f'[t]\ncommand = ["{sys.executable}", "-I", "{d / "fake.py"}"]\nchecks = false\n'
                                      '[[t.chunk]]\nid = "A"\n')
            chunks.main(["--matrix", str(d / "m.toml"), "--results", str(d), "--run", "t"])
            st = json.loads((d / "t.state.json").read_text())["chunks"]["A"]
            self.assertIn("foreign_own_l3_mean", st["foreign"])
            self.assertIn("foreign cores own", (d / "t.verdict.md").read_text())
            # a queue step's summary and end line
            (d / "q.toml").write_text(f'[queue]\nname = "dq"\nlog = "{d / "log"}"\n[[step]]\nname = "s"\ndir = "."\nargv = ["sleep", "0.15"]\n')
            self.assertEqual(queue.main([str(d / "q.toml")]), 0)
            self.assertIn("foreign_own_l3_mean", json.loads((d / "log" / "summary.json").read_text())["steps"][0]["foreign"])
            self.assertIn("foreign cores own", (d / "log" / "series.log").read_text())
            # and the step's clock / temperature window (journal 0069): start and end readings, whatever this box offers
            th = json.loads((d / "log" / "summary.json").read_text())["steps"][0]["thermal"]
            self.assertEqual((sorted(k for k in ("start", "end", "samples") if k in th), th["samples"] >= 2),
                             (["end", "samples", "start"], True))
            self.assertIn("thermal: ", (d / "log" / "series.log").read_text())
            mem = json.loads((d / "log" / "summary.json").read_text())["steps"][0]["mem"]
            self.assertEqual(sorted(mem), ["end", "start"])
            self.assertIn("MemAvailable", mem["end"])
            self.assertIn("mem: ", (d / "log" / "series.log").read_text())
        finally:
            shutil.rmtree(d)


class HeavyHook(unittest.TestCase):
    """D-145: the Claude Code hook over stdin, as the harness calls it: it warns, never blocks, and is silent on any fault."""
    TOOL = REPO / "tools" / "heavy_hook.py"
    sleeper, stop = Marker.sleeper, staticmethod(Marker.stop)

    def setUp(self):
        for f in MARKS.glob("*.json"):
            f.unlink()

    def call(self, command, cwd=REPO, raw=None):
        r = subprocess.run([sys.executable, "-I", str(self.TOOL)], capture_output=True, text=True, timeout=20,
                           input=raw if raw is not None else json.dumps(
                               {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}}))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, r.stderr

    def test_a_live_run_of_another_project_warns_and_nothing_else_does(self):
        from bench_kit import marker
        self.assertEqual(self.call("cargo build --release"), ("", ""))  # no mark
        s = self.sleeper()
        marker.put("busy", "other", "a build", pid=s, name="b")
        self.assertEqual(self.call("cargo build --release"), ("", ""))  # a build disturbs no build
        marker.put("timed", "other", "a batch", pid=s, name="t")
        out = json.loads(self.call("cd x && cargo build --release | tail")[0])["hookSpecificOutput"]
        self.assertEqual(sorted(out), ["additionalContext", "hookEventName"])  # no permissionDecision: the usual flow goes on
        self.assertEqual(out["hookEventName"], "PreToolUse")
        for part in ("`cargo build --release` would", "timed other since", "a batch", "busy.py --wait-min 30 -- CMD", "nothing was blocked"):
            self.assertIn(part, out["additionalContext"])
        self.assertNotIn("a build", out["additionalContext"])
        self.assertEqual(self.call("ls -l"), ("", ""))
        self.assertEqual(self.call("python -I tools/busy.py -- cargo test"), ("", ""))
        d = tmpdir()  # the run's own project, told by its repository from a directory inside it
        self.addCleanup(shutil.rmtree, d)
        (d / "other" / ".git").mkdir(parents=True)
        (d / "other" / "src").mkdir()
        self.assertEqual(self.call("cargo test", cwd=d / "other" / "src"), ("", ""))
        self.assertIn("a batch", self.call("cargo test", cwd=d)[0])
        self.stop(s)
        self.assertEqual(self.call("cargo build --release"), ("", ""))  # stale: its holder is gone
        marker.put("plan", "other", "a night", pid=self.sleeper(), until=time.time() + 60)
        self.assertIn("plan other since", self.call("make test")[0])

    def test_a_fault_is_silent_to_the_session(self):
        for raw in ("", "not json", "[]", "{}", '{"tool_name": "Bash"}', '{"tool_name": "Bash", "tool_input": {"command": 3}}'):
            out, _err = self.call(None, raw=raw)
            self.assertEqual(out, "", raw)

    def test_which_commands_are_heavy(self):
        spec = importlib.util.spec_from_file_location("heavy_hook", self.TOOL)
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        for command, want in (
                ("RUST_LOG=1 nice -n 19 make test", "RUST_LOG=1 nice -n 19 make test"), ("cargo +nightly test; ls", "cargo +nightly test"),
                ("make docs-check; make install", "make install"), ("/usr/bin/make -j8 all | tail", "/usr/bin/make -j8 all"),
                ("timeout 60 pytest -q", "timeout 60 pytest -q"), ("python -I -m unittest discover", "python -I -m unittest discover"),
                ("echo $(cargo t)", "cargo t"), ("ls\nmakepkg -f", "makepkg -f"), ("npm run build", "npm run build"),
                ("python -I tools/rig.py unda up", "python -I tools/rig.py unda up"),
                ("python -I tools/busy.py -- cargo build && cargo test", "cargo test"),
                ("make", ""), ("make help", ""), ("cargo --version", ""), ("git commit -m 'make test'", ""), ("ls | grep make", ""),
                ("cat Makefile", ""), ("python -I tools/rig.py down", ""), ("python -I tools/busy.py -- make test", "")):
            self.assertEqual(hook.heavy(command), want, command)


class Licence(unittest.TestCase):
    """GPL-3.0-or-later (T-165): the licence text is there and every source file says so in its first two lines."""
    KINDS = (".py", ".rs", ".toml", ".conf", ".sh", ".mk")

    def missing(self, root):
        line = "SPDX-License-Identifier: GPL-3.0-or-later"
        files = [p for part in ("bench_kit", "tools", "tests", "scripts", "examples") for p in (root / part).rglob("*")
                 if p.suffix in self.KINDS and "target" not in p.parts and p.stat().st_size]
        return sorted(str(p.relative_to(root)) for p in [*files, root / "Makefile"]
                      if not any(line in ln for ln in p.read_text().split("\n")[:3]))

    def test_every_source_file_names_it(self):
        self.assertIn("GNU GENERAL PUBLIC LICENSE", (REPO / "LICENSE").read_text()[:60])
        self.assertEqual(self.missing(REPO), [])

    def test_a_file_without_the_line_is_named(self):
        d = tmpdir()
        try:
            (d / "tools").mkdir()
            (d / "tools" / "x.py").write_text("print()\n")
            (d / "Makefile").write_text("# SPDX-License-Identifier: GPL-3.0-or-later\n")
            self.assertEqual(self.missing(d), ["tools/x.py"])
        finally:
            shutil.rmtree(d)


class Counters(unittest.TestCase):
    """D-035 (T-014): perf stat around a command gives its clock and IPC."""

    def test_parse_and_wrap(self):
        from bench_kit.probes import counters
        text = ("# started on Mon Oct 12 12:39:21 2026\n\n85926626978,,cycles:u,16217498439,100.00,,\n"
                "395077148487,,instructions:u,16217498439,100.00,,\n16217.50,msec,task-clock:u,16217498439,100.00,,\n")
        self.assertEqual(counters.parse(text), {"cpu_ghz": 5.298, "ipc": 4.598})
        self.assertEqual(counters.parse(text.replace("85926626978", "<not counted>")), {})
        self.assertEqual(counters.parse(""), {})
        # T-171: perf 7.3.9 on a hybrid CPU (2026-12-17), one command pinned to a core of each kind, then unpinned: it ran
        # 1 % of its time on the other kind, whose counts perf scales up to the whole run. 656.1 M is the program's count
        pinned = ("<not counted>,,cpu_atom/cycles/u,0,0.00,,\n148145625,,cpu_core/cycles/u,32702116,100.00,,\n"
                  "<not counted>,,cpu_atom/instructions/u,0,0.00,,\n656063076,,cpu_core/instructions/u,32702116,100.00,,\n"
                  "32.70,msec,task-clock:u,32702116,100.00,,\n")
        self.assertEqual(counters.counts(pinned), {"cycles": 148145625, "instructions": 656063076, "task-clock": 32.7})
        moved = ("34220245,,cpu_atom/cycles/u,401363,1.00,,\n149242792,,cpu_core/cycles/u,32466146,98.00,,\n"
                 "19447091,,cpu_atom/instructions/u,401363,1.00,,\n663968214,,cpu_core/instructions/u,32466146,98.00,,\n"
                 "32.87,msec,task-clock:u,32867509,100.00,,\n")
        self.assertAlmostEqual(counters.counts(moved)["instructions"] / 656.1e6, 1, places=3)  # the plain sum: 4 % over
        self.assertEqual(counters.counts("<not counted>,,cpu_atom/cycles/u,0,0.00,,\n"), {})
        self.assertEqual(counters.wrap(["true"], "/x.perf")[-2:], ["--", "true"])
        self.assertIn("-x,", counters.wrap(["true"], "/x.perf"))

    def test_a_known_program_counts_as_many_instructions_as_it_has(self):
        # T-147: until 0.3.0 two unpinned loops' IPC were compared, which another session's load moves; a count does not
        from bench_kit import known
        rows = known.c18_instructions(repeats=2, turns=20_000_000)
        if rows[0].ok is None:
            self.skipTest(rows[0].error)
        self.assertEqual([r.line() for r in rows if not r.ok], [])


class WaylandWire(unittest.TestCase):
    """D-096: the stdlib Wayland client under probes.photon and tools/photon_client.py."""

    def test_arguments_round_trip_with_padding(self):
        from bench_kit import wayland as wl
        body = wl.u32(7) + wl.i32(-3) + wl.string("wl_shm") + wl.array(b"\x01\x02\x03") + wl.string("") + wl.u32(0)
        self.assertEqual(len(body) % 4, 0)
        self.assertEqual(wl.decode(body, "uisass"), [7, -3, "wl_shm", b"\x01\x02\x03", "", None])  # length 0: null

    def test_stamp_and_socket_path(self):
        from bench_kit import wayland as wl
        self.assertEqual(wl.stamp_ns(1, 2, 3), ((1 << 32) | 2) * 1_000_000_000 + 3)
        self.assertEqual(wl.socket_path({"XDG_RUNTIME_DIR": "/run/x", "WAYLAND_DISPLAY": "wayland-1"}),
                         "/run/x/wayland-1")
        self.assertEqual(wl.socket_path({"WAYLAND_DISPLAY": "/abs/sock"}), "/abs/sock")
        with self.assertRaises(wl.Error):  # sun_path holds 107 bytes (python_lesson_learned: processes)
            wl.socket_path({"XDG_RUNTIME_DIR": "/" + "d" * 120, "WAYLAND_DISPLAY": "wayland-0"})

    def test_events_dispatch_with_the_read_time_and_their_fds(self):
        import socket as so
        from bench_kit import wayland as wl
        a, b = so.socketpair(so.AF_UNIX, so.SOCK_STREAM)
        c = wl.Connection.__new__(wl.Connection)  # no compositor: the wire alone
        c.sock, c.next_id, c.rbuf, c.fds, c.globals = a, 2, b"", [], []
        c.handlers = {1: c._display}
        got = []
        oid = c.new_id(lambda op, body, t: got.append((op, wl.decode(body, "uu"), t, c.take_fd())))
        r, w = os.pipe()
        msg = wl.u32(4, 5)
        head = wl.u32(oid, ((8 + len(msg)) << 16) | 3)
        so.send_fds(b, [head + msg[:4]], [w])  # an event split over two reads, its fd on the first
        os.close(w)
        self.assertIsNotNone(c.read(1.0))
        self.assertEqual(got, [])
        b.sendall(msg[4:])
        t = c.read(1.0)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][:3], (3, [4, 5], t))
        os.close(got[0][3])
        os.close(r)
        err = wl.u32(9, 2) + wl.string("bad")
        b.sendall(wl.u32(1, ((8 + len(err)) << 16) | 0) + err)  # wl_display.error
        with self.assertRaises(wl.Error):
            c.read(1.0)
        a.close()
        b.close()

    def test_level_skips_row_padding(self):
        from bench_kit import wayland as wl
        buf = wl.ShmBuffer.__new__(wl.ShmBuffer)
        buf.width, buf.height, buf.stride = 2, 2, 12  # 4 bytes of padding per row
        px = bytes((100, 100, 100, 255)) * 2
        buf.data = px + b"\xff" * 4 + px + b"\xff" * 4
        self.assertEqual(buf.level(), 100.0)


class LoadCheck(unittest.TestCase):
    """D-093: Rig.up reads the box before it starts anything and refuses above 1.5 foreign busy cores on the
    contenders' L3 unless forced; down reads it again (a Rust GUI study's handoff 2026-10-29, item 4)."""

    def reading(self, own):
        return {"time": "t", "load": ["9.0", "8.0", "7.0"], "own_l3": "0-7", "foreign_own_l3": own,
                "foreign_other_l3": None, "top_foreign": ["game 922.0%", "obs 569.0%"], "bar": 1.5}

    def test_top_foreign_leaves_ours_out_names_only(self):
        from bench_kit import loadcheck
        hz = os.sysconf("SC_CLK_TCK")
        a = {1: ("game", 0), 2: ("mine", 0), 3: ("idle", 0), 4: ("obs", 0)}
        b = {1: ("game", 9 * hz), 2: ("mine", 5 * hz), 3: ("idle", 0), 4: ("obs", hz // 2), 5: ("new", hz)}
        self.assertEqual(loadcheck.top_foreign(a, b, {2}, 1.0), ["game 900.0%", "obs 50.0%"])
        self.assertEqual(loadcheck.top_foreign(a, b, {2}, 1.0, n=1), ["game 900.0%"])

    def test_refuse_above_the_bar_unless_forced(self):
        from bench_kit import loadcheck
        with mock.patch.dict(os.environ, {"BENCH_KIT_FORCE": ""}):
            self.assertFalse(loadcheck.refuse_above(self.reading(1.5)))  # at the bar is quiet
            with self.assertRaises(loadcheck.Busy) as e:
                loadcheck.refuse_above(self.reading(1.6))
            self.assertIn("game 922.0%", str(e.exception))
            self.assertIn("BENCH_KIT_FORCE=1", str(e.exception))
            chk = self.reading(3.0)
            self.assertTrue(loadcheck.refuse_above(chk, force=True))
            self.assertTrue(chk["forced"] and chk["above_bar"])
        with mock.patch.dict(os.environ, {"BENCH_KIT_FORCE": "1"}):
            chk = self.reading(3.0)
            self.assertTrue(loadcheck.refuse_above(chk))
            self.assertTrue(chk["forced"])

    def test_rig_up_refuses_starts_nothing_and_records(self):
        from bench_kit import loadcheck
        d = tmpdir()
        try:
            with mock.patch.dict(os.environ, {"BENCH_KIT_FORCE": ""}), \
                    mock.patch.object(loadcheck, "check", side_effect=lambda **kw: self.reading(4.0)):
                r = rig.Rig("kittest-load", d / "scratch")
                with self.assertRaises(loadcheck.Busy):
                    r.up(dbus=True)
                self.assertFalse(r.rt.exists())
                self.assertIsNone(r.state())
                self.assertEqual(json.loads(r.load_file.read_text())["before"]["foreign_own_l3"], 4.0)
                self.assertEqual(r.our_pids(), [])
                f = rig.Rig("kittest-load", d / "scratch", force=True)
                st = f.up(dbus=False)
                self.assertTrue(st["load_before"]["forced"])
                f.down()
                load = json.loads(f.load_file.read_text())
                self.assertEqual((load["before"]["foreign_own_l3"], load["after"]["foreign_own_l3"]), (4.0, 4.0))
                m = manifest.capture("end", rig=f)
                self.assertEqual(m["rig_load"]["after"]["top_foreign"], ["game 922.0%", "obs 569.0%"])
                self.assertEqual(manifest.capture("end", processes=False, rig=f)["rig_load"]["before"]["top_foreign"],
                                 "not recorded")
                csv_path = d / "run.csv"
                path = manifest.write(csv_path, {"project": "kittest"}, "", "s", "e", packages=False, rig=f)
                self.assertEqual(json.loads(path.read_text())["rig_load"]["after"]["foreign_own_l3"], 4.0)
                path = manifest.write(csv_path, {"project": "kittest"}, "", "s", "e", packages=False, rig=f,
                                      processes=False)
                self.assertEqual(json.loads(path.read_text())["rig_load"]["after"]["top_foreign"], "not recorded")
                path = manifest.write(csv_path, {"project": "kittest"}, "", "s", "e", packages=False)
                self.assertNotIn("rig_load", json.loads(path.read_text()))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_headroom_reads_meminfo_and_a_vram_counter(self):
        # D-109 (unda's handoff 2026-11-19): MemAvailable and swap from meminfo, free VRAM from amdgpu's counters; a
        # GPU without them (Intel) is recorded as not counted.
        from bench_kit import loadcheck
        d = tmpdir()
        try:
            (d / "meminfo").write_text("MemTotal: 32000000 kB\nMemAvailable: 4194304 kB\nSwapTotal: 8388608 kB\n"
                                       "SwapFree: 2097152 kB\n")
            dev = d / "drm" / "renderD128" / "device"
            dev.mkdir(parents=True)
            (dev / "mem_info_vram_total").write_text(str(12 << 30))
            (dev / "mem_info_vram_used").write_text(str(11 << 30))
            (d / "drm" / "renderD129" / "device").mkdir(parents=True)
            hr = loadcheck.headroom("/dev/dri/renderD128", meminfo=d / "meminfo", drm=d / "drm")
            self.assertEqual((hr["mem_available_gib"], hr["swap_used_gib"], hr["swap_total_gib"]), (4.0, 6.0, 8.0))
            self.assertEqual((hr["vram_free_gib"], hr["vram_total_gib"]), (1.0, 12.0))
            hr = loadcheck.headroom("/dev/dri/renderD129", meminfo=d / "meminfo", drm=d / "drm")
            self.assertEqual((hr["vram_node"], hr["vram_free_gib"]), ("/dev/dri/renderD129", None))
            self.assertIn("no VRAM counter", loadcheck.headroom_text(hr))
            self.assertIsNone(loadcheck.headroom(None, meminfo=d / "meminfo", drm=d / "drm")["vram_node"])
            (d / "meminfo").write_text("MemTotal: 1 kB\n")
            with self.assertRaises(RuntimeError):  # strict: a meminfo without the fields is an error, never 0
                loadcheck.headroom(None, meminfo=d / "meminfo")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def memory(self, mem, vram):
        return {"time": "t", "mem_available_gib": mem, "swap_used_gib": 7.9, "swap_total_gib": 8.0,
                "vram_node": "/dev/dri/renderD128", "vram_free_gib": vram, "vram_total_gib": 12.0}

    def test_refuse_low_below_the_floors_unless_forced(self):
        from bench_kit import loadcheck
        with mock.patch.dict(os.environ, {"BENCH_KIT_FORCE": ""}):
            self.assertFalse(loadcheck.refuse_low(self.memory(8.0, 2.0)))  # at the floors is enough
            with self.assertRaises(loadcheck.Busy) as e:
                loadcheck.refuse_low(self.memory(7.9, 5.0))
            self.assertIn("MemAvailable 7.9 GiB under 8.0", str(e.exception))
            self.assertIn("swap used 7.9 of 8.0 GiB", str(e.exception))
            with self.assertRaises(loadcheck.Busy) as e:
                loadcheck.refuse_low(self.memory(20.0, 0.5))
            self.assertIn("free VRAM 0.5 GiB under 2.0 on /dev/dri/renderD128", str(e.exception))
            self.assertFalse(loadcheck.refuse_low(self.memory(20.0, None)))  # not counted: never judged
            self.assertFalse(loadcheck.refuse_low(self.memory(1.0, 0.1), mem_floor_gib=0, vram_floor_gib=0))
            hr = self.memory(1.0, 0.1)
            self.assertTrue(loadcheck.refuse_low(hr, force=True))
            self.assertTrue(hr["forced"])
            self.assertEqual(len(hr["low"]), 2)

    def test_rig_up_refuses_on_low_memory_and_headroom_between_runs(self):
        # D-109: up refuses below the floors before it starts anything; the VRAM floor is a GUI rig's; headroom()
        # between runs raises the same way; up, run and down readings go to load.json and the manifest.
        from bench_kit import loadcheck
        d = tmpdir()
        readings = []

        def fake(node):
            readings.append(node)
            return self.memory(*levels)
        try:
            with mock.patch.dict(os.environ, {"BENCH_KIT_FORCE": ""}), \
                    mock.patch.object(loadcheck, "check", side_effect=lambda **kw: self.reading(0.0)), \
                    mock.patch.object(loadcheck, "headroom", side_effect=fake):
                levels = (3.0, 10.0)
                r = rig.Rig("kittest-mem", d / "scratch")
                with self.assertRaises(loadcheck.Busy):
                    r.up(dbus=True)
                self.assertIsNone(r.state())
                self.assertEqual(r.our_pids(), [])
                self.assertEqual(json.loads(r.load_file.read_text())["headroom"][0]["low"],
                                 ["MemAvailable 3.0 GiB under 8.0"])
                levels = (20.0, 0.5)  # low VRAM, but not a GUI rig: its floor is not judged, nor its node read
                r = rig.Rig("kittest-mem", d / "scratch")
                r.up(dbus=False)
                self.assertEqual(readings[-1], None)
                self.assertEqual(r.headroom()["phase"], "run")
                levels = (2.0, 10.0)
                with self.assertRaises(loadcheck.Busy):
                    r.headroom()
                again = rig.Rig("kittest-mem", d / "scratch", mem_floor_gib=1)  # another process, its own floors
                self.assertEqual(again.headroom()["floors_gib"], {"mem": 1, "vram": None})
                again.down()
                load = json.loads(again.load_file.read_text())
                self.assertEqual([h["phase"] for h in load["headroom"]], ["up", "run", "run", "run", "down"])
                m = manifest.capture("end", processes=False, rig=again)
                self.assertEqual(m["rig_load"]["headroom"][-1]["phase"], "down")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_real_reading_names_a_hog_outside_not_our_child(self):
        # our busy child is ours (left out of the names); an orphaned loop, another session's work, is named. Both are
        # `yes` copies under their own names, stopped by the pids recorded at their start.
        from bench_kit import loadcheck
        d = tmpdir()
        try:
            yes = shutil.which("yes")
            for name in ("kitmine", "kithog"):
                shutil.copy(yes, d / name)
            child = subprocess.Popen([str(d / "kitmine")], stdout=subprocess.DEVNULL)
            pid = int(subprocess.run(["sh", "-c", f"'{d / 'kithog'}' >/dev/null 2>&1 & echo $!"], capture_output=True,
                                     text=True).stdout)
            try:
                time.sleep(0.2)
                chk = loadcheck.check(top=500)
            finally:
                os.kill(pid, 9)
                child.kill()
                child.wait()
            names = [t.rsplit(" ", 1)[0] for t in chk["top_foreign"]]
            self.assertIn("kithog", names, chk)
            self.assertNotIn("kitmine", names, chk)
            self.assertGreaterEqual(chk["foreign_own_l3"], 0.5, chk)
            self.assertEqual(len(chk["load"]), 3)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class GpuMem(unittest.TestCase):
    def test_a_counter_the_driver_lacks_is_none_and_never_zero(self):
        """Spike S7, 2026-12-17: on i915 `process_kib` said (0, 0) for a client that held the card."""
        from bench_kit.probes import gpumem
        amd = "drm-pdev:\t0000:03:00.0\ndrm-client-id:\t7\ndrm-resident-vram:\t2048 KiB\ndrm-resident-gtt:\t1 MiB\n"
        i915 = "drm-driver:\ti915\ndrm-pdev:\t0000:00:02.0\ndrm-client-id:\t7362\ndrm-resident-system0:\t8004 KiB\n"
        self.assertEqual(gpumem.clients_kib([amd, amd, "pos:\t0\n"]), (2048, 1024))  # one client, two fds
        self.assertEqual(gpumem.clients_kib([i915]), (None, None))
        self.assertEqual(gpumem.clients_kib([i915, amd]), (2048, 1024))  # a laptop with both cards
        self.assertEqual(gpumem.clients_kib(["pos:\t0\n"]), (0, 0))     # no client: nothing on any card


class GpuLoad(unittest.TestCase):
    # reeve 2026-10-12: an image generator on the same GPU took reeve's model from 25 to 5.5 tokens/s and nothing saw it (D-029)
    DEV = "0000:03:00.0"

    @staticmethod
    def fdinfo(cid, gfx=None, compute=None, vram="10 MiB", pdev="0000:03:00.0"):
        lines = ["pos:\t0", "drm-driver:\tamdgpu", f"drm-pdev:\t{pdev}", f"drm-client-id:\t{cid}",
                 "drm-resident-vram:\t99999 MiB", f"drm-total-vram:\t{vram}"]
        lines += [f"drm-engine-gfx:\t{gfx} ns"] if gfx is not None else []
        lines += [f"drm-engine-compute:\t{compute} ns"] if compute is not None else []
        return "\n".join(lines) + "\n"

    def test_clients_count_once_per_device_with_gfx_and_compute(self):
        from bench_kit.probes import gpuload
        self.assertIsNone(gpuload.client("pos:\t0\nflags:\t02\n"))  # not a DRM fd
        c = gpuload.client(self.fdinfo(7, gfx=100, compute=50, vram="2048 KiB"))
        self.assertEqual((c["id"], c["ns"], c["vram_kib"]), ("7", 150, 2048))  # drm-total-vram, never resident
        pairs = [(10, self.fdinfo(7, gfx=100)), (11, self.fdinfo(7, gfx=100)),   # one client, forked: counted once
                 (12, self.fdinfo(8, compute=30)), (13, self.fdinfo(9, gfx=5, pdev="0000:7d:00.0"))]  # other GPU
        got = gpuload.clients(pairs, self.DEV)
        self.assertEqual(sorted(got), [(self.DEV, "7"), (self.DEV, "8")])
        self.assertEqual(got[(self.DEV, "7")]["pids"], {10, 11})
        self.assertEqual(got[(self.DEV, "8")]["ns"], 30)
        i915 = ("drm-driver:\ti915\ndrm-pdev:\t0000:00:02.0\ndrm-client-id:\t3\n"
                "drm-engine-render:\t700 ns\ndrm-engine-copy:\t9 ns\ndrm-total-system0:\t4 MiB\n")
        self.assertEqual(gpuload.client(i915)["ns"], 700)  # the old notebook's 3D ring (T-086); copy is not counted

    def test_window_ours_foreign_unattributed(self):
        from bench_kit.probes.gpuload import Reading, summarize
        S = 10 ** 9
        # ours (client 1) runs half the time; a foreign client (2) a quarter, then a new foreign one (3) appears and
        # a busy sample of 90 % leaves 0.15 unattributed; client 2 is gone at the end and adds nothing after
        a = Reading(0.0, 80, {"1": (0, 0, True), "2": (0, 1024, False)}, 900)
        t1 = Reading(1.0, 90, {"1": (S // 2, 0, True), "2": (S // 4, 1024, False)}, 900)
        t2 = Reading(2.0, 90, {"1": (S, 0, True), "2": (S // 2, 1024, False), "3": (S // 4, 2048, False)}, 900)
        b = Reading(3.0, 100, {"1": (3 * S // 2, 0, True), "3": (S // 2, 2048, False)}, 950)
        v = summarize(a, b, [t1, t2])
        self.assertEqual(v["ours_gpu_mean"], 0.5)
        self.assertEqual(v["foreign_gpu_mean"], round((S // 2 + S // 2) / S / 3, 3))  # 2: 0.5 s, 3: 0.5 s
        self.assertEqual(v["foreign_gpu_peak"], 0.5)  # the whole tick t1 -> t2: 0.25 + 0.25
        self.assertEqual(v["gpu_busy_mean"], 0.9)
        self.assertEqual(v["unattributed_gpu_mean"], round(0.9 - 0.5 - v["foreign_gpu_mean"], 3))
        self.assertEqual((v["foreign_vram_mib"], v["gpu_vram_used_mib"]), (2.0, 950))
        # more engine time than busy: unattributed floors at 0; no busy reading: no busy metrics; peak >= mean
        c = Reading(0.0, 10, {"1": (0, 0, False)}, None)
        d = Reading(1.0, 10, {"1": (S, 0, False)}, None)
        v = summarize(c, d, [])
        self.assertEqual((v["unattributed_gpu_mean"], v["foreign_gpu_peak"]), (0, 1.0))
        self.assertNotIn("gpu_vram_used_mib", v)
        v = summarize(Reading(0.0, None, {}), Reading(1.0, None, {}), [])
        self.assertNotIn("gpu_busy_mean", v)
        self.assertNotIn("unattributed_gpu_mean", v)
        self.assertEqual(summarize(d, d, []), {})

    def test_compare_and_parity_never_flag_it(self):
        from bench_kit import parity
        d = tmpdir()
        try:
            Compare.write(d / "a.csv", [("x", "foreign_gpu_mean", "share", [0.0] * 6), ("x", "wall_s", "s", [1.0] * 6)])
            Compare.write(d / "b.csv", [("x", "foreign_gpu_mean", "share", [0.9] * 6), ("x", "wall_s", "s", [1.0] * 6)])
            r = compare.report([str(d / "a.csv")], [str(d / "b.csv")])
            self.assertEqual((r["status"], r["flagged"]), ("PASS", 0))
            self.assertTrue(next(x for x in r["text"].splitlines() if "foreign_gpu_mean" in x).startswith("skip"))
            self.assertEqual(parity.verdict([([str(d / "a.csv")], [str(d / "b.csv")])])["foreign_gpu_mean"]["status"], "SKIP")
        finally:
            shutil.rmtree(d)

    @unittest.skipIf(os.environ.get("BENCH_KIT_NO_GUI") or not all(shutil.which(t) for t in ("sway", "vkcube")),
                     "needs sway and vkcube")
    def test_our_vkcube_reads_ours_an_orphaned_one_foreign(self):
        from bench_kit.probes import gpuload
        dev = gpuload.display_device()
        if gpuload.busy_percent(dev) is None:
            self.skipTest(f"{dev} has no gpu_busy_percent (not amdgpu)")
        ids = [Path(f"/sys/bus/pci/devices/{dev}/{k}").read_text().strip()[2:] for k in ("vendor", "device")]
        d = tmpdir()
        r = rig.Rig("kittest-gpu", d / "scratch")
        try:
            r.up(gui=True, dbus=False)
            # the rig's GPU; lsfg-vk's implicit layer left vkcube drawing nothing (T-100): env_for turns it off (T-106)
            env = {**r.env_for("vkcube", fresh=True), "MESA_VK_DEVICE_SELECT": ":".join(ids) + "!"}
            with gpuload.Monitor(device=dev) as m:
                p = r.spawn_contender(["vkcube", "--wsi", "wayland"], env, no_net=False,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1.0)
                a = m.mark()
                time.sleep(2.2)
                ours = m.window(a, m.mark())
                r.stop_contender(p)
                # another session's vkcube: orphaned at once, not our descendant; stopped by the pid it printed
                line = " ".join(f"'{x}'" for x in ["vkcube", "--wsi", "wayland"])
                pid = int(subprocess.run(["sh", "-c", f"{line} >/dev/null 2>&1 & echo $!"], env=env,
                                         capture_output=True, text=True).stdout)
                try:
                    self.assertNotIn(pid, gpuload.tree([os.getpid()]))
                    time.sleep(1.0)
                    a = m.mark()
                    time.sleep(2.2)
                    other = m.window(a, m.mark())
                finally:
                    os.kill(pid, 9)
                self.assertLess(m.cost_ms(), 15.0)
        finally:
            left = r.down(quiet=True)
            shutil.rmtree(d, ignore_errors=True)
        got = {"ours": ours, "other": other}
        self.assertGreater(ours["ours_gpu_mean"], 0.0, got)
        self.assertEqual(other["ours_gpu_mean"], 0.0, got)
        self.assertGreaterEqual(other["foreign_gpu_mean"], 0.5 * ours["ours_gpu_mean"], got)  # others only add
        self.assertEqual(left, 0)


class Findings(unittest.TestCase):
    """two consumers' findings of 2026-10-13 / 14 (journal 0030)."""


    def test_a_code_fence_stands_on_its_own_line(self):
        # 2026-12-22: a script that wraps long lines joined two of the README's code blocks into prose
        for f in [*REPO.glob("*.md"), *REPO.glob("docs/**/*.md")]:
            text = f.read_text()
            bad = [n for n, ln in enumerate(text.splitlines(), 1) if "```" in ln.replace("````", "") and not re.match(r"[\s>]*(- )?```[^`]*$", ln)
                   and not re.search(r"`` ?```|`{3,}[^`]+`{3,}", ln)]
            self.assertEqual(bad, [], f"{f.name}: a code fence inside a line")
            self.assertEqual(sum(bool(re.match(r"[\s>]*(- )?```", ln)) for ln in text.splitlines()) % 2, 0, f"{f.name}: a fence is not closed")

    def test_version_equals_VERSION(self):
        import bench_kit
        self.assertEqual(bench_kit.__version__, (bench_kit.HOME / "VERSION").read_text().strip())

    def test_describe_without_git_takes_the_controllers(self):
        import bench_kit
        d, home, old = tmpdir(), bench_kit.HOME, os.environ.get("BENCH_KIT_DESCRIBE")
        try:
            bench_kit.HOME = d  # a copy with no .git, as `git archive` unpacks it on a box
            os.environ.pop("BENCH_KIT_DESCRIBE", None)
            self.assertEqual(bench_kit.describe(), bench_kit.__version__)
            os.environ["BENCH_KIT_DESCRIBE"] = "v0.2.14-3-gabc1234"
            self.assertEqual(bench_kit.describe(), f"{bench_kit.__version__} (v0.2.14-3-gabc1234, controller)")
        finally:
            bench_kit.HOME = home
            if old is None:
                os.environ.pop("BENCH_KIT_DESCRIBE", None)
            else:
                os.environ["BENCH_KIT_DESCRIBE"] = old
            shutil.rmtree(d)

    def test_rig_differences_show_the_governor(self):
        d = tmpdir()
        try:
            for side, gov in (("a", "performance"), ("b", "powersave")):
                (d / f"{side}.csv").write_text(",".join(results.FIELDS) + "\n")
                (d / f"{side}.manifest.json").write_text(json.dumps(
                    {"kernel": "7.2.9", "start": {"time": side, "cpu": {"governor": gov, "driver": "amd-pstate-epp"}},
                     "end": {"time": side, "cpu": {"governor": gov, "driver": "amd-pstate-epp"}}}))
            diff = compare.manifest_diff([str(d / "a.csv")], [str(d / "b.csv")])
            self.assertIn("  start.cpu.governor: performance  ->  powersave", diff)
            self.assertIn("  end.cpu.governor: performance  ->  powersave", diff)
            self.assertFalse([x for x in diff if ".time" in x or "driver" in x])  # times never; equal fields never
        finally:
            shutil.rmtree(d)

    def test_tested_binary_names_its_package(self):
        if not shutil.which("pacman"):
            self.skipTest("no pacman")
        self.assertTrue(manifest.owning_package(sys.executable).startswith("python "))
        d = tmpdir()
        try:
            (d / "x").write_text("")
            self.assertTrue(manifest.owning_package(d / "x").startswith("?"))
            self.assertEqual(manifest.owning_package(d / "missing"), "? (missing)")
            self.assertIn("package", manifest.repo_state(d, tested=sys.executable))
        finally:
            shutil.rmtree(d)

    def test_mem_text(self):
        """swap used and MemAvailable at a step's start and end."""
        d = tmpdir()
        try:
            (d / "m").write_text("MemTotal: 4096000 kB\nMemAvailable: 3276800 kB\nSwapTotal: 1024000 kB\nSwapFree: 1024000 kB\n")
            a = manifest.mem_mb(d / "m")
            self.assertEqual(a, {"MemTotal": 4000, "MemAvailable": 3200, "SwapTotal": 1000, "SwapFree": 1000})
            b = dict(a, SwapFree=600, MemAvailable=2900)
            self.assertEqual(manifest.mem_text(a, b), "mem: swap used 0 -> 400 MB, available 3200 -> 2900 MB")
            self.assertEqual(manifest.mem_text({}, {}), "mem: nothing readable")
        finally:
            shutil.rmtree(d)

    def test_tested_describe_without_git(self):
        """T-097: a fleet payload has no .git; the exported describe names the build, git's answer stays beside it,
        and the driver's own revision never takes it."""
        d = tmpdir()
        try:
            with mock.patch.dict(os.environ, {"BENCH_KIT_TESTED_DESCRIBE": "v0.2.0-781-gd98a083"}):
                r = manifest.repo_state(d)
                self.assertEqual((r["describe"], r["describe_source"]), ("v0.2.0-781-gd98a083", "BENCH_KIT_TESTED_DESCRIBE"))
                self.assertTrue(r["git_describe"].startswith("? (exit"), r["git_describe"])
                self.assertTrue(manifest.repo_state(d, exported=False)["describe"].startswith("?"))
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BENCH_KIT_TESTED_DESCRIBE", None)
                r = manifest.repo_state(d)
                self.assertEqual(r["describe_source"], "git")
                self.assertNotIn("git_describe", r)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
