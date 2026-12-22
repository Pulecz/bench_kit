#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""Several benches in series from one file (D-023): python -I tools/queue.py QUEUE.toml [--dry-run]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import queue  # noqa: E402

sys.exit(queue.main(sys.argv[1:]))
