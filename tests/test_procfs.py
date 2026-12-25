# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.procfs: a process whose name is no UTF-8 is read, counted and stopped like any other."""
import builtins
import dis
import os
import re
import shutil
import signal
import subprocess
import sys
import types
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

    def test_a_name_makes_no_line(self):
        """U+0085 ends a line for `str.splitlines`, and a process may put it into its name: `x`, then a size of its choice."""
        code = ("import ctypes, sys\nx = bytearray(40 << 20)\nctypes.CDLL(None).prctl(15, b'\\xc2\\x85VmRSS: 9 k', 0, 0, 0)\n"
                "print('up', flush=True)\nsys.stdin.read()\n")
        p = subprocess.Popen([sys.executable, "-I", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        self.assertEqual(p.stdout.readline(), b"up\n")
        self.assertIn("\x85VmRSS: 9 k\n", procfs.text(f"/proc/{p.pid}/status"))
        self.assertGreater(procstat._status_kib(p.pid)[0], 40 << 10)
        self.assertEqual(procfs.lines("a\x85b\u2028c\x0b\x0c\x1c\rd\n\ne\n"), ["a\x85b\u2028c\x0b\x0c\x1c\rd", "", "e"])
        self.assertEqual((procfs.lines(""), procfs.lines("a")), ([], ["a"]))

    def test_an_environment_is_whole_or_not_there(self):
        """Read in several reads it ended early, without an error, when the process started another program in between."""
        pad = {f"PAD_{n:02}": "x" * 400 for n in range(40)}
        p = subprocess.Popen([*["env"] * 1500, "sleep", "60"], env={"PATH": os.environ["PATH"], "FIRST": "1", **pad, "LAST": "1"})
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        whole = cut = 0
        while rig.comm(p.pid) != "sleep":  # each `env` starts the next one
            try:
                got = procfs.environ(f"/proc/{p.pid}")
            except PermissionError:  # as it may be for a moment in the middle of a start, when there may be none too
                continue
            whole += b"FIRST=1" in got and b"LAST=1" in got
            cut += (b"FIRST=1" in got) != (b"LAST=1" in got)
        self.assertGreater(whole, 1000)
        self.assertEqual(cut, 0)

    def test_no_other_way_to_read_an_environment(self):
        found = [f"{p.name}:{n}" for top in ("bench_kit", "tools") for p in sorted((REPO / top).rglob("*.py")) if p.name != "procfs.py"
                 for n, line in enumerate(p.read_text().splitlines(), 1) if re.search(r"(/|[\"'])environ[\"']", line) and "procfs.environ" not in line]
        self.assertEqual(found, [])

    def test_no_other_way_to_split_a_text_of_proc(self):
        proc = re.compile(r"procfs|/proc|meminfo|_read\(|\bproc\b|fdinfo")
        found = [f"{p.name}:{n}" for top in ("bench_kit", "tools") for p in sorted((REPO / top).rglob("*.py")) if p.name != "procfs.py"
                 for n, line in enumerate(p.read_text().splitlines(), 1)
                 if "splitlines" in line and (proc.search(line) or p.name in ("gpuload.py", "gpumem.py", "disturb.py", "thermal.py", "threads.py", "procstat.py"))]
        self.assertEqual(found, [])

    def test_every_name_a_module_uses_is_there(self):
        """A name that is missing is an error only where the line runs, and that can be on one box in ten (4738a65)."""
        found = []
        for p in sorted(p for top in ("bench_kit", "tools", "tests") for p in (REPO / top).rglob("*.py")):
            code = [compile(p.read_text(), str(p), "exec")]
            made, used = set(dir(builtins)) | {"__file__", "__doc__", "__name__", "__path__", "__package__", "__spec__"}, set()
            while code:
                c = code.pop()
                for step in dis.get_instructions(c):
                    if step.opname in ("STORE_GLOBAL", "STORE_NAME"):
                        made.add(step.argval)
                    elif step.opname == "LOAD_GLOBAL":
                        used.add(step.argval)
                code += [k for k in c.co_consts if isinstance(k, types.CodeType)]
            found += [f"{p.name}: {name}" for name in sorted(used - made)]
        self.assertEqual(found, [])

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
