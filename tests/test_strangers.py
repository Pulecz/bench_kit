# SPDX-License-Identifier: GPL-3.0-or-later
"""What another user of the box, a tested tree or a package can put in the kit's way: a directory in /tmp, a link, a file
name, a manifest, a git config (journal 0240). Each case is planted for real and must change nothing it should not."""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from bench_kit import browserbench, clean, cmdbench, compare, corpus, crosscheck, loadcheck, manifest, marker, parity, preflight, queue, report
from bench_kit import results, rig, service, vkbd
from bench_kit.probes import cmd as command
from tests import common
from tests.common import REPO, tmpdir


def tearDownModule():
    common.check_left()


class Planted(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)

    def rig(self, name):
        r = rig.Rig(name, self.d / "scratch")
        r.scratch.mkdir(parents=True)
        (r.scratch / rig.SENTINEL).write_text("")
        return r

    def test_a_link_or_an_open_directory_is_no_runtime_dir(self):
        r = self.rig("kittest-own")
        there = self.d / "elsewhere"
        there.mkdir(mode=0o700)
        (there / "kept").write_text("x")
        os.symlink(there, r.rt)
        self.addCleanup(r.rt.unlink)
        for call in (lambda: r.up(dbus=False), r.down):
            with self.assertRaisesRegex(SystemExit, "is not this rig's"):
                call()
        self.assertEqual([p.name for p in there.iterdir()], ["kept"])
        s = rig.Rig("kittest-open", self.d / "scratch")
        s.rt.mkdir()
        s.rt.chmod(0o777)
        self.addCleanup(s.rt.rmdir)
        with self.assertRaisesRegex(SystemExit, "nobody else can open"):
            s.up(dbus=False)

    def test_a_socket_names_no_pid_to_kill(self):
        """A leftover socket's number may be another sway's by now: the owner's desktop."""
        shutil.copy(shutil.which("sleep"), self.d / "sway")
        other = subprocess.Popen([str(self.d / "sway"), "60"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.assertTrue(rig.wait_for(lambda: rig.comm(other.pid) == "sway", 5))
        r = self.rig("kittest-sock")
        self.addCleanup(shutil.rmtree, r.rt, ignore_errors=True)
        r.rt.mkdir(mode=0o700)
        (r.rt / f"sway-ipc.{os.getuid()}.{other.pid}.sock").write_text("")
        self.assertEqual(r.sway_pids(), [])
        self.assertEqual(r.down(), 0)
        self.assertIsNone(other.poll(), "a sway that is not the rig's must live")
        self.assertFalse(r.rt.exists())

    def test_env_is_safe_to_eval(self):
        odd = f"it's; touch {self.d / 'ran'} #$(touch {self.d / 'ran2'})\n\"end"
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"ODD": odd, "BASH_FUNC_x%%": f"() {{ touch {self.d / 'ran3'}; }}"}), \
                contextlib.redirect_stdout(out):
            rig.main(["env", "--project", "kittest-env", "--scratch", str(self.d / "scratch")])
        got = subprocess.run(["sh", "-c", 'eval "$1"; printf %s "$ODD"', "sh", out.getvalue()], capture_output=True, text=True,
                             env={"PATH": os.environ["PATH"]})
        self.assertEqual((got.stdout, got.stderr), (odd, ""))
        self.assertEqual([p.name for p in self.d.glob("ran*")], [])

    def test_a_credential_reaches_no_contender(self):
        held = {"GITHUB_TOKEN": "a", "MY_API_KEY": "b", "DB_PASSWORD": "c", "AWS_SECRET_ACCESS_KEY": "d", "X_SESSION_COOKIE": "e",
                "HTTPS_PROXY": "http://me:pw@proxy:3128", "npm_config__auth": "f"}
        passed = {"LANG": "C.UTF-8", "MANGOHUD": "0", "NO_PROXY": "http://localhost:80", "GIT_AUTHOR_NAME": "x", "KEYBOARD": "us",
                  "MONKEY": "1"}
        r = self.rig("kittest-cred")
        with mock.patch.dict(os.environ, {**held, **passed}):
            env = r.env_for("x", fresh=True)
        self.assertEqual({k for k in held if k in env}, set())
        self.assertEqual({k: env.get(k) for k in passed}, passed)
        self.assertLessEqual(set(held), set(r.held_back))
        self.assertEqual(env[rig.TOKEN], str(r.rt))

    def test_a_layers_switch_sets_no_other_variable(self):
        fake = self.d / "layers"
        fake.mkdir()
        for n, (name, switch) in enumerate((("A", {"LD_PRELOAD": "/x.so"}), ("B", {"HOME": "/", "DISABLE_B": "1"}),
                                            ("C", {"DISABLE_C": "1"}), ("D", {"DISABLE_D": "1\0"}))):
            (fake / f"{n}.json").write_text(json.dumps({"layer": {"name": name, "disable_environment": switch}}))
        r = self.rig("kittest-vkenv")
        with mock.patch.dict(os.environ, {"VK_IMPLICIT_LAYER_PATH": str(fake)}):
            env = r.env_for("x", fresh=True)
        self.assertNotIn("LD_PRELOAD", env)
        self.assertEqual(env["HOME"], str(r.scratch / "home" / "x"))
        self.assertEqual({k: env.get(k) for k in ("DISABLE_B", "DISABLE_C", "DISABLE_D")}, {"DISABLE_B": None, "DISABLE_C": "1", "DISABLE_D": None})
        self.assertEqual(r.vk_layers["off"], {"C": "DISABLE_C=1"})
        self.assertEqual(r.vk_layers["switch refused"], {"A": "LD_PRELOAD", "B": "HOME DISABLE_B", "D": "DISABLE_D"})

    def test_the_tested_trees_git_config_runs_nothing(self):
        repo = self.d / "tree"
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org", *a],  # noqa: E731
                                        check=True, capture_output=True)
        git("init", "-q")
        (repo / "a.txt").write_text("one\n")
        (repo / ".gitattributes").write_text("*.txt filter=odd\n")
        git("add", ".")
        git("commit", "-q", "-m", "first")
        for key, name in (("core.fsmonitor", "monitor"), ("filter.odd.clean", "clean"), ("gpg.program", "gpg")):
            script = self.d / f"{name}.sh"
            script.write_text(f"#!/bin/sh\ntouch {self.d}/ran-{name}\ncat\n")
            script.chmod(0o755)
            git("config", key, str(script))
        git("config", "log.showSignature", "true")
        (repo / "a.txt").write_text("two\n")
        got = manifest.repo_state(repo)
        self.assertEqual([p.name for p in self.d.glob("ran-*")], [])
        self.assertTrue(got["describe"].endswith("-dirty"), got)
        self.assertEqual([line.split() for line in got["status_short"]], [["M", "a.txt"]])
        self.assertEqual(len(got["log"]), 1)


