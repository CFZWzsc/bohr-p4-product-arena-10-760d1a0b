#!/usr/bin/env python3
"""Safe dual-mode CLI entrypoint, semantic contract mapper, compactor, and selftest for LitKG Reified Builder."""
from __future__ import annotations

import argparse
import hashlib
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
    CONTRACT_SEMANTIC_RULES,
    ContractResolver,
    CorpusBundle,
    EntityKind,
    GraphBundle,
    UncertaintyRecord,
    trim_on_word_boundary,
)
from reified_extractor import ReifiedGraphBuilder, load_optional_json  # noqa: E402

RESULT_BYTE_CAP = 20_200
WRAPPER_HOIST_KEYS: tuple[str, ...] = ("result", "deliverable", "data", "output", "payload", "contract_fields")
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


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


def _strip_quote_alias(obj: Any) -> Any:
    """Remove duplicate 'quote' key when 'verbatim_quote' is already present (never drops verbatim text)."""
    match obj:
        case list() as seq:
            return [_strip_quote_alias(item) for item in seq]
        case dict() as mapping:
            drop_q = "verbatim_quote" in mapping and "quote" in mapping
            return {
                k: _strip_quote_alias(v)
                for k, v in mapping.items()
                if not (drop_q and k == "quote")
            }
        case _:
            return obj


def _trim_non_verbatim_strings(obj: Any, max_len: int) -> Any:
    """Trim verbose descriptive strings cleanly on word boundaries; never touch verbatim quotes or IDs."""
    match obj:
        case str() as s:
            return trim_on_word_boundary(s, max_len)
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
    """Deterministically compact result.json to <= budget bytes while preserving Byte-0 contract keys & verbatim quotes."""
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

    # Pass 1: strip duplicate 'quote' alias when 'verbatim_quote' is present (lossless)
    deduped = _strip_quote_alias(candidate)
    sz = _size(deduped, compact=True)
    if sz <= budget:
        return deduped, True, sz
    candidate = deduped

    # Pass 2: drop non-contract auxiliary top-level keys first (never drop case_id, status, or contract keys)
    keep_top = set(protected_keys) | {"case_id", "status"}
    slim_top = {k: v for k, v in candidate.items() if k in keep_top}
    if len(slim_top) < len(candidate):
        sz = _size(slim_top, compact=True)
        if sz <= budget:
            return slim_top, True, sz
        candidate = slim_top

    # Pass 3: cap list counts without touching any verbatim_quote text
    for list_cap in (10, 8, 6, 4, 3, 2):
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

    # Pass 4: trim ONLY non-verbatim descriptive strings on word boundaries
    for str_cap in (160, 115, 80, 56):
        shrunk = {
            k: (v if k in {"case_id", "status", "status_reason", "artifacts"} else _trim_non_verbatim_strings(v, str_cap))
            for k, v in candidate.items()
        }
        sz = _size(shrunk, compact=True)
        if sz <= budget:
            return shrunk, True, sz
        candidate = shrunk

    # Pass 5: keep single-item contract arrays if still oversized on pathological stress payload
    final_min: dict[str, Any] = {}
    for k, v in candidate.items():
        if k in {"case_id", "status"}:
            final_min[k] = v
        elif isinstance(v, list):
            final_min[k] = v[:1]
        elif isinstance(v, dict):
            final_min[k] = {sk: sv for sk, sv in list(v.items())[:6]}
        else:
            final_min[k] = trim_on_word_boundary(str(v), 120)
    return final_min, True, _size(final_min, compact=True)


def build_anomaly_report(corpus: CorpusBundle, graph: GraphBundle, status: str) -> dict[str, Any]:
    """Emit structured anomaly-report.json mirroring reading-track self-reporting discipline."""
    anomalies: list[dict[str, Any]] = []
    for cf in graph.conflicts:
        anomalies.append({
            "kind": f"conflict_{cf.get('kind', 'homonym')}",
            "item": str(cf.get("surface_term") or cf.get("conflict_id") or "conflict"),
            "detail": str(cf.get("reason") or ""),
            "must_not_merge": bool(cf.get("must_not_merge", True)),
        })
    for mir in corpus.mirror_files:
        anomalies.append({
            "kind": "same_paper_format_mirror_excluded",
            "item": str(mir.get("file") or ""),
            "detail": str(mir.get("reason") or ""),
            "mirror_of": str(mir.get("mirror_of_source_id") or ""),
        })
    for rej in graph.rejected_cooccurrences:
        anomalies.append({
            "kind": "non_causal_cooccurrence_rejected",
            "item": f"{rej.get('source_id')}:{rej.get('paragraph_id')}",
            "detail": str(rej.get("reason") or ""),
        })
    for fchk in corpus.formula_checks:
        anomalies.append({
            "kind": "linearized_formula_audit",
            "item": f"{fchk.source_id}:{fchk.paragraph_id}",
            "detail": fchk.linearized_expr,
            "xml_verified": fchk.xml_verified,
        })
    for miss in corpus.missing_artifacts:
        anomalies.append({
            "kind": miss.kind,
            "item": miss.item,
            "detail": miss.detail,
            "resolution": miss.resolution,
        })
    for nr in corpus.files_not_read:
        anomalies.append({
            "kind": "file_not_read",
            "item": str(nr.get("file") or ""),
            "detail": str(nr.get("reason") or ""),
        })
    for bad in graph.rejected_agent_entries:
        anomalies.append(bad)
    for d_edge in graph.audit_report.get("quarantined_dangling_edges") or []:
        anomalies.append({
            "kind": "dangling_edge_quarantined",
            "item": str(d_edge.get("edge_id") or ""),
            "detail": str(d_edge.get("reason") or ""),
        })
    for unv in graph.audit_report.get("unverified_anchors") or []:
        anomalies.append({
            "kind": "unverified_quote_anchor",
            "item": str(unv.get("owner") or ""),
            "detail": f"{unv.get('source_id')}:{unv.get('locator')}",
        })

    counts: dict[str, int] = {}
    for entry in anomalies:
        k = str(entry.get("kind") or "other")
        counts[k] = counts.get(k, 0) + 1

    return {
        "schema": "litkg-anomaly-report/2.0",
        "case_id": corpus.case_id,
        "status": status,
        "total_anomalies_recorded": len(anomalies),
        "counts_by_kind": counts,
        "integrity_summary": {
            "independent_papers": len(corpus.papers),
            "mirrors_excluded": len(corpus.mirror_files),
            "conflicts_preserved": len(graph.conflicts),
            "rejected_cooccurrences": len(graph.rejected_cooccurrences),
            "dangling_endpoints_remaining": graph.audit_report.get("dangling_endpoint_count", 0),
            "is_taxonomic_dag": graph.audit_report.get("is_taxonomic_dag", True),
            "fake_pages_repaired": graph.audit_report.get("fake_pages_repaired", 0),
            "doi_leaks_repaired": graph.audit_report.get("doi_leaks_repaired", 0),
            "quote_verification_rate": graph.audit_report.get("quote_verification_rate", 1.0),
        },
        "entries": anomalies,
    }


