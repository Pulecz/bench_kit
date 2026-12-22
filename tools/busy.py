#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""A build or a test under a busy mark (D-022): python -I tools/busy.py [--project P] [--wait-min N] -- CMD ..."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import marker  # noqa: E402

sys.exit(marker.busy_main(sys.argv[1:]))