class Files(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)

    def test_an_id_is_one_directory_name(self):
        """The work dir of an id is deleted after its launch, so an id must not lead out of the scratch."""
        (self.d / "corpus").mkdir()
        (self.d / "corpus" / "f").write_text("x")
        victim = self.d / "v-1"
        victim.mkdir()
        (victim / "kept").write_text("x")
        for cid in ("../../v", "a/b", "", "a\0b"):
            with self.assertRaisesRegex(SystemExit, "an id names a directory"):
                cmdbench.run([cmdbench.Contender(cid, lambda w, c: ["true"], "1")], self.d / "corpus", "c", 1, self.d / "out" / "x.csv",
                             REPO, log=lambda *_: None, floor_n=0, monitor=False)
        self.assertTrue((victim / "kept").is_file())

    def test_only_a_mark_is_removed_as_a_stale_mark(self):
        marks = self.d / "marks"
        marks.mkdir(mode=0o700)
        (marks / "package.json").write_text('{"name": "x"}')
        (marks / "list.json").write_text("[1]")
        (marks / "broken.json").write_text("{")
        (marks / "stale.json").write_text(json.dumps({"kind": "busy", "project": "p", "what": "w", "pid": 1, "start_time": -1, "boot_id": "x"}))
        with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(marks)}):
            gone = []
            self.assertEqual(marker.live(stale=gone), [])
            self.assertEqual(gone, ["stale.json"])
            self.assertEqual(sorted(p.name for p in marks.iterdir()), ["broken.json", "list.json", "package.json"])
            marks.chmod(0o777)
            with self.assertRaisesRegex(SystemExit, "nobody else can write to"):
                marker.live()

    def test_a_mark_holds_no_argument(self):
        marks = self.d / "marks"
        script = self.d / "job.py"
        script.write_text(f"import pathlib, shutil\nfor p in pathlib.Path({str(marks)!r}).glob('*.json'):\n    shutil.copy(p, {str(self.d / 'seen')!r})\n")
        with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(marks)}):
            for cmd, what in ((["env", "TOKEN=hunter2", sys.executable, "-I", str(script)], "env"),
                              ([sys.executable, "-I", str(script), "--password", "hunter2"], f"{Path(sys.executable).name} job.py")):
                self.assertEqual(marker.busy_main(["--project", "p", "--", *cmd]), 0)
                self.assertEqual(json.loads((self.d / "seen").read_text())["what"], what)

    def test_a_corpus_goes_through_no_link(self):
        src = self.d / "src"
        src.mkdir()
        (src / "f").write_text("x")
        spec = {"s": (src, lambda p: True, 0)}
        victim = self.d / "victim"
        victim.write_text("mine")
        build = lambda dest, name="c1": corpus.build(dest, name, spec, out=lambda *_: None)  # noqa: E731
        out = self.d / "out"
        out.mkdir()
        os.symlink(victim, out / "c1.json")
        build(out)
        self.assertEqual(victim.read_text(), "mine")
        self.assertFalse((out / "c1.json").is_symlink())
        self.assertEqual(json.loads((out / "c1.json").read_text())["files"], 1)
        os.symlink(out, self.d / "link")
        (self.d / "open").mkdir()
        (self.d / "open").chmod(0o777)
        (self.d / "open" / "below").mkdir()
        os.symlink(self.d / "elsewhere", out / "c2")
        for dest, name, why in ((self.d / "link", "c1", "no link"), (self.d / "open", "c1", "nobody else can write"),
                                (self.d / "open" / "below", "c1", "another user can change"), (out, "c2", "is a link"),
                                (out, "../c1", "no name for a directory")):
            with self.assertRaisesRegex(SystemExit, why):
                build(dest, name)
        self.assertEqual(sorted(p.name for p in (self.d / "open").iterdir()), ["below"])
        build(self.d / "new" / "deep")  # made by the kit, closed to others whatever the umask

    def test_a_log_is_its_owners_until_it_is_clean(self):
        log = self.d / "q"
        (self.d / "q.toml").write_text(
            f'[queue]\nname = "q"\nlog = "{log}"\nalongside = ["sleep", "20"]\n[[step]]\nname = "a"\ndir = "."\n'
            f'argv = ["sh", "-c", "stat -c %a {log} {log}/a.log {log}/a.alongside {log}/series.log > {self.d}/modes"]\n')
        self.assertEqual(queue.main([str(self.d / "q.toml")]), 0)
        self.assertEqual((self.d / "modes").read_text().split(), ["700", "600", "600", "600"])
        mode = lambda p: oct(p.stat().st_mode & 0o777)  # noqa: E731
        server = self.d / "server.log"
        server.write_text("the last run's\n")  # one of an older version, open to all
        with service.Service(["sh", "-c", "echo up; exec sleep 60"], lambda: server.is_file() and b"up" in server.read_bytes(), log=server):
            self.assertEqual(mode(server), "0o600")
        r = rig.Rig("kittest-log", self.d / "scratch")
        r.scratch.mkdir(parents=True)
        (r.scratch / rig.SENTINEL).write_text("")
        p = r.spawn_contender(["sleep", "30"], r.env_for("x"), no_net=False, log_path=self.d / "contender.log")
        self.assertEqual(mode(self.d / "contender.log"), "0o600")
        r.stop_contender(p)

    def test_a_private_page_in_every_form(self):
        long, short = "http://Host.Example:1/my notes/d\u00e9j\u00e0?q=a b&n=1#top one", "http://Host.Example:1/my notes"
        said = ("goto http://host.example:1/my%20notes/d%C3%A9j%C3%A0?q=a%20b&n=1#top%20one failed; http://Host.Example:1/my notes gone; "
                "GET /my%20notes/d%C3%A9j%C3%A0?q=a%20b&n=1 ; query q=a%20b&n=1")
        for urls in ([short, long], [long, short]):
            got = browserbench._redacted(said, urls)
            for part in ("notes", "d%C3", "d\u00e9j", "q=a", "n=1", "top"):
                self.assertNotIn(part, got)
        self.assertEqual(browserbench._redacted("a / b", ["http://h/"]), "a / b")

    def test_a_corpus_path_in_every_form(self):
        """Given through a link, and as a relative path: the record's argv names neither."""
        real = self.d / "real-name"
        real.mkdir()
        (real / "f").write_text("x")
        os.symlink(real, self.d / "secret-link")
        was = os.getcwd()
        self.addCleanup(os.chdir, was)
        os.chdir(self.d)
        (self.d / "sub").mkdir()
        for n, given in enumerate((self.d / "secret-link", "sub/../secret-link")):
            path = cmdbench.run([cmdbench.Contender("bad", lambda w, c: ["sh", "-c", f"cat {given}/none"], "1")], given, "c", 1,
                                self.d / "out" / f"{n}.csv", REPO, log=lambda *_: None, floor_n=0, monitor=False, argv=["bench", str(given)])
            for f in (path, path.with_suffix(".manifest.json")):
                self.assertNotIn("secret-link", f.read_text(), f.name)
                self.assertNotIn("real-name", f.read_text(), f.name)

    def test_the_kernels_command_line(self):
        line = ("BOOT_IMAGE=/vmlinuz root=UUID=11-22 rw resume=/dev/mapper/swap cryptdevice=UUID=33:root rd.luks.name=44=home ip=10.0.0.1::x "
                "mitigations=off amdgpu.ppfeaturemask=0xffff quiet secretword isolcpus=2-7 video=DP-1:1920x1080@60 loglevel=$(x)")
        got = manifest.kernel_words(line).split()
        self.assertEqual(got, ["BOOT_IMAGE=<redacted>", "root=<redacted>", "rw", "resume=<redacted>", "cryptdevice=<redacted>",
                               "rd.luks.name=<redacted>", "ip=<redacted>", "mitigations=off", "amdgpu.ppfeaturemask=0xffff", "quiet", "<redacted>",
                               "isolcpus=2-7", "video=DP-1:1920x1080@60", "loglevel=<redacted>"])


