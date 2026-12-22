#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare two compressors on licence texts, with every input checked.

    python -I examples/compressors.py OUT_DIR

Writes OUT_DIR/compressors.csv, its manifest (the machine, the kernel, the versions) and prints a table.
"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import cmdbench, report  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
CORPUS = Path("/usr/share/licenses/spdx")


def packer(program, level):
    def argv(work, corpus):
        return ["sh", "-c", f'tar -cf - -C "$1" . | {program} -{level} > "$2"', "sh", str(corpus), str(work / "out")]
    return argv


def unpacks(program):
    """A run counts only if the result unpacks to a tar that names files."""
    def verify(contender, work, corpus):
        r = subprocess.run(["sh", "-c", f'{program} -dc < "$1" | tar -tf - | wc -l', "sh", str(work / "out")],
                           capture_output=True, text=True)
        size = (work / "out").stat().st_size
        return int(r.stdout or 0) > 1, r.stderr.strip(), {"size_kib": (round(size / 1024, 1), "KiB")}
    return verify


def main():
    out = Path(sys.argv[1]).resolve()
    contenders = [cmdbench.Contender("gzip-6", packer("gzip", 6), verify=unpacks("gzip")),
                  cmdbench.Contender("zstd-3", packer("zstd", 3), verify=unpacks("zstd"))]
    path = cmdbench.run(contenders, corpus=CORPUS, label="licences", runs=5, csv_path=out / "compressors.csv", repo=REPO)
    report.table([path])


if __name__ == "__main__":
    main()
