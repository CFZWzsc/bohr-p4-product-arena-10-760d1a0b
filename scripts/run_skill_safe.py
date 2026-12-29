#!/usr/bin/env python3
"""Safe dual-mode CLI entrypoint, contract mapper, compactor, and selftest for LitKG Reified Builder."""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from corpus_loader import CorpusLoader  # noqa: E402
from graph_verifier import GraphVerifierAndQueryEngine, detect_taxonomic_cycles  # noqa: E402
from kg_models import (  # noqa: E402
    ContractResolver,
    CorpusBundle,
    EntityKind,
    GraphBundle,
    UncertaintyRecord,
)
from reified_extractor import ReifiedGraphBuilder, load_optional_json  # noqa: E402

RESULT_BYTE_CAP = 20_200
EXEMPT_VERBATIM_KEYS: frozenset[str] = frozenset({
    "verbatim_quote",
    "quote",
    "case_id",
    "status",
    "source_id",
    "paragraph_id",
    "locator",
    "doi",
    "node_id",
    "edge_id",
})


def _write_json(path: Path, payload: Any, compact: bool = False) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if compact
        else json.dumps(payload, ensure_ascii=False, indent=2)
    ) + "\n"
    raw = text.encode("utf-8")
    path.write_bytes(raw)
    return len(raw)


def _trim_non_verbatim_strings(obj: Any, max_len: int) -> Any:
    """Trim verbose descriptive strings ONLY; never touch verbatim_quote or identifier keys."""
    match obj:
        case str() as s:
            return s if len(s) <= max_len else s[:max_len].rstrip()
        case list() as seq:
            return [_trim_non_verbatim_strings(item, max_len) for item in seq]
        case dict() as mapping:
            return {
                k: (v if k in EXEMPT_VERBATIM_KEYS else _trim_non_verbatim_strings(v, max_len))
                for k, v in mapping.items()
            }
        case _:
            return obj


def _cap_lists(obj: Any, max_items: int) -> Any:
    match obj:
        case list() as seq:
            return [_cap_lists(item, max_items) for item in seq[:max_items]]
        case dict() as mapping:
            return {k: _cap_lists(v, max_items) for k, v in mapping.items()}
        case _:
            return obj


def compact_result_payload(
    payload: dict[str, Any],
    protected_keys: set[str],
    budget: int = RESULT_BYTE_CAP,
) -> tuple[dict[str, Any], bool, int]:
    """Deterministically compact result.json to <= budget bytes without ever corrupting verbatim_quote."""
    candidate = payload

    def _size(obj: dict[str, Any], compact: bool) -> int:
        s = (
            json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            if compact
            else json.dumps(obj, ensure_ascii=False, indent=2)
        ) + "\n"
        return len(s.encode("utf-8"))

    sz = _size(candidate, compact=False)
    if sz <= budget:
        return candidate, False, sz

    sz = _size(candidate, compact=True)
    if sz <= budget:
        return candidate, True, sz

    # Stage 1: cap list counts first without touching any string content
    for list_cap in (10, 8, 6, 4, 3):
        shrunk: dict[str, Any] = {}
        for key, val in candidate.items():
            if key in {"case_id", "status", "status_reason", "artifacts"}:
                shrunk[key] = val
            else:
                shrunk[key] = _cap_lists(val, list_cap)
        sz = _size(shrunk, compact=True)
        if sz <= budget:
            return shrunk, True, sz
        candidate = shrunk

    # Stage 2: trim ONLY non-verbatim descriptive strings (exempt verbatim_quote & IDs)
    for str_cap in (160, 120, 90):
        shrunk = {
            k: (v if k in {"case_id", "status", "status_reason", "artifacts"} else _trim_non_verbatim_strings(v, str_cap))
            for k, v in candidate.items()
        }
        sz = _size(shrunk, compact=True)
        if sz <= budget:
            return shrunk, True, sz
        candidate = shrunk

    # Stage 3: drop non-contract diagnostic extras only, never contract keys or verbatim_quote
    trimmed = {
        k: v for k, v in candidate.items()
        if k in protected_keys or k in {"case_id", "status", "status_reason", "artifacts"}
    }
    return trimmed, True, _size(trimmed, compact=True)