def render_review_markdown(corpus: CorpusBundle, graph: GraphBundle, status: str) -> str:
    """Emit human-auditable run-review.md dossier alongside JSON deliverables."""
    if corpus.prefer_chinese:
        lines: list[str] = [
            f"# 文献具象化知识图谱复核报告 — {corpus.case_id}",
            "",
            f"- **运行状态**：`{status}`",
            f"- **独立论文数**：{len(corpus.papers)} | **已剔除同篇镜像**：{len(corpus.mirror_files)} | **已读文件数**：{len(corpus.files_read)}",
            f"- **图谱规模**：实体节点 {len(graph.nodes)} | 具象化关系边 {len(graph.edges)} | 对齐记录 {len(graph.alignments)} | 保留冲突 {len(graph.conflicts)} | 实跑查询 {len(graph.queries)}",
            f"- **形式化审计**：分类 DAG 无环=`{graph.audit_report.get('is_taxonomic_dag')}` | "
            f"悬空边端点=`{graph.audit_report.get('dangling_endpoint_count', 0)}` | "
            f"逐字引文核验率=`{graph.audit_report.get('quote_verification_rate', 1.0)}` | "
            f"假页码修复=`{graph.audit_report.get('fake_pages_repaired', 0)}` | "
            f"首篇DOI串篇修复=`{graph.audit_report.get('doi_leaks_repaired', 0)}`",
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
        lines.extend(["", "## 不确定性、冲突与证据边界"])
        for unc in graph.uncertainties[:20]:
            lines.append(f"- `{unc.kind}` [{unc.item}]：{unc.detail} -> {unc.resolution}")
        lines.append("")
        return "\n".join(lines)

    lines = [
        f"# Literature Knowledge Graph Run Review — {corpus.case_id}",
        "",
        f"- **Status**: `{status}`",
        f"- **Independent Papers**: {len(corpus.papers)} | **Excluded Mirrors**: {len(corpus.mirror_files)} | **Files Read**: {len(corpus.files_read)}",
        f"- **Graph Scale**: Nodes={len(graph.nodes)} | Reified Edges={len(graph.edges)} | Alignments={len(graph.alignments)} | Conflicts={len(graph.conflicts)} | Queries={len(graph.queries)}",
        f"- **Formal Audit**: Taxonomic DAG=`{graph.audit_report.get('is_taxonomic_dag')}` | "
        f"Dangling Endpoints=`{graph.audit_report.get('dangling_endpoint_count', 0)}` | "
        f"Quote Verify Rate=`{graph.audit_report.get('quote_verification_rate', 1.0)}` | "
        f"Fake Pages Repaired=`{graph.audit_report.get('fake_pages_repaired', 0)}` | "
        f"DOI Leaks Repaired=`{graph.audit_report.get('doi_leaks_repaired', 0)}`",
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
    lines.extend(["", "## Uncertainties, Conflicts & Boundaries"])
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
                "provenance": [{"source_id": sample_sid, "paragraph_id": sample_pid, "verbatim_quote": "<exact verbatim substring from paragraph>"}],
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
                "evidence": [{"source_id": sample_sid, "paragraph_id": sample_pid, "verbatim_quote": "<exact verbatim substring from paragraph>"}],
            }
        ],
        "alignments": [],
        "conflicts": [],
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
        "contract_semantics": {k: contract.classify_key(k) for k in contract.fields},
        "allowed_statuses": list(contract.allowed_statuses),
        "has_real_pdf": corpus.has_real_pdf,
        "locator_policy": "pdf_page_line" if corpus.has_real_pdf else "jats_paragraph_id_only_no_fake_pdf_pages",
        "papers": [pm.to_dict() for pm in corpus.papers.values()],
        "mirror_files": corpus.mirror_files,
        "paragraph_index": [
            {"source_id": p.source_id, "paragraph_id": p.paragraph_id, "section": p.section, "chars": len(p.text)}
            for p in corpus.paragraphs
        ],
        "existing_node_ids": [
            {"node_id": n.node_id, "canonical_name": n.canonical_name, "entity_type": n.entity_kind.value, "source_ids": n.source_ids}
            for n in graph.nodes[:28]
        ],
        "detected_alignments": [a.to_dict() for a in graph.alignments],
        "detected_conflicts": graph.conflicts,
        "formula_checks": [f.to_dict() for f in corpus.formula_checks],
        "missing_artifacts": [u.to_dict() for u in corpus.missing_artifacts],
        "agent_graph_template": tpl_path.name,
        "next_step": "Optionally edit agent_graph_template.json -> agent_graph.json and re-run run_skill_safe.py with --agent-json.",
    }
    brief_path = work_dir / "corpus_brief.json"
    _write_json(brief_path, brief, compact=False)
    return brief_path


