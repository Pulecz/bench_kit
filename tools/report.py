#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.report from a shell (python -I tools/report.py --help)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import report  # noqa: E402

sys.exit(report.main(sys.argv[1:]))