def render_markdown_report(corpus: CorpusBundle, graph: GraphBundle, status: str) -> str:
    """Emit a human-auditable Markdown knowledge graph dossier alongside JSON artifacts."""
    if corpus.prefer_chinese:
        lines: list[str] = [
            f"# 文献具象化知识图谱复核报告 — {corpus.case_id}",
            "",
            f"- **运行状态**：`{status}`",
            f"- **独立论文数**：{len(corpus.papers)} | **已剔除同篇镜像**：{len(corpus.mirror_files)}",
            f"- **实体节点数**：{len(graph.nodes)} | **具象化关系边**：{len(graph.edges)} | **已执行查询**：{len(graph.queries)}",
            f"- **分类 DAG 无环**：`{graph.audit_report.get('is_taxonomic_dag')}` | "
            f"**悬空边端点**：`{graph.audit_report.get('dangling_endpoint_count', 0)}` | "
            f"**逐字引文核验率**：`{graph.audit_report.get('quote_verification_rate', 1.0)}`",
            "",
            "## 独立论文来源清单",
        ]
        for sid, pm in sorted(corpus.papers.items()):
            lines.append(f"- `{sid}` | DOI：`{pm.doi or 'not_reported'}` | 篇名：{pm.title or 'not_reported'}")
        lines.extend(["", "## 跨篇概念对齐与同名异物处置"])
        if graph.alignments:
            for aln in graph.alignments:
                lines.append(f"- **{aln.surface_term}**（`{aln.outcome.value}`）：{aln.rationale} 边界：{aln.non_merge_boundary}")
        else:
            lines.append("- 当前语料无跨篇对齐项或为单篇范围。")
        lines.extend(["", "## 实际执行的结构化查询"])
        for qry in graph.queries:
            lines.append(f"- **{qry.query_id}**（`{qry.status}`）：{qry.summary}")
        lines.extend(["", "## 不确定性与证据边界"])
        for unc in graph.uncertainties[:20]:
            lines.append(f"- `{unc.kind}` [{unc.item}]：{unc.detail} -> {unc.resolution}")
        lines.append("")
        return "\n".join(lines)

    lines = [
        f"# Literature Knowledge Graph Report — {corpus.case_id}",
        "",
        f"- **Status**: `{status}`",
        f"- **Independent Papers**: {len(corpus.papers)} | **Excluded Mirrors**: {len(corpus.mirror_files)}",
        f"- **Nodes**: {len(graph.nodes)} | **Reified Edges**: {len(graph.edges)} | **Queries**: {len(graph.queries)}",
        f"- **Taxonomic DAG Acyclic**: `{graph.audit_report.get('is_taxonomic_dag')}` | "
        f"**Dangling Endpoints**: `{graph.audit_report.get('dangling_endpoint_count', 0)}` | "
        f"**Quote Verification Rate**: `{graph.audit_report.get('quote_verification_rate', 1.0)}`",
        "",
        "## Independent Paper Provenance",
    ]
    for sid, pm in sorted(corpus.papers.items()):
        lines.append(f"- `{sid}` | DOI: `{pm.doi or 'not_reported'}` | Title: {pm.title or 'not_reported'}")
    lines.extend(["", "## Alignment & Homonym Decisions"])
    if graph.alignments:
        for aln in graph.alignments:
            lines.append(f"- **{aln.surface_term}** (`{aln.outcome.value}`): {aln.rationale} | Boundary: {aln.non_merge_boundary}")
    else:
        lines.append("- None applicable or single-source corpus.")
    lines.extend(["", "## Executed Queries"])
    for qry in graph.queries:
        lines.append(f"- **{qry.query_id}** (`{qry.status}`): {qry.summary}")
    lines.extend(["", "## Uncertainties & Boundaries"])
    for unc in graph.uncertainties[:20]:
        lines.append(f"- `{unc.kind}` [{unc.item}]: {unc.detail} -> {unc.resolution}")
    lines.append("")
    return "\n".join(lines)


