# SPDX-License-Identifier: GPL-3.0-or-later
"""What another user of the box, a tested tree or a package can put in the kit's way: a directory in /tmp, a link, a file
name, a manifest, a git config (journal 0240). Each case is planted for real and must change nothing it should not."""
import asyncio
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import pwd
import random
import re
import resource
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import tracemalloc
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import bench_kit
from bench_kit import vklayers
from bench_kit import browserbench, clean, cmdbench, compare, corpus, crosscheck, loadcheck, manifest, marker, parity, preflight, queue, report
from bench_kit import chunks, ownership, procfs, results, rig, service, vkbd
from bench_kit.probes import cmd as command
from tests import common
from tests.common import REPO, tmpdir


def tearDownModule():
    common.check_left()


def wait_until(true, seconds=20):
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            raise AssertionError("it did not come")
        time.sleep(0.01)


def gone(pid):
    """Has this process ended? A killed one can stand there as a zombie until init has seen it."""
    try:
        wait_until(lambda: marker.start_time(pid) is None or Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z", 5)
    except (FileNotFoundError, ProcessLookupError):
        pass
    return True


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

    def test_a_credential_by_every_name_and_form(self):
        """Each kind of name with what can follow it, and each form of value D-169 lists; auditer's are among them."""
        plain, tail = "0a" * 16, "a1B2" * 9  # filler, no key of anybody
        for name in ("API_KEY", "APIKEY", "ACCESS_KEY", "X_KEY", "X_KEYS", "SSHKEY", "DB_PWD", "MYPW", "GH_PAT", "X_OTP", "DB_PASSWORD", "A_TOKEN", "MY_SECRET", "NETRC",
                     "X_AUTH", "JWT", "SENTRY_DSN", "X_WEBHOOK", "X_COOKIE", "X_CREDENTIALS"):
            for end in ("", "1", "2", "_1", "_PROD", "-2", "10_OLD"):
                for form in (name + end, (name + end).lower()):
                    self.assertTrue(rig.secret(form, plain), form)
        for name in ("API_KEYRING", "OPENAI_APIKEYPROD", "myApiKeyProd", "CREDS", "MY_CREDS1", "GPG_PASSPHRASE3", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "TS_AUTHKEY", "dbPwd1", "ENCRYPTION_KEY_BASE64"):
            self.assertTrue(rig.secret(name, plain), name)
        for value in ("Basic dTpwYXNz", "basic dTpw", "Authorization: Basic dTpwYXNz", "eyJ" + "a1B2" * 900 + ".eyJ" + tail):
            self.assertTrue(rig.secret("FOO", value), value[:40])
        for value in ("basic settings", "Basic auth", "basic dGVzdA"):  # words, and base64 of a word without a colon
            self.assertFalse(rig.secret("FOO", value), value)
        for name in ("MONKEY1", "TURKEY2", "KEYBOARD1", "XKB_KEYMAP", "KEYSYM", "OLDPWD", "PWD", "PATH", "PATTERN", "MY_PATH2", "COMPASS1", "BYPASS2", "LIBOTPLUG", "SPWX", "PASSTHROUGH1", "KEYFILER", "PASSED", "SACRED", "CREDITS", "DESIGN",
                     "XDG_SESSION_ID", "XDG_SESSION_TYPE", "XDG_SEAT", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "SWAYSOCK", "XCURSOR_SIZE", "LD_LIBRARY_PATH", "MESA_GLTHREAD", "SSH_AGENT_PID",
                     "GIT_AUTHOR_EMAIL", "LESSOPEN", "PYTHONPATH", "QT_QPA_PLATFORM", "MOZ_ENABLE_WAYLAND", "EDITOR", "TERM", "SHLVL", "SYSTEMD_EXEC_PID", "INVOCATION_ID", "JOURNAL_STREAM", "GTK_THEME"):
            self.assertFalse(rig.secret(name, plain), name)
        for value in ("sk_live_" + tail, "rk_test_" + tail, "whsec_" + tail, f"SG.{tail}.{tail}", "ya29." + tail, "1//0" + tail, "GOCSPX-" + tail, "dop_v1_" + plain, "doo_v1_" + plain,
                      "AGE-SECRET-KEY-1" + tail.upper(), "https://hooks.slack.com/services/T0/B0/" + tail, "https://discord.com/api/webhooks/1/" + tail,
                      "https://api.telegram.org/bot12:" + tail, "https://x.webhook.office.com/webhookb2/1", "glrt-" + tail, "xapp-1-" + tail, "dckr_pat_" + tail, "hvs." + tail, "SK" + plain,
                      "https://h/a?token=" + tail, "https://h/a?x=1&sig=" + tail, "https://h/a?X-Amz-Signature=" + tail, "https://h/#access_token=" + tail, "h/a?api_key=" + tail,
                      "Authorization: Bearer " + tail, f'-H "Authorization: Bearer {tail}"', "authorization: Basic " + tail, "host=h user=u password=" + tail, "--api-key=" + tail, "a=12345;token=" + tail,
                      "https://h/a;jsessionid=" + tail, "https://h/a?a=1&amp;sig=" + tail, "PuTTY-User-Key-File-3: ssh-ed25519",
                      "one two ghp_" + tail, "x=eyJhbGciOiJ9.eyJ" + tail, "https://a@h", "https://a:b@h", "x https://a:b/c@h y"):
            self.assertTrue(rig.secret("FOO", value), value)
        for value in ("https://h/a?page=1&size=20", "https://h/a?design=blue-green", "a sg.x", "task_live_x", "https://h/a#keyboard=1", "/usr/bin:/opt/python@3/bin", "me@host.example", "a b@c https://h",
                      "https://h a@b", "@", "://", plain, "basic settings file", "di=01;34:ln=01;36:*.tar=01;31", "position=top-left,toggle_hud=Shift_R+F12", "-O2 -march=native -mtune=native", "unix:path=/run/user/1000/bus",
                      "https://h/?monkey=banana1", "https://h/?author=someone-x", "disk-0123456789abcdef", "task-0123456789abcdef0123", "git@github.com:me/r.git", "sha256:" + "0a" * 32, "https://h/#section-12345678"):
            self.assertFalse(rig.secret("FOO", value), value)
        for value, held in (("me:pw@proxy:3128", True), ("proxy:3128", False), ("a b:c d@e", False), (":@", False), ("user@host:22", False)):
            self.assertEqual(rig.secret("MY_HOST", value), held, value)
        t0 = time.monotonic()
        for value in ("://" * 43000, "a:" * 65000, "?" + "key" * 43000, "?key" * 32000, "eyJ" * 43000, "eyJa." * 26000, "-eyJ" * 32000, "basic " * 21000, "&" * 131000, "sk-" * 43000, "a_live_" * 18000):
            rig.secret("MY_HOST", value)
        self.assertLess(time.monotonic() - t0, 2)  # the longest a variable can be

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

    def let_user_1_write(self, d):
        """By an access list; the group may not."""
        entries = ((1, 7, -1), (2, 7, 1), (4, 5, -1), (16, 7, -1), (32, 5, -1))
        os.setxattr(d, "system.posix_acl_access", struct.pack("<I", 2) + b"".join(struct.pack("<HHi", *e) for e in entries))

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
        try:
            self.let_user_1_write(d)
        except OSError as e:
            self.skipTest(f"no access lists here: {e}")
        with self.group_of(me):
            self.assertFalse(ownership.mine(d))

    def test_what_is_written_after_the_cleaning(self):
        """A server that a hook or a step leaves running writes on. Its line comes here while the next thing runs, each time told by a
        file and never by a time."""
        late = f"(until [ -e {self.d}/go-$N ]; do sleep 0.01; done; echo \"$SAYS\"; : > {self.d}/said-$N) &"

        def wait(name):
            (self.d / f"go-{name}").touch()
            end = time.monotonic() + 20
            while not (self.d / f"said-{name}").exists():
                self.assertLess(time.monotonic(), end)
                time.sleep(0.01)

        class Fake:
            version = "fake 1"

            def run(self, url, collect, timeout):
                wait("page")
                return {"supported": ["navigation"], "ttfb": 1.0, "dcl": 2.0, "load": 3.0, "marks": {}}, 4.0

            def close(self):
                pass

        url = "http://127.0.0.1:1/record/hunter2-page"
        out = self.d / "b.csv"
        with mock.patch.dict(browserbench.DRIVERS, {"chromium": Fake}, clear=True), contextlib.redirect_stdout(io.StringIO()):
            browserbench.main(["--page", f"cold={url}", "--redact-page", "cold", "--before-run", f"cold=N=page SAYS='late {url}'; {late}", "--engines", "chromium", "--runs", "1",
                               "--out", str(out), "--no-monitor", "--repo", str(REPO)])
        log = (self.d / "b.csv.before-run.log").read_text()
        self.assertIn("late <redacted>", log)
        self.assertNotIn("hunter2", log)
        secret = self.d / "hunter2-private"
        waits = f"import pathlib, time\nd = pathlib.Path({str(self.d)!r})\n(d / 'go-step').touch()\nwhile not (d / 'said-step').exists(): time.sleep(0.01)"
        (self.d / "late.toml").write_text(
            f"[queue]\nname = 'late'\nlog = '{self.d}/late'\nredact = {{ '{secret}' = 'corpus:real' }}\n[[step]]\nname = 'first'\ndir = '.'\n"
            f"argv = ['sh', '-c', {json.dumps(f'N=step SAYS="late {secret}/x"; {late}')}]\n[[step]]\nname = 'second'\ndir = '.'\nargv = ['python', '-I', '-c', {json.dumps(waits)}]\n")
        q = queue.load(self.d / "late.toml")
        self.assertEqual(queue.run(q), 0)
        self.assertEqual((self.d / "late" / "first.log").read_text(), "late <corpus:real>/x\n")

    def test_the_last_act_of_a_run_follows_no_link(self):
        """The hook's log was cleaned once more at the end by its name: another user's link there led to a file that was then rewritten,
        and a run without any hook did it too."""
        class Fake:
            version = "fake 1"
            run = staticmethod(lambda url, collect, timeout: (GOOD, 4.0))
            close = staticmethod(lambda: None)
        behind, out = self.d / "behind", self.d / "r.csv"
        text = "\x1b[1mnot a log\x1b[0m\n"
        behind.write_text(text)
        log = self.d / "r.csv.before-run.log"
        log.symlink_to(behind)
        args = ["--page", "p=http://h/p", "--engines", "chromium", "--runs", "1", "--out", str(out), "--no-monitor", "--repo", str(REPO)]
        with mock.patch.dict(browserbench.DRIVERS, {"chromium": Fake}, clear=True), contextlib.redirect_stdout(io.StringIO()), self.theirs(log):
            self.assertEqual(browserbench.main(args), 0)
            self.assertEqual(behind.read_text(), text)
            with self.assertRaises(OSError):
                clean.file(log)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(browserbench.main([*args, "--before-run", "p=true"]), 0)
        self.assertEqual(behind.read_text(), text)

    def test_no_log_is_cleaned_through_anothers_link(self):
        """The log of a service and of a contender was cleaned by its name after they had ended: swapped for a link while they ran, the
        file behind it was rewritten."""
        behind, text = self.d / "behind", "\x1b[1mnot a log\x1b[0m\n"
        behind.write_text(text)

        def up(log):
            return log.exists() and "up" in log.read_text()

        def swapped(log):
            wait_until(lambda: up(log))
            log.unlink()
            log.symlink_to(behind)
            return self.theirs(log)
        s = service.Service(["sh", "-c", "echo up; exec sleep 60"], lambda: up(self.d / "service.log"), log=self.d / "service.log")
        s.start()
        with swapped(self.d / "service.log"), self.assertRaises(OSError):
            s.stop()
        self.assertIsNotNone(s.proc.poll())
        r = rig.Rig("kittest-swap", self.d / "scratch")
        p = r.spawn_contender(["sh", "-c", "echo up; exec sleep 60"], r.env_for("x"), log_path=self.d / "contender.log")
        with swapped(self.d / "contender.log"), self.assertRaises(OSError):
            r.stop_contender(p)
        self.assertIsNotNone(p.poll())
        self.assertEqual(behind.read_text(), text)
        with mock.patch.object(ownership, "own", os.open):  # the control: without the question the file behind is rewritten
            clean.file(self.d / "contender.log")
        self.assertEqual(behind.read_text(), "not a log\n")

    def test_no_result_is_written_through_anothers_link(self):
        """The CSV, the manifest and the package list lie side by side in a directory that can be /tmp, and any link there was followed."""
        behind, out = self.d / "behind", self.d / "out"
        behind.write_text("mine")
        out.mkdir()
        static = {"host": {"hostname": "h"}}
        run = types.SimpleNamespace(state={"chunks": {}}, results=out, state_path=out / "c.state.json", verdict_path=out / "c.verdict.md", name="c", spec={})

        def rows():
            w = results.Writer(out / "r.csv")
            w.row(contender="c")
            w.close()
        writers = {"r.csv": rows, "r.manifest.json": lambda: manifest.write(out / "r.csv", static, "pk", {}, {}),
                   "r.packages.txt": lambda: manifest.write(out / "r.csv", static, "pk", {}, {}), "parity.verdict.md": lambda: parity.write({}, [], (), [], out),
                   "parity.json": lambda: parity.write({}, [], (), [], out), "c.state.json": lambda: chunks.Run.save(run),
                   "c.verdict.md": lambda: chunks.Run.verdict(run, "x")}
        for name, write in writers.items():
            f = out / name
            f.symlink_to(behind)
            with self.theirs(f), self.assertRaises(OSError, msg=name):
                write()
            self.assertEqual(behind.read_text(), "mine", name)
            with mock.patch.object(ownership, "own", os.open):  # the control: without the question the file behind is written
                write()
            self.assertNotEqual(behind.read_text(), "mine", name)
            behind.write_text("mine")
            f.unlink()
            with mock.patch.object(ownership.os, "getuid", lambda real=os.getuid(): real + 1):  # a file of another user's
                f.write_text("")
                with self.assertRaises(OSError, msg=name):
                    write()
            self.assertEqual(f.read_text(), "", name)
            for mode in (0o644, 0o600):  # one's own stays as open to others as it was
                f.chmod(mode)
                write()
                self.assertEqual(f.stat().st_mode & 0o777, mode, name)
            f.unlink()
            f.symlink_to(self.d / "elsewhere")  # and one's own link is followed
            write()
            self.assertTrue(f.is_symlink() and (self.d / "elsewhere").stat().st_size, name)
            for p in (*out.iterdir(), self.d / "elsewhere"):
                p.unlink()

    def test_what_was_planted_while_the_scratch_was_open(self):
        """Closed again it was the rig's own, and `up` wrote its three records through the links that still lay there."""
        r = rig.Rig("kittest-was-open", self.d / "scratch")
        self.addCleanup(lambda: r.down())  # the rig that `r` is at the end
        r.env_for("x")
        behind = self.d / "behind"
        behind.write_text("{}")
        for name in ("load.json", "rig.json", "watch.json", "logs", "home", "new\nline"):
            planted = r.scratch / name
            if planted.exists():
                planted.rename(self.d / f"{name}-aside")
            planted.symlink_to(behind)
            with self.theirs(planted), contextlib.redirect_stdout(io.StringIO()):
                for call in (lambda: r.up(dbus=False, audio=False, gui=False), lambda: r.env_for("x"), r.headroom):
                    with self.assertRaisesRegex(SystemExit, re.escape(f"holds {name!r}, which another user put there")):
                        call()
                self.assertEqual((r.status(), r.down()), ("down", 0))
            self.assertEqual((behind.read_text(), planted.is_symlink()), ("{}", True), name)
            planted.unlink()
        for name in ("load.json", "rig.json", "watch.json"):  # one's own link in a record's place is replaced
            (r.scratch / name).symlink_to(behind)
        behind.write_text("")
        with contextlib.redirect_stdout(io.StringIO()):
            r = rig.Rig("kittest-was-open", self.d / "scratch", force=True)
            r.home = self.d
            r.up(dbus=False, audio=False, gui=False, watch=["behind"])
        self.assertEqual((behind.read_text(), [p.name for p in r.scratch.iterdir() if p.is_symlink()]), ("", []))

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

    def theirs(self, *paths):
        """These places read as another user's."""
        real, handle, names = os.lstat, os.fstat, {str(p) for p in paths}
        as_theirs = lambda st: types.SimpleNamespace(st_mode=st.st_mode, st_uid=os.getuid() + 1, st_gid=st.st_gid, st_dev=st.st_dev, st_ino=st.st_ino)  # noqa: E731

        def lstat(path, **kw):
            st = real(path, **kw)
            return as_theirs(st) if str(path) in names else st

        def fstat(fd):  # a link that was opened itself
            st = handle(fd)
            theirs = stat.S_ISLNK(st.st_mode) and any(os.path.samestat(st, real(p)) for p in names if os.path.lexists(p))
            return as_theirs(st) if theirs else st
        return mock.patch.multiple(ownership.os, lstat=lstat, fstat=fstat)

    def test_a_link_is_asked_and_followed_as_one(self):
        """Its owner was asked by name and the file opened by name again: swapped in between, another file was written (auditer's finding
        dfb91168)."""
        mine, behind, link = self.d / "mine", self.d / "behind", self.d / "link"
        for how in (ownership.own, ownership.closed):
            mine.write_text("")
            behind.write_text("kept")
            link.symlink_to("mine")  # from the link's own directory

            def then_swapped(call):
                def swaps(*a, **k):
                    got = call(*a, **k)
                    link.unlink()
                    link.symlink_to(behind)
                    return got
                return swaps
            with mock.patch.multiple(ownership.os, **{name: then_swapped(getattr(os, name)) for name in ("lstat", "readlink")}), open(link, "w", opener=how) as fh:
                fh.write("x")
            self.assertEqual((mine.read_text(), behind.read_text()), ("x", "kept"), how)
            link.unlink()
        r, w = os.pipe()  # `>(cmd)` of a shell: a link of the kernel's, whose text is no path
        with open(r) as out:
            with open(f"/dev/fd/{w}", "w", opener=ownership.own) as fh:
                fh.write("x")
            os.close(w)
            self.assertEqual(out.read(), "x")

    def test_every_link_on_the_way_is_asked(self):
        """Only the first one was: a second link behind it was followed, whoever had made it, and so was one in the middle (auditer's
        finding ad3594b0)."""
        d, handles = self.d, lambda: len(os.listdir("/proc/self/fd"))
        for sub in ("open", "deep"):
            (d / sub).mkdir()
        for name, to in (("mine", "open/second"), ("open/second", "../kept"), ("open/way", "../deep"), ("far", d / "open/way/x"), ("a", "b"), ("b", "a"),
                         ("new", "deep/made"), ("root", "/")):
            (d / name).symlink_to(to)
        before = handles()
        for how in (ownership.own, ownership.closed):
            def write(path, how=how):
                with open(path, "w", opener=how) as fh:
                    fh.write("x")
            for path, strange, at in (("mine", "open/second", "kept"), ("open/way/x", "open/way", "deep/x"), ("far", "open/way", "deep/x")):
                (d / at).write_text("kept")
                with self.theirs(d / strange), self.assertRaisesRegex(PermissionError, "another user's link") as e:
                    write(d / path)
                self.assertEqual(((d / at).read_text(), e.exception.filename), ("kept", str(d / path)))
                write(d / path)  # all of them are this user's own
                self.assertEqual((d / at).read_text(), "x")
            write(d / "new")  # a link of one's own to what is not there yet makes it, as ever
            (d / "deep/made").unlink()
            for path, error in (("a", errno.ELOOP), ("a/x", errno.ELOOP), ("none/x", errno.ENOENT), ("kept/x", errno.ENOTDIR), ("kept/", errno.ENOTDIR), ("root", errno.EISDIR)):
                for call in (write, lambda p: os.open(p, os.O_WRONLY)):  # as the kernel says it
                    with self.assertRaises(OSError) as e:
                        call(f"{d}/{path}")
                    self.assertEqual((e.exception.errno, e.exception.filename), (error, f"{d}/{path}"))
            fd = os.open(d / "deep", os.O_RDONLY)  # a link of the kernel's in the middle
            write(f"/dev/fd/{fd}/y")
            os.close(fd)
            self.assertEqual((d / "deep/y").read_text(), "x")
            (d / "deep/y").unlink()
        self.assertEqual(handles(), before)

    def test_65534_is_an_account_like_any_other(self):
        """A container shows the host's root as 65534, so that number was no stranger, on a machine of its own too, where services run as it
        (auditer's finding 9284b7a7)."""
        if os.stat("/").st_uid:
            self.skipTest("in such a container already")
        d = self.d.resolve()
        for sub in ("open", "deep/x"):
            (d / sub).mkdir(parents=True)
        for name, to in (("open/way", "../deep"), ("open/last", "../deep/file"), ("far", "open/way")):
            (d / name).symlink_to(to)
        whole, some = "         0          0 4294967295\n", "         0       1000          1\n         1     100000      65536\n"  # it is mapped in both

        real = ownership._open

        def asked(theirs, *paths, knows=some, links=(), shared=()):  # which of these are followed, by the look before a write and by the write
            # the directories above `d` count as closed to others, as those above /home are: a temp dir lies in one open to all
            text = mock.Mock(side_effect=knows) if knows is OSError else lambda p: {"/proc/self/uid_map": knows}[p]
            with self.theirs(*(d / t for t in theirs.split())), mock.patch.multiple(ownership, NOBODY=os.getuid() + 1, LINKS=links, SHARED=shared,
                    _open=lambda p, st: p not in d.parents and real(p, st)), \
                    mock.patch.object(procfs, "text", text):
                got = []
                for path in paths:
                    got.append(ownership.way_in(d / path) is None)
                    try:
                        with open(d / path, "w", opener=ownership.own):
                            got.append(True)
                    except PermissionError:
                        got.append(False)
                return got
        links = (("open/way", "open/way/file", "far/file"), ("open/last", "open/last"))
        for link, *paths in links:
            for knows in (whole, OSError):  # a kernel without user namespaces has no such file
                self.assertEqual(asked(link, *paths, knows=knows), [False] * 2 * len(paths), link)
            # in a container too, whoever holds it: that directory's owner may be the stranger (auditer's finding 1bde21f0)
            for theirs in (link, f"open {link}"):
                self.assertEqual(asked(theirs, *paths), [False] * 2 * len(paths), theirs)
                self.assertEqual(asked(theirs, *paths, links=("/not/there", d / "open")), [True] * 2 * len(paths), theirs)  # the system's place
        self.assertEqual([asked("deep", "deep/x/file", knows=knows)[0] for knows in (whole, OSError, some)], [False, False, True])  # a directory
        for mode in (0o777, 0o1777):  # who can write there can have made the link
            (d / "open").chmod(mode)
            for link, *paths in links:
                self.assertEqual(asked(link, *paths, links=(d / "open",)), [False] * 2 * len(paths), link)
        # sticky keeps others out, and not the directory's owner: only the system's own is one to work under
        self.assertEqual([asked("open", "open/file", shared=shared)[0] for shared in ((), (d / "deep",), (d / "open",))], [False, False, True])
        (d / "open").chmod(0o777)
        self.assertFalse(asked("open", "open/file", shared=(d / "open",))[0])  # and that only while it is sticky
        # in a place open to all anybody can have made a directory and closed it since (auditer's finding 9ca8eee3): /home passes, this not
        (d / "open").chmod(0o1777)
        (d / "open/theirs/mine").mkdir(parents=True)
        (d / "open/away").symlink_to(d / "deep")
        ways = ("open/theirs/file", "open/theirs/mine/file", "open/file", "open/../deep/x/file", "open/away/x/file")
        for theirs, passes in (("open open/theirs deep", (False, False, True, True, True)), ("open open/theirs/mine", (True, False, True, True, True))):
            self.assertEqual(asked(theirs, *ways, shared=(d / "open",))[::2], list(passes), theirs)
        # and so in any other that is open to all: it need not be one the kit knows by name (auditer's finding 920bb5b3)
        for theirs, passes in (("open/theirs", (False, False, True, True, True)), ("open/theirs/mine", (True, False, True, True, True))):
            self.assertEqual(asked(theirs, *ways, shared=(d / "deep",))[::2], list(passes), theirs)
        self.assertEqual(asked("deep/x", "deep/x/file")[::2], [True])  # what lies above this one is closed to others
        (d / "open").chmod(0o755)
        try:
            self.let_user_1_write(d / "open")
        except OSError:
            return  # a filesystem without access lists
        for link, *paths in links:
            self.assertEqual(asked(link, *paths, links=(d / "open",)), [False] * 2 * len(paths), link)
        (d / "open").chmod(0o1775)  # an access list that lets one other write opens a directory as well
        self.assertEqual(asked("open/theirs", "open/theirs/file", "open/file")[::2], [False, True])

    def test_a_link_of_the_kernels_lies_on_a_mounted_proc(self):
        """Without one, `/proc` is a directory of the disk, and every link on that disk was opened by name, the ones behind it unasked."""
        real, d = os.stat, self.d.resolve()
        (d / "first").symlink_to("second")
        (d / "second").symlink_to("file")

        def none_mounted(path, **kw):
            if str(path).startswith("/proc/self/") and not str(path).startswith("/proc/self/fd/"):
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
            return real(d if path == "/proc" else path, **kw)
        for proc in (real, none_mounted):
            with mock.patch.object(ownership.os, "stat", proc), self.theirs(d / "second"), self.assertRaises(PermissionError):
                open(d / "first", "w", opener=ownership.own).close()
        self.assertFalse((d / "file").exists())
        self.assertEqual([ownership._on_proc(real(p)) for p in ("/proc", "/proc/self/fd", "/", d)], [True, True, False, False])

    def test_in_a_container(self):
        """In one where `/`, `/dev` and `/proc/self` show as 65534's a result is written, and so is what goes to a shell's `>(cmd)`."""
        box = ["unshare", "--user", "--map-current-user"]
        if subprocess.run([*box, "true"], capture_output=True).returncode:
            self.skipTest("no user namespaces here")
        code = (f"import os, sys\nsys.path.insert(0, {str(REPO)!r})\nfrom bench_kit import ownership\nassert os.stat(\"/\").st_uid == 65534\n"
                f"print(ownership.way_in({str(self.d)!r}), ownership.way_in(\"/var/run/user\"), ownership.way_in(\"/dev/shm/x\"))\nr, w = os.pipe()\n"
                f"for to in ({str(self.d / 'out')!r}, f\"/dev/fd/{{w}}\", \"/dev/stdout\"):\n    with open(to, \"w\", opener=ownership.own) as fh: fh.write(\"x\")\n"
                "print(os.read(r, 9))\n")
        r = subprocess.run([*box, sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=20)
        self.assertEqual((r.stdout, (self.d / "out").read_text()), ("xNone None None\nb'x'\n", "x"), r.stderr)

    def test_the_scratch_is_closed(self):
        """With the umask's mode another user of a shared group could put a `.config` into a contender's HOME (auditer's finding d3805642).
        The owner, 2026-12-24: the rig closes the directory it was given by itself, and touches nothing in it (D-173)."""
        mode = lambda p: p.stat().st_mode & 0o777  # noqa: E731
        self.addCleanup(os.umask, os.umask(0o002))
        r = rig.Rig("kittest-new", self.d / "a/scratch")
        r.env_for("x")
        self.assertEqual((mode(r.scratch), mode(r.scratch / "home")), (0o700, 0o700))
        r = rig.Rig("kittest-there", self.d / "scratch")
        for p, m in ((".", 0o755), ("home", 0o755), ("corpus", 0o550)):
            (r.scratch / p).mkdir(parents=True, exist_ok=True)
            (r.scratch / p).chmod(m)
        (r.scratch / "f").write_text("")
        (r.scratch / "f").chmod(0o666)
        with contextlib.redirect_stdout(io.StringIO()):
            r.status(), r.down()
        self.assertEqual(mode(r.scratch), 0o755)  # who only looks changes nothing
        r.env_for("x")
        self.assertEqual([mode(r.scratch / p) for p in (".", "home", "corpus", "f")], [0o700, 0o755, 0o550, 0o666])
        (r.scratch / "home").chmod(0o777)
        with self.assertRaisesRegex(SystemExit, "holds 'home', a directory that others can write to"):
            r.env_for("x")
        (r.scratch / "home").chmod(0o755)
        with mock.patch.object(ownership.os, "fchmod"), self.assertRaisesRegex(SystemExit, "stays open to others"):  # a disk without modes
            r.scratch.chmod(0o755)
            r.env_for("x")

    def test_every_step_of_the_way_is_looked_at(self):
        """auditer's: /tmp/a led to /tmp/open/b, and that to /tmp/good; whoever can write to /tmp/open can turn `b`."""
        d = self.d.resolve()
        for name in ("good/x", "open", "shut/deep"):
            (d / name).mkdir(parents=True)
        (d / "open").chmod(0o777)
        for link, to in (("open/b", d / "good"), ("a", d / "open/b"), ("rel", "open/b"), ("chain", "rel"), ("up", "shut/deep/../../open/b"),
                         ("shut/deep/back", "../../a"), ("fine", "good"), ("fine2", d / "fine"), ("loop", "loop")):
            os.symlink(to, d / link)
        for path in ("a/x", "rel/x", "chain/x", "up/x", "shut/deep/back/x", "a", "open/b", "open/new", "open/b/x", "shut/../open/new/y", "a/not/there"):
            self.assertEqual(ownership.way_in(d / path), d / "open", path)
        for path in ("good/x", "fine/x", "fine2/x", "shut/deep", "open", "fine/not/there", "open/../good/x"):
            self.assertIsNone(ownership.way_in(d / path), path)
        with self.assertRaises(OSError):
            ownership.way_in(d / "loop" / "x")
        with contextlib.chdir(d):
            self.assertEqual((ownership.way_in("a/x"), ownership.way_in("fine/x")), (d / "open", None))
        for link in ("fine", "fine2"):
            with self.theirs(d / link):
                self.assertEqual(ownership.way_in(d / "fine2/x"), d / link)

    def test_nothing_is_made_before_the_look(self):
        """auditer's: with /tmp/bench somebody else's link, /tmp/bench/logs/night was refused, and stood there all the same."""
        d = self.d.resolve()
        (d / "mine").mkdir()
        os.symlink(d / "mine", d / "bench")
        (d / "open").mkdir()
        (d / "open").chmod(0o777)
        spec = {"s": (d / "mine", lambda p: True, 0)}

        def marks(path):
            with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(path)}):
                marker.mark_dir()

        def refused(make, path):
            with self.assertRaisesRegex(SystemExit, "another user"):
                make(path)
        for make in (marks, lambda p: corpus.build(p, "c", spec, out=lambda *_: None), lambda p: rig.Rig("kittest-made", p).env_for("x"),
                     lambda p: cmdbench.run([cmdbench.Contender("t", lambda w, c: ["true"], "1")], d / "mine", "c", 1, d / "out" / "x.csv", REPO,
                                            scratch=p, log=lambda *_: None, floor_n=0, monitor=False)):
            with self.theirs(d / "bench"):
                refused(make, d / "bench" / "logs" / "night")
                refused(make, d / "bench")
            refused(make, d / "open" / "logs" / "night")
        self.assertEqual([p.name for name in ("mine", "open") for p in (d / name).iterdir()], [])
        real = os.mkdir

        def faster(path, *a, **kw):  # somebody makes the first directory in the moment between the look and ours
            real(path, *a, **kw)
            raise FileExistsError(str(path))
        with self.theirs(d / "mine" / "new"), mock.patch.object(ownership.os, "mkdir", faster):
            self.assertIn("another user can change", ownership.made(d / "mine" / "new" / "deep"))
        self.assertEqual(list((d / "mine" / "new").iterdir()), [])
        self.assertIsNone(ownership.made(d / "bench" / "logs" / "night", 0o700))  # this user's own link
        self.assertEqual(oct((d / "mine/logs/night").stat().st_mode & 0o777), "0o700")

    def test_the_scratch_is_where_it_was(self):
        """auditer's: /tmp/scr led to /tmp/evil when the rig was named; without the link it checked one directory and used the other."""
        d = self.d.resolve()
        for name in ("evil", "good", "elsewhere"):
            (d / name).mkdir()
        os.symlink(d / "evil", d / "scr")
        r = rig.Rig("kittest-where", d / "scr")
        self.assertTrue(r.env_for("x")["HOME"].startswith(str(d / "evil")))
        os.unlink(d / "scr")
        for again in (lambda: None, lambda: os.symlink(d / "good", d / "scr")):
            again()
            for call in (lambda: r.env_for("x"), lambda: r.up(dbus=False)):
                with self.assertRaisesRegex(SystemExit, "led to .*evil and leads to"):
                    call()
        self.assertEqual([p.name for p in (d / "good").iterdir()], [])
        with contextlib.chdir(d):
            r = rig.Rig("kittest-where", "rel")
            os.chdir(d / "elsewhere")
            self.assertEqual(r.env_for("x")["HOME"], str(d / "rel" / "home" / "x"))
        self.assertEqual([p.name for p in (d / "elsewhere").iterdir()], [])

    def test_a_state_without_its_rig_steers_nothing(self):
        """auditer's: a `rig.json` from before a reboot named the bus, the sound and the display under a name in /tmp that is free."""
        r = rig.Rig("kittest-stale", self.d / "scratch")
        r.env_for("x")
        sock = f"{r.rt}/sway-ipc.sock"
        r.save({"procs": [], "dbus": True, "audio": True, "gui": {"wayland": "wayland-1", "swaysock": sock, "x11": ":7"}})

        def named(env):  # what of an environment leads to the rig; the token is its name, no address
            return sorted(k for k, v in env.items() if k != rig.TOKEN and str(r.rt) in v or k in ("WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK"))
        look = lambda: (named(r.env_for("x")), named(r.driver_env()))  # noqa: E731
        self.assertEqual(look(), ([], []))
        with self.assertRaisesRegex(SystemExit, "needs the rig up"):
            r.start_daemon("d", ["sleep", "1"])
        r.rt.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, r.rt)
        both = ["DISPLAY", "SWAYSOCK", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"]
        self.assertEqual(look(), (sorted(both + ["DBUS_SESSION_BUS_ADDRESS", "PIPEWIRE_RUNTIME_DIR"]), both))
        (r.rt / rig.STARTER).write_text(json.dumps({"scratch": str(self.d / "another"), "pid": 1}))  # another run's rig of this name
        self.assertEqual(look(), ([], []))

    def test_a_rigs_records_after_a_power_cut(self):
        """A file that was being written then is empty, zero bytes or half of one, and `up` and `down` both ended on it until somebody
        deleted it by hand."""
        r = rig.Rig("kittest-cut", self.d / "scratch")
        r.env_for("x")
        for doc in ("", "\0" * 300, '{"procs": [{"pi', "5", "[1]", "null", "{}", '{"procs": 5}', '{"procs": [5]}', '{"procs": [{"pid": "x"}]}', "[" * 100000):
            with self.subTest(doc[:20]), contextlib.redirect_stdout(io.StringIO()) as out:
                for f in (r.state_file, r.load_file, r.scratch / "watch.json"):
                    f.write_text("" if f.name == "watch.json" and doc[:2] == "{\"" and doc[-1] == "}" else doc)
                r.rt.mkdir(mode=0o700, exist_ok=True)
                self.assertEqual(r.status(), "down")
                self.assertNotIn("WAYLAND_DISPLAY", r.env_for("x"))
                self.assertEqual((r.down(), r.rt.exists(), r.state_file.exists(), (r.scratch / "watch.json").exists()), (0, False, False, False))
                if doc not in ("{}",):
                    self.assertIn("counts as none", out.getvalue())

    def test_a_scratch_open_to_others_says_nothing(self):
        """`up` refused it, and `down` after that followed the link that stood there for `load.json` and wrote over the file behind."""
        r = rig.Rig("kittest-open", self.d / "scratch")
        r.env_for("x")
        behind = self.d / "behind"
        behind.write_text("{}")
        r.state_file.write_text(json.dumps({"procs": [], "load_before": {"why": "planted"}, "gui": None}))
        r.load_file.symlink_to(behind)
        os.chmod(r.scratch, 0o777)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            with self.assertRaisesRegex(SystemExit, "that nobody else can write to"):
                rig.Rig("kittest-open", self.d / "scratch").headroom()
            self.assertEqual(rig.Rig("kittest-open", self.d / "scratch").status(), "down")
            self.assertEqual(rig.Rig("kittest-open", self.d / "scratch").down(), 0)
        self.assertIn("counts as none: the scratch", said.getvalue())
        self.assertEqual((behind.read_text(), r.state_file.exists()), ("{}", True))  # nothing there is touched, a sticky scratch would refuse it half way
        os.chmod(r.scratch, 0o755)  # and in a scratch of one's own a link in that place is replaced, not followed
        r = rig.Rig("kittest-open", self.d / "scratch", force=True)
        with contextlib.redirect_stdout(io.StringIO()):
            r.headroom()
        self.assertEqual((behind.read_text(), r.load_file.is_symlink()), ("{}", False))

    def test_a_runtime_directory_of_anothers_says_nothing(self):
        """Its record was read before anybody asked whose it is: `down` waited for good on a pipe there, and a planted record of any live
        process made it say "left alone" and stop nothing."""
        r = rig.Rig("kittest-planted", self.d / "scratch")
        r.rt.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, r.rt)
        planted = r.rt / rig.STARTER
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        planted.write_text(json.dumps({"scratch": str(self.d / "another"), "pid": other.pid, "start_time": marker.start_time(other.pid)}))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(r.down(), 0)  # the control: a record in a directory of our own is the rig's word
            self.assertIn("left alone", said.getvalue())
            os.chmod(r.rt, 0o755)
            with self.assertRaisesRegex(SystemExit, "is not this rig's"):
                r.down()
            planted.unlink()
            os.mkfifo(planted)
            for mode in (0o755, 0o700):
                os.chmod(r.rt, mode)
                got = []
                t = threading.Thread(target=lambda: got.append(r._starter()), daemon=True)
                t.start()
                t.join(10)
                self.assertEqual(got, [{}], oct(mode))

    def test_a_user_without_a_name(self):
        def nobody(uid):
            raise KeyError(uid)
        d = self.d / "shared"
        d.mkdir()
        d.chmod(0o775)
        with mock.patch.object(ownership.pwd, "getpwuid", nobody):
            self.assertFalse(ownership.mine(d))
            d.chmod(0o755)
            self.assertTrue(ownership.mine(d))
            for env, home in (({"HOME": "/somewhere"}, "/somewhere"), ({}, "/")):
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(str(rig._real_home()), home)
                    clean.pairs()
        r = subprocess.run([sys.executable, "-I", "-c", "import pwd, sys\ndef nobody(uid): raise KeyError(uid)\npwd.getpwuid = nobody\n"
                            f"sys.path.insert(0, {str(REPO)!r})\nfrom bench_kit import *\nimport bench_kit.rig, bench_kit.cmdbench, bench_kit.labels as n\nn.load()"],
                           env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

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
                    "D&eacute;j&#224;", "D&#233j&#xe0/", "D\\u{e9}j\\u{0000e0}", "D\\x{e9}j\\x{E0}", "D%u00e9j%u00E0", "D%25u00e9j%25u00e0", "D=C3=A9j=C3=A0", "/my notes//D\u00e9j\u00e0/", "/my notes/././D\u00e9j\u00e0", '\\\\/my notes\\\\/D\\\\u00e9j\\\\u00e0', "who=3DJ=C3=B6rg Bo", "D\\\\u{e9}j\\\\u{e0}", "D\u00c3\u00a9j\u00c3\u00a0", "De\u0301ja\u0300", "my%2520notes", "Last+Word", "JO\u0308RG%20bo"):
            got = browserbench._redacted(f"<{odd}>", [url]).lower()
            self.assertEqual([part for part in ("tageb", "notes", "d\u00e9", "303", "eacute", "\u00e3", "ja", "last", "word", "bo") if part in got], [], odd)
        long = [f"https://host.example/{i}/" + "/".join(f"directory {k} \u00e9" for k in range(40)) + "?" + "&".join(f"key{k}=value {k}" for k in range(40)) for i in range(20)]
        t0 = time.monotonic()
        self.assertNotIn("directory", browserbench._redacted("INFO GET /directory%201%20%C3%A9 200 0.3 ms\n" * 20000 + "/directory 7 \u00c3\u00a9/", long))
        self.assertLess(time.monotonic() - t0, 5)
        for text in ("a \u00e9\u00e8 \u201cq\u201d 100% 50%25 C:\\new\\x &amp; &nope; \\", "\u6f22\u5b57 \\u6f22 \\ud83d end", "\u00c3 \u00c3\u00a9"):
            self.assertEqual(browserbench._redacted(text, [url]), text)  # what is no part of it stays as it is written
            self.assertEqual(browserbench._redacted(f"{text} my%20notes {text}", [url]), f"{text} <redacted> {text}")
        for text, url in (("GET /?k=cafe1&year=2023 =20 =CA", "http://h.example/?k=cafe1&year=2023"), ("a=1&notes;b=copy", "http://h.example/?a=1&notes;b=copy"),
                          ("a=1&notes=deg;&copyright=x", "http://h.example/?a=1&notes=deg;&copyright=xxxx")):  # no codes, though they look like some
            got = browserbench._redacted(text, [url])
            self.assertEqual([w for w in ("cafe1", "2023", "notes", "copy") if w in got], [], got)
        for host in ("2001:db8:0:0:0:0:0:1f", "2001:0db8:0000:0000:0000:0000:0000:001f", "2001:DB8::1F"):
            self.assertNotIn("1f", browserbench._redacted(f"refused by [{host}]:8", ["http://[2001:db8::1f]:8/x"]).lower())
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

    def test_the_tested_program_says_its_version_as_a_contender(self):
        """It was asked with everything the driver has: the caller's tokens, the real HOME and the network."""
        prog = self.d / "prog"
        with open(os.open(prog, os.O_WRONLY | os.O_CREAT, 0o755), "w") as fh:
            fh.write("#!/bin/sh\necho \"token=$GITHUB_TOKEN home=$HOME there=$(ls -A \"$HOME\" | wc -l) links=$(ls /sys/class/net | wc -l) kept=$KEPT $1\"\n"
                     "ip -o link 2>/dev/null | wc -l\n: > \"$HOME/left\"\n")
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "hunter2", "KEPT": "yes"}):
            said = manifest.build_record(prog)["version"]
            asked = manifest.build_record(prog, [str(prog), "-V"])["version"]
        words = dict(w.partition("=")[::2] for w in said.split("\n")[0].split())
        self.assertEqual((words["token"], words["there"], words["kept"], said.split("\n")[-1]), ("", "0", "yes", "1"), said)  # one link: its own loopback
        self.assertNotEqual(words["home"], str(Path.home()))
        self.assertFalse(Path(words["home"]).exists())
        self.assertIn("-V", asked)

    def test_a_version_without_end(self):
        """All that the program printed in 20 s was kept, and what it had started stayed behind."""
        prog, up, child = self.d / "prog", self.d / "up", self.d / "child"
        shutil.copy(shutil.which("sleep"), child)  # found by this path: its number is another one inside its own process namespace

        def left():
            def runs(p):
                try:
                    return str(child).encode() in p.read_bytes()
                except OSError:
                    return False
            return [p for p in Path("/proc").glob("[0-9]*/cmdline") if runs(p)]

        def asked(script):
            up.unlink(missing_ok=True)
            with open(os.open(prog, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o755), "w") as fh:
                fh.write("#!/bin/sh\n" + script)
            return manifest.build_record(prog)["version"]
        t0, before = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.assertEqual(asked("exec cat /dev/zero"), "? (over 64 KB)")
        self.assertLess(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before, 50_000)
        for how in ("", "setsid "):  # one in a session of its own got away (auditer's finding 76115f75)
            starts = f"{how}sh -c ': > {up}; exec {child} 60' & until [ -e {up} ]; do :; done\n"
            quiet = starts.replace("60' &", "60' > /dev/null &")
            self.assertEqual(asked(f"{starts}exec cat /dev/zero"), "? (over 64 KB)")
            wait_until(lambda: not left())
            self.assertLess(time.monotonic() - t0, 10)
            with mock.patch.object(manifest, "VERSION_S", 1.0):
                for script in (f"{starts}echo 1.2; wait", f"{quiet}exec >&-; wait"):  # it hangs; it says nothing more
                    self.assertEqual(asked(script), "? (TimeoutExpired)")
                    wait_until(lambda: not left())
            for script in (starts, quiet):  # it ends, and with it a child that would keep its output open
                self.assertEqual(asked(f"{script}echo 1.2"), "1.2")
                wait_until(lambda: not left())
        for first in ("", "os.kill(0, 9)\n"):  # it switches its death signal off, or ends `unshare` by their group too (auditer's finding 70c895ab)
            with mock.patch.object(manifest, "VERSION_S", 1.0):
                said = asked(f"exec {sys.executable} -I -c 'import ctypes, os\nctypes.CDLL(None).prctl(1, 0, 0, 0, 0)\nsleep = [\"{child}\", \"60\"]\n"
                             f"if not os.fork(): os.setsid(); open(\"{up}\", \"w\"); os.execv(sleep[0], sleep)\nwhile not os.path.exists(\"{up}\"): pass\n"
                             f"{first}try: os.setsid()\nexcept OSError: pass\nos.execv(sleep[0], sleep)'\n")
            self.assertEqual((left(), up.exists(), said), ([], True, "? (TimeoutExpired)"), first)
        self.assertEqual([asked(s) for s in ("printf 'v 1\\r\\nb\\n\\n'", "echo 1.2; exit 3", "head -c 65536 /dev/zero | tr '\\0' x")],
                         ["v 1\nb", "? (exit 3)", "x" * 65536])

    def test_the_kernels_command_line(self):
        line = ("BOOT_IMAGE=/vmlinuz root=UUID=11-22 rw resume=/dev/mapper/swap cryptdevice=UUID=33:root rd.luks.name=44=home ip=10.0.0.1::x "
                "mitigations=off amdgpu.ppfeaturemask=0xffff quiet secretword isolcpus=2-7 video=DP-1:1920x1080@60 loglevel=$(x)")
        got = manifest.kernel_words(line).split()
        self.assertEqual(got, ["BOOT_IMAGE=<redacted>", "root=<redacted>", "rw", "resume=<redacted>", "cryptdevice=<redacted>",
                               "rd.luks.name=<redacted>", "ip=<redacted>", "mitigations=off", "amdgpu.ppfeaturemask=0xffff", "quiet", "<redacted>",
                               "isolcpus=2-7", "video=DP-1:1920x1080@60", "loglevel=<redacted>"])


