# SPDX-License-Identifier: GPL-3.0-or-later
"""C-19 (T-045): names and paths planted in a HOME, a corpus and a terminal escape go through every writer of the kit;
every file written is then read back, and none of them may hold a planted string or an escape byte."""
import io
import json
import os
import random
import re
import shutil
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

from bench_kit import chunks, clean, cmdbench, corpus, manifest, parity, queue, results, rig, service
from tests import common
from tests.common import REPO, tmpdir

OWNER, DIARY, HOST, MACHINE = "zz-owner-zz", "zz-diary-zz", "zz-host-zz", "0123456789abcdef0123456789abcdee"
PLANTED = (OWNER, DIARY, HOST, MACHINE, "\x1b")
# what sudo writes under `ssh -t` since systemd 257 (0x0-moderation, 2026-10-13)
CONTEXT = f"\x1b]3008;start={MACHINE};machineid={MACHINE};user={OWNER};hostname={HOST};type=elevate\x1b\\"
# every module that writes a file, and where its text is cleaned or why it needs no cleaning
WRITERS = {
    "browserbench": "results.Writer, manifest.write; the --before-run log by clean.file; user.js holds preferences",
    "chunks": "state and verdict",
    "churn": "the fleet layer: text from fleet.run, cleaned there",
    "clean": "the cleaner",
    "cmdbench": "results.Writer, manifest.write",
    "compare": "the selftest's own temp CSVs",
    "corpus": "the record beside a corpus",
    "crosscheck": None,
    "fleet": "the fleet layer: a run's text and the box's log; its own run records stay on the controller",
    "known": "programs and their logs in its own temp dir, removed with it; its rows go to the terminal",
    "manifest": "write",
    "ownership": "write_new: the caller's text, a corpus's record",
    "marker": "a mark in /run/user, removed at the end of the run: no result",
    "parity": "write",
    "probes.frames": "one-byte orders to its own reader process: no file",
    "probes.cmd": "the command's stderr, in the caller's scratch; cmdbench deletes it and stores its first line",
    "probes.ptyprobe": "log",
    "queue": "series.log, summary.json, the step logs",
    "results": "Writer",
    "rig": "a contender's log; the rest is state in the scratch, removed with it",
    "service": "the server's log, by clean.file when the server has ended",
    "sampler": "the box history: numbers only, keyed by whole block devices and network interfaces; no path or name",
    "tools.photon_check": "keys.csv holds numbers, client.log the kit's own client's lines; meta.json by clean.doc and labels.record",
    "tools.public_sync": "the lab's: files of a commit, checked by its own gate",
    "uinput": "a device", "vkbd": "a memory file",
}
WRITES = re.compile(r"\.write(?:_text|_bytes|lines)?\(|open\([^)]*[\"'][rwa]?b?\+?[wa]b?[\"']|os\.write\(")


def tearDownModule():
    common.check_left()


def dirty(root):
    """[(file, planted string)] over every file under `root`, file names included."""
    out = []
    for p in sorted(Path(root).rglob("*")):
        text = str(p.relative_to(root)) + "\n" + (p.read_bytes().decode("utf-8", "replace") if p.is_file() else "")
        out += [(str(p.relative_to(root)), s) for s in PLANTED if s in text]
    return out