def write_work_brief(work_dir: Path, corpus: CorpusBundle, graph: GraphBundle, contract: ContractResolver) -> Path:
    """Write corpus_brief.json and ready-to-fill agent_graph_template.json into work_dir."""
    first_para = corpus.paragraphs[0] if corpus.paragraphs else None
    sample_sid = first_para.source_id if first_para else "paper_1"
    sample_pid = first_para.paragraph_id if first_para else "P001"
    sample_node = graph.nodes[0] if graph.nodes else None

    template = {
        "case_id": corpus.case_id,
        "nodes": [
            {
                "node_id": sample_node.node_id if sample_node else "ent_example_01",
                "canonical_name": sample_node.canonical_name if sample_node else "EntityName",
                "entity_type": sample_node.entity_kind.value if sample_node else "Material",
                "aliases": [],
                "source_ids": [sample_sid],
                "epistemic_stance": "reported",
                "provenance": [{"source_id": sample_sid, "paragraph_id": sample_pid, "verbatim_quote": "<exact substring <= 115 chars>"}],
            }
        ],
        "edges": [
            {
                "subject_id": sample_node.node_id if sample_node else "ent_example_01",
                "predicate": "outperforms",
                "object_id": "<target_node_id>",
                "qualifiers": {
                    "condition": "<experimental condition>",
                    "dose_or_parameter": "<numeric value with unit>",
                    "sample_scope": sample_sid,
                    "polarity": "promotes",
                    "certainty": "high",
                    "epistemic_stance": "reported",
                    "source_conflict": False,
                    "conflict_note": "",
                },
                "evidence": [{"source_id": sample_sid, "paragraph_id": sample_pid, "verbatim_quote": "<exact substring <= 115 chars>"}],
            }
        ],
        "alignments": [],
        "queries": [],
        "claims": [],
        "uncertainties": [],
        "deliverable": "<concise grounded synthesis matching case language>",
        "contract_fields": {},
    }
    tpl_path = work_dir / "agent_graph_template.json"
    _write_json(tpl_path, template, compact=False)

    brief = {
        "case_id": corpus.case_id,
        "prefer_chinese": corpus.prefer_chinese,
        "contract_keys": list(contract.fields.keys()),
        "allowed_statuses": list(contract.allowed_statuses),
        "papers": [pm.to_dict() for pm in corpus.papers.values()],
        "mirror_files": corpus.mirror_files,
        "paragraph_index": [
            {"source_id": p.source_id, "paragraph_id": p.paragraph_id, "section": p.section, "chars": len(p.text)}
            for p in corpus.paragraphs
        ],
        "existing_node_ids": [
            {"node_id": n.node_id, "canonical_name": n.canonical_name, "entity_type": n.entity_kind.value, "source_ids": n.source_ids}
            for n in graph.nodes[:24]
        ],
        "detected_alignments": [a.to_dict() for a in graph.alignments],
        "formula_checks": [f.to_dict() for f in corpus.formula_checks],
        "missing_artifacts": [u.to_dict() for u in corpus.missing_artifacts],
        "agent_graph_template": tpl_path.name,
        "next_step": "Copy/edit agent_graph_template.json into agent_graph.json and re-run run_skill_safe.py with --agent-json.",
    }
    brief_path = work_dir / "corpus_brief.json"
    _write_json(brief_path, brief, compact=False)
    return brief_path


def _collect_evidence_entries(graph: GraphBundle, limit: int = 14) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for edge in graph.edges:
        for anc in edge.evidence:
            key = (anc.source_id, anc.locator, anc.verbatim_quote[:60])
            if key not in seen:
                seen.add(key)
                entries.append(anc.to_dict())
    for node in graph.nodes:
        for anc in node.provenance:
            key = (anc.source_id, anc.locator, anc.verbatim_quote[:60])
            if key not in seen:
                seen.add(key)
                entries.append(anc.to_dict())
    return entries[:limit]