TITLE = "\x1b]0;taken\x07"  # sets the terminal's title; the same as a C1 control below
C1 = "\u009d0;taken\u009c"


class Text(unittest.TestCase):
    """A file, a process name, a note: words from anywhere, printed, put into a table and compared."""

    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)

    def csv(self, name, values, contender="a", metric="m", note="", manifest_of=None):
        path = self.d / name
        rows = "".join(f'"{contender}",1,warm,"{metric}",ms,{i},{v},yes,"{note}"\n' for i, v in enumerate(values, 1))
        path.write_text(f"# made{TITLE}: by{TITLE}\n" + ",".join(results.FIELDS) + "\n" + rows)
        if manifest_of is not None:
            path.with_suffix(".manifest.json").write_text(json.dumps(manifest_of))
        return str(path)

    def said(self, call):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            call()
        got = out.getvalue() + err.getvalue()
        self.assertTrue(got.strip())
        self.assertIsNone(re.search("[\x00-\x08\x0b-\x1f\x7f-\x9f]", got), repr(got))
        self.assertNotIn("taken", got)
        return got

    def test_no_command_line_tool_prints_an_escape(self):
        odd = {"contender": f"a{TITLE}b", "metric": f"m{C1}n", "note": f"n{TITLE}"}
        man = {"kind": "gui", "rig": {"kind": f"x{TITLE}"}, "tested": {"version": f"1{C1}"}}
        a, b = self.csv("a.csv", [1, 1, 1, 1, 1], manifest_of=man, **odd), self.csv("b.csv", [9, 9, 9, 9, 9], manifest_of={**man, "host": f"h{TITLE}"}, **odd)
        for call in (lambda: compare.main([a, "--", b]), lambda: parity.main([a, "--", b]), lambda: report.main([a, b]),
                     lambda: manifest.main(["--diff", a.replace(".csv", ".manifest.json"), b.replace(".csv", ".manifest.json")])):
            self.said(call)
        # a queue's log dir whose summary names a step that way
        q = self.d / "q"
        q.mkdir()
        (q / "series.log").write_text(f"2026-01-01 00:00:00 start x{TITLE}\n")
        (q / "summary.json").write_text(json.dumps({"queue": "q", "steps": [{"name": f"x{TITLE}", "rc": 0, "start": "2026-01-01 00:00:00",
                                                                             "end": "2026-01-01 00:00:09"}]}))
        self.said(lambda: crosscheck.main([str(q)]))
        self.said(lambda: preflight.report([preflight.Check("hogs", False, "fail", f"hog: x{TITLE} 90%", "close it")]))
        chk = {"load": ["1", "1", "1"], "foreign_own_l3": 9.0, "own_l3": "0-7", "top_foreign": [f"x{TITLE} 90%"]}
        self.said(lambda: rig.log(loadcheck.text(chk)))
        (self.d / "marks").mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(self.d / "marks")}):
            marker.put("busy", f"p{TITLE}", "w", pid=os.getppid(), name="x")
            doc = json.loads((self.d / "marks" / "x.json").read_text())
            with mock.patch.object(marker, "live", lambda *a, **k: [doc]):
                self.said(lambda: marker.main([]))

    def test_every_module_prints_through_say(self):
        """A bare print is allowed where the text is the kit's own: a protocol line of a probe's process, a program's source."""
        own = {"clean.py", "known.py", "labels.py", "box_requires.py"}
        found = [f"{p.name}:{n}" for p in sorted((REPO / "bench_kit").glob("*.py")) if p.name not in own
                 for n, line in enumerate(p.read_text().splitlines(), 1)
                 if re.search(r"(^|[^.\w`])print\(|=print\b", line) and "shlex.quote" not in line and not line.strip().startswith(("#", '"'))]
        self.assertEqual(found, [])

    def test_a_cell_forges_no_row(self):
        path = self.csv("a.csv", [1, 2, 3], contender="x | y\n| forged | 9 |", metric="a|b", manifest_of={"kind": "cli"})
        out = []
        report.table([path], out=out.append)
        self.assertEqual(out, ["| contender | condition | n | a\\|b |", "|---|---|---|---|", "| x \\| y \\| forged \\| 9 \\| | warm | 3 | 2.000 |"])

    def test_a_long_note_or_plain_text_is_untouched(self):
        self.assertEqual(clean.cell("plain \u00e9"), "plain \u00e9")
        out = io.StringIO()
        clean.say("tab\there \u20ac\nnext", file=out)
        self.assertEqual(out.getvalue(), "tab\there \u20ac\nnext\n")

    def test_half_a_letter_ends_no_run(self):
        """A file name that is no UTF-8, and half of a surrogate pair out of a JSON file."""
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        clean.say("name \udcff, pair \ud800", file=out)
        out.flush()
        self.assertEqual(out.buffer.getvalue(), b"name ?, pair ?\n")
        self.assertEqual(clean.doc({"n": "a\ud800b\x1b[1m"}, []), {"n": "a?b"})

    def test_the_log_names_no_corpus_path(self):
        (self.d / "diary").mkdir()
        (self.d / "diary" / "f").write_text("x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cmdbench.run([cmdbench.Contender("bad", lambda w, c: ["cat", f"{c}/none"], "1")], self.d / "diary", "real", 1,
                         self.d / "x.csv", REPO, floor_n=0, monitor=False)
        self.assertIn("INVALID: exit 1: cat: '?<corpus:real>/none", out.getvalue().replace("cat: <", "cat: '?<").replace("cat: '<", "cat: '?<"))
        self.assertNotIn("diary", out.getvalue())

    def test_no_number_is_no_pass(self):
        good = self.csv("good.csv", [10, 10, 10, 10, 10])
        for bad in ("nan", "inf", "-inf", "NaN"):
            r = compare.report([self.csv("bad.csv", [bad] * 5)], [good])
            self.assertEqual((r["status"], r["comparable"]), ("NOT COMPARABLE", 0), bad)
            self.assertIn("invalid", r["text"])
        r = compare.report([self.csv("some.csv", ["nan", 20, 20, 20, 20, 20])], [good])
        self.assertEqual(r["status"], "FAIL")  # the row without a number is left out, the rest is judged
        with self.assertRaises(ValueError):
            compare.report([self.csv("word.csv", ["fast"] * 5)], [good])

    def test_a_binary_that_claims_too_much(self):
        def elf(name, table_size=None, text_size=None):
            names = b"\0.shstrtab\0.comment\0"
            sections = [struct.pack("<2I4Q2I2Q", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
                        struct.pack("<2I4Q2I2Q", 1, 3, 0, 0, 64, table_size or len(names), 0, 0, 0, 0),
                        struct.pack("<2I4Q2I2Q", 11, 1, 0, 0, 64 + len(names), text_size or 4, 0, 0, 0, 0)]
            head = bytearray(64)
            head[:6] = b"\x7fELF\x02\x01"
            struct.pack_into("<Q", head, 0x28, 64 + len(names) + 4)
            struct.pack_into("<3H", head, 0x3A, 64, 3, 1)
            (self.d / name).write_bytes(bytes(head) + names + b"GCC\0" + b"".join(sections))
            return self.d / name
        self.assertEqual(manifest.compilers(elf("fine")), ["GCC"])
        self.assertEqual(manifest.compilers(elf("table", table_size=1 << 50)), [])
        self.assertEqual(manifest.compilers(elf("text", text_size=1 << 50)), [])
        sparse = elf("sparse", text_size=1 << 33)
        os.truncate(sparse, 1 << 34)  # a hole: no disk behind it
        self.assertEqual(manifest.compilers(sparse), [])

    def test_a_run_without_a_record_is_not_publishable(self):
        for name, man, blind in (("none.csv", None, True), ("gui.csv", {"kind": "gui"}, True), ("list.csv", [1], True), ("half.csv", {"kind": "gui", "rig": {"name": "x"}}, True),
                                 ("cli.csv", {"kind": "cli"}, False), ("rig.csv", {"kind": "gui", "rig": "display"}, False),
                                 ("local.csv", {"kind": "gui", "profile": {"publish": "local"}}, False)):
            out = []
            report.table([self.csv(name, [1, 2, 3], manifest_of=man)], out=out.append)
            self.assertEqual(out[0].startswith(f"NOT PUBLISHABLE: no manifest, or one that names no rig, beside {name}"), blind, (name, out[0]))


GOOD = {"supported": [], "ttfb": 1.0, "response_end": 1.5, "dcl": 2.0, "load": 3.0, "marks": {}}


class Pages(unittest.TestCase):
    """A page that hangs or lies is an invalid run; the batch goes on. (Both real browsers: docs/evidence/0240-*.txt.)"""

    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)

    def bench(self, drivers, *pages):
        with mock.patch.object(browserbench, "DRIVERS", drivers), contextlib.redirect_stdout(io.StringIO()) as said:
            rc = browserbench.main([*(x for p in pages for x in ("--page", f"{p}=http://h/{p}")), "--engines", "chromium", "--runs", "2",
                                    "--timeout", "0.2", "--out", str(self.d / "r.csv"), "--no-monitor", "--repo", str(REPO)])
        self.assertEqual(rc, 0)
        rows = {(r["condition"], r["run"]): (r["valid"], r["note"]) for r in results.load(self.d / "r.csv")[1] if r["metric"] == "ttfb_ms"}
        return rows, said.getvalue()

    def test_a_page_that_lies_is_one_invalid_run(self):
        answers = {"good": GOOD, "text": {**GOOD, "ttfb": "x"}, "list": [1], "true": {**GOOD, "load": True}, "marks": {**GOOD, "marks": 3},
                   "nan": {**GOOD, "dcl": float("nan")}}

        class Fake:
            version = "fake 1"
            run = staticmethod(lambda url, collect, timeout: (answers[url.rsplit("/", 1)[1]], 4.0))
            close = staticmethod(lambda: None)
        rows, _ = self.bench({"chromium": Fake}, *answers)
        for page in answers:
            for run in "12":
                self.assertEqual(rows[(page, run)][0], "yes" if page == "good" else "no", (page, run))

    def test_a_page_that_hangs_gets_a_new_browser(self):
        """Playwright's own `evaluate` waits for ever; the driver's limit, and the sandbox Playwright leaves out unless asked."""
        launched, closed = [], []

        def async_api():
            async def nothing(*a, **k):
                return None

            async def evaluate(url, script):
                if url[0].endswith("hang"):
                    await asyncio.Event().wait()
                return json.dumps(GOOD)

            async def new_page():
                url = [""]

                async def goto(to, **k):
                    url[0] = to
                return types.SimpleNamespace(goto=goto, evaluate=lambda script: evaluate(url, script))

            async def new_context(**k):
                return types.SimpleNamespace(add_init_script=nothing, new_page=new_page, close=nothing)

            async def close():
                closed.append(1)

            async def launch(**k):
                launched.append(k)
                return types.SimpleNamespace(version="1", new_context=new_context, close=close)

            async def start():
                return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=launch), stop=nothing)
            return types.SimpleNamespace(start=start)
        fake = {"playwright": types.ModuleType("playwright"), "playwright.async_api": types.SimpleNamespace(async_playwright=async_api)}
        with mock.patch.dict(sys.modules, fake), mock.patch.object(browserbench, "SPARE_S", 0.2, create=True):
            rows, said = self.bench({"chromium": browserbench.Chromium}, "a", "hang", "b")
        self.assertEqual([rows[(p, r)][0] for r in "12" for p in ("a", "hang", "b")], ["yes", "no", "yes"] * 2)
        self.assertIn("no answer within 0.4 s", rows[("hang", "1")][1])
        self.assertEqual((len(launched), len(closed)), (3, 3))  # the first, and one after each run that hung
        self.assertTrue(all(k["chromium_sandbox"] is True for k in launched))
        self.assertEqual(said.count("its browser is started again"), 2)

    def test_firefoxs_events_do_not_move_its_limit(self):
        end = time.monotonic() + 3
        fox = browserbench.Firefox.__new__(browserbench.Firefox)

        def recv(timeout):
            if time.monotonic() > end:
                raise AssertionError("still reading")
            return '{"type": "event", "method": "log.entryAdded"}'
        fox.n, fox.ws = 0, types.SimpleNamespace(send=lambda text: None, recv=recv)
        with mock.patch.object(browserbench, "SPARE_S", 0.2, create=True), self.assertRaises(RuntimeError) as got:
            fox.run("http://h/", "() => 1", 0.2)
        self.assertEqual(type(got.exception).__name__, "Hung")


