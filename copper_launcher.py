#!/usr/bin/env python3
"""Compatibility entry point for Copper Launcher.

Delegates to the ``copper_launcher`` package so existing invocations such as
``.venv/bin/python copper_launcher.py`` keep working.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from copper_launcher.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
