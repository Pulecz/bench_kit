# SPDX-License-Identifier: GPL-3.0-or-later
"""The trust checks of `bench_kit.known`, in their shortest form, and the faults they found."""
import io
import json
import shutil
import subprocess
import time
import unittest
from unittest import mock

from bench_kit import known
from bench_kit.probes import procstat, threads
from tests import common

try:
    import numpy as np
except ImportError:
    np = None


def tearDownModule():
    common.check_left()


class Sampling(unittest.TestCase):
    """C-14 (T-040, D-127)."""

    def all_pass(self, rows):
        self.assertEqual([r.line() for r in rows if not r.ok], [])

    def test_cpu_against_processes_that_log_their_own(self):
        self.all_pass(known.c14_cpu(windows=1, seconds=3.0))

    def test_a_short_peak_is_flagged_and_a_met_one_is_not(self):
        self.all_pass(known.c14_peak(windows=1) + known.c14_child())

    def test_a_child_that_ends_adds_nothing_from_before_the_window(self):
        # until 0.3.0: 97.9 % of a core for a tree that used none (docs/evidence/0168-sampling.txt)
        code = ("import os, sys, time\npid = os.fork()\nif pid == 0:\n    while time.process_time() < 0.5: pass\n"
                "    print('burnt', flush=True)\n    sys.stdin.readline()\n    os._exit(0)\n"
                "os.waitpid(pid, 0)\nprint('reaped', flush=True)\nsys.stdin.readline()\n")
        p = subprocess.Popen([*known.PY, code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        try:
            p.stdout.readline()
            tree = procstat.Tree(p.pid)
            a = tree.sample()
            p.stdin.write("end\n")
            p.stdin.flush()
            p.stdout.readline()
            b = tree.sample()
        finally:
            p.stdin.close()
            p.wait()
        self.assertGreater(sum(b.ticks.values()), 45)  # the parent holds the child's half second ...
        self.assertLessEqual(sum(procstat.used(a.stat, b.stat)), 3)  # ... none of it from the window

    def test_used_over_whole_trees(self):
        a = {1: (0, 10, 5), 2: (1, 100, 0), 3: (2, 40, 0), 4: (1, 7, 0)}  # 1 has 2 and 4, 2 has 3
        for b, want, why in (
                ({1: (0, 12, 5), 2: (1, 130, 0), 3: (2, 41, 0), 4: (1, 7, 0)}, (33, 0), "nobody ended"),
                ({1: (0, 12, 5), 2: (1, 130, 45), 4: (1, 7, 0)}, (32, 5), "3 ended after 5 more ticks, reaped by 2"),
                ({1: (0, 12, 155), 4: (1, 7, 0)}, (2, 10), "2 reaped 3, then 1 reaped 2: 10 more ticks in all"),
                ({1: (0, 12, 5), 4: (1, 7, 0)}, (2, 0), "2 and 3 gone to another parent: never below 0"),
                ({1: (0, 12, 5), 2: (1, 100, 0), 3: (2, 40, 0), 4: (1, 7, 0), 5: (1, 9, 3)}, (11, 3), "5 is new")):
            self.assertEqual(procstat.used(a, b), want, why)

    def test_a_slow_walk_of_proc_is_not_in_the_number(self):
        # T-177: on a loaded box the walk that finds the tree takes tens of ms, and the time was taken before it
        b = known._Burner(known.ONE, 0.5)
        real, slow = procstat.Tree.pids, []

        def pids(tree):
            late = slow.pop(0) * 0.3
            time.sleep(late)  # before the tree's own processes are met, and after
            got = real(tree)
            time.sleep(late)
            return got
        try:
            b.ready(("one",))
            with mock.patch.object(procstat.Tree, "pids", pids):
                slow[:] = [False, True]
                x = b.tree.sample()
                time.sleep(1.0)
                y = b.tree.sample()
                slow[:] = [False, True]
                t0 = time.monotonic()
                rows = threads.window(b.tree, 1.0)
                t1 = time.monotonic()
            time.sleep(0.05)  # the burner logs every 10 ms: its line behind the last sample
            self.assertAlmostEqual(procstat.cpu_pct(x, y), known._truth(b.series(), x.at, y.at), delta=3)  # was 15 too much
            self.assertAlmostEqual(sum(v for _k, v in rows), known._truth(b.series(), t0, t1), delta=6)
        finally:
            slow[:] = [False] * 9
            b.close()

    def test_a_read_cut_in_two_is_done_again(self):
        waits, began = [0.02, 0.0, 0.0], []

        def read():
            began.append(time.monotonic())
            time.sleep(waits.pop(0))
            return len(waits)
        t0 = time.monotonic()
        at, got = procstat.timed(read, 1)
        self.assertEqual((got, len(waits)), (1, 1))  # the second read stands, and no third was made
        self.assertGreaterEqual(at - t0, 0.02)
        waits[:] = [0.02, 0.012, 0.03, 0.02, 0.02, 0.0]
        began.clear()
        at, got = procstat.timed(read, 1)
        self.assertEqual(got, 4)  # none was quick: the shortest of five
        self.assertAlmostEqual(at - began[1], 0.006, delta=0.004)  # its middle
        self.assertEqual(len(waits), 1)

    def test_the_thread_rows_add_up_to_the_tree(self):
        b = known._Burner(known.THREADS)
        try:
            b.ready(("low", "high", "short"))
            x = b.tree.sample()
            rows = threads.window(b.tree, 2.0)
            y = b.tree.sample()
        finally:
            b.close()
        self.assertAlmostEqual(sum(v for _k, v in rows), procstat.cpu_pct(x, y), delta=4)  # 2 ticks a thread, 4 threads
        self.assertTrue(any(k.endswith("/(ended threads)") and v > 10 for k, v in rows), rows)

    def test_the_counters_against_a_known_program(self):
        rows = known.c18_instructions(repeats=1, turns=20_000_000) + known.c18_clock(repeats=1, turns=1_000_000_000)
        if all(r.ok is None for r in rows):
            self.skipTest(rows[0].error)
        self.assertEqual([r.line() for r in rows if r.ok is False], [])

    def test_the_known_program_is_what_it_says(self):
        d = common.tmpdir()
        self.addCleanup(shutil.rmtree, d)
        for nops in (0, 6, 100):
            prog = known.loop_program(d / str(nops), 1000, nops)
            self.assertEqual(subprocess.run([prog]).returncode, 0)  # it ran to its end: a wrong jump would crash or hang
        with self.assertRaises(FileExistsError):
            known.loop_program(d / "0", 1)

    def test_a_skipped_test_is_not_a_pass(self):
        for out, want in (({"ran": 3, "bad": [], "skipped": []}, True), ({"ran": 3, "bad": [], "skipped": [["a.b", "no ip"]]}, None),
                          ({"ran": 3, "bad": ["a.b"], "skipped": [["a.c", "no ip"]]}, False), ({}, False)):
            done = subprocess.CompletedProcess([], 0, "rig: up\n" + json.dumps(out) + "\n", "")
            with mock.patch("bench_kit.known.subprocess.run", return_value=done):
                self.assertIs(known.c20()[0].ok, want, out)

    def test_the_cli(self):
        out, err = io.StringIO(), io.StringIO()
        row = known.Row("C-14", "x", "1", "2", "e", "b", None)
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            self.assertEqual(known.main(["C-99"]), 2)
            for ok, rc in ((True, 0), (False, 1), (None, 3)):
                row.ok = ok
                with mock.patch.dict(known.CHECKS, {"C-14": (lambda: [row],)}, clear=True):
                    self.assertEqual(known.main([]), rc)
        self.assertIn("1 not run here", out.getvalue())


class FakeProbe:
    """A screen that `draw(now)` paints as one gray level, captured every 2 ms by whoever asks."""
    error = None

    def __init__(self, draw):
        self.draw, self.got = draw, []

    def clear(self):
        self.got = []

    def snapshot(self):
        now = time.monotonic()
        self.got.append((now, 0.0, 0.0, 0.0, np.full((32, 32), float(self.draw(now)), np.float32)))
        return list(self.got)


@unittest.skipIf(np is None, "numpy is not installed")
class Reach(unittest.TestCase):
    """C-17 (T-043, D-129)."""

    def setUp(self):
        from bench_kit import reach
        self.reach, self.level, self.sent = reach, 10, []

    def tap(self, key):
        self.sent.append(key)
        self.level = {"Right": 200, "Left": 90}.get(key, self.level)

    def check(self, keys, draw=None, **kw):
        kw = {"timeout": 0.1, "still": 0.05, "settle": 0.3, **kw}
        return self.reach.check("viewer", keys, self.tap, FakeProbe(draw or (lambda now: self.level)), **kw)

    def test_a_key_with_no_effect_reads_missing(self):
        # pqiv's `next` on 2026-10-13: never measured, and nothing said so
        found = self.check({"prev": "Left", "next": "n", "zoom": "Right"})
        self.assertEqual([(k.key, k.state) for k in found], [("prev", "reached"), ("next", "MISSING"), ("zoom", "reached")])
        self.assertEqual(self.sent, ["Left", "n", "Right"])
        self.assertEqual(self.reach.missing(found), ["viewer: next MISSING (no change on the screen within 0.1 s of the key)"])
        with self.assertRaisesRegex(RuntimeError, "viewer: next MISSING"):
            self.reach.require(found)
        self.reach.require([found[0], found[2]])

    def test_a_picture_that_never_stands_still_proves_nothing(self):
        found = self.check({"next": "Right"}, draw=lambda now: 100 * (int(now * 50) % 2))
        self.assertEqual((found[0].state, found[0].ms, self.sent), ("not still", None, []))  # the key was not even sent

    def test_a_blink_is_not_an_answer(self):
        t0 = time.monotonic()
        found = self.check({"next": "n"}, draw=lambda now: 100 if now - t0 < 0.15 else 0, still=0.2, settle=2.0)
        self.assertEqual(found[0].state, "MISSING")

    def test_a_key_that_quits_the_program_is_no_answer(self):
        found = self.check({"quit": "Right"}, alive=lambda: not self.sent)
        self.assertEqual((found[0].state, found[0].ms), ("ended", None))

    def test_a_dead_probe_stops_the_check(self):
        probe = FakeProbe(lambda now: 0)
        probe.error = RuntimeError("grim failed")
        with self.assertRaisesRegex(RuntimeError, "the screen probe stopped: grim failed"):
            self.reach.check("viewer", {"next": "n"}, self.tap, probe)

    def test_the_rows_reach_the_report_as_invalid(self):
        from bench_kit import results
        data, invalid, _v = results.aggregate(self.reach.rows(self.check({"prev": "Left", "next": "n"}), version="1.2"))
        self.assertEqual(len(data["reach_prev"][("viewer", "warm")]), 1)
        self.assertEqual(dict(invalid), {("reach_next", "viewer", "warm"): 1})

    def test_real_keys_in_the_headless_rig(self):
        rows = known.c17(still=0.3, timeout=0.5)
        if rows[0].ok is None:
            self.skipTest(rows[0].error)
        self.assertEqual(len(rows), 7)
        self.assertEqual([r.line() for r in rows if not r.ok], [])


if __name__ == "__main__":
    unittest.main()