class Commands(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)

    def test_a_dry_run_runs_nothing(self):
        """A step's own file named `sh`, and the start file that bash reads."""
        for name in ("sh", "env"):
            (self.d / name).write_text(f"#!/bin/sh\ntouch {self.d}/ran-{name}\n")
            (self.d / name).chmod(0o755)
        (self.d / "q.toml").write_text(
            f'[queue]\nname = "q"\nlog = "{self.d}/log"\n[[step]]\nname = "a"\ndir = "."\nargv = ["{self.d}/sh", "-c", "x"]\n'
            '[[step]]\nname = "b"\ndir = "."\nargv = ["bash", "-c", "echo $(ls)"]\n')
        with mock.patch.dict(os.environ, {"BASH_ENV": str(self.d / "env")}), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(queue.main([str(self.d / "q.toml"), "--dry-run"]), 0)
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), ["env", "q.toml", "sh"])
        self.assertTrue(queue.shell_error([str(self.d / "sh"), "-c", "echo $("]))  # and it is still asked whether it parses

    def test_the_hook_reads_a_long_command_at_once(self):
        spec = importlib.util.spec_from_file_location("heavy_hook", REPO / "tools" / "heavy_hook.py")
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        t0 = time.monotonic()
        self.assertEqual(hook.heavy("nice " + "-1 " * 24 + "x"), "")
        self.assertEqual(hook.heavy("\n" * 5000 + "x"), "")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(hook.heavy("timeout -k 5 1.5h nice -n -5 taskset -c 0-3,8 make all"), "timeout -k 5 1.5h nice -n -5 taskset -c 0-3,8 make all")