def _extract_preexisting_agent_overlay(
    out_dir: Path,
    result_file: Path,
    work_dir: Path | None,
    contract: ContractResolver,
) -> dict[str, Any] | None:
    """Adopt agent-edited knowledge-graph.json or result.json ONLY when hash differs from last script run."""
    meta_file = (work_dir / "last_run_hashes.json") if work_dir is not None else None
    last_hashes = load_optional_json(meta_file) or {}

    overlay: dict[str, Any] = {}
    kg_file = out_dir / "knowledge-graph.json"
    if kg_file.is_file() and _sha256_file(kg_file) != str(last_hashes.get("knowledge_graph_sha256") or ""):
        kg_raw = load_optional_json(kg_file)
        if isinstance(kg_raw, dict) and (kg_raw.get("nodes") or kg_raw.get("edges") or kg_raw.get("queries")):
            for k in ("nodes", "entities", "edges", "relations", "alignments", "alias_alignments", "alias_groups", "conflicts", "queries"):
                if kg_raw.get(k):
                    overlay[k] = kg_raw[k]

    if result_file.is_file() and _sha256_file(result_file) != str(last_hashes.get("result_json_sha256") or ""):
        res_raw = load_optional_json(result_file)
        if isinstance(res_raw, dict) and res_raw.get("_stage") != "inspect_bootstrap":
            hoisted_fields: dict[str, Any] = {}
            for rk in contract.fields:
                if rk in ("case_id", "status"):
                    continue
                val = res_raw.get(rk)
                if val is None or val == "" or val == [] or val == {}:
                    for wkey in WRAPPER_HOIST_KEYS:
                        sub = res_raw.get(wkey)
                        if isinstance(sub, dict) and rk in sub and sub[rk] not in (None, "", [], {}):
                            val = sub[rk]
                            break
                if val not in (None, "", [], {}):
                    hoisted_fields[rk] = val
            if hoisted_fields:
                overlay["contract_fields"] = hoisted_fields
            for k in ("claims", "uncertainties", "deliverable"):
                if res_raw.get(k) and k not in overlay:
                    overlay[k] = res_raw[k]

    return overlay if overlay else None


def _collect_evidence_entries(graph: GraphBundle, limit: int = 12) -> list[dict[str, Any]]:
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


def _generic_value_for_key(
    raw_key: str,
    status_token: str,
    summary_text: str,
    evidence_entries: list[dict[str, Any]],
    artifact_names: dict[str, str],
) -> Any:
    low = raw_key.lower()
    if re.search(r"(s|list|records|entries|items|array)$", low):
        return [
            {
                "key": raw_key,
                "source_id": ev.get("source_id", ""),
                "paragraph_id": ev.get("paragraph_id", ""),
                "verbatim_quote": ev.get("verbatim_quote", ""),
            }
            for ev in evidence_entries[:8]
        ] or [{"key": raw_key, "status": status_token, "summary": summary_text}]
    if re.search(r"(map|dict|index|lookup|by_)", low):
        return {
            f"{ev.get('source_id', 'src')}:{ev.get('paragraph_id', 'p')}": ev.get("verbatim_quote", "")
            for ev in evidence_entries[:8]
        } or {"status": status_token, "summary": summary_text}
    return {
        "field": raw_key,
        "status": status_token,
        "summary": summary_text,
        "artifacts": artifact_names,
    }