def assemble_contract_result(
    corpus: CorpusBundle,
    graph: GraphBundle,
    contract: ContractResolver,
    state: str,
    status_reason: str,
    artifact_names: dict[str, str],
) -> dict[str, Any]:
    """Build final result.json covering 100% of output_contract keys with grounded values."""
    status_token = contract.resolve_status(state)
    evidence_entries = _collect_evidence_entries(graph, limit=12)
    uncertainties_list = [u.to_dict() for u in graph.uncertainties[:12]]
    zh = corpus.prefer_chinese

    if graph.agent_deliverable:
        default_summary = graph.agent_deliverable
    elif state != "normal":
        default_summary = status_reason
    elif zh:
        hom_cnt = sum(1 for a in graph.alignments if a.outcome.value == "separated_homonym")
        mrg_cnt = sum(1 for a in graph.alignments if a.outcome.value == "merged_concept_only")
        default_summary = (
            f"已基于 {len(corpus.papers)} 篇独立论文构建具象化文献知识图谱（剔除同篇镜像 {len(corpus.mirror_files)} 份）："
            f"共抽取 {len(graph.nodes)} 个规范实体节点、{len(graph.edges)} 条条件限定关系边，"
            f"完成 {mrg_cnt} 组概念层保守对齐与 {hom_cnt} 组同名异物隔离冲突记录，并实际执行 {len(graph.queries)} 组可回溯子图查询。"
        )
    else:
        default_summary = (
            f"Constructed reified literature knowledge graph across {len(corpus.papers)} independent paper(s): "
            f"{len(graph.nodes)} canonical entities, {len(graph.edges)} condition-qualified relations, "
            f"{len(graph.alignments)} alignment/homonym decision(s), and {len(graph.queries)} executed queries."
        )

    main_result_obj: dict[str, Any] = {
        "summary": default_summary,
        "independent_papers": [
            {
                "source_id": pm.source_id,
                "doi": pm.doi or "not_reported",
                "title": pm.title or "not_reported",
                "authors": pm.authors,
                "is_primary": pm.is_primary,
            }
            for pm in corpus.papers.values()
        ],
        "deduped_mirrors": corpus.mirror_files,
        "entity_counts_by_type": {
            ek.value: sum(1 for n in graph.nodes if n.entity_kind is ek)
            for ek in EntityKind
            if any(n.entity_kind is ek for n in graph.nodes)
        },
        "alignments_and_conflicts": [a.to_dict() for a in graph.alignments[:8]],
        "executed_queries": [
            {
                "query_id": q.query_id,
                "title": q.title,
                "status": q.status,
                "summary": q.summary,
                "matched_nodes": len(q.matched_node_ids),
                "matched_edges": len(q.matched_edge_ids),
                "undetermined_notes": q.undetermined_notes[:3],
            }
            for q in graph.queries[:6]
        ],
        "graph_audit": {
            "dangling_endpoint_count": graph.audit_report.get("dangling_endpoint_count", 0),
            "is_taxonomic_dag": graph.audit_report.get("is_taxonomic_dag", True),
            "quote_verification_rate": graph.audit_report.get("quote_verification_rate", 1.0),
            "component_count": graph.audit_report.get("connectivity", {}).get("component_count", 0),
            "isolated_node_count": graph.audit_report.get("connectivity", {}).get("isolated_node_count", 0),
            "root_metadata_isolated": corpus.root_metadata_isolated,
        },
        "artifacts": artifact_names,
    }

    payload: dict[str, Any] = {
        "case_id": corpus.case_id,
        "status": status_token,
        "status_reason": status_reason,
    }

    for raw_key in contract.fields.keys():
        if raw_key in graph.agent_contract_fields:
            payload[raw_key] = graph.agent_contract_fields[raw_key]
            continue
        low_key = raw_key.lower().strip()
        match low_key:
            case "case_id":
                payload[raw_key] = corpus.case_id
            case "status":
                payload[raw_key] = status_token
            case "result" | "knowledge_graph" | "graph" | "deliverable" | "answer" | "main_result" | "summary":
                payload[raw_key] = main_result_obj if low_key != "summary" else main_result_obj["summary"]
            case "claims" | "findings" | "assertions":
                payload[raw_key] = graph.claims[:10] if graph.claims else [
                    {
                        "claim_id": "clm_boundary",
                        "kind": "not_reported",
                        "text": status_reason,
                        "source_id": "none",
                        "location": "none",
                        "evidence": [],
                    }
                ]
            case "evidence" | "sources" | "provenance" | "citations":
                payload[raw_key] = evidence_entries if evidence_entries else [
                    {
                        "source_id": "none",
                        "paragraph_id": "none",
                        "locator": "none",
                        "locator_kind": "not_reported",
                        "pdf_page": None,
                        "verbatim_quote": status_reason,
                        "verified": False,
                    }
                ]
            case "uncertainties" | "uncertainty" | "limitations" | "boundaries" | "conflicts":
                payload[raw_key] = uncertainties_list if uncertainties_list else [
                    {
                        "kind": "scope_boundary",
                        "item": "语料范围边界" if zh else "corpus_scope",
                        "detail": status_reason,
                        "resolution": "未补充无原文依据的推断。" if zh else "No ungrounded inference added.",
                    }
                ]
            case "queries" | "query_results":
                payload[raw_key] = [q.to_dict() for q in graph.queries[:6]]
            case "entities" | "nodes":
                payload[raw_key] = [n.to_dict() for n in graph.nodes[:14]]
            case "relations" | "edges":
                payload[raw_key] = [e.to_dict() for e in graph.edges[:14]]
            case "alignments" | "entity_alignment":
                payload[raw_key] = [a.to_dict() for a in graph.alignments[:10]]
            case "change_log" | "incremental_updates":
                payload[raw_key] = graph.incremental_log or {"mode": "fresh_build", "events": len(graph.nodes)}
            case "verification" | "audit" | "graph_audit":
                payload[raw_key] = graph.audit_report
            case _:
                payload[raw_key] = {
                    "field": raw_key,
                    "status": status_token,
                    "summary": main_result_obj["summary"],
                    "artifacts": artifact_names,
                }

    payload.setdefault("result", main_result_obj)
    payload.setdefault("evidence", evidence_entries)
    payload.setdefault("uncertainties", uncertainties_list)
    payload["artifacts"] = artifact_names
    payload["graph_audit"] = main_result_obj["graph_audit"]
    payload["change_log"] = graph.incremental_log or {
        "mode": "agent_overlay_verified" if graph.agent_adopted else "deterministic_extraction",
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "queries": len(graph.queries),
    }
    return payload