TITLE = "\x1b]0;taken\x07"  # sets the terminal's title; the same as a C1 control below
C1 = "\u009d0;taken\u009c"


FORGED = "verdict: 0 flagged -> PASS"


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

    def test_no_name_is_a_line_of_any_tool(self):
        """Every tool a user starts, with what it reads named or worded so that a line of its own would read as a verdict. auditer
        found one such line per round, in another tool each time."""
        for sep in ("\n", "\r", "\x85", "\u2028", "\x0b", "\x1b[1E"):
            bad = f"x{sep}{FORGED}{sep}y"
            d = self.d / f"dir{ord(sep[0])}"
            (d / "nights").mkdir(parents=True)
            man = {"kind": "gui", "rig": {"kind": bad}, "tested": {"describe": bad}, "host": bad}
            a, b = (self.csv(f"dir{ord(sep[0])}/{n}{bad}.csv", v, manifest_of=man, contender=bad, metric=bad) for n, v in (("a", [1] * 5), ("b", [9] * 5)))
            (d / f"m{bad}.toml").write_text((f'[r]\nnote = {json.dumps(bad)}\ncommand = ["true", {json.dumps(bad)}]\n[[r.chunk]]\nid = {json.dumps(bad)}\n'))
            (d / "q.toml").write_text(f'[queue]\nname = "q"\nlog = {json.dumps(str(d / bad))}\nalongside = ["true", {json.dumps(bad)}]\n[[step]]\nname = "s"\n'
                                      f'dir = {json.dumps(bad)}\nargv = ["true", {json.dumps(bad)}]\noutputs = [{json.dumps(bad + "/*.csv")}]\n')
            (d / "bad.toml").write_text(f'[queue]\nname = {json.dumps(bad)}\nlog = "l"\n{json.dumps(bad)} = 1\n')
            (d / "log").mkdir()
            (d / "log" / "series.log").write_text("2026-01-01 00:00:00 start s\n")
            (d / "log" / "summary.json").write_text(json.dumps({"queue": bad, "steps": [{"name": bad, "rc": bad, "start": bad, "end": bad}]}))
            ma, mb = (str(Path(p).with_suffix("")) + ".manifest.json" for p in (a, b))
            none = str(d / f"none{bad}")
            runs = [["compare", a, "--", b], ["compare", a, "--", none], ["compare", "--skip", bad, "--tolerance", bad + "=1", a, "--", b], ["parity", a, "--", b], ["parity", a, "--", none],
                    ["parity", "--skip", bad, "--write", str(d / f"out{bad}"), a, "--", b], ["report", a, b], ["report", none], ["report", "--rename", bad, a], ["report", "--parity", none, a],
                    ["crosscheck", str(d / "log")], ["crosscheck", none], ["crosscheck", str(d)], ["manifest", "--diff", ma, mb], ["manifest", "--diff", ma, none],
                    ["queue", str(d / "q.toml"), "--dry-run"], ["queue", str(d / "bad.toml"), "--dry-run"], ["queue", none], ["chunks", "--help"], ["sweep", bad],
                    ["rig", "status", "--project", bad, "--scratch", none], ["rig", "status", "--project", "kittest-line", "--scratch", none], ["busy", "--project", bad, "--", "true", bad],
                    ["busy", "--", none], ["marker", "plan", "--start", bad, "--project", bad, "--until", bad], ["marker", bad], ["status", "--queue", bad], ["status", bad],
                    ["chunks", "--matrix", str(d / f"m{bad}.toml"), "--results", str(d), "--run", bad], ["chunks", "--matrix", str(d / f"m{bad}.toml"), "--results", str(d), "--run", "r", "--status"],
                    ["chunks", "--matrix", none, "--results", str(d), "--run", "r"], ["browserbench", "--page", bad + "=http://127.0.0.1:1/", "--before-run", bad, "--runs", "1", "--out", str(d / "o.csv")],
                    ["browserbench", "--page", bad, "--runs", "1", "--out", none]]
            env = {**os.environ, "BENCH_KIT_MARK_DIR": str(self.d / "tool-marks")}
            going = [(r, subprocess.Popen([sys.executable, "-I", str(REPO / "tools" / f"{r[0]}.py"), *r[1:]], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, cwd=self.d)) for r in runs]
            for r, p in going:
                said = p.communicate(timeout=60)[0].decode(errors="replace")
                with self.subTest(sep=sep, tool=r[0], args=r[1:4], said=said[-700:]):
                    self.assertEqual([line for line in said.splitlines() if line.strip().startswith(FORGED)], [])
                    self.assertNotIn("\x1b", said)
            for f in d.rglob("*.md"):
                self.assertEqual([line for line in f.read_text().splitlines() if line.strip().startswith(FORGED)], [], f)

    def test_every_message_is_one_line(self):
        """`say` is for a text made of lines; a message with a name in it goes through `tell`."""
        found = [f"{p.name}:{n}" for p in sorted((REPO / "bench_kit").glob("*.py")) if p.name not in ("clean.py", "known.py", "labels.py", "box_requires.py")
                 for n, text in enumerate(p.read_text().splitlines(), 1) if re.search(r"clean\.say\((f['\"]|e\b|str\(|describe)", text)]
        self.assertEqual(found, [])
        mains = {p.name: p.read_text() for p in (REPO / "bench_kit").glob("*.py")}
        self.assertEqual([name for name, text in sorted(mains.items()) if "argparse.ArgumentParser(" in text and name != "clean.py"], [])
        bare = [f"{name}: {m[2]}" for name, text in sorted(mains.items()) if name != "box_requires.py" for m in re.finditer(r"(?m)^(.*)\n(def (?:\w+_)?main\(.*)$", text)
                if not m[1].startswith(("@clean.", "@_clean."))]
        self.assertEqual(bare, [])

    def test_a_record_nested_too_deep(self):
        deep = {"list": "[" * 200000, "closed": "[" * 5000 + "]" * 5000, "map": '{"a":' * 3000 + "1" + "}" * 3000}
        for name, text in deep.items():
            with self.assertRaisesRegex(ValueError, "nested too deep", msg=name):
                clean.parsed(text)
        with self.assertRaisesRegex(ValueError, "nested too deep"):
            clean.parsed("a = " + "[" * 5000 + "]" * 5000, tomllib.loads)
        self.assertEqual(clean.parsed('{"a": [[[1]], {"b": {}}]}'), {"a": [[[1]], {"b": {}}]})
        with self.assertRaises(ValueError):
            clean.parsed("{")
        layers = self.d / "layers"
        layers.mkdir()
        for name, text in deep.items():
            (layers / f"{name}.json").write_text(text)
        self.assertEqual(vklayers.off({"VK_IMPLICIT_LAYER_PATH": str(layers)}), ({}, {"off": {}, "kept": [], "unreadable": ["closed.json", "list.json", "map.json"]}))
        marks = self.d / "deep-marks"
        marks.mkdir(mode=0o700)
        (marks / "x.json").write_text(deep["list"])
        with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(marks)}):
            self.assertEqual(marker.live(), [])
        a = self.csv("deep.csv", [1] * 5)
        Path(a).with_suffix(".manifest.json").write_text(deep["closed"])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(compare.main([a, "--", a]), 2)
        self.assertIn("nested too deep", err.getvalue())

    def test_a_record_of_another_shape(self):
        """Valid JSON or TOML that holds something else: an ordinary error or a line that says so, never the end of a tool in the middle."""
        odd = ["5", '"x"', "[]", "[1]", "{}", "null", "1e999", "NaN", "", "\0", '{"a": ' + "9" * 5000 + "}", '{"layer": 5}', '{"layers": [5]}', '{"layer": {"name": 5, "disable_environment": 5}}',
               '{"queue": "q", "steps": 5}', '{"queue": "q", "steps": [5]}', '{"queue": "q", "steps": [{}]}', '{"metrics": 5}', '{"metrics": {"m": 5}}', '{"rig": [1], "profile": 5, "tested": "x"}',
               '{"rig": {"name": [1]}, "tested": {"describe": 5, "compilers": 5}, "start": 5}', '{"pid": "x", "kind": 5, "project": [], "started": {}, "what": 1}']
        a = self.csv("shape.csv", [1] * 5)
        man, par, layers, marks, log = (self.d / n for n in ("shape.manifest.json", "parity.json", "odd-layers", "odd-marks", "odd-log"))
        for d in (layers, log):
            d.mkdir()
        marks.mkdir(mode=0o700)
        (log / "series.log").write_text("")
        calls = ((man, lambda: compare.report([a], [a])), (man, lambda: parity.verdict([([a], [a])])), (man, lambda: report.table([a], out=str)), (man, lambda: manifest.diff(str(man), str(man))),
                 (par, lambda: report.table([a], out=str, parity=str(par))), (layers / "x.json", lambda: vklayers.off({"VK_IMPLICIT_LAYER_PATH": str(layers)})), (marks / "x.json", marker.live),
                 (log / "summary.json", lambda: crosscheck.main([str(log)])))
        with mock.patch.dict(os.environ, {"BENCH_KIT_MARK_DIR": str(marks)}), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            for path, call in calls:
                for doc in odd:
                    path.write_text(doc)
                    with self.subTest(path=path.name, doc=doc[:60]), contextlib.suppress(ValueError, SystemExit):
                        call()
                path.unlink()
        head = '[queue]\nname="q"\nlog="l"\n'
        for doc in ("step = 5", "queue = [1]", "step = [5]\n" + head, head + "step = 5", '[queue]\nname="q"\nlog=5\n[[step]]\nname="s"\ndir="."\nargv=["x"]', head + '[[step]]\nname="s"\ndir=5\nargv=["x"]',
                    head + '[[step]]\nname=5\ndir="."\nargv=["x"]', "r = 5", "[r]", "[r]\nchunk = 5", "[r]\nchunk = [5]", "[[r]]\nx = 1", "[[r.chunk]]\nid = 5", ""):
            (self.d / "odd.toml").write_text(doc)
            for read in (lambda: queue.load(self.d / "odd.toml"), lambda: chunks.Run(str(self.d / "odd.toml"), str(self.d), "r")):
                with self.subTest(doc), self.assertRaises((ValueError, SystemExit)):
                    read()

    def test_an_error_and_what_it_carries(self):
        """Python prints an error's words as they are, and its notes, its cause and a group's members too."""
        def stop(how):
            if how == "group":
                raise ExceptionGroup(f"g\n{FORGED}", [ValueError(f"first\n{FORGED}"), OSError(2, "second", f"file\n{FORGED}")])
            if how == "note":
                e = ValueError("noted")
                e.add_note(f"n\n{FORGED}")
                raise e
            if how == "cause":
                try:
                    raise OSError(2, "the cause", f"file\n{FORGED}")
                except OSError as e:
                    raise ValueError(f"the end\r{FORGED}") from e
            if how == "syntax":
                compile(f"a = (\n{FORGED}", f"n\n{FORGED}", "exec")
            raise SystemExit([f"a list\n{FORGED}"] if how == "object" else f"words\n{FORGED}")
        for wrap, code in ((clean.program, 1), (clean.verdict, 2)):
            for how, said in (("group", ("first", "second")), ("note", ("noted", "n ")), ("cause", ("the cause", "the end")), ("syntax", ("SyntaxError",)), ("object", ("a list",)), ("words", ("words",))):
                err = io.StringIO()
                with self.subTest(how, wrap=wrap.__name__), contextlib.redirect_stderr(err):
                    try:
                        self.assertEqual(wrap(stop)(how), code)
                    except SystemExit as e:
                        self.assertEqual((wrap, how in ("object", "words")), (clean.program, True))
                        err.write(str(e.code))
                    for part in said:
                        self.assertIn(part, err.getvalue())
                    self.assertEqual([line for line in err.getvalue().splitlines() if line.strip(" |").startswith(FORGED)], [])

    def test_no_name_is_a_line_of_what_a_bench_logs(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            preflight.report([preflight.Check("x", False, "fail", f"a\n{FORGED}", f"b\n{FORGED}")])
            cmdbench.run([cmdbench.Contender(f"x\n{FORGED}\ny", lambda *a: ["true"]), cmdbench.Contender(f"z\n{FORGED}", lambda *a: ["sh", "-c", f"echo; echo '{FORGED}' >&2; exit 3"])],
                         self.d, "l", 1, self.d / "c.csv", str(self.d), scratch=self.d / "work", monitor=False, project="kittest")
        self.assertIn("exit", out.getvalue())
        self.assertEqual([line for line in out.getvalue().splitlines() if line.strip().startswith(FORGED)], [])

    def test_no_reader_is_left_out(self):
        """What comes from outside is read by `clean.parsed`; the rest is the kit's own words read back."""
        own = {"clean.py", "known.py", "box_requires.py", "fleet.py"}
        found = [f"{p.name}:{n}" for p in sorted((REPO / "bench_kit").rglob("*.py")) if p.name not in own for n, text in enumerate(p.read_text().splitlines(), 1)
                 if re.search(r"(json|tomllib)\.loads?\(", text) and "json.loads(json.dumps(" not in text]
        self.assertEqual(found, [])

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

    def headed(self, name, *head, under=()):
        path = self.d / name
        path.write_text("".join(f"{h}\n" for h in head) + ",".join(results.FIELDS) + "\n" + "".join(f"a,1,warm,m,ms,{i},{10 + i % 2},yes,\n" for i in range(1, 7))
                        + "".join(f"{h}\n" for h in under))
        return str(path)

    def test_a_guard_line_is_read_or_refused(self):
        """How a metric is judged stands in one line of the header. One that is lost leaves the general bar, without a word."""
        bars = {"tolerance": "m=1", "deterministic": "m", "fit": "m: f >= 0.9", "capture": "c: m", "frame": "17: m"}
        self.assertEqual(set(bars), set(results.GUARDS))
        for what, bar in bars.items():
            for line in (f"# {what}: {bar}", f"#{what}:{bar}", f"#   {what}  :  {bar}  ", f"# {what[:2]}\x1b[0m{what[2:]}: {bar}", f"# {what}\x07: {bar}"):
                self.assertEqual(results.load(self.headed("one.csv", "# made: x", line))[0].get(what), bar, repr(line))
            for before in ("\ufeff", " ", "\t", "\n", "\n \n  ", "# made: x\r", "# made: x\u2028", "# made: x\x85", "# made: x\x0b"):  # a guard behind it was lost, or its line read as the names of the columns
                h, rows = results.load(self.headed("before.csv", f"{before}# {what}: {bar}"))
                self.assertEqual((h.get(what), len(rows)), (bar, 6), repr(before))
            for near in (f"## {what}: {bar}", f"# {what} = {bar}", f"# {what} m=1", f"# {what}", f"# {what}s: {bar}", f"# {what}\uff1a {bar}", f"# {what[:3]}\u200b{what[3:]}: {bar}", f"# made: x\u2028# {what.upper()}: {bar}"):
                with self.assertRaisesRegex(ValueError, "has to stand once", msg=near):
                    results.load(self.headed("near.csv", near))
            self.assertEqual(len(results.load(self.headed("prose.csv", f"# {what}-free prose", f"# no {what} here: x", f"# {what}_of: y"))[1]), 6)
            lost = [([f"# {what.capitalize()}: {bar}"], ()), ([f"# {what.upper()}: {bar}"], ()), ([f"# {what}: {bar}", f"# {what}: {bar}"], ()), ([f"# {what}: {bar}", f"# {what.upper()}: x"], ()),
                    ([f"# {what}: {bar}", f"# {what[:3]}\x1b[1m{what[3:]}: {bar}"], ()), ([], [f"# {what}: {bar}"]), ([f"# {what}: {bar}"], [f"#{what}: {bar}"]),
                    ([f"# {what[0].upper()}\x1b[0m{what[1:]}: {bar}"], ())]
            for head, under in lost:
                with self.assertRaises(ValueError, msg=(head, under)):
                    results.load(self.headed("lost.csv", *head, under=under))
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            quoted = self.headed("quoted.csv", '"# tolerance: m=1"')
            self.assertEqual(compare.main([quoted, "--", quoted]), 2)  # that line stands where the names of the columns should
        h, rows = results.load(self.headed("other.csv", "# made: x", "# made: y", "# made: x: y", "# made: x", "# no colon", "# note: a: b"))
        self.assertEqual((h["made"], h["note"], len(rows)), ("x; y; x: y; x", "a: b", 6))

    def test_a_long_header_takes_no_time(self):
        """Two patterns took time with the square of a line's length, and joining the values of one name with the square of their number."""
        t0 = time.monotonic()
        for line in ("# fit" + " " * 128000 + "x", "# " + "\v" * 64000 + "x", "# made: " + "x" * 4000):
            with self.assertRaisesRegex(ValueError, "a header line of [0-9]+ characters, 4000 at most"):
                results.load(self.headed("long.csv", line))
        h, rows = results.load(self.headed("many.csv", *["# made: x"] * 80000, *(f"# made: {i}" for i in range(80000)), *["# fit" + "-" + " " * 3900 + "x", "# " + "\v" * 3900 + "x"] * 200))
        self.assertEqual((len(h["made"].split("; ")), len(rows)), (80001, 6))
        with self.assertRaisesRegex(ValueError, "has to stand once"):
            results.load(self.headed("guards.csv", *["# fit: m: f >= 0.9"] * 80000))
        self.assertLess(time.monotonic() - t0, 12)
        with self.assertRaisesRegex(ValueError, "the header line '# pages: .* is over 4000 characters"):
            results.Writer(self.d / "new.csv", {"pages": "x" * 5000})  # said before the run, not when its file is read
        self.assertFalse((self.d / "new.csv").exists())

    def test_a_bar_in_one_sides_file_alone(self):
        """`# tolerance: m=1e99` in the file of a program that is five times slower: PASS (D-170)."""
        fast, slow = self.d / "fast.csv", self.d / "slow.csv"

        def write(path, value, *head):
            path.write_text("\n".join([*head, ",".join(results.FIELDS), *(f"p,1,c,{m},ms,{r},{v},yes," for m, v in (("m", value), ("k", 50), ("cap", 1), ("ncc", 0.99)) for r in range(1, 7))]) + "\n")
            return path
        for what, bar in (("tolerance", "m=1e99"), ("fit", "ncc 0.5: m"), ("capture", "cap: m"), ("capture", "m: nosuch"), ("frame", "1000: m"), ("deterministic", "m")):
            write(fast, 100)
            write(slow, 500, f"# {what}: {bar}")
            for a, b, side in ((fast, slow, "B"), (slow, fast, "A")):
                got = compare.report([a], [b])
                self.assertEqual(got["status"], "NOT COMPARABLE", (what, got["text"]))
                self.assertIn("bar? m ", got["text"])
                self.assertIn(f"`# {what}:` stands in side {side}'s file alone", got["text"])
                per = parity.verdict([([a], [b])])
                self.assertEqual((per["m"]["status"], per["k"]["status"], parity.status(per)), ("NOT COMPARABLE", "PASS", "NOT COMPARABLE"))
            given = compare.report([fast], [slow], **{what: bar})  # the caller's own word, and a bar that both files have
            write(fast, 100, f"# {what}: {bar}")
            both = compare.report([fast], [slow])
            self.assertEqual((given["status"], "bar?" in given["text"]), (both["status"], False), what)
            self.assertNotIn("bar?", both["text"])
            self.assertNotIn("bar?", compare.report([slow, write(self.d / "bare.csv", 500)], [fast])["text"])  # one file of a side says it for the side
        with contextlib.redirect_stdout(io.StringIO()):
            write(fast, 100)
            write(slow, 500, "# frame: 1000: m")
            self.assertEqual(parity.main([str(fast), "--", str(slow)]), 3)
            self.assertNotEqual(parity.main([str(fast), "--", str(slow), "--frame", "1000: m"]), 3)

    def test_no_header_line_of_one_side_skips_a_metric(self):
        """`# capture: m: zzz` in one file made m a skipped metric, in that pair and in every later one, and SKIP was asked before FAIL: a
        metric that pair 1 had flagged passed (auditer's finding a0b8ecfe, D-174)."""
        def write(name, m, *head, runs=6):
            path = self.d / name
            path.write_text("\n".join([*head, ",".join(results.FIELDS), *(f"p,1,c,{x},ms,{r},{v},yes," for x, v in (("m", m), ("k", 50)) if v for r in range(runs))]) + "\n")
            return [path]
        def of(*pairs, **own):
            per = parity.verdict(pairs, **own)
            return per["m"]["status"], parity.status(per)
        fast, slow, line, bad = write("fast.csv", 100), write("slow.csv", 500), "# capture: m: zzz", ("NOT COMPARABLE", "NOT COMPARABLE")
        for gone in (write("gone.csv", None), write("gone2.csv", None, line)):  # no value of m on side B
            self.assertEqual(of((fast, gone)), bad)
        said, both = write("said.csv", 100, line), write("both.csv", 100, line)
        for pairs in ([(fast, slow), (fast, said)], [(fast, said), (fast, slow)], [(fast, slow), (both, said)], [(both, said), (fast, slow)]):
            self.assertEqual(of(*pairs), ("FAIL", "FAIL"), pairs)
        self.assertEqual(of((fast, fast), (fast, gone)), bad)  # that pair has no row of m with both sides, and they still disagree
        self.assertEqual(of((both, said)), ("SKIP", "PASS"))  # the controls: what both say, and what the caller says, holds
        self.assertEqual(of((fast, slow), skip=["m"]), ("SKIP", "PASS"))
        self.assertEqual(compare.report(fast, gone)["status"], "PASS")  # k is alike; what one side alone measured is judged by nobody
        one, other, none = write("one.csv", 100, runs=1), write("other.csv", 100, "# deterministic: m, k", runs=1), {"m", "k"}
        self.assertEqual((compare.report(one, other)["status"], of((one, other))), ("NOT COMPARABLE", bad))  # one run a side was enough
        self.assertEqual((compare.report(one, other, deterministic=none)["status"], of((one, other), deterministic=none)), ("PASS", ("PASS", "PASS")))
        self.assertEqual(compare.report(other, other)["status"], "PASS")
        rows = compare.judge(compare.load_side(one), compare.load_side(other))  # nor by the way of a caller of `judge`
        self.assertEqual({r["mark"] for r in rows}, {"n<5"})

    def test_the_two_sides_say_another_thing_of_a_metric(self):
        """With `# fit: ncc 0.95: m` in one file and 0.99999 in the other the higher one held for both, and took a program out that was
        five times slower: PASS (D-171)."""
        a, b = self.d / "a.csv", self.d / "b.csv"

        def write(path, value, *head, unit="ms"):
            path.write_text("\n".join([*head, ",".join(results.FIELDS), *(f"p,1,c,{m},{unit},{r},{v},yes," for m, v in (("m", value), ("k", 50), ("cap", 1), ("cap2", 1), ("ncc", 0.99)) for r in range(1, 7))]) + "\n")
        cases = [("fit", "ncc 0.95: m", "ncc 0.99999: m", "ncc 0.5: m"), ("fit", "ncc 0.95: m: c", "ncc 0.95: m", "ncc 0.5: m"), ("fit", "ncc 0.95: m: c", "ncc 0.95: m: d", "ncc 0.5: m"),
                 ("capture", "cap: m", "m: cap", "cap: m"), ("capture", "cap: m", "cap2: m", "cap: m"), ("capture", "cap: m", "cap: m; m: cap2", "cap: m")]
        seen = set()
        for what, one, other, mine in cases:
            for left, right in ((one, other), (other, one)):
                write(a, 100, f"# {what}: {left}")
                write(b, 500, f"# {what}: {right}")
                got = compare.report([a], [b])
                self.assertEqual((got["status"], got["flagged"]), ("NOT COMPARABLE", 0), got["text"])
                self.assertIn(f"`# {what}:` says one thing in side A's files and another in side B's", got["text"])
                seen.add(compare.report([a], [b], **{what: right})["status"])  # the control: with one side's word five times slower is not flagged
                self.assertEqual(parity.verdict([([a], [b])])["m"]["status"], "NOT COMPARABLE", (left, right))
                self.assertEqual(compare.report([a], [b], **{what: mine})["status"], "FAIL", (left, right))  # the caller's word is not added to theirs
                self.assertEqual(parity.verdict([([a], [b])], **{what: mine})["m"]["status"], "FAIL", (left, right))
            write(b, 500, f"# {what}: {one}")
            write(a, 100, f"# {what}: {one}")
            self.assertNotIn("bar?", compare.report([a], [b])["text"])
        self.assertIn("PASS", seen)
        self.assertEqual(compare.what_holds([a], [b], fit="ncc 0.5: k")[0]["fit"], {"k": ("ncc", 0.5)})
        for mine, want in (("cap2: k", {"cap": {"m"}, "cap2": {"k"}}), ("m: k", {"cap": set(), "m": {"k"}}), ("k: cap", {"k": {"cap"}})):
            self.assertEqual((compare.what_holds([a], [b], capture=mine)[0]["capture"], compare.header_capture([a, b], mine)), (want, want))
        for one, other in (("s", "ms"), ("ms", "s")):  # 3 ms are nothing; 3 s are five times as long
            write(a, 0.5, unit=one)
            write(b, 2.5, unit=other)
            self.assertEqual(compare.report([a], [b])["status"], "FAIL", (one, other))
            write(a, 0.5, unit="ms")
            write(b, 2.5, unit="ms")
            self.assertEqual(compare.report([a], [b])["status"], "PASS")

    def test_two_bars_for_one_metric(self):
        a, b, none, same = (self.headed(f"{n}.csv", *head) for n, head in (("a", ["# tolerance: m=5"]), ("b", ["# tolerance: m=0.5"]), ("none", []), ("same", ["# tolerance: m=5, k=1"])))
        for left, right in (([a, b], [a]), ([a], [b]), ([none, a], [none, b]), ([b], [a, none])):
            with self.assertRaisesRegex(ValueError, "tolerance for 'm': two bars.*only one can hold"):
                compare.report(left, right)
            with self.assertRaisesRegex(ValueError, "two bars"):
                parity.verdict([(left, right)])
            self.assertEqual(compare.report(left, right, tolerance="m=5")["status"], "PASS")  # the caller says which
            self.assertEqual(parity.status(parity.verdict([(left, right)], tolerance="m=5")), "PASS")
        self.assertEqual(compare.report([a, none, same], [same])["status"], "PASS")
        with self.assertRaisesRegex(ValueError, "two bars"):
            compare.parse_tolerance("m=1,m=2")
        slow, fast = self.headed("slow.csv", "# frame: 17: m"), self.headed("fast.csv", "# frame: 6: m")
        with self.assertRaisesRegex(ValueError, "frame for 'm': two bars, 17.0 and 6.0; only one can hold"):
            compare.report([slow], [fast])
        with self.assertRaisesRegex(ValueError, "two bars"):
            parity.verdict([([slow], [fast])])
        self.assertIn("status", compare.report([slow], [fast], frame="17: m"))
        parity.verdict([([slow], [fast])], frame="17: m")
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(compare.main([a, "--", b]), 2)
        self.assertIn("two bars", err.getvalue())

    def test_fishers_test_with_many_runs(self):
        """Every table's number was kept, each with as many digits as there are runs: gigabytes for 80,000 a side."""
        rng = random.Random(6)
        for n in (30, 700, compare.FISHER_N):  # both ways of adding up, on the same tables
            for _ in range(12):
                a, b = rng.randint(0, n), n - rng.randint(0, n // 2)
                table = (a, n - a, max(0, min(n, a + rng.randint(-n // 20 - 1, n // 20 + 1))), 0)
                table = table[:3] + (b - min(b, table[2]) if table[2] <= b else 0,)
                exact = compare.fisher_p(*table)
                with mock.patch.object(compare, "FISHER_N", 0):
                    logs = compare.fisher_p(*table)
                self.assertLess(abs(logs - exact), 1e-7 * exact + 1e-300, table)
        tracemalloc.start()
        try:
            t0 = time.monotonic()
            for table in ((40000, 40000, 40400, 39600), (0, 80000, 80000, 0), (80000, 0, 80000, 0), (1, 79999, 0, 80000)):
                p = compare.fisher_p(*table)
                self.assertTrue(0 <= p <= 1 + 1e-9, (table, p))
            self.assertLess(time.monotonic() - t0, 20)
            self.assertLess(tracemalloc.get_traced_memory()[1], 1 << 20)
        finally:
            tracemalloc.stop()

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

    def test_an_address_is_recorded_without_its_secrets(self):
        """The manifest held a page's address with its login and its query, and a hook's command whole, unless the page was named private."""
        class Fake:
            version = "fake 1"
            close = staticmethod(lambda: None)

            def run(self, url, collect, timeout):
                if "/bad" in url or "/sent" in url:
                    raise RuntimeError(f"net::ERR_FAILED at {url if '/bad' in url else 'http://h/login?key=hunter2'}")
                return GOOD, 4.0
        for cmd, name in (("sh -c 'x hunter2'", "sh"), (" A=hunter2 B='hunter2 x' C=\"hunter2 y\"z  ./a/b-c.sh hunter2", "./a/b-c.sh"), ("cat<<<hunter2 x", "cat"), ("~/bin/x;hunter2", "~/bin/x"),
                          *((bad, "?") for bad in ("'hunter2", "A=hunter2;x", "", "TOKEN=$(printf hunter2) curl x", "TOKEN=`printf hunter2` curl x", "A=\"$(echo hunter2)\" x", "A=x\\ hunter2 y",
                                                   "$(hunter2)", "A=hunter2", "B+=hunter2 cat", "hunter2() { x; }", "\"hunter2\" x", "A=hunter2 'x'y", "x\u00e9hunter2 y", "(hunter2)", "x$hunter2"))):
            self.assertEqual(browserbench._program(cmd), name, cmd)
        for url, kept in (("http://h/a/b", "http://h/a/b"), ("HTTPS://h.example:81/a~b_c-d.html", "HTTPS://h.example:81/a~b_c-d.html"), ("http://[::1]:8/x", "http://[::1]:8/x"), ("file:///a/b", "file:///a/b"),
                          ("https://h/?hunter2", "https://h/?..."), ("https://h?a=hunter2&b.c=&hunter2#hunter2", "https://h?a=...&b.c=...&...#..."), ("http://h/#", "http://h/#..."), ("http://h/?", "http://h/?..."),
                          *((bad, "<left out>") for bad in ("http://me:hunter2@proxy/https://site/x", "http:/me:hunter2@h/", "http:///me:hunter2@h/", "http:me:hunter2@h/x", "http://h/x;jsessionid=hunter2", "http://h/@me/x",
                                                            "http:\\\\me:hunter2@h", "http://me:hunter2", "http://h/a%20hunter2", "http://h/\u00e9", "data:text/html,hunter2", "about:hunter2", "http://h/x\nhunter2", "hunter2"))):
            self.assertEqual(browserbench._public(url), kept, url)
        t0 = time.monotonic()
        for long in ("A=" * 100_000, "A=x " * 50_000, "x" * 200_000 + "\u00e9", "http://" + "a" * 200_000 + "\u00e9", "http://h/?" + "a&" * 100_000, "a+" * 100_000):
            browserbench._program(long), browserbench._public(long)
        self.assertLess(time.monotonic() - t0, 5)
        url = "http://me:hunter2@h:8080/%s/a?token=\"hunter2&n=hunter2#hunter2"
        with mock.patch.dict(browserbench.DRIVERS, {"chromium": Fake}, clear=True), contextlib.redirect_stdout(io.StringIO()):
            browserbench.main(["--page", "ok=" + url % "ok", "--page", "bad=" + url % "bad", "--page", "sent=http://h/sent", "--before-run", "ok=PW=hunter2 /bin/true -H hunter2 http://me:hunter2@h/x", "--engines", "chromium",
                               "--runs", "1", "--out", str(self.d / "r.csv"), "--no-monitor", "--repo", str(REPO)])
        doc = (self.d / "r.manifest.json").read_text()
        extra = json.loads(doc)
        self.assertEqual(extra["pages"], {"ok": "<left out>", "bad": "<left out>", "sent": "http://h/sent"})
        self.assertEqual(extra["before_run"], {"ok": "/bin/true"})
        self.assertNotIn("hunter2", doc)
        self.assertNotIn("hunter2", (self.d / "r.csv").read_text())
        self.assertEqual({r["note"] for r in results.load(self.d / "r.csv")[1] if r["condition"] != "ok"}, {"RuntimeError: net::ERR_FAILED"})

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
                "marks": {**GOOD, "marks": {"http://h/marks": "x"}}, "gone": browserbench.Hung("no answer within 1 s"),
                **{f"open{i}": f"sent on to {to}" for i, to in enumerate(("(h.example/cb#hunter2)", "//h.example/cb#hunter2", "h.example/cb?hunter2", "h.example:8080/cb?hunter2"))}}

        class Fake:
            version = "fake 1"
            close = staticmethod(lambda: None)

            @staticmethod
            def run(url, collect, timeout):
                what = said[url.rsplit("/", 1)[1]]
                if isinstance(what, dict):
                    return what, 1.0
                raise what if isinstance(what, Exception) else ValueError(what)
        rows, out = self.bench({"chromium": Fake}, *said, more=[x for page in said if "open" not in page for x in ("--redact-page", page)])
        hidden = "ValueError: its text is left out, it can hold a page's address"
        self.assertEqual({page: rows[(page, "1")][1] for page in said}, {
            "refused": "ValueError: net::ERR_CONNECTION_REFUSED", "odd": hidden, "late": "ValueError: Timeout 200ms exceeded", "net::ERR_NAME": hidden,
            "marks": "Told: collector returned no number for a mark", "gone": "Hung: no answer within 1 s", **{f"open{i}": hidden for i in range(4)}})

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

    def test_a_cursor_saved_again_and_again(self):
        """Each `ESC 7` was kept until it was restored: 9.8 MB of them took 873 MiB."""
        screen = self.pp._Screen(80, 24)
        stream = self.pp._Stream(screen)
        for i in range(50):
            stream.feed(b"\x1b7" * 1000)
        self.assertLess(len(screen.savepoints), 100)
        stream.feed(b"\x1b[5;7H\x1b7\x1b[1;1Hxx\x1b8")
        self.assertEqual((screen.cursor.y, screen.cursor.x), (4, 6))

    def asks(self, code):
        p = self.pp.PtyProbe([sys.executable, "-I", "-S", "-c", "import hashlib, os, sys, threading, time, tty\ntty.setraw(0)\n" + code], {"PATH": os.environ["PATH"]}, rows=10, cols=60)
        self.addCleanup(p.close)
        return p

    def test_a_program_that_never_reads(self):
        """Its answers filled the terminal and the reader waited in a write for good: what the program wrote then read as "not on
        screen", and no error said why."""
        p = self.asks("os.write(1, b'\\x1b[6n' * 5000 + b'five thousand')\ntime.sleep(60)")
        self.assertIsNotNone(p.wait_text("five thousand", timeout=20))
        self.assertIsNone(p.error)
        p.send("n")
        with self.assertRaisesRegex(self.pp.RenderError, "does not read its input: [0-9]+ bytes wait"):
            p.wait_text("the next track", timeout=0.3)
        p = self.asks("for i in range(40):\n    os.write(1, b'\\x1b[6n' * 1000)\nos.write(1, b'at the end')\ntime.sleep(60)")
        with self.assertRaisesRegex(self.pp.RenderError, "does not read its input: [0-9]+ bytes of answers wait"):
            while True:
                self.assertIsNotNone(p.wait(lambda p: False, timeout=20))
        t0 = time.monotonic()
        p.close()
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertFalse(p.reader.is_alive() or p.renderer.is_alive())

    def test_what_is_typed_arrives_whole_and_in_order(self):
        """The control: a program that reads, however slowly, gets every answer and every key, and no error."""
        p = self.asks("def ask():\n    for i in range(40):\n        os.write(1, b'\\x1b[5n' * 500)\nt = threading.Thread(target=ask)\nt.start()\ngot = b''\n"
                      "while len(got) < 80000:\n    got += os.read(0, 700)\nt.join()\nprint('answers', got == b'\\x1b[0n' * 20000, flush=True)\n"
                      "got = b''\nwhile len(got) < 300002:\n    got += os.read(0, 5000)\nprint('keys', hashlib.sha256(got).hexdigest()[:16], flush=True)\ntime.sleep(60)")
        self.assertIsNotNone(p.wait_text("answers True", timeout=30))
        paste = (bytes(range(32, 127)) * 3158)[:300000]
        t0 = time.monotonic()
        p.send(paste)
        p.send("yz")
        self.assertLess(time.monotonic() - t0, 1)
        self.assertIsNotNone(p.wait_text("keys " + hashlib.sha256(paste + b"yz").hexdigest()[:16], timeout=30))
        self.assertIsNone(p.error)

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
