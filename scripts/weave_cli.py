#!/usr/bin/env python3
"""Command-line entrypoint for ScholarWeave KG (`survey`, `verify`, `selftest`)."""

from __future__ import annotations

from pathlib import Path
import sys

PKG_ROOT = Path(__file__).resolve().parents[1]
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

from scholar_weave.pipeline import cli_main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(cli_main())
