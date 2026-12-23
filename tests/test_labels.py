# SPDX-License-Identifier: GPL-3.0-or-later
"""D-163 (T-183): the names of a label map stay out of every record, with a made-up map and a made-up machine."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import unittest
from unittest import mock

from bench_kit import cmdbench, labels, manifest
from tests import common
from tests.common import REPO, tmpdir

MAP = """# name, label, flag
openthing\topenthing\t
zorb\ta made-up tool\truled
zorb_site\tzorb_site\t
longname\ta made-up tool\t
longname_two\tanother tool\t
quiet_garden_planner\ta garden\t
kitty_x\ta kit\tstamp
"""
LISTED = "aom 3.15-1\nzorb-git r1-1\nlongname 3-1\nlongname-two 4-1\npython-zorb 2-1\nzorba 9-1\nopenthing 1-1"
SAVED = "aom 3.15-1\na-made-up-tool-git r1-1\na-made-up-tool-2 3-1\nanother-tool 4-1\npython-a-made-up-tool 2-1\nzorba 9-1\nopenthing 1-1"
NAMES = ("zorb ", "zorb-", "longname", "quiet_garden", "zorb'")


def tearDownModule():
    common.check_left()


class Labels(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.addCleanup(shutil.rmtree, self.d)
        (self.d / "labels.tsv").write_text(MAP)
        env = mock.patch.dict(os.environ, {"PUBLIC_RELEASE_LABELS": str(self.d / "labels.tsv")})
        env.start()
        self.addCleanup(env.stop)
        self.names = labels.load()

    def test_a_name_is_found_as_the_release_check_finds_it(self):
        for said, want in (
                ("zorb's Zorb, zorba, my_zorb", "a made-up tool's a made-up tool, zorba, my_zorb"),    # under six letters: a whole word
                ("longnames, longname-two, longname_two", "a made-up tools, another tool, another tool"),   # `-` is `_`, longest first
                ("zorb_site zorb-site openthing", "zorb_site zorb-site openthing"),                    # public, one begins like a private one
                ("quiet_garden_planner quiet_garden_pl 9.0% quiet_garden_plots", "a garden a garden 9.0% quiet_garden_plots"),  # cut at 15
                ("kitty_x_1, kitty_x, kitty_x v2", "kitty_x_1, kitty_x, a kit v2"),                    # stamp: before a version only
                ("", "")):
            self.assertEqual(labels.text(said, self.names), want, said)

    def test_a_package_keeps_its_version_and_its_suffix(self):
        self.assertEqual(labels.packages(LISTED, self.names), SAVED)
        self.assertEqual(labels.packages(SAVED, self.names), SAVED)  # a list with labels stays as it is

    def test_where_the_map_is(self):
        config = self.d / "config" / "public_release_standard"
        config.mkdir(parents=True)
        (config / "labels.tsv").write_text("other\tsomething else\t\n")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.d / "config")}):
            os.environ.pop("PUBLIC_RELEASE_LABELS")
            self.assertEqual(labels.text("other zorb", labels.load()), "something else zorb")
            (config / "labels.tsv").write_text("# only\nopen\topen\t\n")
            self.assertIsNone(labels.load())  # no name to replace
            (config / "labels.tsv").unlink()
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                self.assertIsNone(labels.load())
            self.assertEqual(said.getvalue(), "")  # most machines have none
        with mock.patch.dict(os.environ, {"PUBLIC_RELEASE_LABELS": str(self.d / "gone")}), contextlib.redirect_stderr(said):
            self.assertIsNone(labels.load())
        self.assertIn("no name is replaced", said.getvalue())  # one that was named and is not there is said

    def record(self):
        doc, _ = manifest.static("zorb", REPO, kind="cli", argv=["bench", "--with", "zorb"], extra={"marks": {"zorb": ["zorb row"]}})
        doc["tested"].update(log=["abc1234 fix: as zorb does"], status_short=[" M zorb.md"], describe="v1")
        doc["graphics"] = {"open_windows": {"count": 6, "by_app_id": {"zorb": 1, "longname": 2, "foot": 3}}}
        doc.update(packages_count=7, packages_sha256=hashlib.sha256(LISTED.encode()).hexdigest())
        state = {"time": "x", "top_cpu_processes": ["quiet_garden_pl 9.0%", "zorb 2.0%", "python 1.0%"]}
        return doc, state, {**state, "rig_load": {"before": {"top_foreign": ["zorb 3.0%"]}}}

    def write(self, stem, **kw):
        doc, start, end = self.record()
        path = manifest.write(self.d / f"{stem}.csv", doc, LISTED, start, end, **kw)
        return json.loads(path.read_text()), (self.d / f"{stem}.packages.txt").read_text()

    def test_what_the_kit_read_from_the_machine_gets_labels_and_the_callers_words_stay(self):
        doc, listed = self.write("a")
        self.assertEqual(listed.split("\n", 1)[1], SAVED + "\n")
        self.assertEqual((doc["packages_count"], doc["packages_sha256"], doc["name_labels"]),
                         (7, hashlib.sha256(SAVED.encode()).hexdigest(), "machine"))
        self.assertEqual(doc["start"]["top_cpu_processes"], ["a garden 9.0%", "a made-up tool 2.0%", "python 1.0%"])
        self.assertEqual(doc["end"]["rig_load"]["before"]["top_foreign"], ["a made-up tool 3.0%"])
        self.assertEqual(doc["graphics"]["open_windows"], {"count": 6, "by_app_id": {"a made-up tool": 3, "foot": 3}})  # added up
        self.assertEqual((doc["tested"]["log"], doc["tested"]["status_short"]), (["abc1234 fix: as a made-up tool does"], [" M a made-up tool.md"]))
        self.assertEqual((doc["project"], doc["command"], doc["marks"]), ("zorb", ["bench", "--with", "zorb"], {"zorb": ["zorb row"]}))

    def test_all_leaves_no_name_anywhere_and_false_leaves_every_one(self):
        doc, listed = self.write("all", labels="all")
        self.assertEqual((doc["project"], doc["marks"], doc["name_labels"]), ("a made-up tool", {"a made-up tool": ["a made-up tool row"]}, "all"))
        saved = (self.d / "all.manifest.json").read_text() + listed
        self.assertEqual([n for n in NAMES if n in saved], [])
        doc, listed = self.write("off", labels=False)
        self.assertEqual(listed.split("\n", 1)[1], LISTED + "\n")
        self.assertEqual((doc["packages_sha256"], doc["start"]["top_cpu_processes"][1]), (hashlib.sha256(LISTED.encode()).hexdigest(), "zorb 2.0%"))
        self.assertNotIn("name_labels", doc)
        with self.assertRaisesRegex(ValueError, "labels: 'every' is not"):
            self.write("bad", labels="every")

    def test_an_old_record_does_not_differ_by_a_name(self):
        self.write("old", labels=False)
        self.write("new")
        old, new = (str(self.d / f"{n}.manifest.json") for n in ("old", "new"))
        self.assertEqual(manifest.diff(old, new), [])
        with open(self.d / "new.packages.txt", "a") as f:
            f.write("zlib 1-1\n")
        self.assertEqual(manifest.diff(old, new)[-2:], ["other packages changed: 1", "  zlib: - -> 1-1"])

    def test_two_keys_with_one_label_that_count_nothing_are_numbered(self):
        self.assertEqual(labels.record({"zorb": "x", "longname": "y"}, self.names, every=True), {"a made-up tool": "x", "a made-up tool (2)": "y"})

    def test_a_command_bench_writes_no_name(self):
        # the caller cannot reach cmdbench's record: it writes it itself (blik's handoff)
        corpus = self.d / "corpus"
        corpus.mkdir()
        (corpus / "f").write_text("x")
        do = [cmdbench.Contender("true", lambda work, corpus: ["true"])]
        for how, want in ((None, SAVED), (False, LISTED)):
            with mock.patch.object(manifest, "packages", lambda: LISTED), \
                    mock.patch.object(manifest, "_top_processes", lambda *a: ["zorb 2.0%"]):
                csv = cmdbench.run(do, corpus, "c", 1, self.d / f"{want is SAVED}.csv", REPO, log=lambda *_: None, floor_n=0, labels=how)
            self.assertEqual(csv.with_suffix(".packages.txt").read_text().split("\n", 1)[1], want + "\n")
            doc = json.loads(csv.with_suffix(".manifest.json").read_text())
            self.assertEqual(doc["end"]["top_cpu_processes"], ["zorb 2.0%" if how is False else "a made-up tool 2.0%"])
        with self.assertRaisesRegex(ValueError, "labels: 'every' is not"):
            cmdbench.run(do, corpus, "c", 1, self.d / "bad.csv", REPO, labels="every")
        self.assertFalse((self.d / "bad.csv").exists())


if __name__ == "__main__":
    unittest.main()
