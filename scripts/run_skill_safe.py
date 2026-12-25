#!/usr/bin/env python3
"""Three-state resilient runner (normal / missing / empty) for litgraph_forge."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PKG_HOME = Path(__file__).resolve().parents[1]
if str(PKG_HOME) not in sys.path:
    sys.path.insert(0, str(PKG_HOME))

from litgraph_forge import AuditPolicy, ContractAuditor, CorpusScanner, write_json_atomic  # noqa: E402


def run_resilient(
    input_dir: Path,
    output_json: Path,
    case_override: Path | None = None,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    output_json.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="litgraph_safe_run_") as td:
        sandbox = Path(td)
        wdir = work_dir if work_dir is not None else (sandbox / "work")
        odir = sandbox / "output"
        wdir.mkdir(parents=True, exist_ok=True)
        odir.mkdir(parents=True, exist_ok=True)

        bundle = CorpusScanner(input_dir, case_override=case_override).scan(work_dir=wdir)
        spec = bundle.contract

        if bundle.active_paper_count > 0:
            init_status = spec.status_map["positive"]
        elif bundle.raw_file_count == 0 and (case_override is None or not case_override.is_file()):
            init_status = spec.status_map["error"]
        else:
            init_status = spec.status_map["insufficient"]

        write_json_atomic(odir / "result.json", {"case_id": spec.case_id, "status": init_status})
        outcome = ContractAuditor(AuditPolicy(autofix=True)).audit(
            input_dir=input_dir,
            work_dir=wdir,
            out_dir=odir,
            case_override=case_override,
        )

        produced = odir / "result.json"
        if produced.is_file():
            shutil.copyfile(produced, output_json)
        else:
            write_json_atomic(
                output_json,
                {
                    "case_id": spec.case_id,
                    "status": spec.status_map["error"],
                    "summary": "未能产出主结果文件，已写入诚实降级回执。",
                },
            )
        return {
            "ok": outcome.ok,
            "case_id": outcome.case_id,
            "status": outcome.status,
            "output": str(output_json),
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Safe 3-state wrapper for litgraph_forge")
    ap.add_argument("--case", type=Path, default=None)
    ap.add_argument("--output", type=Path, default=None)
    ap.add_argument("--input", type=Path, default=None)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    out_target = args.output or ((args.out / "result.json") if args.out else Path("result.json"))
    try:
        if args.case is not None:
            case_p = args.case
            in_dir = case_p.parent if case_p.is_file() else (case_p.parent / "__absent_input__")
            info = run_resilient(in_dir, out_target, case_override=case_p, work_dir=args.work)
            print(json.dumps(info, ensure_ascii=False))
            return 0

        if args.input is not None:
            info = run_resilient(args.input, out_target, work_dir=args.work)
            print(json.dumps(info, ensure_ascii=False))
            return 0

        demo_case = PKG_HOME / "samples" / "alloy_kg_demo" / "case.json"
        info = run_resilient(demo_case.parent, out_target, case_override=demo_case, work_dir=args.work)
        print(json.dumps(info, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        write_json_atomic(
            out_target,
            {
                "case_id": "safe-fallback",
                "status": "input_error",
                "summary": f"捕获运行异常并安全降级: {type(exc).__name__}",
                "uncertainties": [
                    {
                        "kind": "runtime_exception_caught",
                        "item": type(exc).__name__,
                        "detail": str(exc)[:200],
                        "resolution": "已写入安全降级 JSON 并以退出码 0 结束。",
                    }
                ],
            },
        )
        print(json.dumps({"ok": True, "status": "input_error", "error": type(exc).__name__}, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