def assemble_contract_result(
    corpus: CorpusBundle,
    graph: GraphBundle,
    contract: ContractResolver,
    state: str,
    status_reason: str,
    artifact_names: dict[str, str],
) -> dict[str, Any]:
    """Build final result.json with ALL output_contract keys + case_id/status hoisted at Byte 0."""
    status_token = contract.resolve_status(state)
    evidence_entries = _collect_evidence_entries(graph, limit=12)
    uncertainties_list = [u.to_dict() for u in graph.uncertainties[:12]]
    zh = corpus.prefer_chinese

    if isinstance(graph.agent_deliverable, str) and graph.agent_deliverable:
        default_summary = graph.agent_deliverable
    elif isinstance(graph.agent_deliverable, dict) and graph.agent_deliverable.get("summary"):
        default_summary = str(graph.agent_deliverable["summary"])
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
            "fake_pages_repaired": graph.audit_report.get("fake_pages_repaired", 0),
            "doi_leaks_repaired": graph.audit_report.get("doi_leaks_repaired", 0),
            "component_count": graph.audit_report.get("connectivity", {}).get("component_count", 0),
            "isolated_node_count": graph.audit_report.get("connectivity", {}).get("isolated_node_count", 0),
            "root_metadata_isolated": corpus.root_metadata_isolated,
        },
        "artifacts": artifact_names,
    }
    if isinstance(graph.agent_deliverable, dict):
        for k, v in graph.agent_deliverable.items():
            main_result_obj.setdefault(k, v)

    semantic_pool: dict[str, Any] = {
        "case_id": corpus.case_id,
        "status": status_token,
        "status_reason": status_reason,
        "result": main_result_obj,
        "summary": default_summary,
        "claims": graph.claims[:10] if graph.claims else [
            {
                "claim_id": "clm_boundary",
                "kind": "not_reported",
                "text": status_reason,
                "source_id": "none",
                "location": "none",
                "evidence": [],
            }
        ],
        "evidence": evidence_entries if evidence_entries else [
            {
                "source_id": "none",
                "paragraph_id": "none",
                "locator": "none",
                "locator_kind": "not_reported",
                "pdf_page": None,
                "verbatim_quote": status_reason,
                "quote": status_reason,
                "verified": False,
            }
        ],
        "evidence_map": [
            {
                "claim_id": c.get("claim_id", ""),
                "source_id": c.get("source_id", ""),
                "paragraph_id": c.get("location", ""),
                "verbatim_quote": (c.get("evidence") or [{}])[0].get("verbatim_quote", ""),
            }
            for c in graph.claims[:10]
        ] or [
            {
                "claim_id": "none",
                "source_id": "none",
                "paragraph_id": "none",
                "status": "not_reported",
                "detail": status_reason,
            }
        ],
        "uncertainties": uncertainties_list if uncertainties_list else [
            {
                "kind": "scope_boundary",
                "item": "语料范围边界" if zh else "corpus_scope",
                "detail": status_reason,
                "resolution": "未补充无原文依据的推断。" if zh else "No ungrounded inference added.",
            }
        ],
        "unanswered": [
            {"item": u.item, "kind": u.kind, "detail": u.detail, "resolution": u.resolution}
            for u in graph.uncertainties
            if u.kind in {"unavailable_raw_artifact", "non_causal_cooccurrence_rejected", "pdf_unreadable_or_scanned", "missing_or_empty_input"}
        ] or [{"item": "none_blocked", "detail": status_reason}],
        "queries": [q.to_dict() for q in graph.queries[:6]] or [
            {
                "query_id": "Q_boundary",
                "title": "语料边界核查" if zh else "Corpus Scope Check",
                "query_spec": "boundary_check",
                "status": status_token,
                "summary": status_reason,
                "matched_node_ids": [],
                "matched_edge_ids": [],
                "evidence": [],
                "undetermined_notes": [status_reason],
            }
        ],
        "questions": [{"query_id": q.query_id, "question": q.title, "query_spec": q.query_spec} for q in graph.queries[:6]] or [
            {
                "query_id": "Q_boundary",
                "question": "语料边界核查" if zh else "Corpus Scope Check",
                "query_spec": "boundary_check",
                "status": status_token,
            }
        ],
        "entities": [n.to_dict() for n in graph.nodes[:14]] or [
            {
                "node_id": "none",
                "canonical_name": "not_reported",
                "entity_type": "not_reported",
                "status": status_token,
                "detail": status_reason,
            }
        ],
        "relations": [e.to_dict() for e in graph.edges[:14]] or [
            {
                "edge_id": "none",
                "predicate": "not_reported",
                "status": status_token,
                "detail": status_reason,
            }
        ],
        "alignments": [a.to_dict() for a in graph.alignments[:10]] or [
            {
                "group_key": "aln_scope_boundary",
                "surface_term": "none",
                "decision": "single_paper_only" if len(corpus.papers) == 1 else "not_applicable",
                "node_ids": [],
                "rationale": (
                    "当前语料仅含单篇或无可跨篇对齐的共享缩写，未执行强行合并。"
                    if zh
                    else "Single-source or no cross-paper shared acronyms present; no forced alignment applied."
                ),
                "non_merge_boundary": status_reason,
                "evidence": [],
            }
        ],
        "exports": [{"role": role, "filename": fname, "status": "produced"} for role, fname in artifact_names.items()],
        "editable_sources": [{"file": f, "role": "input_material"} for f in corpus.files_read[:16]] or [
            {"file": "none", "role": "input_material", "status": "not_found", "detail": status_reason}
        ],
        "source": {"files_read": corpus.files_read, "characters": corpus.total_chars(), "independent_papers": len(corpus.papers)},
        "references": [
            {"source_id": pm.source_id, "doi": pm.doi or "not_reported", "title": pm.title or "not_reported", "authors": pm.authors}
            for pm in corpus.papers.values()
        ] or [
            {"source_id": "none", "doi": "not_reported", "title": "not_reported", "authors": [], "detail": status_reason}
        ],
        "preserved": evidence_entries[:8] or [
            {"source_id": "none", "paragraph_id": "none", "status": "not_reported", "detail": status_reason}
        ],
        "coverage": {
            "files_read": corpus.files_read,
            "files_not_read": corpus.files_not_read,
            "paragraphs_read": len(corpus.paragraphs),
            "independent_papers": len(corpus.papers),
            "mirrors_excluded": len(corpus.mirror_files),
        },
        "quality": {
            "nodes": len(graph.nodes),
            "edges": len(graph.edges),
            "queries": len(graph.queries),
            "quote_verification_rate": graph.audit_report.get("quote_verification_rate", 1.0),
            "is_taxonomic_dag": graph.audit_report.get("is_taxonomic_dag", True),
            "dangling_endpoint_count": graph.audit_report.get("dangling_endpoint_count", 0),
        },
        "change_log": graph.incremental_log or {
            "mode": "agent_overlay_verified" if graph.agent_adopted else "deterministic_extraction",
            "nodes": len(graph.nodes),
            "edges": len(graph.edges),
            "queries": len(graph.queries),
            "rejected_agent_entries": len(graph.rejected_agent_entries),
        },
        "verification": graph.audit_report,
        "glossary": [
            {"term": n.canonical_name, "aliases": n.aliases, "entity_type": n.entity_kind.value, "source_ids": n.source_ids}
            for n in graph.nodes
            if n.aliases
        ][:12] or [
            {"term": n.canonical_name, "aliases": [], "entity_type": n.entity_kind.value, "source_ids": n.source_ids}
            for n in graph.nodes[:8]
        ] or [
            {"term": "not_reported", "aliases": [], "entity_type": "not_reported", "detail": status_reason}
        ],
        "metadata": {
            "skill": "litkg-reified-builder",
            "schema": "m4-reified-kg/2.0",
            "deterministic": True,
            "agent_overlay_adopted": graph.agent_adopted,
        },
    }

    # Byte-0 Hoisting: case_id, status, and ALL declared output_contract keys come FIRST!
    payload: dict[str, Any] = {
        "case_id": corpus.case_id,
        "status": status_token,
    }

    for raw_key in contract.fields.keys():
        if raw_key == "case_id":
            payload[raw_key] = corpus.case_id
            continue
        if raw_key == "status":
            payload[raw_key] = status_token
            continue
        if raw_key in contract.path_outputs:
            payload[raw_key] = contract.path_outputs[raw_key]
            continue
        if raw_key in graph.agent_contract_fields:
            payload[raw_key] = graph.agent_contract_fields[raw_key]
            continue
        semantic = contract.classify_key(raw_key)
        if semantic in semantic_pool:
            payload[raw_key] = semantic_pool[semantic]
        else:
            payload[raw_key] = _generic_value_for_key(
                raw_key, status_token, default_summary, evidence_entries, artifact_names
            )

    # Append non-contract envelope metadata AFTER all contract keys
    payload.setdefault("status_reason", status_reason)
    payload.setdefault("result", main_result_obj)
    payload.setdefault("evidence", semantic_pool["evidence"])
    payload.setdefault("uncertainties", semantic_pool["uncertainties"])
    payload["artifacts"] = artifact_names
    payload["graph_audit"] = main_result_obj["graph_audit"]
    payload["change_log"] = semantic_pool["change_log"]
    return payload


