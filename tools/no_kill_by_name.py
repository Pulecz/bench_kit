#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
# Fails (exit 1) if any script or program under the given dirs kills by process name: p-kill,
# kill-all, `kill $(p-grep ...)` / `kill $(pid-of ...)` (or backticks), `p-grep ... | xargs kill`
# (hyphens added here and the names joined from pieces below, so this file passes the
# standard's check 11, which strips comments but not strings).
#
# Never kill by name (the owner's global rule, 2026-10-08: unda's p-kill -x foot closed every
# terminal of the owner, and the Claude session with them). A process name is not an identity: kill a pid recorded at start,
# or one proven ours (bench.py's batch token in /proc/<pid>/environ). Comments may name the
# commands; code may not. From unda's bench/rig/no_kill_by_name.py (d3fd872).
#
#   python -I tools/no_kill_by_name.py bench_kit tools tests
"""The kill-by-name guard (see the comment above)."""
import re
import sys
from pathlib import Path

PK, KA, PG, PO = "p" + "kill", "kill" + "all", "p" + "grep", "pid" + "of"
WORD = re.compile(rf"\b({PK}|{KA})\b"
                  rf"|\bkill\b.*(\$\(|`)\s*({PG}|{PO})\b"
                  rf"|\b({PG}|{PO})\b.*\|\s*xargs\s+(-\S+\s+)*kill\b")
COMMENT = {".sh": "#", ".py": "#", ".rs": "//", ".just": "#"}


def hits(root):
    for p in sorted(Path(root).rglob("*")):
        if p.suffix not in COMMENT or "target" in p.parts or p.resolve() == Path(__file__).resolve():
            continue
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            code = line.split(COMMENT[p.suffix], 1)[0]
            if WORD.search(code):
                yield f"{p}:{n}: {line.strip()}"


def main():
    found = [h for root in sys.argv[1:] for h in hits(root)]
    for h in found:
        print(h)
    print(f"no-kill-by-name: {len(found)} kills by name")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
