# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.service: a server under test per sweep point (T-057, D-155), against a tiny HTTP server on this machine."""
import os
import shutil
import signal
import socket
import sys
import time
import unittest
import urllib.request
from pathlib import Path

from bench_kit import service, sweep
from tests import common
from tests.common import tmpdir

# Says 503 for its first answers, as a model server does while it loads; then the point's value from its argv and
# environment. It starts a child of its own, as `ollama serve` does, and writes both pids.
SERVER = '''
import http.server, os, pathlib, signal, subprocess, sys
port, size, pids, stubborn = int(sys.argv[1]), sys.argv[2], pathlib.Path(sys.argv[3]), sys.argv[4] == "stubborn"
if stubborn:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
kid = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import signal; signal.pause()"])
held = bytearray(32 << 20)
loading = [3]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        loading[0] -= 1
        self.send_response(503 if loading[0] >= 0 else 200)
        self.end_headers()
        self.wfile.write(f"{size} {os.environ.get('KV')}".encode())
    def log_message(self, *a):
        pass
pids.write_text(f"{os.getpid()} {kid.pid}")
print("listening", flush=True)
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def tearDownModule():
    common.check_left()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def running(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in "ZX"
    except OSError:
        return False


class Service(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}/health"
        (self.d / "server.py").write_text(SERVER)
        self.addCleanup(self.no_strays)  # before the dir goes: a `stop` that fails its test leaves nothing running
        self.seen = []

    def no_strays(self):
        """Ends the recorded pids still running; each is ours by the token its server put into its environment."""
        for pid in self.seen:
            try:
                ours = f"SERVICE_TEST={self.d}".encode() in Path(f"/proc/{pid}/environ").read_bytes()
            except OSError:
                continue
            if ours:
                os.kill(pid, signal.SIGKILL)

    def argv(self, size="8", how="plain"):
        return [sys.executable, "-I", "-S", str(self.d / "server.py"), str(self.port), size, str(self.d / "pids"), how]

    def pids(self):
        now = [int(p) for p in (self.d / "pids").read_text().split()]
        self.seen += now
        return now

    def service(self, argv, url=None, env=None, **kw):
        s = service.Service(argv, url or self.url, env={**os.environ, **(env or {}), "SERVICE_TEST": str(self.d)},
                            **{"timeout": 30, "grace": 3, **kw})
        self.addCleanup(s.stop)  # a second stop does nothing; one that a broken test never reached ends here
        return s

    def test_one_server_per_point_and_gone_after_each(self):
        space, said = {"size": [8, 16], "kv": ["f16", "q8_0"]}, []
        for p in sweep.points(space):
            argv, env = sweep.fill(self.argv("{size}"), {"KV": "{kv}"}, p)
            with self.service(argv, env=env, log=self.d / "log") as s:
                with urllib.request.urlopen(self.url, timeout=5) as r:
                    said.append((r.read().decode(), r.status))
                pids, memory = self.pids(), s.memory()
                self.assertEqual(s.pid, pids[0])
                self.assertTrue(all(map(running, pids)), pids)
            self.assertEqual([p for p in pids if running(p)], [], "the server or its child outlived the point")
            self.assertEqual(s.stopped, {"by": "SIGTERM", "rc": -signal.SIGTERM})
            self.assertGreater(memory["server_rss_kib"][0], 32 << 10)  # it holds 32 MiB
            self.assertGreater(s.ready_s, 0)
        self.assertEqual(said, [("8 f16", 200), ("8 q8_0", 200), ("16 f16", 200), ("16 q8_0", 200)])

    def test_another_server_at_the_address_is_refused(self):
        with self.service(self.argv()):
            before = self.pids()
            with self.assertRaisesRegex(RuntimeError, "another server is there"):
                self.service(self.argv()).start()
            self.assertEqual(self.pids(), before)  # nothing was started
            self.assertTrue(running(before[0]))
        self.assertFalse(running(before[0]))

    def test_a_server_that_dies_or_never_answers_is_an_error_with_its_log(self):
        dies = [sys.executable, "-I", "-S", "-c", "import sys; sys.exit('no such model')"]
        s = self.service(dies, log=self.d / "log")
        with self.assertRaisesRegex(RuntimeError, "ended before it answered; its log ends: no such model"):
            s.start()
        self.assertEqual(s.stopped, {"by": "itself", "rc": 1})
        s = self.service(self.argv(), lambda: False, log=self.d / "log", timeout=1)
        with self.assertRaisesRegex(RuntimeError, "did not answer within 1 s"):
            s.start()
        self.assertFalse(running(s.pid))

    def test_a_server_that_ignores_sigterm_is_killed_and_a_child_left_behind_too(self):
        with self.service(self.argv(how="stubborn"), grace=0.5) as s:
            pids = self.pids()
        self.assertEqual((s.stopped, [p for p in pids if running(p)]), ({"by": "SIGKILL", "rc": -signal.SIGKILL}, []))
        with self.service(self.argv()) as s:
            pids = self.pids()
            os.kill(pids[0], signal.SIGKILL)  # the server crashes in the middle of its point
            end = time.monotonic() + 10
            while running(pids[0]) and time.monotonic() < end:
                time.sleep(0.01)
            with self.assertRaisesRegex(RuntimeError, "is gone"):
                s.memory()
        self.assertEqual((s.stopped, running(pids[1])), ({"by": "itself", "rc": -signal.SIGKILL}, False))


if __name__ == "__main__":
    unittest.main()
