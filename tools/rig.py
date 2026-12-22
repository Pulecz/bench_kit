#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""The rig from a shell: python -I tools/rig.py up|down|status|env --project NAME --scratch DIR [--gui] [--audio]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bench_kit.rig import main  # noqa: E402

main()
