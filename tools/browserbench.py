# SPDX-License-Identifier: GPL-3.0-or-later
# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright==1.63.0", "websockets==15.0.1"]
# ///
"""CLI wrapper for `bench_kit.browserbench` (D-067): run it under `uv run --script`, which fetches the two pinned
packages into uv's cache. The kit package imports neither at module level, so it stays importable without them.

    uv run --script tools/browserbench.py --page LABEL=URL [--mark NAME ...] --runs N --out FILE.csv
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `uv run --script` puts this folder first on sys.path (no `python -I` here), and tools/queue.py would then shadow
# the stdlib `queue` that websockets imports: queue.py's CLI ran on browserbench's arguments (2026-10-16, exit 2).
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE]
sys.path.insert(0, str(HERE.parent))

from bench_kit import browserbench  # noqa: E402

if __name__ == "__main__":
    sys.exit(browserbench.main())