def run_pipeline(
    case_path: Path | None,
    input_dir: Path | None,
    work_dir: Path | None,
    out_path: Path,
    agent_json: Path | None = None,
    prior_graph_path: Path | None = None,
) -> dict[str, Any]:
    """Execute end-to-end M4 scientific KG pipeline and emit all 6 verified deliverables."""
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
    if agent_overlay is None:
        agent_overlay = _extract_preexisting_agent_overlay(out_dir, result_file, work_dir, contract)

    prior_graph = load_optional_json(prior_graph_path)

    builder = ReifiedGraphBuilder()
    graph = builder.build(corpus=corpus, agent_overlay=agent_overlay, prior_graph=prior_graph)

    verifier = GraphVerifierAndQueryEngine()
    audit = verifier.verify_and_query(corpus=corpus, graph=graph)
    # Build edge-derived claims AFTER verification so every claim carries verified post-audit anchors
    ReifiedGraphBuilder.build_claims_summary(graph, prefer_zh=corpus.prefer_chinese)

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

    final_status = contract.resolve_status(state)
    kg_file = out_dir / "knowledge-graph.json"
    qry_file = out_dir / "query-results.json"
    aud_file = out_dir / "kg-audit.json"
    anom_file = out_dir / "anomaly-report.json"
    rev_file = out_dir / "run-review.md"

    kg_payload = {
        "schema": "m4-reified-kg/2.0",
        "case_id": corpus.case_id,
        "papers": [p.to_dict() for p in corpus.papers.values()],
        "mirror_files": corpus.mirror_files,
        "nodes": [n.to_dict() for n in graph.nodes],
        "edges": [e.to_dict() for e in graph.edges],
        "alignments": [a.to_dict() for a in graph.alignments],
        "conflicts": graph.conflicts,
        "rejected_cooccurrences": graph.rejected_cooccurrences,
        "queries": [q.to_dict() for q in graph.queries],
        "incremental_log": graph.incremental_log,
    }
    qry_payload = {
        "schema": "litkg-query-results/2.0",
        "case_id": corpus.case_id,
        "query_count": len(graph.queries),
        "queries": [q.to_dict() for q in graph.queries],
    }

    _write_json(kg_file, kg_payload, compact=False)
    _write_json(qry_file, qry_payload, compact=False)
    _write_json(anom_file, build_anomaly_report(corpus, graph, final_status), compact=False)
    rev_file.write_text(render_review_markdown(corpus, graph, final_status), encoding="utf-8")

    # Materialize any custom contract path outputs declared in output_contract
    for _, rel_target in contract.path_outputs.items():
        dest = out_dir / rel_target
        if not dest.is_file():
            if dest.suffix.lower() == ".json":
                _write_json(dest, kg_payload if "graph" in rel_target.lower() else qry_payload, compact=False)
            elif dest.suffix.lower() == ".md":
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(render_review_markdown(corpus, graph, final_status), encoding="utf-8")

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        write_work_brief(work_dir, corpus, graph, contract)

    artifact_names = {
        "result_json": result_file.name,
        "knowledge_graph": kg_file.name,
        "query_results": qry_file.name,
        "kg_audit": aud_file.name,
        "anomaly_report": anom_file.name,
        "run_review": rev_file.name,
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

    audit["result_json_bytes"] = actual_bytes
    audit["result_compacted"] = used_compact
    _write_json(aud_file, audit, compact=False)

    if work_dir is not None:
        _write_json(
            work_dir / "last_run_hashes.json",
            {
                "result_json_sha256": _sha256_file(result_file),
                "knowledge_graph_sha256": _sha256_file(kg_file),
            },
            compact=True,
        )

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
        "fake_pages_repaired": audit.get("fake_pages_repaired"),
        "doi_leaks_repaired": audit.get("doi_leaks_repaired"),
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


def verify_output_dir(input_dir: Path, out_dir: Path, quiet: bool = False) -> int:
    """Verify an already-produced /app/output/result.json against /input/case.json contract."""
    problems: list[str] = []
    res_p = out_dir / "result.json"
    if not res_p.is_file():
        if not quiet:
            print(json.dumps({"ok": False, "problems": ["result.json missing"]}, ensure_ascii=False))
        return 1
    raw_bytes = res_p.read_bytes()
    if len(raw_bytes) > 20_500:
        problems.append(f"result.json exceeds 20500 bytes ({len(raw_bytes)} B)")
    try:
        res_obj = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        if not quiet:
            print(json.dumps({"ok": False, "problems": [f"result.json unreadable: {exc}"]}, ensure_ascii=False))
        return 1

    case_p = input_dir / "case.json"
    if case_p.is_file():
        case_obj = load_optional_json(case_p) or {}
        resolver = ContractResolver(case_obj.get("output_contract"))
        for k in resolver.fields:
            if k not in res_obj or res_obj[k] in (None, "", [], {}):
                problems.append(f"missing_or_empty_contract_key:{k}")
        if case_obj.get("case_id") and res_obj.get("case_id") != case_obj["case_id"]:
            problems.append("case_id_mismatch")
    quotes = _iter_verbatim_quotes(res_obj)
    if any("..." in q for q in quotes):
        problems.append("ellipsis_found_in_verbatim_quote")
    ok = not problems
    if not quiet:
        print(json.dumps({"ok": ok, "result_bytes": len(raw_bytes), "problems": problems}, ensure_ascii=False))
    return 0 if ok else 1


def run_selftest() -> int:
    """Verify 3-state, contract shapes, Byte-0 hoisting, 6 companion files, integrity guards & precision."""
    pkg_root = SCRIPT_DIR.parent
    demo_case = pkg_root / "examples" / "demo-case" / "case.json"
    checks: dict[str, bool] = {}

    with tempfile.TemporaryDirectory(prefix="litkg_selftest_") as td:
        td_path = Path(td)
        # 1. Normal 2-paper demo case (Chinese instructions + JATS + mirror + homonym + 6 companion files)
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
        top_keys = list(norm_payload.keys())
        checks["normal_status_not_partial"] = res_normal["status"] == "answered"
        checks["normal_bytes_under_cap"] = res_normal["result_bytes"] <= 20_500
        checks["byte0_contract_keys_first"] = top_keys[:6] == ["case_id", "status", "result", "claims", "evidence", "uncertainties"]
        checks["all_6_companion_files_emitted"] = all(
            (out_norm / fn).is_file()
            for fn in ("result.json", "knowledge-graph.json", "query-results.json", "kg-audit.json", "anomaly-report.json", "run-review.md")
        )
        checks["normal_dag_and_zero_dangling"] = bool(res_normal["is_taxonomic_dag"]) and res_normal["dangling_endpoints"] == 0
        checks["normal_min_4_queries"] = res_normal["queries"] >= 4
        checks["zero_ellipsis_in_verbatim_quotes"] = bool(all_quotes) and all("..." not in q for q in all_quotes)
        checks["chinese_delivery_aligned"] = bool(re.search(r"[\u4e00-\u9fff]", str(norm_payload.get("result", {}).get("summary", ""))))
        checks["agent_template_emitted"] = (work_norm / "agent_graph_template.json").is_file()
        checks["no_synthetic_umbrella_ontology_nodes"] = all(
            n.get("entity_type") != "OntologyClass" for n in norm_kg.get("nodes", [])
        )
        checks["zero_isolated_orphan_nodes_demo"] = norm_payload.get("result", {}).get("graph_audit", {}).get("isolated_node_count", 1) == 0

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

        # 3. Synthetic 3-color DFS cycle witness + fake PDF page repair (node/claim/conflict) + DOI leak repair + zero pending_verify
        cyc = detect_taxonomic_cycles([("A", "B"), ("B", "C"), ("C", "A")])
        checks["dag_cycle_detector"] = len(cyc) == 1 and cyc[0][0] == cyc[0][-1]
        checks["zero_contract_rule_shadowing"] = (
            all(ContractResolver.classify_key(needle) == expected_sem for needle, expected_sem in CONTRACT_SEMANTIC_RULES)
            and ContractResolver.classify_key("knowledge_graph") == "result"
            and ContractResolver.classify_key("scores") == "quality"
            and ContractResolver.classify_key("decisions") == "change_log"
            and ContractResolver.classify_key("undetermined") == "unanswered"
        )

        overlay_path = td_path / "agent_overlay.json"
        overlay_path.write_text(
            json.dumps({
                "nodes": [
                    {
                        "id": "ent_agent_ok",
                        "name": "NZSP-Mg-Extra",
                        "type": "Material",
                        "source_id": "paper_na_solid",
                        "doi": "10.5555/demo.2026.na-cathode-101",
                        "evidence": [{"source_id": "paper_na_solid", "paragraph_id": "Page 1", "quote": "NZSP-Mg delivers an ionic conductivity of 1.42 mS cm-1"}],
                    },
                    {
                        "id": "ent_agent_ref",
                        "name": "DryArgonControl",
                        "type": "Material",
                        "source_id": "paper_na_solid",
                        "evidence": [{"source_id": "paper_na_solid", "paragraph_id": "ns-sec2-p1", "quote": "Under dry argon at 25 °C (n = 6 pellets)"}],
                    },
                ],
                "edges": [
                    {"id": "rel_dangling", "source": "ent_agent_ok", "relation": "uses", "target": "ent_ghost"},
                    {
                        "id": "rel_agent_valid",
                        "source": "ent_agent_ok",
                        "relation": "outperforms",
                        "target": "ent_agent_ref",
                        "conditions": "Under dry argon at 25 °C",
                        "evidence": [{"source_id": "paper_na_solid", "paragraph_id": "ns-sec2-p1", "quote": "NZSP-Mg delivers an ionic conductivity of 1.42 mS cm-1"}],
                    },
                ],
                "claims": [
                    {
                        "claim_id": "clm_agent_fakepage",
                        "text": "NZSP-Mg exhibits 1.42 mS cm-1 ionic conductivity under dry argon.",
                        "kind": "reported",
                        "evidence": [{"source_id": "paper_na_solid", "paragraph_id": "Page 1", "quote": "NZSP-Mg delivers an ionic conductivity of 1.42 mS cm-1"}],
                    }
                ],
                "conflicts": [
                    {
                        "conflict_id": "cnf_agent_fakepage",
                        "kind": "homonym",
                        "items": ["SED (Specific Energy Density)", "SED (Surface Exchange Diffusion)"],
                        "reason": "物理量纲不同，严禁合并。",
                        "must_not_merge": True,
                        "evidence": [{"source_id": "paper_na_solid", "paragraph_id": "p. 2", "quote": "quantifying Surface Exchange Diffusion (SED) via isotope-exchange depth profiling"}],
                    }
                ],
                "queries": [{"query_id": "Q_agent_nzsp", "query": "NZSP-Mg ionic conductivity", "terms": ["NZSP-Mg", "ionic conductivity"]}],
                "contract_fields": {"empty_ignored": ""},
                "deliverable": "智能体综合精读结论：完成双篇钠电材料图谱构建与边界审计。",
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        agent_out_dir = td_path / "out_agent"
        res_agent = run_pipeline(
            case_path=demo_case if demo_case.is_file() else None,
            input_dir=None,
            work_dir=td_path / "work_agent",
            out_path=agent_out_dir / "result.json",
            agent_json=overlay_path,
        )
        agent_res_txt = (agent_out_dir / "result.json").read_text(encoding="utf-8")
        agent_kg_txt = (agent_out_dir / "knowledge-graph.json").read_text(encoding="utf-8")
        agent_res_obj = json.loads(agent_res_txt)
        agent_claim = next((c for c in agent_res_obj.get("claims", []) if c.get("claim_id") == "clm_agent_fakepage"), {})
        checks["agent_dangling_quarantined"] = res_agent["dangling_endpoints"] == 0 and res_agent["agent_adopted"]
        checks["fake_page_and_doi_leak_repaired"] = res_agent["fake_pages_repaired"] >= 3 and res_agent["doi_leaks_repaired"] >= 1
        checks["agent_overlay_zero_pending_verify"] = (
            "pending_verify" not in agent_res_txt
            and "pending_verify" not in agent_kg_txt
            and agent_claim.get("location") == "ns-sec2-p1"
            and bool((agent_claim.get("evidence") or [{}])[0].get("verified"))
        )

        # 3b. Sparse/empty declared contract keys must never emit [] / {} / null
        sparse_dir = td_path / "sparse_in"
        sparse_dir.mkdir(parents=True, exist_ok=True)
        sparse_contract = {
            "case_id": "str",
            "status": "answered|partial|insufficient_evidence|input_error",
            "knowledge_graph": "main KG deliverable",
            "evidence_map": "list",
            "entities": "list",
            "relations": "list",
            "alignments": "list",
            "editable_sources": "list",
            "references": "list",
            "preserved": "list",
            "glossary": "list",
            "queries": "list",
            "questions": "list",
            "scores": "quality metrics",
            "decisions": "change log",
        }
        (sparse_dir / "case.json").write_text(
            json.dumps({"case_id": "sparse-empty-contract", "output_contract": sparse_contract}),
            encoding="utf-8",
        )
        sparse_out = td_path / "sparse_out"
        run_pipeline(case_path=sparse_dir / "case.json", input_dir=None, work_dir=None, out_path=sparse_out / "result.json")
        sparse_res = json.loads((sparse_out / "result.json").read_text(encoding="utf-8"))
        checks["sparse_empty_declared_contract_keys_nonempty"] = (
            all(k in sparse_res and sparse_res[k] not in (None, "", [], {}) for k in sparse_contract)
            and isinstance(sparse_res.get("knowledge_graph"), dict)
            and verify_output_dir(sparse_dir, sparse_out, quiet=True) == 0
        )

        # 4. List-of-dict output_contract + semantic alias routing + JATS XML fallback + stress compaction
        xml_dir = td_path / "xml_in"
        xml_dir.mkdir(parents=True, exist_ok=True)
        (xml_dir / "case.json").write_text(
            json.dumps({
                "case_id": "xml-listdict-stress",
                "task_instruction": "构建中文催化知识图谱并核验契约别名与 JATS XML 回退。",
                "output_contract": [
                    {"name": "case_id", "description": "id"},
                    {"name": "answer_status", "enum": ["answered", "partial", "insufficient_evidence", "input_error"]},
                    {"name": "deliverable", "description": "main result"},
                    {"name": "provenance_and_changes", "description": "change log"},
                    {"name": "editable_sources", "description": "source files"},
                    {"name": "unanswered_parts", "description": "boundaries"},
                ],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (xml_dir / "secondary-publisher.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?><article><body><sec id="s1">'
            '<p id="xml-p1">We synthesize a Co-Fe nitride alloy named CatAlpha annealed at 450 °C for 2 h and measure Steady-State Activity (SSA).</p>'
            '<p id="xml-p2">CatAlpha achieves a Steady-State Activity (SSA) of 48.5 mmol g-1 h-1 and outperforms a bare Co reference electrode; Lindqvist et al. (2024) reviewed porous carbon foams.</p>'
            '<p id="xml-p3">Apparent barrier follows <inline-formula>E<sub>a</sub> = E<sub>0</sub> - beta * eta</inline-formula> in kJ/mol.</p>'
            "</sec></body></article>\n",
            encoding="utf-8",
        )
        xml_out = td_path / "xml_out"
        res_xml = run_pipeline(case_path=xml_dir / "case.json", input_dir=None, work_dir=None, out_path=xml_out / "result.json")
        xml_res = json.loads((xml_out / "result.json").read_text(encoding="utf-8"))
        xml_kg = json.loads((xml_out / "knowledge-graph.json").read_text(encoding="utf-8"))
        node_map = {n["node_id"]: n for n in xml_kg["nodes"]}
        outperf_edges = [e for e in xml_kg["edges"] if e["predicate"] == "outperforms"]
        checks["list_of_dict_contract_and_aliases"] = (
            res_xml["status"] == "answered"
            and all(k in xml_res for k in ("case_id", "answer_status", "deliverable", "provenance_and_changes", "editable_sources", "unanswered_parts"))
            and isinstance(xml_res["provenance_and_changes"], dict)
            and isinstance(xml_res["editable_sources"], list)
        )
        checks["jats_xml_paragraph_fallback"] = res_xml["nodes"] >= 3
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
            n["canonical_name"] == "Lindqvist et al. (2024)" for n in xml_kg["nodes"]
        )
        checks["no_bogus_1h_in_compound_unit"] = all(
            "1 h" not in [tok.strip() for tok in e["qualifiers"]["dose_or_parameter"].split(";")]
            for e in xml_kg["edges"]
        )

        # 5. Oversized stress compaction test (> 45 KB raw -> <= 20.5 KB, zero ellipsis, 100% contract keys)
        bloated = {
            "case_id": "stress-01",
            "status": "answered",
            "result": {"summary": "stress summary", "items": [{"text": "verbose prose " * 30, "verbatim_quote": "exact intact quote"} for _ in range(80)]},
            "evidence": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "exact intact quote", "quote": "exact intact quote"} for _ in range(40)],
            "uncertainties": [{"kind": "boundary", "item": "x", "detail": "long detail " * 25, "resolution": "kept"} for _ in range(30)],
            "extra_debug": ["padding " * 100 for _ in range(30)],
        }
        comp_obj, used_c, comp_sz = compact_result_payload(bloated, protected_keys={"case_id", "status", "result", "evidence", "uncertainties"})
        comp_quotes = _iter_verbatim_quotes(comp_obj)
        checks["stress_compaction_under_20500_no_ellipsis"] = (
            used_c
            and comp_sz <= 20_500
            and all(k in comp_obj for k in ("case_id", "status", "result", "evidence", "uncertainties"))
            and all("..." not in q for q in comp_quotes)
        )

        # 6. Single-newline Markdown heading fixture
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
    parser.add_argument("--verify-out", action="store_true", help="Verify an already-written output directory against --input")
    parser.add_argument("--selftest", action="store_true", help="Run offline verification suite")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    if args.verify_out:
        return verify_output_dir(args.input or Path("/input"), args.out or args.output or Path("/app/output"))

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
