#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.manifest from a shell (python -I tools/manifest.py --help)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import manifest  # noqa: E402

sys.exit(manifest.main(sys.argv[1:]))
