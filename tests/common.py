# SPDX-License-Identifier: GPL-3.0-or-later
"""What every test module shares: private marks, the forced load check, temp dirs and the check that none is left."""
import atexit
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# Rule 35: the suite leaves nothing in the temp dir. Every dir the kit or its tools make there carries one of these
# prefixes; check_left fails on any new one (2026-11-27: tools/photon_check.py left 2.2 MB a run).
KIT_TMP = ("bench-kit-", "bk-")
TMP_BEFORE = {p.name for p in Path(tempfile.gettempdir()).iterdir() if p.name.startswith(KIT_TMP)}
# Every mark the suite writes (rig, chunks, cmdbench, busy) goes to a private dir, never the owner's
# /run/user/<uid>/bench_kit, where another session would see it (D-022). One dir for all modules, removed at exit.
MARKS = Path(tempfile.mkdtemp(prefix="bench-kit-marks-"))
os.environ["BENCH_KIT_MARK_DIR"] = str(MARKS)
# The suite runs on a box doing other work (the workstation at load 17-27 on 2026-10-30): every Rig.up here is forced past the
# load check (D-093), which still reads and records; class LoadCheck takes the variable out to test the refusal.
os.environ["BENCH_KIT_FORCE"] = "1"
# No test reads the owner's label map (D-163): an empty one, and a made-up one where a test is about it.
os.environ["PUBLIC_RELEASE_LABELS"] = "/dev/null"
# Where every other session's rigs mark themselves; the suite's own marks never land there.
OWNER_MARKS = Path(f"/run/user/{os.getuid()}/bench_kit")
_PID = os.getpid()


def _drop_marks():
    if os.getpid() == _PID:  # never a forked child's exit
        shutil.rmtree(MARKS, ignore_errors=True)


atexit.register(_drop_marks)


def _others_rigs():
    """The temp dirs of the rigs other sessions hold up, by their live marks in OWNER_MARKS."""
    from bench_kit import marker
    out = set()
    for p in OWNER_MARKS.glob("rig-*.json"):
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError):  # dropped as it was read
            continue
        if marker.is_live(doc):
            out.add(f"bench-kit-{doc['project']}-{os.getuid()}")
    return out


def check_left(wait_s=10):
    """For each module's tearDownModule: AssertionError when a temp dir of the suite is left. Another session's rig may
    come up while the suite runs (2026-12-22, hs2tool's): its dir is known by its mark, which `up` writes some seconds
    after the dir, so a dir without one is looked at again for `wait_s`."""
    end = time.monotonic() + wait_s
    while True:
        new = {p.name for p in Path(tempfile.gettempdir()).iterdir()
               if p.name.startswith(KIT_TMP) and p.name not in TMP_BEFORE and p != MARKS}
        left = sorted(new - _others_rigs()) if new else []
        if not left or time.monotonic() >= end:
            break
        time.sleep(0.1)
    if left:
        raise AssertionError(f"the suite left {len(left)} dirs in {tempfile.gettempdir()}: {left}")


def tmpdir():
    return Path(tempfile.mkdtemp(prefix="bench-kit-test-"))
