# SPDX-License-Identifier: GPL-3.0-or-later
"""C-8 (T-034): a timer a program prints reaches the CSV, and every reader of the CSV, digit for digit."""
import os
import random
import shutil
import struct
import subprocess
import sys
import unittest

from bench_kit import clean, compare, results
from tests import common
from tests.common import tmpdir

APP = """
import random
rng = random.Random(8)
for i in range(400):
    x = rng.uniform(-1, 1) * 10 ** rng.randint(-12, 12)
    name = "t" + "".join(chr(97 + int(d)) for d in str(i))  # no digit: a name is text, and text is cleaned
    print(f"timer {name}", (repr(x), f"{x:.3f}", f"{x:.17g}", f"{x:e}", f"{x:E}", f"{x:+.1f}", str(int(x)), "-0.0", ".5", "7", "007.50")[i % 11])
"""
BITS = struct.Struct("<d").pack  # -0.0 and 0.0 are two values, as are neighbours one bit apart


def tearDownModule():
    common.check_left()


class Timers(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        out = subprocess.run([sys.executable, "-I", "-c", APP], capture_output=True, text=True, check=True).stdout
        self.said = dict(line.removeprefix("timer ").split() for line in out.splitlines())
        self.assertEqual(len(self.said), 400)

    def rows(self):
        return [dict(contender="app", version="1", condition="warm", metric=m, unit="ms", run=1, value=v, valid="yes") for m, v in self.said.items()]

    def check(self, path, rows=None):
        rows = results.load(path)[1] if rows is None else rows
        self.assertEqual({r["metric"]: r["value"] for r in rows}, self.said)
        data, invalid, _ = results.aggregate(rows)
        self.assertEqual(dict(invalid), {})
        for m, v in self.said.items():
            self.assertEqual(BITS(data[m][("app", "warm")][0]), BITS(float(v)), m)

    def test_every_digit_arrives(self):
        a = self.d / "a.csv"
        # the paths a project hides must not touch a number, not even one whose name is a number
        w = results.Writer(a, {"project": "x"}, redact={"7": "seven", "0": "zero", str(self.d): "dir"})
        for r in self.rows():
            w.row(**r, note=f"from {self.d}/7")
        w.close()
        self.check(a)
        self.assertIn("from <dir>/<seven>", results.load(a)[1][0]["note"])  # the note is text: still cleaned
        self.assertFalse(clean.file(a, clean.pairs({str(self.d): "dir"})))  # the log cleaner finds nothing to change
        self.check(a)
        b = self.d / "b.csv"
        results.write_long(results.load(a)[1], b)  # read and written again
        self.check(b)
        side = compare.load_side([str(b)])[0]
        self.assertTrue(all(BITS(side[m][("app", "warm")][0]) == BITS(float(v)) for m, v in self.said.items()))

    def test_a_wide_file_keeps_them(self):
        wide = self.d / "wide.csv"
        wide.write_text("contender,run," + ",".join(self.said) + "\napp,1," + ",".join(self.said.values()) + "\n")
        self.check(wide, results.from_wide(wide, dict.fromkeys(self.said, "ms"))[1])

    def test_a_number_keeps_every_bit(self):
        rng, path = random.Random(9), self.d / "n.csv"
        want = [x for x in (struct.unpack("<d", rng.randbytes(8))[0] for _ in range(500)) if x == x and abs(x) != float("inf")]
        w = results.Writer(path)
        for i, x in enumerate(want):
            w.row(contender="app", condition="warm", metric="t", unit="ms", run=i, value=x, valid="yes")
        w.close()
        got = [float(r["value"]) for r in results.load(path)[1]]
        self.assertEqual([BITS(x) for x in got], [BITS(x) for x in want])

    def test_text_in_value_is_still_cleaned(self):
        path = self.d / "t.csv"
        w = results.Writer(path)
        w.row(contender="app", condition="warm", metric="t", value=f"{os.environ['HOME']}/x \x1b[31mred", valid="no")
        w.close()
        self.assertEqual(results.load(path)[1][0]["value"], "~/x red")


if __name__ == "__main__":
    unittest.main()
