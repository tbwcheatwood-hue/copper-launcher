"""Module entry point: ``python -m copper_launcher``."""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
