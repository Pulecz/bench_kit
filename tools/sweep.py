#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.sweep from a shell: print a space's points and their argv (python -I tools/sweep.py eps=1e-4,2e-8 -- cmd --eps {eps})."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import sweep  # noqa: E402

sys.exit(sweep.main(sys.argv[1:]))
