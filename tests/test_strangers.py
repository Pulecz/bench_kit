# SPDX-License-Identifier: GPL-3.0-or-later
"""What another user of the box, a tested tree or a package can put in the kit's way: a directory in /tmp, a link, a file
name, a manifest, a git config (journal 0240). Each case is planted for real and must change nothing it should not."""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
import pwd
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import bench_kit
from bench_kit import browserbench, clean, cmdbench, compare, corpus, crosscheck, loadcheck, manifest, marker, parity, preflight, queue, report
from bench_kit import ownership, results, rig, service, vkbd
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
                "HTTPS_PROXY": "http://me:pw@proxy:3128", "LDAP_BINDPW": "x", "MY_JWT": "x", "HEADER": "Bearer abcdefgh", "npm_config__auth": "f", "SSHPASS": "g", "NETRC": "/h", "PGPASSFILE": "/i",
                "BORG_PASSCOMMAND": "j", "MYSQL_PWD": "k", "SENTRY_DSN": "l", "SSHKEY": "m", "SSH_KEYFILE": "/n", "SLACK_WEBHOOK": "o",
                "REMOTE": "https://ghp_x@host/r.git", "MIRROR": "https://me:p/w@host", "ftp_proxy": "me:pw@proxy:3128",
                "LINES_OF_TWO": "a\nhttps://u:p@h", "NOTE": "ghp_" + "a1" * 18, "NOTE2": "-----BEGIN OPENSSH PRIVATE KEY-----\nx"}
        passed = {"LANG": "C.UTF-8", "MANGOHUD": "0", "NO_PROXY": "http://localhost:80", "GIT_AUTHOR_NAME": "x", "KEYBOARD": "us",
                  "MONKEY": "1", "OLDPWD": "/", "PWD": "/", "PATH": "/usr/bin:/opt/python@3/bin", "COREPACK_ENABLE_AUTO_PIN": "0",
                  "MESA_VK_BYPASS": "1", "COMPASS": "n", "LS_COLORS": "*.a@b=01", "http_proxy": "http://proxy:3128"}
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
                                            ("C", {"DISABLE_C": "1"}), ("D", {"DISABLE_D": "1\0"}), ("E", {"NODE_OPTIONS": "--require=/x.js"}),
                                            ("F", {"NOTIFY_SOCKET": "/x"}), ("G", {"ELECTRON_DISABLE_SANDBOX": "1"}),
                                            ("H", {"DISABLE_H": "1 --require=/x.js"}), ("I", {"DISABLE_I\n": "1"}))):
            (fake / f"{n}.json").write_text(json.dumps({"layer": {"name": name, "disable_environment": switch}}))
        r = self.rig("kittest-vkenv")
        with mock.patch.dict(os.environ, {"VK_IMPLICIT_LAYER_PATH": str(fake)}):
            env = r.env_for("x", fresh=True)
        self.assertNotIn("LD_PRELOAD", env)
        self.assertEqual(env["HOME"], str(r.scratch / "home" / "x"))
        self.assertEqual({k: env.get(k) for k in ("DISABLE_B", "DISABLE_C", "DISABLE_D")}, {"DISABLE_B": None, "DISABLE_C": "1", "DISABLE_D": None})
        self.assertEqual(r.vk_layers["off"], {"C": "DISABLE_C=1"})
        self.assertEqual(r.vk_layers["switch refused"], {"A": "LD_PRELOAD", "B": "HOME DISABLE_B", "D": "DISABLE_D", "E": "NODE_OPTIONS",
                                                         "F": "NOTIFY_SOCKET", "G": "ELECTRON_DISABLE_SANDBOX", "H": "DISABLE_H",
                                                         "I": "DISABLE_I\n"})
        self.assertEqual({k for k in env.keys() - os.environ.keys() if k.startswith(("NODE_", "NOTIFY", "ELECTRON", "DISABLE_"))}, {"DISABLE_C"})

    def tree(self, name="tree", attributes="*.txt filter=odd\n"):
        """A repository with one commit and one changed file, and its git command."""
        repo = self.d / name
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", os.fspath(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",  # noqa: E731
                                         "-c", "protocol.file.allow=always", *a], check=True, capture_output=True)
        git("init", "-q")
        (repo / "a.txt").write_text("one\n")
        (repo / ".gitattributes").write_bytes(attributes if isinstance(attributes, bytes) else attributes.encode())
        git("add", ".")
        git("commit", "-q", "-m", "first")
        (repo / "a.txt").write_text("two\n")
        return repo, git

    def script(self, name):
        """A program that leaves `ran-<name>` when anything starts it."""
        path = self.d / f"{name}.sh"
        path.write_text(f"#!/bin/sh\ntouch {self.d}/ran-{name}\ncat\n")
        path.chmod(0o755)
        return str(path)

    def reads(self, repo, changed=("M a.txt",), log=1):
        """What the kit says of the tree is right, and nothing the tree names was started."""
        got = manifest.repo_state(repo)
        self.assertEqual([p.name for p in self.d.glob("ran-*")], [])
        self.assertEqual([" ".join(line.split()) for line in got["status_short"]], list(changed))
        self.assertEqual(got["describe"].endswith("-dirty"), bool(changed), got)
        self.assertEqual(len(got["log"]), log)
        return got

    def test_the_tested_trees_git_config_runs_nothing(self):
        repo, git = self.tree()
        for key, name in (("core.fsmonitor", "monitor"), ("filter.odd.clean", "clean"), ("gpg.program", "gpg"),
                          ("filter.odd.process", "process"), ("core.pager", "pager"), ("diff.external", "diff"), ("core.sshCommand", "ssh")):
            git("config", key, self.script(name))
        git("config", "log.showSignature", "true")
        git("config", "status.branch", "true")  # one more line of `git status --short`, and no changed file
        self.reads(repo)

    def test_the_callers_git_variables_lead_to_no_other_repository(self):
        """git sets them for a hook and for an alias; a bench started from one described that repository, and not its own."""
        repo, _ = self.tree()
        other, git = self.tree("other")
        git("commit", "-q", "-a", "-m", "second")
        want = self.reads(repo)
        for name, value in (("GIT_DIR", other / ".git"), ("GIT_WORK_TREE", other), ("GIT_INDEX_FILE", other / ".git/index"), ("GIT_COMMON_DIR", other / ".git"),
                            ("GIT_OBJECT_DIRECTORY", other / ".git/objects"), ("GIT_CONFIG_PARAMETERS", f"'core.fsmonitor={self.script('monitor')}'"),
                            ("GIT_CONFIG_COUNT", "x"), ("GIT_NAMESPACE", "x")):
            with self.subTest(name), mock.patch.dict(os.environ, {name: os.fspath(value)}):
                self.assertEqual(self.reads(repo), want)

    def test_a_filter_with_a_name_that_is_no_text(self):
        repo, git = self.tree(attributes=b"*.txt filter=\xff\xfe\n")
        with open(repo / ".git" / "config", "ab") as fh:
            fh.write(b'[filter "\xff\xfe"]\n\tclean = ' + os.fsencode(self.script("bytes")) + b"\n")
        self.reads(repo)

    def test_a_filter_in_an_included_file(self):
        repo, git = self.tree()
        (repo / ".git" / "more").write_text(f"[filter \"odd\"]\n\tclean = {self.script('more')}\n")
        git("config", "includeIf.gitdir:**.path", "more")
        self.reads(repo)

    def test_a_filter_list_that_cannot_be_read(self):
        """No list, no look for changed files: the record says so."""
        repo, git = self.tree()
        git("config", "filter.odd.clean", self.script("unlisted"))
        real = subprocess.run

        def run(argv, **kw):
            return types.SimpleNamespace(returncode=3, stdout=b"") if "--get-regexp" in argv else real(argv, **kw)
        with mock.patch.object(subprocess, "run", run):
            got = manifest.repo_state(repo)
        self.assertEqual([p.name for p in self.d.glob("ran-*")], [])
        self.assertEqual((got["describe"][-7:], got["status_short"]), ("-dirty?", ["? (not known)"]))

    def test_a_hook_of_the_tested_tree(self):
        for name in ("own", "elsewhere"):
            repo, git = self.tree(name)
            hooks = repo / ".git" / "hooks" if name == "own" else self.d / "hooks"
            hooks.mkdir(exist_ok=True)
            for hook in ("post-index-change", "fsmonitor-watchman", "reference-transaction"):
                shutil.copy(self.script(f"{name}-{hook}"), hooks / hook)
            if name == "elsewhere":
                git("config", "core.hooksPath", str(hooks))
                (repo / "a.txt").write_text("one\n")  # as committed, with a new time: the index would be written again
            else:
                (repo / "a.txt").write_text("one\n")
            for left in self.d.glob("ran-*"):  # git's own commands above may run them
                left.unlink()
            self.reads(repo, changed=())

    def test_a_submodule_of_the_tested_tree(self):
        inner, _ = self.tree("inner")
        repo, git = self.tree("outer", attributes="")
        git("submodule", "add", "-q", str(inner), "sub")
        git("commit", "-q", "-a", "-m", "second")
        sub = repo / "sub"
        for key, name in (("filter.odd.clean", "sub-clean"), ("core.fsmonitor", "sub-monitor")):
            subprocess.run(["git", "-C", str(sub), "config", key, self.script(name)], check=True)
        (sub / "a.txt").write_text("three\n")
        git("config", "submodule.sub.ignore", "none")
        git("config", "status.submoduleSummary", "true")
        self.reads(repo, changed=(), log=2)

    @unittest.skipUnless(shutil.which("git-lfs"), "git-lfs not installed")
    def test_git_lfs_takes_programs_from_the_tree(self):
        """The filter is the user's own, and the program it starts is the tree's: an `lfs.extension`."""
        repo, git = self.tree(attributes="*.txt filter=lfs\n")
        for key, value in (("lfs.extension.odd.clean", self.script("lfs")), ("lfs.extension.odd.smudge", "cat"),
                           ("lfs.extension.odd.priority", "0")):
            git("config", key, value)
        user = self.d / "user.gitconfig"
        user.write_text('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n\tprocess = git-lfs filter-process\n\trequired = true\n')
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(user)}):
            self.reads(repo)

    def test_a_commit_that_is_missing_is_not_fetched(self):
        repo, git = self.tree()
        git("commit", "-q", "-a", "-m", "second")
        gone = git("rev-parse", "HEAD^").stdout.decode().strip()
        (repo / ".git" / "objects" / gone[:2] / gone[2:]).unlink()
        for key, value in (("remote.odd.url", f"ext::{self.script('fetch')} x"), ("remote.odd.promisor", "true"),
                           ("extensions.partialClone", "odd"), ("protocol.ext.allow", "always"), ("core.repositoryFormatVersion", "1")):
            git("config", key, value)
        for given in ({}, {"GIT_NO_LAZY_FETCH": "0"}):
            with mock.patch.dict(os.environ, given):
                manifest.repo_state(repo)
                self.assertEqual([p.name for p in self.d.glob("ran-*")], [])

    def test_the_kits_own_describe_reads_the_same_way(self):
        repo, git = self.tree()
        git("config", "filter.odd.clean", self.script("kit"))
        with mock.patch.object(bench_kit, "HOME", repo):
            self.assertRegex(bench_kit.describe(), r"\([0-9a-f]{7,}-dirty\)$")
        self.assertEqual([p.name for p in self.d.glob("ran-*")], [])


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

    def group_of(self, *members, name=None):
        """Every group reads as one with these members: a test cannot make one."""
        me = pwd.getpwuid(os.getuid()).pw_name
        return mock.patch.object(ownership.grp, "getgrgid", lambda gid: types.SimpleNamespace(gr_name=name or me, gr_mem=list(members)))

    def test_a_directory_a_group_can_write_to(self):
        me = pwd.getpwuid(os.getuid()).pw_name
        d = self.d / "shared"
        (d / "below").mkdir(parents=True)
        d.chmod(0o775)
        with self.group_of(me):
            self.assertTrue(ownership.mine(d))
            self.assertIsNone(ownership.way_in(d / "below"))
            first = types.SimpleNamespace(pw_name="someone", pw_uid=os.getuid() + 1, pw_gid=d.stat().st_gid)
            with mock.patch.object(ownership.pwd, "getpwall", lambda: [first]):  # a member by its first group only
                self.assertFalse(ownership.mine(d))
        for others in (self.group_of(me, "someone"), self.group_of(name="users")):
            with others:
                self.assertFalse(ownership.mine(d))
                self.assertEqual(ownership.way_in(d / "below"), d)
                d.chmod(0o1775)  # sticky: what lies in it cannot be swapped
                self.assertIsNone(ownership.way_in(d / "below"))
                d.chmod(0o775)
        entries = ((1, 7, -1), (2, 7, 1), (4, 5, -1), (16, 7, -1), (32, 5, -1))  # user 1 may write, the group may not
        try:
            os.setxattr(d, "system.posix_acl_access", struct.pack("<I", 2) + b"".join(struct.pack("<HHi", *e) for e in entries))
        except OSError as e:
            self.skipTest(f"no access lists here: {e}")
        with self.group_of(me):
            self.assertFalse(ownership.mine(d))

    def test_a_queue_writes_through_nothing_planted(self):
        victim = self.d / "victim"
        victim.write_text("mine")
        (self.d / "job.py").write_text("print('done')\n")

        def queue_in(log):
            (self.d / "q.toml").write_text(
                f'[queue]\nname = "q"\nlog = "{log}"\nalongside = ["sleep", "20", "hunter2"]\n[[step]]\nname = "a"\ndir = "{self.d}"\n'
                f'argv = ["{Path(sys.executable).name}", "-I", "job.py", "--password", "hunter2"]\n')
            return queue.main([str(self.d / "q.toml")])
        (self.d / "open" / "below").mkdir(parents=True)
        (self.d / "open").chmod(0o777)
        for log in ("open", "open/below", "open/new"):
            with self.assertRaisesRegex(SystemExit, "nobody else can write to|another user can change"):
                queue_in(self.d / log)
        self.assertEqual([p.name for p in self.d.glob("open/**/*") if p.is_file()], [])
        log = self.d / "log"
        log.mkdir(mode=0o755)
        os.symlink(victim, log / "summary.json")
        (log / "pids").write_text("")
        (log / "pids").chmod(0o644)
        os.symlink(log, self.d / "own-link")
        self.assertEqual(queue_in(self.d / "own-link"), 0)
        self.assertEqual(victim.read_text(), "mine")
        self.assertEqual({p.name: oct(p.stat().st_mode & 0o777) for p in log.iterdir() if p.stat().st_mode & 0o077}, {})
        self.assertEqual([p.name for p in log.iterdir() if "hunter2" in p.read_text()], ["a.alongside.err"])  # sleep's own words
        self.assertEqual(json.loads((log / "summary.json").read_text())["steps"][0]["program"], f"{Path(sys.executable).name} job.py")

    def test_a_log_that_stood_there(self):
        old = self.d / "old.log"

        def write(how, path=old):
            with open(path, how, opener=ownership.closed) as fh:
                fh.write("new")
        for how, text in (("a", "oldnew"), ("w", "new")):
            old.write_text("old")
            old.chmod(0o644)
            write(how)
            self.assertEqual((old.read_text(), oct(old.stat().st_mode & 0o777)), (text, "0o600"))
        os.symlink(old, self.d / "link")
        write("w", self.d / "link")
        write("w", "/dev/null")
        os.mkfifo(self.d / "pipe")
        with self.assertRaises(OSError):  # and no wait for a reader
            write("a", self.d / "pipe")
        old.write_text("theirs")
        old.chmod(0o666)
        with mock.patch.object(os, "getuid", lambda real=os.getuid(): real + 1):  # so every file here is another user's
            for path in (old, self.d / "link"):
                for how in ("a", "w"):
                    with self.assertRaises(OSError):
                        write(how, path)
            self.assertIn("another user's link", ownership.made(self.d / "link"))
        self.assertEqual((old.read_text(), oct(old.stat().st_mode & 0o777)), ("theirs", "0o666"))

    def test_the_rigs_directories_are_looked_at_every_time(self):
        r = rig.Rig("kittest-look", self.d / "scratch")
        env = r.env_for("x")  # no rig is up: the name in /tmp is free for anybody
        self.assertEqual(env["XDG_RUNTIME_DIR"], str(r.scratch / "no-runtime-dir"))
        self.assertFalse(r.rt.exists())
        r.save({"procs": [], "gui": None, "audio": False})  # as a rig left it that is up
        r.rt.mkdir()
        r.rt.chmod(0o777)
        self.addCleanup(r.rt.rmdir)
        for call in (lambda: r.up(dbus=False), lambda: r.env_for("x"), r.driver_env):
            with self.assertRaisesRegex(SystemExit, "nobody else can open"):
                call()
        r.rt.chmod(0o700)
        self.assertEqual(r.env_for("x")["XDG_RUNTIME_DIR"], str(r.rt))
        r.scratch.chmod(0o777)
        for call in (lambda: r.up(dbus=False), lambda: r.env_for("x")):
            with self.assertRaisesRegex(SystemExit, "scratch .* nobody else can write to"):
                call()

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
        url = "https://Anna:pa%3Ass@Tageb\u00fccher.example:443/x/../my notes/D\u00e9j\u00e0;v=1/?1&who=J\u00f6rg Bo&k=last word#The End"
        said = ("https://xn--tagebcher-u9a.example/my%20notes/D%c3%a9j%c3%a0;v=1/?1&who=J%C3%B6rg%20Bo&k=last%20word | tageb\u00fccher.example refused | "
                "who=J%C3%B6rg+Bo | {\"who\": \"J\\u00f6rg Bo\"} | user Anna pa:ss pa%3Ass | cd 'my notes' | D%25C3%25A9j%25C3%25A0 | The%20End")
        got = browserbench._redacted(said, [url]).lower()
        for part in ("tageb", "notes", "%a9", "j\u00f6", "rg", "last", "word", "anna", "pa:", "pa%3", "a9j", "end"):
            self.assertNotIn(part, got)
        for odd in (url.upper(), "TAGEB\u00dcCHER.example", "/my\\ notes/", "\\/my notes\\/", repr("D\u00e9j\u00e0").encode("unicode_escape").decode(), "D\\303\\251j\\303\\240",
                    "D&eacute;j&#224;", "D\u00c3\u00a9j\u00c3\u00a0", "De\u0301ja\u0300", "my%2520notes", "Last+Word", "JO\u0308RG%20bo"):
            got = browserbench._redacted(f"<{odd}>", [url]).lower()
            self.assertEqual([part for part in ("tageb", "notes", "d\u00e9", "303", "eacute", "\u00e3", "ja", "last", "word", "bo") if part in got], [], odd)
        long = [f"https://host.example/{i}/" + "/".join(f"directory {k} \u00e9" for k in range(40)) + "?" + "&".join(f"key{k}=value {k}" for k in range(40)) for i in range(20)]
        t0 = time.monotonic()
        self.assertNotIn("directory", browserbench._redacted("INFO GET /directory%201%20%C3%A9 200 0.3 ms\n" * 20000 + "/directory 7 \u00c3\u00a9/", long))
        self.assertLess(time.monotonic() - t0, 5)
        for text in ("a \u00e9\u00e8 \u201cq\u201d 100% 50%25 C:\\new\\x &amp; &nope; \\", "\u6f22\u5b57 \\u6f22 \\ud83d end", "\u00c3 \u00c3\u00a9"):
            self.assertEqual(browserbench._redacted(text, [url]), text)  # what is no part of it stays as it is written
            self.assertEqual(browserbench._redacted(f"{text} my%20notes {text}", [url]), f"{text} <redacted> {text}")
        self.assertEqual(browserbench._redacted("run 1 of 11 on 127.0.0.1 and localhost", ["http://127.0.0.1/?1", "http://localhost/a/b"]),
                         "run 1 of 11 on 127.0.0.1 and localhost")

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
        self.assertIn("GCC", manifest.compilers(sparse))  # its first 64 KiB, whatever it claims
        self.assertEqual(max(map(len, manifest.elf_sections(sparse, (".comment",)).values())), 1 << 16)

    def test_a_binary_with_many_sections(self):
        """65,000 sections that are all named .comment, each as large as the file: read once each, that is 65,000 files."""
        names = b"\0.shstrtab\0" + b".comment\0" + b"x" * (1 << 19) + b"\0"
        note = b"\0".join(b"tool %d \x1b]0;taken\x07 " % n + b"y" * 400 for n in range(150)).ljust(1 << 16, b"z")
        count = 65000
        entry = struct.Struct("<2I4Q2I2Q")
        table = entry.pack(*[0] * 10) + entry.pack(1, 3, 0, 0, 64, len(names), 0, 0, 0, 0)
        table += entry.pack(11, 1, 0, 0, 64 + len(names), len(note), 0, 0, 0, 0) + entry.pack(21, 1, 0, 0, 64, 1 << 20, 0, 0, 0, 0) * (count - 3)
        head = bytearray(64)
        head[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<Q", head, 0x28, 64 + len(names) + len(note))
        struct.pack_into("<3H", head, 0x3A, 64, count, 1)
        (self.d / "many").write_bytes(bytes(head) + names + note + table)
        t0 = time.monotonic()
        got = manifest.compilers(self.d / "many")
        self.assertLess(time.monotonic() - t0, 1)
        self.assertEqual((len(got), max(map(len, got)), "taken" in "".join(got)), (20, 200, False))
        struct.pack_into("<H", head, 0x3A, 40)  # entries of another size than the format has
        (self.d / "many").write_bytes(bytes(head) + names + note + table)
        self.assertEqual(manifest.compilers(self.d / "many"), [])

    def test_a_number_no_run_can_have(self):
        good = self.csv("good.csv", [5, 6, 5, 6, 5, 6])
        for n, values in enumerate(([1e308] * 3 + [-1e308] * 3, [1.7e308] * 6, [1e101, 2e101] * 3)):
            bad = self.csv(f"bad{n}.csv", values)
            for a, b in ((good, bad), (bad, good), (bad, bad)):
                self.assertEqual(compare.report([a], [b])["status"], "NOT COMPARABLE", values)
        large = self.csv("large.csv", [1e99, 2e99, 1.1e99, 1.2e99, 1.3e99, 1.4e99])
        self.assertEqual(compare.report([good], [large])["status"], "FAIL")

    def test_an_error_is_no_verdict(self):
        """Exit 1 says FAIL. A tolerance of nan said PASS: no comparison with it is true."""
        good, far = self.csv("good.csv", [5, 6, 5, 6, 5, 6]), self.csv("far.csv", [500, 600] * 3)
        run = lambda main, *argv: self.said(lambda: codes.append(main(list(argv))))  # noqa: E731
        codes = []
        run(compare.main, good, "--", far)
        run(compare.main, good, "--", good)
        self.assertEqual(codes, [1, 0])
        for n, head in enumerate(("tolerance: m=nan", "tolerance: m=inf", "tolerance: m=nan%", "frame: 1e-320: m", "frame: nan: m", "fit: f inf: m")):
            path = self.d / f"h{n}.csv"
            path.write_text(f"# {head}\n" + Path(far).read_text())
            codes.clear()
            for main in (compare.main, parity.main):
                run(main, good, "--", str(path))
            self.assertEqual(codes, [2, 2], head)
        for name, text in (("word.csv", Path(far).read_text().replace(",500,", ",much,")), ("none.csv", "a,b\n1,2\n"),
                           ("deep.csv", Path(far).read_text())):
            (self.d / name).write_text(text)
            (self.d / "deep.manifest.json").write_text("[" * 200000)
            codes.clear()
            said = run(compare.main, good, "--", str(self.d / name))
            self.assertEqual(codes, [2], name)
            self.assertIn("no verdict", said)
        (self.d / "x.state.json").write_text('{"chunks": 3}')
        codes.clear()
        run(crosscheck.main, str(self.d / "x.state.json"))
        self.assertEqual(codes, [2])

    def test_no_value_prints_a_line_of_its_own(self):
        forged = "0 flagged -> PASS"
        for n, sep in enumerate(("\n", "\r", "\x0b", "\x85", "\u2028", "\u2029", "\x1b[1E")):
            doc = {"kind": "gui", "rig": {"name": f"x{sep}{forged}{sep}", f"k{sep}{forged}": 1}, "tested": {"describe": f"v1.2.3{sep}{forged}",
                   "compilers": [f"GCC{sep}{forged}"]}, "list": [f"a{sep}{forged}"]}
            a = self.csv(f"a{n}.csv", [5, 6, 5, 6, 5, 6], contender=f"c{sep}{forged}", metric=f"m{sep}{forged}", manifest_of=doc)
            b = self.csv(f"b{n}.csv", [500, 600] * 3, contender=f"c{sep}{forged}", metric=f"m{sep}{forged}", manifest_of={"kind": "gui"})
            text = compare.report([a], [b])["text"]
            text += "\n".join(manifest.diff(a.replace(".csv", ".manifest.json"), b.replace(".csv", ".manifest.json")))
            self.assertIn(forged, text)
            self.assertEqual([line for line in text.splitlines() if line.strip().startswith(forged)], [], repr(sep))
        self.assertEqual(clean.line("a\u202eSSAP\u202c b\u2066c"), "aSSAP bc")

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

    def bench(self, drivers, *pages, more=()):
        with mock.patch.object(browserbench, "DRIVERS", drivers), contextlib.redirect_stdout(io.StringIO()) as said:
            rc = browserbench.main([*(x for p in pages for x in ("--page", f"{p}=http://h/{p}")), "--engines", "chromium", "--runs", "2",
                                    "--timeout", "0.2", "--out", str(self.d / "r.csv"), "--no-monitor", "--repo", str(REPO), *more])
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

    def test_an_error_on_a_private_page_keeps_its_code_only(self):
        """No list of spellings is complete, and a page can put its address into what it returns."""
        said = {"refused": 'Page.goto: net::ERR_CONNECTION_REFUSED at http://xn--h/%2572efused\n  - navigating to "..."', "odd": "at \u202edesufer/h//:ptth",
                "late": "Page.goto: Timeout 200ms exceeded. Call log: h/late", "net::ERR_NAME": "Page.goto: failed at http://h/net::ERR_NAME",
                "marks": {**GOOD, "marks": {"http://h/marks": "x"}}, "gone": browserbench.Hung("no answer within 1 s"), "open": "at http://h/open"}

        class Fake:
            version = "fake 1"
            close = staticmethod(lambda: None)

            @staticmethod
            def run(url, collect, timeout):
                what = said[url.rsplit("/", 1)[1]]
                if isinstance(what, dict):
                    return what, 1.0
                raise what if isinstance(what, Exception) else ValueError(what)
        rows, out = self.bench({"chromium": Fake}, *said, more=[x for page in said if page != "open" for x in ("--redact-page", page)])
        hidden = "ValueError: its text is left out, the page is private"
        self.assertEqual({page: rows[(page, "1")][1] for page in said}, {
            "refused": "ValueError: net::ERR_CONNECTION_REFUSED", "odd": hidden, "late": "ValueError: Timeout 200ms exceeded", "net::ERR_NAME": hidden,
            "marks": "Told: collector returned no number for a mark", "gone": "Hung: no answer within 1 s", "open": "ValueError: at http://h/open"})

    def test_a_firefox_that_does_not_start_is_not_left(self):
        pid = self.d / "pid"
        fake = self.d / "firefox"
        fake.write_text(f"#!/bin/sh\necho $$ > {pid}\necho 'WebDriver BiDi listening on ws://127.0.0.1:1' >&2\nexec sleep 60\n")
        fake.chmod(0o755)

        def refused(*a, **k):
            raise ConnectionRefusedError("no")

        def silent(*a, **k):
            return types.SimpleNamespace(send=lambda text: None, recv=lambda timeout: '{"id": 1, "type": "error", "error": "session not created"}')
        for binary, connect in ((fake, refused), (fake, silent), (self.d / "missing", refused)):
            mods = {"websockets": types.ModuleType("websockets"), "websockets.exceptions": types.SimpleNamespace(ConnectionClosed=EOFError),
                    "websockets.sync": types.ModuleType("websockets.sync"), "websockets.sync.client": types.SimpleNamespace(connect=connect)}
            with mock.patch.dict(sys.modules, mods), mock.patch.object(browserbench, "FIREFOX", str(binary)), \
                    mock.patch.object(browserbench, "SPARE_S", 0.2), mock.patch.dict(os.environ, {"TMPDIR": str(self.d)}), \
                    mock.patch.object(tempfile, "tempdir", None), self.assertRaises((OSError, RuntimeError)):
                browserbench.Firefox()
            self.assertEqual(list(self.d.glob("bk-firefox-*")), [])
            self.assertFalse(Path(f"/proc/{pid.read_text().strip()}").exists())

    def test_a_browser_that_closes_the_line_is_replaced(self):
        """websockets does so itself when one message is larger than the limit."""
        fox = browserbench.Firefox.__new__(browserbench.Firefox)

        def recv(timeout):
            raise EOFError("1009 message too big")
        fox.gone, fox.n, fox.ws = EOFError, 0, types.SimpleNamespace(send=lambda text: None, recv=recv)
        with self.assertRaisesRegex(browserbench.Hung, "4 MiB"):
            fox.run("http://h/", "() => 1", 0.2)

    def test_what_a_page_returns_is_bounded(self):
        for text in (None, 3, "", "{", "[" * 60000):
            with self.assertRaises(browserbench.Told):
                browserbench.checked(browserbench.parsed(text))
        with self.assertRaises(browserbench.Told):
            browserbench.checked(browserbench.parsed('{"ttfb": 1e300}'))
        self.assertRegex(browserbench.collect_js(["m"], 5), r'typeof s === "string" && s\.length <= 65536 \? s : null')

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
        for part in ("\n", "(/", " ;", "a= ", ";a=", "nice ", "env a=b ", "\t\n", "$(", "nice -n 5 "):
            t0 = time.monotonic()
            for long in (part * 50000, "x" + part * 50000 + "x"):
                self.assertIn(hook.heavy(long + "\nmake all"), ("make all", part.strip() and (part * 60).strip()[:80] and hook.heavy(long + "\nmake all")))
            self.assertLess(time.monotonic() - t0, 1.5, repr(part))
        self.assertEqual(hook.heavy("echo " + "x" * 9000 + "\n\n  make all"), "make all")
        self.assertEqual(hook.heavy("make all # " + "x" * 9000), ("make all # " + "x" * 80)[:80])
        self.assertEqual(hook.heavy("x" * 6000 + "make all" + " " * 3990), "")  # the last part begins inside a word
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
            for ask, said in ((service.answers, False), (service.listens, True)):
                t0 = time.monotonic()
                self.assertIs(ask(url, 0.5), said)
                self.assertLess(time.monotonic() - t0, 1.5, ask.__name__)
            over.set()
            th.join(5)

    def server(self, reply):
        """A port that gives `reply(connection)` to each connection. -> (its URL, the list of what was asked)"""
        s = socket.create_server(("127.0.0.1", 0))
        asked, kept = [], []

        def serve():
            while True:
                try:
                    c = s.accept()[0]
                except OSError:
                    return
                kept.append(c)
                with contextlib.suppress(OSError):
                    reply(c, asked)

        def end():
            s.shutdown(socket.SHUT_RDWR)
            for x in (s, *kept):
                x.close()
            th.join(5)
        th = threading.Thread(target=serve, daemon=True)
        th.start()
        self.addCleanup(end)
        return f"http://127.0.0.1:{s.getsockname()[1]}/", asked

    def test_whatever_takes_a_connection_holds_the_port(self):
        silent, _ = self.server(lambda c, asked: None)
        closes, _ = self.server(lambda c, asked: c.close())
        for url in (silent, closes, silent.replace("127.0.0.1", "localhost")):
            self.assertTrue(service.listens(url, 0.3), url)
            with self.assertRaisesRegex(RuntimeError, "another server is there"):
                service.Service(["touch", str(self.d / "started")], url).start()
        self.assertFalse((self.d / "started").exists())
        with socket.socket() as s:  # bound, and nobody listens
            s.bind(("127.0.0.1", 0))
            self.assertFalse(service.listens(f"http://127.0.0.1:{s.getsockname()[1]}/", 0.3))
        self.assertFalse(service.listens("http://no-such-host.invalid:1/", 0.3))
        for bad in ("127.0.0.1:80", "http://", "file:///etc/hostname"):
            with self.assertRaisesRegex(ValueError, "no host and port"):
                service.listens(bad)

    def test_a_redirect_is_no_answer(self):
        def ok(c, asked):
            asked.append(c.recv(4096))
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        other, reached = self.server(ok)

        def away(c, asked):
            asked.append(c.recv(4096))
            c.sendall(b"HTTP/1.1 302 Found\r\nLocation: " + other.encode() + b"\r\n\r\n")
            sent = 0
            while sent < 1 << 26:  # a body without a length: only what is read of it is taken
                sent += c.send(b"x" * 65536)
            asked.append("all of it")
        url, asked = self.server(away)
        self.assertFalse(service.answers(url, 2))
        with mock.patch.dict(os.environ, {"http_proxy": other, "no_proxy": ""}):  # nor somebody else's word for it
            self.assertFalse(service.answers(url, 2))
        self.assertEqual((reached, len(asked)), ([], 2))
        self.assertTrue(service.answers(other, 2))
        s = service.Service(["sleep", "60"], url, timeout=0.2)
        with mock.patch.object(service, "listens", lambda _: False), self.assertRaisesRegex(RuntimeError, "HTTP 200, last with 302"):
            s.start()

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

    def test_thousands_of_runs_are_tested_in_time(self):
        t0 = time.monotonic()
        self.assertAlmostEqual(compare.fisher_p(2500, 2500, 2750, 2250), 6.1e-7, delta=1e-8)
        p, exact = compare.mwu_p(range(0, 6000, 2), range(1, 6001, 2))
        self.assertLess(time.monotonic() - t0, 1)
        self.assertFalse(exact)
        rng = random.Random(5)
        for n in (100, 101):  # the last one that is counted out, and the first that is not: the same answer
            a, b = [rng.gauss(0, 1) for _ in range(n)], [rng.gauss(0.3, 1) for _ in range(n)]
            p, exact = compare.mwu_p(a, b)
            self.assertEqual(exact, n == 100)
            with mock.patch.object(compare, "EXACT_N", 201 - n):
                self.assertAlmostEqual(compare.mwu_p(a, b)[0], p, delta=0.002)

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

    def screens(self, data, cuts=()):
        """What the screen and its cells are after these bytes, fed in one piece or cut at the places given."""
        screen = self.pp._Screen(24, 5)
        stream = self.pp._Stream(screen)
        for a, b in zip((0, *cuts), (*cuts, len(data))):
            stream.feed(data[a:b])
        return ([self.pp._row_text(screen, y) for y in range(5)], [[tuple(screen.buffer[y][x]) for x in range(24)] for y in range(5)], (screen.cursor.y, screen.cursor.x),
                screen.title, (screen.columns, screen.lines), stream.dcs_strings)

    def test_any_code_ends_no_probe_wherever_it_is_cut(self):
        """Random pieces of every kind of sequence: no error, the size stays, and a cut anywhere changes nothing."""
        rng = random.Random(20261223)
        pieces = [b"\x1b", b"\x1b[", b"\xc2\x9b", b"\x1b]", b"\x1bP", b"\x1b_", b"\xc2\x90", b"\x1b\\", b"\xc2\x9c", b"\x07", b"\x18", b"\x1a", b"\x1b(",
                  b"\x1b#", b"\x1b*", b"\x1b%", b"?", b">", b"<", b"=", b";", b":", b" ", b"!", b"$", b"'", b"0", b"1", b"2", b"5", b"38;5;1", b"38:2::1:2:3", b"58;2;1;2;3",
                  b"4:3", b"99999", b"1" * 5000, b"3", b"7", b"\r", b"\n", b"\t", b"\x08", b"\0", b"\x01", b"\x0e", b"\x7f", b"\xc2\x85", b"\xc2\xb2",
                  "\u6f22".encode(), b"e\xcc\x81", b"\xff", b"\xe6\xbc", b"text", *(bytes((c,)) for c in range(0x40, 0x7F))]
        t0, n = time.monotonic(), 0
        while time.monotonic() - t0 < 3:
            data = b"".join(rng.choice(pieces) for _ in range(rng.randrange(2, 40)))
            try:
                whole = self.screens(data)
                self.assertEqual(whole[4], (24, 5))
                self.assertEqual(self.screens(data, range(1, len(data)) if len(data) < 300 else sorted(rng.sample(range(len(data)), 9))), whole)
            except Exception as e:
                raise AssertionError(f"{data!r}: {e.__class__.__name__}: {e}") from e
            n += 1
        self.assertGreater(n, 200)

    def test_codes_pyte_does_not_know(self):
        """Each is shown as a terminal shows it that has not got it; its rest was drawn, or it ended the probe."""
        for data, rows in (
                (b"a\x1b[4:3mb\x1b[38:2::1:2:3mc\x1b[58:2::1:2:3md", ["abcd"]), (b"a\x1b[!pb\x1b[2 qc\x1b[1 @d", ["abcd"]),
                (b"a\x1b_Gf=100;AAAA\x1b\\b\x1b^c\x1b\\d\x1bXe\x1b\\f", ["abdf"]), (b"a\x1b*Bb\x1b Fc\x1b-Ad", ["abcd"]), (b"ab\x01c\x7fd", ["abcd"]),
                ("ab\u0085cd\u0099ef".encode(), ["ab", "cdef"]), (b"ab\x1b[1;2;3A\x1b[?1A\x1b[6;1n\x1b[>1;2c\x1b[1;5;3rcd", ["cd"]),
                (b"ab\x1b[7J\x1b[7Kcd", ["abcd"]), (b"ab\x1b[" + b"1" * 5000 + b"mcd", ["abcd"]), (b"ab\x1b[" + b"1" * 3000 + b" " + b"1" * 3000 + b"mcd", ["abcd"]),
                (b"ab\x1b[" + b"1" * 3000 + b"\n" + b"1" * 3000 + b"mcd", ["ab", "  cd"]), ("ab\x1b[\u00b2cd".encode(), ["ab\u00b2cd"]),
                (b"ab\x1b[1\x1bPq\x1b\\5Cd", ["ab5Cd"]), (b"ab\x1b[1\x185Cd", ["ab5Cd"]), (b"\x1b[2\r\n;3Hx", ["", "  x"])):
            with self.subTest(data[:40]):
                got = self.screens(data)[0]
                self.assertEqual([r.rstrip() for r in got], rows + [""] * (5 - len(rows)))
        cells = lambda data: self.screens(data)[1][0]  # noqa: E731
        red = cells(b"\x1b[38;2;1;2;3mx\x1b[0my")
        for same in (b"\x1b[38:2:1:2:3mx\x1b[my", b"\x1b[38:2::1:2:3;58;2;4;5;9mx\x1b[58;5;1m\x1b[0my", b"\x1b[0038;2;1;2;000000003mx\x1b[;my"):
            self.assertEqual(cells(same)[:2], red[:2], same)
        self.assertEqual(cells(b"\x1b[31m\x1b[58:5:1mx")[0], cells(b"\x1b[31mx")[0])  # left out whole, not read as a reset
        self.assertEqual((cells(b"\x1b[4:3mx")[0], cells(b"\x1b[4m\x1b[4:0mx")[0]), (cells(b"\x1b[4mx")[0], cells(b"x")[0]))

    def test_text_after_a_character_without_width_is_drawn(self):
        """pyte left out the rest of the text after an emoji's variation mark or a joiner: of a gear and "Settings" only the gear."""
        for text in ("\u2699\ufe0f Settings", "\U0001f468\u200d\U0001f469\u200d\U0001f467 family", "a\u200bb", "a\u2060b", "a\u2028b", "\u1112\u1161\u11ab ok", "e\u0323\u0302 ok",
                     "\u0915\u094d\u0937\u093f ok"):
            self.assertEqual(unicodedata.normalize("NFC", self.screens(text.encode())[0][0].rstrip()), unicodedata.normalize("NFC", text))
        self.assertEqual(self.screens("\ufeff\u0301ok".encode())[0][0].rstrip(), "ok")  # there is no cell before it
        self.assertEqual(self.screens(("x" * 24 + "\u0301\ufe0f\r\n\u0302y").encode())[0][:2], ["x" * 23 + "x\u0301\ufe0f\u0302", "y" + " " * 23])
        t0 = time.monotonic()
        self.assertLess(len(self.screens(("e" + "\u0301" * 100000).encode())[0][0]), 100)
        self.assertLess(time.monotonic() - t0, 1.5)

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