def run_pipeline(
    case_path: Path | None,
    input_dir: Path | None,
    work_dir: Path | None,
    out_path: Path,
    agent_json: Path | None = None,
    prior_graph_path: Path | None = None,
) -> dict[str, Any]:
    """Execute end-to-end M4 scientific KG pipeline and write all deliverables."""
    if out_path.suffix.lower() == ".json":
        result_file = out_path
        out_dir = out_path.parent
    else:
        out_dir = out_path
        result_file = out_dir / "result.json"
    out_dir.mkdir(parents=True, exist_ok=True)

    loader = CorpusLoader()
    corpus = loader.load(case_path=case_path, input_dir=input_dir)
    contract = ContractResolver(corpus.output_contract)

    resolved_agent_path = agent_json
    if resolved_agent_path is None and work_dir is not None and work_dir.is_dir():
        for fname in ("agent_graph.json", "agent_judgement.json"):
            cand = work_dir / fname
            if cand.is_file():
                resolved_agent_path = cand
                break

    agent_overlay = load_optional_json(resolved_agent_path)
    prior_graph = load_optional_json(prior_graph_path)

    builder = ReifiedGraphBuilder()
    graph = builder.build(corpus=corpus, agent_overlay=agent_overlay, prior_graph=prior_graph)

    verifier = GraphVerifierAndQueryEngine()
    audit = verifier.verify_and_query(corpus=corpus, graph=graph)

    zh = corpus.prefer_chinese
    if corpus.case_missing:
        state = "missing"
        reason = (
            "输入 case.json 或语料目录不存在，无法读取文献材料。"
            if zh
            else "Input case.json or input directory does not exist; no material could be read."
        )
        graph.uncertainties.append(
            corpus.missing_artifacts[0] if corpus.missing_artifacts else _missing_uncertainty(reason, zh)
        )
    elif corpus.case_empty or not corpus.paragraphs:
        state = "empty"
        reason = (
            "输入包中不含可读科研文献段落，如实返回 insufficient_evidence 而不臆造结论。"
            if zh
            else "Case input contains no readable scientific paragraphs or documents; returned insufficient_evidence honestly."
        )
        graph.uncertainties.append(_missing_uncertainty(reason, zh))
    else:
        state = "normal"
        reason = (
            f"已完成 {len(corpus.papers)} 篇独立论文的具象化知识图谱构建与核验："
            f"产出 {len(graph.nodes)} 个实体节点、{len(graph.edges)} 条限定关系边及 {len(graph.queries)} 组实跑查询。"
            if zh
            else (
                f"Completed grounded reified KG build across {len(corpus.papers)} independent paper(s) "
                f"with {len(graph.nodes)} nodes, {len(graph.edges)} qualified edges, and {len(graph.queries)} executed queries."
            )
        )

    kg_file = out_dir / "knowledge-graph.json"
    qry_file = out_dir / "query-results.json"
    aud_file = out_dir / "kg-audit.json"
    rpt_file = out_dir / "graph-report.md"

    _write_json(
        kg_file,
        {
            "case_id": corpus.case_id,
            "papers": [p.to_dict() for p in corpus.papers.values()],
            "mirror_files": corpus.mirror_files,
            "nodes": [n.to_dict() for n in graph.nodes],
            "edges": [e.to_dict() for e in graph.edges],
            "alignments": [a.to_dict() for a in graph.alignments],
            "rejected_cooccurrences": graph.rejected_cooccurrences,
            "incremental_log": graph.incremental_log,
        },
        compact=False,
    )
    _write_json(
        qry_file,
        {
            "case_id": corpus.case_id,
            "queries": [q.to_dict() for q in graph.queries],
        },
        compact=False,
    )
    _write_json(aud_file, audit, compact=False)
    rpt_file.write_text(
        render_markdown_report(corpus, graph, contract.resolve_status(state)),
        encoding="utf-8",
    )

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        write_work_brief(work_dir, corpus, graph, contract)

    artifact_names = {
        "result_json": result_file.name,
        "knowledge_graph": kg_file.name,
        "query_results": qry_file.name,
        "kg_audit": aud_file.name,
        "graph_report": rpt_file.name,
    }

    raw_payload = assemble_contract_result(
        corpus=corpus,
        graph=graph,
        contract=contract,
        state=state,
        status_reason=reason,
        artifact_names=artifact_names,
    )
    protected = set(contract.fields.keys())
    final_payload, used_compact, _ = compact_result_payload(raw_payload, protected_keys=protected)
    actual_bytes = _write_json(result_file, final_payload, compact=used_compact)

    return {
        "ok": True,
        "case_id": corpus.case_id,
        "state": state,
        "status": final_payload["status"],
        "papers": len(corpus.papers),
        "mirrors_excluded": len(corpus.mirror_files),
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "queries": len(graph.queries),
        "is_taxonomic_dag": audit.get("is_taxonomic_dag"),
        "dangling_endpoints": audit.get("dangling_endpoint_count"),
        "quote_verify_rate": audit.get("quote_verification_rate"),
        "result_bytes": actual_bytes,
        "agent_adopted": graph.agent_adopted,
        "output": str(result_file.name),
    }


