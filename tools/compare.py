#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.compare from a shell (python -I tools/compare.py --help)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import compare  # noqa: E402

sys.exit(compare.main(sys.argv[1:]))
