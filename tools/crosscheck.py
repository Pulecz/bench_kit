#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.crosscheck from a shell: name every disagreement in a run's bookkeeping (C-1)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import crosscheck  # noqa: E402

sys.exit(crosscheck.main(sys.argv[1:]))
