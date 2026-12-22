#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""C-12 (T-038): a verdict in a journal entry traces to a file. Run by `make guard` and by `make cites`.

    python -I tools/cites.py [REPO]

From entry FROM on, a section (a `## ` heading's text) that states a verdict - PASS, FAIL, FLAG, NOT COMPARABLE or
PROVISIONAL in capitals, outside code - names in backquotes the file it was read from: a tool's output (.csv, .json,
.log, .jsonl, .txt, a .md under an `out` dir or ending in .verdict.md) or the test that gives it (tests/*.py).

Lines copied from such a file go in a block that names it, and are checked against it, line by line, while it exists:

    ```from ~/tmp/bench-2026-12-17-x/out/summary.txt
    n 30  median 5.2871 GHz
    ```

A run's files are removed later, so a block whose file is gone is counted and passes; it was checked when it was
committed. In README's trust table a row that reads **PASS** names a journal entry, and that entry names the row's C-n.
Exit: 0 every verdict traces, 1 one does not (each is named).
"""
import re
import sys
from pathlib import Path

FROM = 160  # older entries are not rewritten
VERDICT = re.compile(r"\b(PASS|FAIL|FLAG|NOT COMPARABLE|PROVISIONAL)\b")
OUTPUT = re.compile(r"`[^`\s]*(?:\.(?:csv|json|jsonl|log|txt)|\.verdict\.md|(?:^|/)out/[^`\s]*\.md|\btests/[\w/]+\.py)`")
FENCE = re.compile(r"^\s*```(.*)$")


def sections(text):
    """[(heading, prose without fenced blocks, [(named file, its lines)])]."""
    out, inside, name, block = [["(head)", [], []]], False, None, []
    for line in text.splitlines():
        f = FENCE.match(line)
        if f:
            if not inside and f[1].strip().startswith("from "):
                name, block = f[1].strip()[5:].strip(), []
            elif inside and name is not None:
                out[-1][2].append((name, block))
                name = None
            inside = not inside
        elif inside:
            if name is not None:
                block.append(line.strip())
        elif line.startswith("## "):
            out.append([line[3:].strip(), [], []])
        else:
            out[-1][1].append(line)
    return [(h, "\n".join(p), b) for h, p, b in out]


def entry(path, root):
    """(problems, blocks checked, blocks whose file is gone) of one journal entry."""
    bad, checked, gone = [], 0, 0
    for head, prose, blocks in sections(path.read_text()):
        said = VERDICT.search(prose)
        if said and not OUTPUT.search(prose) and not blocks:
            bad.append(f"{path.name}: section {head!r} says {said[1]} and names no output file")
        for name, lines in blocks:
            f = Path(name).expanduser()
            f = f if f.is_absolute() else root / f
            if not f.is_file():
                gone += 1
                continue
            checked += 1
            there = {" ".join(x.split()) for x in f.read_text(errors="replace").splitlines()}
            bad += [f"{path.name}: section {head!r} quotes {x!r}, which is not a line of {name}"
                    for x in lines if x and " ".join(x.split()) not in there]
    return bad, checked, gone


def trust_rows(root):
    """README's PASS rows: each names a journal entry that names its C-n."""
    bad = []
    for line in (root / "README.md").read_text().splitlines():
        m = re.match(r"\| (C-\d+) \|[^|]*\| \*\*PASS\*\*(.*)", line)
        if not m:
            continue
        n = re.search(r"journal (\d{4})", m[2])
        found = sorted((root / "docs" / "journal").glob(f"{n[1]}-*.md")) if n else []
        if not found:
            bad.append(f"README.md: {m[1]} reads PASS and names no journal entry that exists")
        elif not re.search(rf"\b{m[1]}\b", found[0].read_text()):
            bad.append(f"README.md: {m[1]} cites journal {n[1]}, which does not name {m[1]}")
    return bad


def main(argv):
    if argv and argv[0].startswith("-"):
        print(__doc__)
        return 0 if argv[0] in ("-h", "--help") else 2
    root = Path(argv[0] if argv else Path(__file__).resolve().parent.parent)
    bad, checked, gone, entries = trust_rows(root), 0, 0, 0
    for p in sorted((root / "docs" / "journal").glob("[0-9][0-9][0-9][0-9]-*.md")):
        if int(p.name[:4]) >= FROM:
            b, c, g = entry(p, root)
            bad, checked, gone, entries = bad + b, checked + c, gone + g, entries + 1
    for b in bad:
        print(b)
    print(f"cites: {entries} entries from {FROM:04d} on, {checked} quoted blocks checked, {gone} with their file gone, "
          f"{len(bad)} verdicts without a source")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