class Escapes(unittest.TestCase):
    CASES = (("\x1b[1;31mred\x1b[0m", "red"), ("a\x1b]0;title\x07b", "ab"), ("a" + CONTEXT + "b", "ab"),
             ("\x1b]8;;file:///home/user\x1b\\link\x1b]8;;\x1b\\", "link"), ("\x1bPq#0;1\nsixel\x1b\\x", "x"), ("\x1b_kitty\x1b\\y", "y"),
             ("\x1b(Bz\x1b7\x1b=", "z"), ("caf\u00e9 \u00c2 \u20ac", "caf\u00e9 \u00c2 \u20ac"), ("tab\there\r\nnext\n", "tab\there\r\nnext\n"),
             ("\u009d3008;hostname=h\u009cz", "z"), ("\u009b1mbold", "bold"), ("bell\x07 back\x08 del\x7f", "bell back del"),
             ("a\x1b]2;broken title\nthe log goes on", "a\nthe log goes on"), ("a\x1b]2;cut\x1b[1mb", "ab"), ("a\x1b]2;gone\x18b", "ab"),
             ("end\x1b", "end"), ("end\x1b[12", "end"), ("end\x1b]3008;machineid=1", "end"), ("\x1b[1\u00e9", "\u00e9"),
             ("\x1b\x1b[1mx", "x"), ("\x1b[38;2;1;2;3mq\x1b[?25l", "q"))

    def test_two_removals_join_no_new_escape(self):
        for raw in (b"\xc2\x00\x9b2J", b"\xc2\x1b[m\x9b2J", b"\xc2\xc2\x00\x9b\x9b2J", b"\xc2\x1b]0;t\x07\x00\x9b2J"):
            self.assertEqual(clean.escapes(raw), b"2J", raw)
            f = clean.Escapes()
            self.assertEqual(b"".join(f.feed(bytes((b,))) for b in raw), b"2J", raw)

    def test_each_kind_of_sequence(self):
        for raw, want in self.CASES:
            self.assertEqual(clean.escapes(raw), want, repr(raw))
            self.assertEqual(clean.escapes(clean.escapes(raw)), want, repr(raw))  # a second pass changes nothing

    def test_a_stream_cut_anywhere_reads_the_same(self):
        rng, parts = random.Random(1), [c.encode() for c, _ in self.CASES] + [b"\x1b", b"]", b"[", b"\\", b"\x07", b"\n", b"\xc2", b"x", b"\x9b", b"\x00", b"\x1b[m", b" "]
        for case in range(3000):
            raw = b"".join(rng.choice(parts) for _ in range(rng.randint(1, 8)))
            whole = clean.Escapes()
            want = whole.feed(raw)
            self.assertNotIn(b"\x1b", want, raw)
            self.assertIsNone(clean.C1.search(want), raw)
            self.assertIsNone(clean.C1.search(clean.escapes(raw)), raw)
            self.assertEqual(clean.escapes(clean.escapes(raw)), clean.escapes(raw), raw)
            cut, got, at = clean.Escapes(), b"", 0
            while at < len(raw):
                n = rng.randint(1, 5)
                got, at = got + cut.feed(raw[at:at + n]), at + n
            self.assertEqual((got, cut.half, cut.open), (want, whole.half, whole.open), raw)

    def test_a_long_string_sequence_is_not_kept(self):
        f = clean.Escapes()
        self.assertEqual(f.feed(b"a\x1b]3008;"), b"a")
        for _ in range(100):
            self.assertEqual(f.feed(MACHINE.encode() * 100), b"")
        self.assertLess(len(f.open), 8)
        self.assertEqual(f.feed(b"\x07b"), b"b")


