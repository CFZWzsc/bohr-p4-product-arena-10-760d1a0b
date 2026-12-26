#!/usr/bin/env python3
"""Three-state safe runner and offline self-test entrypoint for ScholarWeave KG."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

PKG_ROOT = Path(__file__).resolve().parents[1]
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

from scholar_weave.pipeline import run_full_selftest, run_standalone_safe  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe three-state wrapper for ScholarWeave KG")
    parser.add_argument("--selftest", action="store_true", help="Run isolated 6-scenario self-test suite")
    parser.add_argument("--input", type=Path, default=None, help="Input corpus directory")
    parser.add_argument("--case", type=Path, default=None, help="Optional explicit case.json file")
    parser.add_argument("--output", type=Path, default=None, help="Output directory or result.json path")
    args = parser.parse_args(argv)

    if args.selftest:
        rep = run_full_selftest(PKG_ROOT)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["ok"] else 1

    if args.output is None:
        parser.error("Either --selftest or --output must be provided")

    out_target = args.output
    if out_target.suffix.lower() == ".json":
        with tempfile.TemporaryDirectory(prefix="sw_case_out_") as td:
            in_dir = args.input if args.input is not None else (args.case.parent if args.case is not None else Path(td) / "missing")
            summary = run_standalone_safe(in_dir, Path(td), explicit_case=args.case)
            out_target.parent.mkdir(parents=True, exist_ok=True)
            out_target.write_text((Path(td) / "result.json").read_text(encoding="utf-8"), encoding="utf-8")
            print(json.dumps(summary, ensure_ascii=False))
            return 0

    in_dir = args.input if args.input is not None else (args.case.parent if args.case is not None else out_target / "_missing_input")
    summary = run_standalone_safe(in_dir, out_target, explicit_case=args.case)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
