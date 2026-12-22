#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""bench_kit.chunks from a shell (python -I tools/chunks.py --help)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit import chunks  # noqa: E402

sys.exit(chunks.main(sys.argv[1:]))