class Privacy(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        self.home, self.diary, self.out = self.d / OWNER, self.d / DIARY, self.d / "out"
        for p in (self.home, self.diary, self.out):
            p.mkdir()
        (self.diary / "a.txt").write_text("dear diary\n")
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.noisy = f"printf '%s\\n' '{CONTEXT}hello from {self.home}/x'; cat {self.diary}/none >&2; cat {self.home}/none >&2"

    def test_every_module_that_writes_is_listed(self):
        found = set()
        for p in (REPO / "bench_kit").rglob("*.py"):
            if WRITES.search(p.read_text()):
                found.add(".".join(p.relative_to(REPO / "bench_kit").with_suffix("").parts))
        for p in (REPO / "tools").glob("*.py"):
            if WRITES.search(p.read_text()):
                found.add(f"tools.{p.stem}")
        self.assertEqual(found - set(WRITERS), set(), "a module writes files and this test does not know it")

    def test_the_box_is_named_by_a_label_only(self):
        """The host's own name is read in one place, manifest.static, where a caller can give a label or leave it out."""
        reads = re.compile(r"platform\.node\(|gethostname\(|/etc/hostname|uname\(\)\.nodename|HOSTNAME")
        found = {p.name for top in ("bench_kit", "tools") for p in (REPO / top).rglob("*.py") if reads.search(p.read_text())}
        self.assertLessEqual(found, {"manifest.py", "fleet.py", "status.py"})

    def test_the_scan_finds_a_dirty_file(self):
        (self.out / "x.log").write_text(f"{CONTEXT}{self.diary}")
        self.assertEqual({s for _, s in dirty(self.out)}, set(PLANTED))

    def test_no_planted_string_in_any_output(self):
        quiet = mock.patch("sys.stdout", io.StringIO())
        quiet.start()
        self.addCleanup(quiet.stop)

        # queue: its file in HOME, a noisy step, a noisy command beside it, a private path in argv and in a note
        (self.home / "q.toml").write_text(
            f'[queue]\nname = "q"\nlog = "{self.out / "queue"}"\nalongside = ["sh", "-c", {json.dumps(self.noisy + "; sleep 20")}]\n'
            f'redact = {{ "{self.diary}" = "corpus:real" }}\n'
            f'[[step]]\nname = "noisy"\ndir = "{self.home}"\nargv = ["sh", "-c", {json.dumps(self.noisy + "; echo done > made.txt")}]\n'
            f'outputs = ["*.txt"]\n[[step]]\nname = "reads"\ndir = "."\nargv = ["cat", "{self.diary}/a.txt"]\n')
        self.assertEqual(queue.main([str(self.home / "q.toml")]), 0)
        log = (self.out / "queue" / "noisy.log").read_text()
        self.assertIn("hello from ~/x", log)
        self.assertIn("<corpus:real>/none", log)
        summary = json.loads((self.out / "queue" / "summary.json").read_text())
        self.assertEqual((summary["file"], summary["steps"][0]["dir"], summary["steps"][1]["argv"]),
                         ("~/q.toml", "~", ["cat", "<corpus:real>/a.txt"]))
        self.assertTrue((self.out / "queue" / "noisy.alongside").read_text().startswith("hello from ~/x"))

        # cmdbench, results.Writer, manifest: a contender whose error line names the private corpus
        bad = cmdbench.Contender("bad", lambda w, c: ["sh", "-c", f"printf '{CONTEXT}' >&2; cat {c}/none"], "1")
        path = cmdbench.run([bad], self.diary, "real", 1, self.out / "cmd" / "x.csv", REPO, log=lambda *_: None, floor_n=0, monitor=False,
                            header={"note": f"from {self.home}\nand more"}, argv=["bench.py", "--corpus", str(self.diary)])
        _, rows = results.load(path)
        self.assertIn("<corpus:real>/none", rows[0]["note"])
        manifest.write(self.out / "m.csv", {"host": "label", "command": [str(self.home)]}, "", {"top": [CONTEXT]}, {"at": str(self.home)},
                       packages=False)

        # chunks: the command, the results dir and the run's note under HOME; parity over its CSVs
        results.write_long([{"contender": "a", "condition": "w", "metric": "m", "unit": "ms", "run": i, "value": 5, "valid": "yes",
                             "note": CONTEXT} for i in range(5)], self.home / "long.csv", {"made": str(self.home)})
        (self.home / "fake.py").write_text(
            "import shutil, sys\nshutil.copy(sys.argv[1], f'{sys.argv[2]}/2026-x-' + sys.argv[sys.argv.index('--tag') + 1] + '.csv')\n")
        (self.home / "m.toml").write_text(
            f'[t]\nnote = "runs in {self.home}"\ncommand = ["{sys.executable}", "-I", "{self.home}/fake.py", "{self.home}/long.csv", '
            f'"{self.home}"]\nchecks = false\n[[t.chunk]]\nid = "A"\n[[t.chunk]]\nid = "B"\n'
            '[[t.chunk]]\nid = "AvB"\ncompare = { a = ["A"], b = ["B"] }\n')
        self.assertEqual(chunks.main(["--matrix", str(self.home / "m.toml"), "--results", str(self.home), "--run", "t"]), 0)
        for name in ("t.state.json", "t.verdict.md", "long.csv"):
            shutil.copy(self.home / name, self.out / name)
        pairs = [([self.home / "2026-x-t-A.csv"], [self.home / "2026-x-t-B.csv"])]
        parity.write(parity.verdict(pairs), pairs, (), [f"compared in {self.home}{CONTEXT}"], self.out / "parity")

        corpus.build(self.out, "copied", {"real": (str(self.diary), lambda p: True, 1 << 20)}, out=lambda *_: None)
        shutil.rmtree(self.out / "copied")  # the copy is the corpus itself; its record is the kit's output

        # a contender's log, through the rig
        r = rig.Rig("kittest-private", self.d / "scratch", redact={str(self.diary): "corpus:real"})
        p = r.spawn_contender(["sh", "-c", self.noisy], r.env_for("x"), no_net=False, log_path=self.out / "contender.log")
        p.wait(timeout=10)
        r.stop_contender(p)
        self.assertIn("hello from ~/x", (self.out / "contender.log").read_text())

        # a server's log, and the error of one that never answered
        log, hidden = self.out / "server.log", {str(self.diary): "corpus:real"}
        with service.Service(["sh", "-c", f"{self.noisy}; exec sleep 60"], lambda: log.is_file() and b"none" in log.read_bytes(), log=log,
                             redact=hidden):
            pass
        self.assertIn("hello from ~/x", log.read_text())
        self.assertIn("<corpus:real>/none", log.read_text())
        with self.assertRaises(RuntimeError) as e:
            service.Service(["sh", "-c", self.noisy], lambda: False, log=self.out / "server2.log", redact=hidden).start()
        self.assertIn("hello from ~/x", str(e.exception))
        self.assertEqual([s for s in PLANTED if s in str(e.exception)], [])

        from bench_kit import browserbench
        url = f"http://127.0.0.1:1/{DIARY}"
        browserbench._before(f"printf '%s\\n' '{CONTEXT}'; cat {self.home}/none; echo {url}", self.out / "before.log", [url])
        self.assertIn("<redacted>", (self.out / "before.log").read_text())

        files = [p for p in self.out.rglob("*") if p.is_file()]
        self.assertGreaterEqual(len(files), 19, files)
        self.assertEqual(dirty(self.out), [])

    def test_a_terminal_log(self):
        try:
            from bench_kit.probes import ptyprobe
        except ImportError as e:
            self.skipTest(str(e))
        with open(self.out / "tui.log", "wb") as log:
            raw = io.BytesIO()
            probe = ptyprobe.PtyProbe(["sh", "-c", f"printf '\\033[31m%s\\033[0mred\\n' '{CONTEXT}'"], {"PATH": os.environ["PATH"]}, log=log,
                                      raw_log=raw)
            try:
                probe.wait_exit(10)
            finally:
                probe.close()
        self.assertEqual((self.out / "tui.log").read_text().strip(), "red")
        self.assertIn(CONTEXT.encode(), raw.getvalue())  # every byte, for the caller who asks
        self.assertEqual(dirty(self.out), [])

    def test_the_last_output_before_the_exit_is_kept(self):
        # 2026-12-17, on a notebook: `close` right after the exit dropped what the reader had not read yet, 5 times of 20
        try:
            from bench_kit.probes import ptyprobe
        except ImportError as e:
            self.skipTest(str(e))

        class Slow(io.BytesIO):
            def write(self, data):
                time.sleep(0.2)  # the reader is busy here while the program writes its last line and ends
                return super().write(data)

        log = Slow()
        probe = ptyprobe.PtyProbe(["sh", "-c", "echo first; sleep 0.05; echo last"], {"PATH": os.environ["PATH"]}, log=log)
        self.assertTrue(probe.wait_exit(10))
        probe.close()
        self.assertEqual(log.getvalue().split(), [b"first", b"last"])
        self.assertIn("last", "\n".join(probe.screen.display))

    def test_a_log_keeps_its_inode_mode_and_time(self):
        f = self.out / "a.log"
        f.write_text(f"{self.home}/x {CONTEXT}\n" * 3)
        os.utime(f, (1000, 1000))
        was = f.stat()
        self.assertTrue(clean.file(f))
        now = f.stat()
        self.assertEqual((now.st_ino, now.st_mode, now.st_mtime), (was.st_ino, was.st_mode, 1000))
        self.assertEqual(f.read_text(), "~/x \n" * 3)
        self.assertFalse(clean.file(f))  # clean already: not written again

    def test_a_queues_redact_map_is_checked(self):
        for bad in ('"x"', '{ "rel/path" = "x" }', '{ "/p" = 3 }', '{ "/p" = "" }'):
            (self.d / "q.toml").write_text(f'[queue]\nname = "q"\nlog = "l"\nredact = {bad}\n[[step]]\nname = "a"\ndir = "."\nargv = ["true"]\n')
            with self.assertRaisesRegex(ValueError, "redact must map"):
                queue.load(self.d / "q.toml")


if __name__ == "__main__":
    unittest.main()
