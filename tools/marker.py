#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""What holds the machine now (D-022): python -I tools/marker.py [--project P]; exit 0 free, 3 a timed run, 4 busy
only, 5 a bench plan. A session's plan (D-034): `plan --start WHAT [--until HH:MM]` / `plan --end`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import marker  # noqa: E402

sys.exit(marker.main(sys.argv[1:]))