def _missing_uncertainty(detail: str, prefer_zh: bool = False) -> UncertaintyRecord:
    return UncertaintyRecord(
        kind="missing_or_empty_input",
        item="输入语料缺失" if prefer_zh else "input_corpus",
        detail=detail,
        resolution=(
            "请提供有效的 case.json 及可读文献材料；系统未编造任何实体或数值。"
            if prefer_zh
            else "Provide a valid case.json and readable material files; no facts fabricated."
        ),
    )


def _iter_verbatim_quotes(obj: Any) -> list[str]:
    quotes: list[str] = []
    match obj:
        case dict() as mapping:
            for k, v in mapping.items():
                if k in {"verbatim_quote", "quote"} and isinstance(v, str):
                    quotes.append(v)
                else:
                    quotes.extend(_iter_verbatim_quotes(v))
        case list() as seq:
            for item in seq:
                quotes.extend(_iter_verbatim_quotes(item))
    return quotes


def run_selftest() -> int:
    """Verify normal/missing/empty, verbatim integrity, Chinese delivery, regex & edge-case invariants."""
    pkg_root = SCRIPT_DIR.parent
    demo_case = pkg_root / "examples" / "demo-case" / "case.json"
    checks: dict[str, bool] = {}

    with tempfile.TemporaryDirectory(prefix="litkg_selftest_") as td:
        td_path = Path(td)
        # 1. Normal 2-paper demo case (Chinese instructions + JATS + mirror + homonym)
        work_norm = td_path / "work_norm"
        out_norm = td_path / "out_norm"
        res_normal = run_pipeline(
            case_path=demo_case if demo_case.is_file() else None,
            input_dir=None,
            work_dir=work_norm,
            out_path=out_norm / "result.json",
        )
        norm_payload = json.loads((out_norm / "result.json").read_text(encoding="utf-8"))
        norm_kg = json.loads((out_norm / "knowledge-graph.json").read_text(encoding="utf-8"))
        all_quotes = _iter_verbatim_quotes(norm_payload) + _iter_verbatim_quotes(norm_kg)
        checks["normal_status_not_partial"] = res_normal["status"] not in {"partial", "input_error", "insufficient_evidence"}
        checks["normal_bytes_under_cap"] = res_normal["result_bytes"] <= 20_500
        checks["normal_dag_and_zero_dangling"] = bool(res_normal["is_taxonomic_dag"]) and res_normal["dangling_endpoints"] == 0
        checks["normal_min_3_queries"] = res_normal["queries"] >= 3
        checks["zero_ellipsis_in_verbatim_quotes"] = bool(all_quotes) and all("..." not in q for q in all_quotes)
        checks["chinese_delivery_aligned"] = bool(re.search(r"[\u4e00-\u9fff]", str(norm_payload.get("result", {}).get("summary", ""))))
        checks["agent_template_emitted"] = (work_norm / "agent_graph_template.json").is_file()
        checks["no_synthetic_umbrella_ontology_nodes"] = all(
            n.get("entity_type") != "OntologyClass" for n in norm_kg.get("nodes", [])
        )

        # 2. Missing & Empty states
        res_missing = run_pipeline(
            case_path=td_path / "absent" / "case.json",
            input_dir=None,
            work_dir=None,
            out_path=td_path / "out_miss" / "result.json",
        )
        checks["missing_handled"] = res_missing["status"] in {"input_error", "missing_input", "insufficient_evidence"}

        empty_dir = td_path / "empty_in"
        empty_dir.mkdir(parents=True, exist_ok=True)
        empty_case = empty_dir / "case.json"
        empty_case.write_text("{}\n", encoding="utf-8")
        res_empty = run_pipeline(
            case_path=empty_case,
            input_dir=None,
            work_dir=None,
            out_path=td_path / "out_empty" / "result.json",
        )
        checks["empty_handled"] = res_empty["status"] in {"insufficient_evidence", "missing_input", "input_error"}

        # 3. Synthetic 3-color DFS cycle witness & agent dangling edge quarantine
        cyc = detect_taxonomic_cycles([("A", "B"), ("B", "C"), ("C", "A")])
        checks["dag_cycle_detector"] = len(cyc) == 1 and cyc[0][0] == cyc[0][-1]

        overlay_path = td_path / "agent_overlay.json"
        overlay_path.write_text(
            json.dumps({
                "nodes": [{"node_id": "ent_agent_ok", "canonical_name": "AgentNode", "entity_type": "Material"}],
                "edges": [
                    {"edge_id": "rel_dangling", "subject_id": "ent_agent_ok", "predicate": "uses", "object_id": "ent_ghost"},
                ],
                "deliverable": "Agent synthesized domain overview.",
            }),
            encoding="utf-8",
        )
        res_agent = run_pipeline(
            case_path=demo_case if demo_case.is_file() else None,
            input_dir=None,
            work_dir=td_path / "work_agent",
            out_path=td_path / "out_agent" / "result.json",
            agent_json=overlay_path,
        )
        checks["agent_dangling_quarantined"] = res_agent["dangling_endpoints"] == 0 and res_agent["agent_adopted"]

        # 4. Forensic regression fixture: CatAlpha outperforms bare Co reference electrode, et al. intact, no bogus "1 h"
        reg_dir = td_path / "reg_in"
        reg_dir.mkdir(parents=True, exist_ok=True)
        (reg_dir / "case.json").write_text(
            json.dumps({
                "case_id": "reg-precision",
                "task_instruction": "构建中文催化知识图谱并核验关系类型与单位精度。",
                "output_contract": ["case_id", "status", "result", "claims", "evidence", "uncertainties"],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (reg_dir / "primary-material.json").write_text(
            json.dumps({
                "source_id": "paper_reg",
                "paragraphs": [
                    {
                        "paragraph_id": "r-p1",
                        "source_id": "paper_reg",
                        "section": "Methods",
                        "text": "We synthesize a Co-Fe nitride alloy named CatAlpha annealed at 450 °C for 2 h and test Steady-State Activity (SSA).",
                    },
                    {
                        "paragraph_id": "r-p2",
                        "source_id": "paper_reg",
                        "section": "Results",
                        "text": "CatAlpha achieves a Steady-State Activity (SSA) of 48.5 mmol g-1 h-1 and outperforms a bare Co reference electrode; Lindqvist et al. (2024) reviewed porous carbon foams.",
                    },
                ],
            }),
            encoding="utf-8",
        )
        reg_out = td_path / "reg_out"
        run_pipeline(case_path=reg_dir / "case.json", input_dir=None, work_dir=None, out_path=reg_out / "result.json")
        reg_res = json.loads((reg_out / "result.json").read_text(encoding="utf-8"))
        reg_kg = json.loads((reg_out / "knowledge-graph.json").read_text(encoding="utf-8"))
        node_map = {n["node_id"]: n for n in reg_kg["nodes"]}
        outperf_edges = [e for e in reg_kg["edges"] if e["predicate"] == "outperforms"]
        checks["list_contract_no_bogus_fields_key"] = "fields" not in reg_res and all(k in reg_res for k in ("case_id", "status", "result", "claims", "evidence", "uncertainties"))
        checks["outperforms_material_to_material_only"] = (
            bool(outperf_edges)
            and all(node_map[e["object_id"]]["entity_type"] != "Metric" for e in outperf_edges)
            and any(
                node_map[e["subject_id"]]["canonical_name"] == "CatAlpha"
                and "bare Co reference electrode" in node_map[e["object_id"]]["canonical_name"]
                for e in outperf_edges
            )
        )
        checks["et_al_cited_researcher_intact"] = any(
            n["canonical_name"] == "Lindqvist et al. (2024)" for n in reg_kg["nodes"]
        )
        checks["no_bogus_1h_in_compound_unit"] = all(
            "1 h" not in [tok.strip() for tok in e["qualifiers"]["dose_or_parameter"].split(";")]
            for e in reg_kg["edges"]
        )

        # 5. Single-newline Markdown heading fixture
        md_dir = td_path / "md_in"
        md_dir.mkdir(parents=True, exist_ok=True)
        (md_dir / "case.json").write_text(
            json.dumps({"case_id": "md-single-nl", "output_contract": {"case_id": "str", "status": "answered|insufficient_evidence", "result": "obj"}}),
            encoding="utf-8",
        )
        (md_dir / "material.md").write_text("# Material\nThe electrode retained 92 % of its initial capacity after 500 cycles at 1 A/g.\n", encoding="utf-8")
        res_md = run_pipeline(case_path=md_dir / "case.json", input_dir=None, work_dir=None, out_path=td_path / "md_out" / "result.json")
        checks["single_newline_md_parsed"] = res_md["status"] == "answered" and res_md["nodes"] >= 2

    all_pass = all(checks.values())
    print(json.dumps({"selftest_ok": all_pass, "checks": checks}, ensure_ascii=False))
    return 0 if all_pass else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="LitKG Reified Builder safe CLI")
    parser.add_argument("--case", type=Path, default=None, help="Path to case.json")
    parser.add_argument("--input", type=Path, default=None, help="Input directory containing case.json and corpus")
    parser.add_argument("--work", type=Path, default=None, help="Working directory for corpus_brief.json and agent overlay")
    parser.add_argument("--out", type=Path, default=None, help="Output directory")
    parser.add_argument("--output", type=Path, default=None, help="Output result.json path or output directory")
    parser.add_argument("--agent-json", type=Path, default=None, help="Optional agent-authored overlay JSON")
    parser.add_argument("--prior-graph", type=Path, default=None, help="Optional prior knowledge-graph.json for incremental updates")
    parser.add_argument("--selftest", action="store_true", help="Run offline verification suite")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    target_out = args.output or args.out or Path("result.json")
    summary = run_pipeline(
        case_path=args.case,
        input_dir=args.input,
        work_dir=args.work,
        out_path=target_out,
        agent_json=args.agent_json,
        prior_graph_path=args.prior_graph,
    )
    print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