class Limits(unittest.TestCase):
    """What a server, a program or a file sends without end costs a bounded time and a bounded amount of memory."""

    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)

    def test_an_answer_in_drops_ends_at_the_limit(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            over = threading.Event()

            def drip():
                for _ in range(2):
                    c = s.accept()[0]
                    with c, contextlib.suppress(OSError):
                        for b in b"HTTP/1.1 200 OK\r\nX-Long: " + b"a" * 40:
                            if over.wait(0.1):
                                return
                            c.sendall(bytes((b,)))
            th = threading.Thread(target=drip, daemon=True)
            th.start()
            url = f"http://127.0.0.1:{s.getsockname()[1]}/"
            for ask in (service.answers, service.listens):
                t0 = time.monotonic()
                self.assertFalse(ask(url, 0.5))
                self.assertLess(time.monotonic() - t0, 1.5, ask.__name__)
            over.set()
            th.join(5)

    def test_a_server_that_ended_did_not_answer(self):
        """Another program took the port first: ours cannot start, and the answer is the other one's."""
        log = self.d / "log"
        asked = []

        def up():
            asked.append(1)
            if len(asked) > 1:
                os.waitid(os.P_PID, s.pid, os.WEXITED | os.WNOWAIT)  # the answer comes once ours has given up
            return len(asked) > 1
        s = service.Service(["sh", "-c", "seq 1 20000; echo port taken; exit 1"], up, log=log)
        with self.assertRaisesRegex(RuntimeError, "another program answers in its place; its log ends: .*20000 . port taken"):
            s.start()

    def test_many_runs_are_compared(self):
        rng = random.Random(3)
        for n in (201, 400):  # the first ones off the exact way: as near to the known error of normal runs as it is
            got = [compare.median_se([rng.gauss(0, 1) for _ in range(n)]) for _ in range(40)]
            self.assertAlmostEqual(sum(got) / len(got) * n ** 0.5, 1.2533, delta=0.15)
        paths = []
        for name, base in (("a", 100), ("b", 120)):
            paths.append(self.d / f"{name}.csv")
            paths[-1].write_text(",".join(results.FIELDS) + "\n" + "".join(f"x,1,warm,t,ms,{i},{rng.gauss(base, 3):.3f},yes,\n" for i in range(1500)))
        t0 = time.monotonic()
        r = compare.report([str(paths[0])], [str(paths[1])])
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual((r["status"], r["flagged"]), ("FAIL", 1))
        self.assertRegex(r["text"], r"sees [5-9]\.\d %")

    def test_an_event_without_a_size_is_an_error(self):
        c = vkbd._Client.__new__(vkbd._Client)
        c.rbuf = struct.pack("=II", 1, 0) * 2
        with self.assertRaisesRegex(vkbd.WaylandError, "malformed"):
            for _ in zip(range(10), c._events()):
                pass

    def test_the_start_of_an_error_is_enough(self):
        r = command.run([sys.executable, "-I", "-c", "import sys; sys.stderr.write('no space ' * 400000); sys.exit(3)"], errfile=self.d / "err")
        self.assertEqual((r.rc, (self.d / "err").stat().st_size), (3, 3600000))
        self.assertTrue(r.err.startswith("no space no space"))
        self.assertLessEqual(len(r.err), 500)

    def test_pictures_are_weighed(self):
        try:
            import numpy as np

            from bench_kit.probes import region
        except ImportError as e:
            self.skipTest(f"numpy: {e}")
        clock = iter(range(10 ** 6))
        picture = np.zeros((256, 1024), np.float32)  # 1 MiB
        with mock.patch.object(region, "output_off", lambda *a: None), \
                mock.patch.object(region, "grab", lambda *a: (picture + 1, (t := next(clock)), t)):
            p = region.RegionProbe((0, 0, 1024, 256))
            p.room = 8 << 20
            p.start()
            deadline = time.monotonic() + 10
            while len(p.snapshot()) < 60 and time.monotonic() < deadline:
                time.sleep(0.001)
            p.stop.set()
            p.join()
        got = p.snapshot()
        self.assertGreaterEqual(len(got), 60)
        self.assertEqual([s[0] for s in got], list(range(len(got))))  # each one's time stays
        self.assertEqual([s[4] is None for s in got], [True] * (len(got) - 8) + [False] * 8)


class Floods(unittest.TestCase):
    """The terminal probe against a program that sends without end."""

    def setUp(self):
        try:
            from bench_kit.probes import ptyprobe
        except ImportError as e:
            self.skipTest(f"pyte missing: {e}")
        self.pp = ptyprobe

    def flood(self, code):
        p = self.pp.PtyProbe([sys.executable, "-I", "-S", "-c", "import os, tty\ntty.setraw(1)\nwhile True:\n    os.write(1, " + code + ")"],
                             {"PATH": os.environ["PATH"]}, rows=50, cols=160)
        self.addCleanup(p.close)
        return p

    def test_a_chunk_that_never_ends_drawing(self):
        """The lock is held while a chunk is drawn, so a wait of 1 s took as long as the chunk did: 40 s and more."""
        for code in ("b'x' + b'\\x1b[9999b' * 9000", "b'\\x1b#8' * 20000"):
            screen = self.pp._Screen(160, 50)
            stream = self.pp._Stream(screen)
            t0 = time.monotonic()
            with self.subTest(code), self.assertRaisesRegex(RuntimeError, "floods the terminal"):
                stream.feed(eval(code)[:14000])  # noqa: S307 - the two texts above; 14,000 bytes: the old code ends too
            self.assertLess(time.monotonic() - t0, 4)
        p = self.flood("b'x' + b'\\x1b[9999b' * 9000")
        with self.assertRaisesRegex(self.pp.RenderError, "floods the terminal"):
            p.wait_text("never", timeout=30)

    def test_what_waits_to_be_drawn_is_bounded(self):
        with mock.patch.object(self.pp, "QUEUE_MAX", 1 << 20, create=True):
            p = self.flood("b'x' + b'\\x1b[40b' * 9000")  # slower to draw than to read
            most, end, full = 0, time.monotonic() + 30, None
            while time.monotonic() < min(end, full or end):
                with p.chunks.mutex:
                    most = max(most, sum(len(c[1]) for c in p.chunks.queue if c))
                if not full and most > 900 << 10:
                    full = time.monotonic() + 1.5  # long enough for the next megabyte
                time.sleep(0.01)
            self.assertGreater(most, 900 << 10)  # it did fill
            self.assertLess(most, (1 << 20) + 65537)
            self.assertIsNone(p.error)
            p.close()
        self.assertFalse(p.reader.is_alive())

    def test_a_sequence_that_never_ends(self):
        for begin, more, end, shown in ((b"\x1b[", b"1;" * 8192, b"mok", "ok"), (b"\x1b]0;", b"t" * 16384, b"\x07ok", "ok"),
                                        (b"\x1b]0;", b"t" * 16384, b"\x1b[1mok", "ok"), (b"\x1b[", b"1;" * 8192, b"\x1b[5Gok", "    ok")):
            with self.subTest(begin=begin, end=end):
                screen = self.pp._Screen(40, 3)
                stream = self.pp._Stream(screen)
                stream.feed(begin)
                for _ in range(8):
                    stream.feed(more)
                    self.assertLessEqual(len(stream.held), 5000)
                for b in end:
                    stream.feed(bytes((b,)))
                self.assertEqual([r.rstrip() for r in screen.display], [shown, "", ""])
                self.assertLessEqual(len(screen.title), 5000)

    def test_a_title_reads_as_before(self):
        for text, title, shown in ((b"\x1b]0;a title\x07x", "a title", "x"), (b"\x1b]2;b\x1b\\x", "b", "x"), ("\u009d2;c\u009cx".encode(), "c", "x"),
                                   (b"\x1b]\x07x", "", "x"), (b"\x1b]8;;http://h/\x1b\\x\x1b]8;;\x1b\\y", "", "xy"), (b"\x1b]P1234567\x07x", "", "x"),
                                   (b"\x1b]2;cut\x1b[1mx", "cut", "x")):
            for size in (len(text), 1):
                screen = self.pp._Screen(20, 2)
                stream = self.pp._Stream(screen)
                for i in range(0, len(text), size):
                    stream.feed(text[i:i + size])
                self.assertEqual((screen.title, screen.display[0].rstrip(), stream.held), (title, shown, ""), (text, size))


if __name__ == "__main__":
    unittest.main()
