# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.procfs: a process whose name is no UTF-8 is read, counted and stopped like any other."""
import os
import re
import shutil
import signal
import subprocess
import sys
import unittest

from bench_kit import loadcheck, manifest, marker, preflight, procfs, rig, service
from bench_kit.probes import cmd, disturb, procstat, threads
from tests import common
from tests.common import REPO, tmpdir

# Names itself and a second thread with a letter cut in half, as the kernel's 15 bytes do; ignores SIGTERM; says so in a file.
ODD = r'''
import ctypes, os, pathlib, signal, sys, threading
signal.signal(signal.SIGTERM, signal.SIG_IGN)
name = lambda: ctypes.CDLL(None).prctl(15, b"bk-odd-\xc3", 0, 0, 0)
up, end = threading.Event(), threading.Event()
def second():
    name(); up.set(); end.wait()
if sys.argv[2] == "escape" and os.fork():
    while not pathlib.Path(sys.argv[1]).exists():
        pass
    os._exit(0)
name()
threading.Thread(target=second, daemon=True).start()
up.wait()
new = pathlib.Path(sys.argv[1] + ".new")
new.write_text(str(os.getpid()))
new.rename(sys.argv[1])
signal.pause()
'''
NAME = "bk-odd-\ufffd"  # U+FFFD: a byte that is no UTF-8


def tearDownModule():
    common.check_left()


class OddName(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        self.addCleanup(self.no_strays)
        (self.d / "odd.py").write_text(ODD)

    def no_strays(self):
        """A stop that fails its test leaves nothing running: the pid the process wrote, ours by its command line."""
        try:
            pid = int((self.d / "up").read_text())
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                ours = str(self.d / "odd.py").encode() in fh.read()
        except (OSError, ValueError):
            return
        if ours:
            os.kill(pid, signal.SIGKILL)

    def argv(self, how="stay"):
        return [sys.executable, "-I", "-S", str(self.d / "odd.py"), str(self.d / "up"), how]

    def named(self):
        return (self.d / "up").exists()

    def odd(self):
        p = subprocess.Popen(self.argv(), start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertTrue(rig.wait_for(self.named, 10))
        return p

    def test_every_reader_goes_on(self):
        p = self.odd()
        self.assertEqual(rig.comm(p.pid), NAME)
        self.assertFalse(rig.gone(p.pid))
        self.assertIsNotNone(marker.start_time(p.pid))
        self.assertEqual(loadcheck._ticks()[p.pid][0], NAME)
        self.assertEqual(manifest._proc_ticks()[str(p.pid)][0], NAME)
        self.assertIsInstance(preflight.cpu_hogs(window=0.05), list)
        self.assertEqual(preflight.running({NAME}), [NAME])
        self.assertIsNotNone(disturb._stat(f"/proc/{p.pid}/stat"))
        self.assertGreater(procstat.Tree(p.pid).sample().rss_kib, 0)
        self.assertEqual({name for _tid, name in threads.thread_ticks([p.pid])}, {f"{NAME}/{NAME}"})
        self.assertEqual(cmd._stat(p.pid)[1], NAME)
        self.assertEqual(service._group(p.pid), [p.pid])

    def test_kill_pids_ends_it(self):
        p = self.odd()
        self.assertEqual(rig.kill_pids([p.pid], grace=0.3), [])
        self.assertEqual(p.wait(5), -signal.SIGKILL)

    def test_a_service_is_stopped(self):
        s = service.Service(self.argv(), self.named, grace=0.3)
        s.start()
        self.assertEqual(s.stop(), {"by": "SIGKILL", "rc": -signal.SIGKILL})

    def test_one_that_outlives_its_command_is_named(self):
        r = cmd.run(self.argv("escape"))
        pid = int((self.d / "up").read_text())
        try:
            self.assertEqual(r.escaped, [(NAME, pid)])
        finally:
            os.kill(pid, signal.SIGKILL)  # the pid it wrote itself; the probe's thread reaps it
            self.assertTrue(rig.wait_for(lambda: rig.gone(pid), 5))

    def test_short_is_what_the_kernel_shows(self):
        self.assertEqual(procfs.short("a-long-program-name"), "a-long-program-")
        self.assertEqual(procfs.short("bk-odd-name-14\u00e9"), "bk-odd-name-14\ufffd")

    def test_no_other_text_read_of_proc(self):
        """The rule that keeps it so: a text read of /proc elsewhere is a run that one odd name can end."""
        read = re.compile(r"read_text\((?!errors)|\bopen\(")
        proc = re.compile(r'["\']/proc|/ "(stat|status|comm|cmdline|children|smaps|smaps_rollup)"')
        found = [f"{p.name}:{n}" for top in ("bench_kit", "tools") for p in sorted((REPO / top).rglob("*.py")) if p.name != "procfs.py"
                 for n, line in enumerate(p.read_text().splitlines(), 1)
                 if read.search(line) and proc.search(line) and '"rb"' not in line]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
