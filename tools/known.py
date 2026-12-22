#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.known from a shell: the trust rows this box can check against known work (C-14 and others)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import known  # noqa: E402

sys.exit(known.main(sys.argv[1:]))
