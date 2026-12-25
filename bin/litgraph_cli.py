#!/usr/bin/env python3
"""Command-line entry point for litgraph_forge: inspect | audit | query | selftest."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

PACKAGE_HOME = Path(__file__).resolve().parents[1]
if str(PACKAGE_HOME) not in sys.path:
    sys.path.insert(0, str(PACKAGE_HOME))

from litgraph_forge import (  # noqa: E402
    AuditPolicy,
    ContractAuditor,
    CorpusScanner,
    GraphQueryEngine,
    safe_load_json,
    write_json_atomic,
)


def handle_inspect(args: argparse.Namespace) -> int:
    in_dir = Path(args.input)
    work_dir = Path(args.work)
    out_dir = Path(args.out) if args.out else None

    bundle = CorpusScanner(in_dir).scan(work_dir=work_dir)
    spec = bundle.contract

    hints = {
        "case_id": spec.case_id,
        "required_result_root_keys": list(spec.required_fields.keys()),
        "allowed_statuses": list(spec.allowed_statuses),
        "positive_status": spec.status_map["positive"],
        "author_outputs": ["/app/output/knowledge-graph.json", "/app/output/result.json"],
        "audit_outputs": ["/app/output/query-results.json", "/app/output/kg-audit.json", "/app/output/run-review.md"],
        "dossier_file": str((work_dir / "corpus_dossier.md").as_posix()),
        "brief_file": str((work_dir / "corpus_brief.json").as_posix()),
    }
    write_json_atomic(work_dir / "contract_hints.json", hints)

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        res_p = out_dir / "result.json"
        if not res_p.is_file():
            boot: dict[str, Any] = {
                "_stage": "inspect_bootstrap",
                "case_id": spec.case_id,
                "status": spec.status_map["partial"] if bundle.active_paper_count > 0 else spec.status_map["error"],
            }
            for rk in spec.required_fields:
                boot.setdefault(rk, f"待完成文献知识图谱抽取与查询（case_id={spec.case_id}）")
            write_json_atomic(res_p, boot)

    summary = {
        "ok": True,
        "case_id": spec.case_id,
        "required_contract_keys": list(spec.required_fields.keys()),
        "allowed_statuses": list(spec.allowed_statuses),
        "positive_status": spec.status_map["positive"],
        "independent_paper_count": bundle.active_paper_count,
        "locator_scheme": bundle.locator_scheme.value,
        "locator_policy": bundle.locator_policy_zh(),
        "papers": [
            {
                "source_id": p.source_id,
                "doi": p.doi,
                "title": p.title,
                "segments": len(p.segments),
                "canonical_files": p.canonical_files,
                "duplicate_format_mirrors": p.mirror_files,
            }
            for p in bundle.papers
        ],
        "duplicate_format_mirrors": bundle.duplicate_mirrors,
        "cross_paper_alias_candidates": bundle.alias_candidates,
        "homonym_conflict_alerts": bundle.homonym_alerts,
        "unreadable_pdfs": bundle.unreadable_pdfs,
        "dossier_path": str((work_dir / "corpus_dossier.md").as_posix()),
        "brief_path": str((work_dir / "corpus_brief.json").as_posix()),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def handle_audit(args: argparse.Namespace) -> int:
    policy = AuditPolicy(
        autofix=bool(args.autofix),
        max_result_bytes=int(args.max_bytes),
        snap_threshold=float(args.snap_threshold),
    )
    outcome = ContractAuditor(policy).audit(
        input_dir=Path(args.input),
        work_dir=Path(args.work),
        out_dir=Path(args.out),
    )
    print(json.dumps(outcome.to_json_dict(), ensure_ascii=False, indent=2))
    return 0 if outcome.ok else 1


def handle_query(args: argparse.Namespace) -> int:
    graph_obj = safe_load_json(Path(args.graph))
    if not isinstance(graph_obj, dict):
        print(json.dumps({"ok": False, "error": f"无法解析图谱 JSON: {args.graph}"}, ensure_ascii=False))
        return 1
    out_p = Path(args.out)
    payload = GraphQueryEngine(graph_obj).execute_and_write(out_p)
    print(json.dumps({"ok": True, "query_count": payload["query_count"], "out": str(out_p)}, ensure_ascii=False))
    return 0


def handle_selftest(_args: argparse.Namespace) -> int:
    results: dict[str, bool] = {}
    demo_dir = PACKAGE_HOME / "samples" / "alloy_kg_demo"

    with tempfile.TemporaryDirectory(prefix="litgraph_selftest_") as td:
        tmp = Path(td)
        w1, o1 = tmp / "work", tmp / "out"
        bundle = CorpusScanner(demo_dir).scan(work_dir=w1)

        results["two_independent_papers"] = bundle.active_paper_count == 2
        results["mirror_deduplicated"] = len(bundle.duplicate_mirrors) >= 1
        results["alias_DFT_detected"] = any(a["abbreviation"] == "DFT" for a in bundle.alias_candidates)
        results["homonym_SSA_detected"] = any(h["abbreviation"] == "SSA" for h in bundle.homonym_alerts)
        results["jats_locator_no_pdf"] = (not bundle.has_pdf) and bundle.locator_scheme.value == "jats_paragraph_id"
        results["dossier_written"] = (w1 / "corpus_dossier.md").is_file()

        # Verify real .xml file parsing in temp sandbox
        xml_dir = tmp / "xml_test"
        xml_dir.mkdir()
        (xml_dir / "secondary-publisher.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?><article><body><sec id="s2">'
            '<p id="xml-eq-1">Apparent barrier follows <inline-formula>E<sub>a</sub> = E<sub>0</sub> - beta * eta</inline-formula> in kJ/mol.</p>'
            "</sec></body></article>\n",
            encoding="utf-8",
        )
        b_xml = CorpusScanner(xml_dir).scan(work_dir=tmp / "w_xml")
        results["runtime_xml_parsed"] = b_xml.has_jats and ("xml-eq-1" in b_xml.jats_formulas)

        # Verify Stage-2 audit --autofix repairs: >=0.88 snap, fake page, Paper-1 DOI leak, key hoist, status upgrade, <=22528B compaction
        s1 = bundle.papers[0].segments[0]
        s2 = bundle.papers[1].segments[0]
        near_quote = s1.text[:72].replace("120", "121") if "120" in s1.text[:72] else (s1.text[:64] + " ")

        kg_test = {
            "schema": "litgraph-kg/2.0",
            "papers": [p.header_summary() for p in bundle.papers],
            "nodes": [
                {
                    "id": "E01",
                    "canonical_name": "CatAlpha",
                    "aliases": ["Co-Fe nitride alloy"],
                    "entity_type": "material",
                    "source_id": bundle.papers[0].source_id,
                    "evidence": [{"source_id": s1.source_id, "paragraph_id": "Page 1", "quote": near_quote}],
                },
                {
                    "id": "E02",
                    "canonical_name": "CatBeta",
                    "aliases": ["Ni-Mo carbide alloy"],
                    "entity_type": "material",
                    "source_id": bundle.papers[1].source_id,
                    "doi": bundle.papers[0].doi,
                    "evidence": [{"source_id": s2.source_id, "paragraph_id": s2.paragraph_id, "quote": s2.text[:76]}],
                },
            ],
            "edges": [
                {
                    "id": "R01",
                    "source": "E01",
                    "relation": "outperforms",
                    "target": "E02",
                    "conditions": "自测样例边（真实分析中不可合并不同论文条件）",
                    "epistemic_status": "reported",
                    "source_id": s1.source_id,
                    "evidence": [{"source_id": s1.source_id, "paragraph_id": s1.paragraph_id, "quote": s1.text[:74]}],
                }
            ],
            "conflicts": [
                {
                    "conflict_id": "C01",
                    "kind": "homonym",
                    "items": ["SSA (Specific Surface Area)", "SSA (Steady-State Activity)"],
                    "reason": "两篇论文中 SSA 含义完全不同，不得合并。",
                    "must_not_merge": True,
                    "evidence": [{"source_id": s2.source_id, "paragraph_id": s2.paragraph_id, "quote": s2.text[:72]}],
                }
            ],
            "queries": [
                {"query_id": "Q1", "query": "检索 CatAlpha 与 CatBeta 的来源隔离与 SSA 同名冲突", "terms": ["CatAlpha", "CatBeta", "SSA"]},
            ],
        }
        write_json_atomic(o1 / "knowledge-graph.json", kg_test)

        bloated = {
            "case_id": "MISMATCHED-ID",
            "status": "partial",
            "result": {
                "summary": "合成合金催化剂双篇图谱自测",
                "claims": [{"text": "自测断言", "kind": "reported", "evidence": [{"source_id": s1.source_id, "paragraph_id": s1.paragraph_id, "quote": s1.text[:62]}]}],
                "pad_blob": ["冗余测试数据" * 140 for _ in range(45)],
            },
        }
        write_json_atomic(o1 / "result.json", bloated)

        out = ContractAuditor(AuditPolicy(autofix=True)).audit(demo_dir, w1, o1)
        results["audit_ok"] = out.ok
        results["status_answered"] = out.status == "answered"
        results["case_id_aligned"] = out.case_id == bundle.contract.case_id
        results["quotes_grounded"] = (out.quotes_exact + out.quotes_snapped) >= 4
        results["fake_page_fixed"] = out.fake_pages_repaired >= 1
        results["doi_leak_fixed"] = out.doi_leaks_repaired >= 1
        results["queries_ge_3"] = out.queries_executed >= 3
        results["budget_compacted"] = out.result_bytes <= 22528 and out.compacted

        # Missing & empty resilience check
        out_miss = ContractAuditor(AuditPolicy(autofix=True)).audit(tmp / "absent_dir", tmp / "wm", tmp / "om")
        results["missing_resilient"] = out_miss.ok and out_miss.status == "input_error"

    passed = all(results.values())
    print(json.dumps({"ok": passed, "passed": sum(results.values()), "total": len(results), "checks": results}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


def make_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="litgraph_forge CLI: 多篇科研文献知识图谱盘点、审计与查询工具")
    sub = ap.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="解析语料清单与多篇原文，执行同篇去重与同名冲突预警")
    p_ins.add_argument("--input", default="/input")
    p_ins.add_argument("--work", default="/app/work")
    p_ins.add_argument("--out", default="/app/output")

    p_aud = sub.add_parser("audit", help="执行非阻断 Stage-2 契约审计、引文对齐、图谱查询与 22KB 体积压缩")
    p_aud.add_argument("--input", default="/input")
    p_aud.add_argument("--work", default="/app/work")
    p_aud.add_argument("--out", default="/app/output")
    p_aud.add_argument("--autofix", action="store_true")
    p_aud.add_argument("--max-bytes", type=int, default=22528)
    p_aud.add_argument("--snap-threshold", type=float, default=0.88)

    p_qry = sub.add_parser("query", help="对 knowledge-graph.json 执行确定性结构化查询")
    p_qry.add_argument("--graph", required=True)
    p_qry.add_argument("--out", required=True)

    sub.add_parser("selftest", help="运行离线全功能自检套件")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    match args.command:
        case "inspect":
            return handle_inspect(args)
        case "audit":
            return handle_audit(args)
        case "query":
            return handle_query(args)
        case "selftest":
            return handle_selftest(args)
        case _:
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
