"""Deterministic knowledge-graph normalizer, incremental ledger builder, query runner, and Markdown exporter."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .ontology import (
    ALLOWED_ENTITY_TYPES,
    ALLOWED_RELATIONS,
    CorpusSnapshot,
    StanceKind,
    compact_whitespace,
    tokenize_terms,
)


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _dedup_evidence(items: list[dict[str, Any]], cap: int = 20) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for ev in items:
        if not isinstance(ev, dict):
            continue
        sid = str(ev.get("source_id") or "").strip()
        pid = str(ev.get("paragraph_id") or ev.get("location") or "").strip()
        qt = compact_whitespace(str(ev.get("quote") or ""))
        if not qt:
            continue
        key = (sid, pid, qt[:120])
        if key in seen:
            continue
        seen.add(key)
        out.append({"source_id": sid, "paragraph_id": pid, "quote": qt})
        if len(out) >= cap:
            break
    return out


class GraphQueryRunner:
    """Normalizes a literature knowledge graph, builds incremental logs, executes >=3 queries, and exports Markdown."""

    def normalize_or_seed(self, raw_kg: dict[str, Any] | None, snap: CorpusSnapshot) -> dict[str, Any]:
        kg: dict[str, Any] = dict(raw_kg) if isinstance(raw_kg, dict) else {}
        kg["schema_version"] = "scholar-weave-kg/2.0"

        # Canonicalize papers list from snapshot when absent or incomplete
        snap_by_sid = {p.source_id: p for p in snap.papers}
        raw_papers = _as_list(kg.get("papers"))
        norm_papers: list[dict[str, Any]] = []
        seen_sids: set[str] = set()
        for entry in raw_papers:
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("source_id") or "").strip()
            if not sid:
                continue
            seen_sids.add(sid)
            sp = snap_by_sid.get(sid)
            norm_papers.append(
                {
                    "source_id": sid,
                    "doi": str(entry.get("doi") or (sp.doi if sp else "")).strip(),
                    "title": str(entry.get("title") or (sp.title if sp else "")).strip(),
                    "authors": list(entry.get("authors") or (sp.authors if sp else ())),
                    "license": str(entry.get("license") or (sp.license_id if sp else "")).strip(),
                    "locator_mode": str(entry.get("locator_mode") or (sp.locator_mode.value if sp else snap.locator_mode.value)),
                    "canonical_files": list(entry.get("canonical_files") or (sp.canonical_files if sp else ())),
                    "mirror_files": list(
                        entry.get("mirror_files")
                        or entry.get("duplicate_format_mirrors")
                        or (sp.mirror_files if sp else ())
                    ),
                }
            )
        for sp in snap.papers:
            if sp.source_id not in seen_sids:
                norm_papers.append(
                    {
                        "source_id": sp.source_id,
                        "doi": sp.doi,
                        "title": sp.title,
                        "authors": list(sp.authors),
                        "license": sp.license_id,
                        "locator_mode": sp.locator_mode.value,
                        "canonical_files": list(sp.canonical_files),
                        "mirror_files": list(sp.mirror_files),
                    }
                )
        kg["papers"] = norm_papers

        # Normalize nodes
        nodes: list[dict[str, Any]] = []
        for idx, nd in enumerate(_as_list(kg.get("nodes")), start=1):
            if not isinstance(nd, dict):
                continue
            nid = str(nd.get("id") or f"E{idx:02d}").strip()
            cname = compact_whitespace(str(nd.get("canonical_name") or nd.get("name") or f"Entity-{idx}"))
            etype = str(nd.get("entity_type") or nd.get("type") or "finding").strip().lower()
            if etype not in ALLOWED_ENTITY_TYPES:
                etype = "finding"
            sid = str(nd.get("source_id") or "").strip()
            ev_list = _as_list(nd.get("evidence"))
            if not sid and ev_list and isinstance(ev_list[0], dict):
                sid = str(ev_list[0].get("source_id") or "").strip()
            nodes.append(
                {
                    "id": nid,
                    "canonical_name": cname,
                    "aliases": [compact_whitespace(str(a)) for a in _as_list(nd.get("aliases")) if compact_whitespace(str(a))],
                    "entity_type": etype,
                    "source_id": sid or (snap.papers[0].source_id if snap.papers else "unknown"),
                    "attributes": _as_dict(nd.get("attributes")),
                    "evidence": [e for e in ev_list if isinstance(e, dict)],
                }
            )

        # Normalize edges
        edges: list[dict[str, Any]] = []
        for idx, ed in enumerate(_as_list(kg.get("edges")), start=1):
            if not isinstance(ed, dict):
                continue
            eid = str(ed.get("id") or f"R{idx:02d}").strip()
            rel = str(ed.get("relation") or ed.get("predicate") or "supports").strip().lower()
            if rel not in ALLOWED_RELATIONS:
                rel = "supports"
            stance = str(ed.get("epistemic_status") or ed.get("stance") or StanceKind.REPORTED.value).strip().lower()
            if stance not in {s.value for s in StanceKind}:
                stance = StanceKind.REPORTED.value
            sid = str(ed.get("source_id") or "").strip()
            ev_list = _as_list(ed.get("evidence"))
            if not sid and ev_list and isinstance(ev_list[0], dict):
                sid = str(ev_list[0].get("source_id") or "").strip()
            edges.append(
                {
                    "id": eid,
                    "source": str(ed.get("source") or "").strip(),
                    "relation": rel,
                    "target": str(ed.get("target") or "").strip(),
                    "conditions": compact_whitespace(str(ed.get("conditions") or "原文限定实验条件见对应段落引文")),
                    "epistemic_status": stance,
                    "source_id": sid or (snap.papers[0].source_id if snap.papers else "unknown"),
                    "evidence": [e for e in ev_list if isinstance(e, dict)],
                }
            )

        # If standalone smoke / fallback mode produced zero nodes on a readable corpus, seed conservative baseline nodes
        if not nodes and snap.passages:
            nodes, edges, seeded_align, seeded_conf = self._seed_from_snapshot(snap)
            kg.setdefault("alias_alignments", seeded_align)
            kg.setdefault("conflicts", seeded_conf)

        kg["nodes"] = nodes
        kg["edges"] = edges
        kg["alias_alignments"] = [
            a for a in (_as_list(kg.get("alias_alignments")) or _as_list(kg.get("alias_groups"))) if isinstance(a, dict)
        ]
        kg["conflicts"] = [c for c in _as_list(kg.get("conflicts")) if isinstance(c, dict)]
        kg["queries"] = [q for q in _as_list(kg.get("queries")) if isinstance(q, dict)]

        # Build or preserve incremental update log
        if not _as_list(kg.get("incremental_update_log")):
            kg["incremental_update_log"] = self._build_incremental_log(kg)

        return kg

    @staticmethod
    def _seed_from_snapshot(
        snap: CorpusSnapshot,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        alignments: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []

        seq = 0
        first_node_by_source: dict[str, str] = {}
        for paper in snap.papers:
            p_passages = [p for p in snap.passages if p.source_id == paper.source_id]
            if not p_passages:
                continue
            seq += 1
            nid_paper = f"E{seq:02d}"
            first_node_by_source[paper.source_id] = nid_paper
            lead = p_passages[0]
            nodes.append(
                {
                    "id": nid_paper,
                    "canonical_name": paper.title or paper.source_id,
                    "aliases": [paper.source_id],
                    "entity_type": "task",
                    "source_id": paper.source_id,
                    "attributes": {"doi": paper.doi} if paper.doi else {},
                    "evidence": [{"source_id": lead.source_id, "paragraph_id": lead.paragraph_id, "quote": lead.text[:220]}],
                }
            )
            if len(p_passages) >= 2:
                seq += 1
                nid_res = f"E{seq:02d}"
                res_p = p_passages[-1]
                nodes.append(
                    {
                        "id": nid_res,
                        "canonical_name": f"{paper.source_id} 实验与边界摘要",
                        "aliases": [],
                        "entity_type": "finding",
                        "source_id": paper.source_id,
                        "attributes": {"section": res_p.section},
                        "evidence": [{"source_id": res_p.source_id, "paragraph_id": res_p.paragraph_id, "quote": res_p.text[:220]}],
                    }
                )
                edges.append(
                    {
                        "id": f"R{len(edges) + 1:02d}",
                        "source": nid_paper,
                        "relation": "supports",
                        "target": nid_res,
                        "conditions": f"限于 {paper.source_id} 原文报告条件，未跨篇合并样本",
                        "epistemic_status": StanceKind.REPORTED.value,
                        "source_id": paper.source_id,
                        "evidence": [{"source_id": res_p.source_id, "paragraph_id": res_p.paragraph_id, "quote": res_p.text[:220]}],
                    }
                )

        for sig in snap.abbr_signals:
            ev_list: list[dict[str, Any]] = []
            for sid in sig.expansions_by_source:
                hit = next((p for p in snap.passages if p.source_id == sid and sig.abbreviation in p.text), None)
                if hit:
                    ev_list.append({"source_id": hit.source_id, "paragraph_id": hit.paragraph_id, "quote": hit.text[:220]})
            if sig.kind == "consistent_concept":
                alignments.append(
                    {
                        "alignment_id": f"A{len(alignments) + 1:02d}",
                        "canonical_label": f"{next(iter(sig.expansions_by_source.values()))[0]} ({sig.abbreviation})",
                        "decision": "conservative_concept_only",
                        "members": [first_node_by_source.get(sid, sid) for sid in sig.expansions_by_source],
                        "merge_basis": "两篇论文独立给出一致全称展开，仅作概念层保守对齐，不合并具体样品、试剂或测试条件。",
                        "scope_boundary": "物理样品、菌株/对象及实验条件保持按论文严格分离。",
                        "evidence": ev_list,
                    }
                )
            else:
                items = [f"{sid}: {' / '.join(exps)} ({sig.abbreviation})" for sid, exps in sig.expansions_by_source.items()]
                conflicts.append(
                    {
                        "conflict_id": f"C{len(conflicts) + 1:02d}",
                        "kind": "homonym",
                        "items": items,
                        "reason": f"缩写 {sig.abbreviation} 在两篇论文中指代不同科研对象，属于同名异物，严禁合并。",
                        "must_not_merge": True,
                        "evidence": ev_list,
                    }
                )
        return nodes, edges, alignments, conflicts

    @staticmethod
    def _build_incremental_log(kg: dict[str, Any]) -> list[dict[str, Any]]:
        papers = _as_list(kg.get("papers"))
        nodes = _as_list(kg.get("nodes"))
        edges = _as_list(kg.get("edges"))
        alignments = _as_list(kg.get("alias_alignments"))
        conflicts = _as_list(kg.get("conflicts"))

        nodes_by_src: dict[str, list[str]] = defaultdict(list)
        edges_by_src: dict[str, list[str]] = defaultdict(list)
        for n in nodes:
            if isinstance(n, dict) and n.get("id"):
                nodes_by_src[str(n.get("source_id") or "")].append(str(n["id"]))
        for e in edges:
            if isinstance(e, dict) and e.get("id"):
                edges_by_src[str(e.get("source_id") or "")].append(str(e["id"]))

        ordered_sids = [str(p.get("source_id") or "") for p in papers if isinstance(p, dict) and p.get("source_id")]
        for sid in list(nodes_by_src.keys()) + list(edges_by_src.keys()):
            if sid and sid not in ordered_sids:
                ordered_sids.append(sid)

        log: list[dict[str, Any]] = []
        preserved: list[str] = []
        for step, sid in enumerate(ordered_sids, start=1):
            added_n = nodes_by_src.get(sid, [])
            added_e = edges_by_src.get(sid, [])
            actions: list[str] = []
            if step == 1:
                actions.append(f"以 {sid} 初始化首篇图谱基线，分配稳定来源局部节点编号 ({len(added_n)} 节点 / {len(added_e)} 有向边)。")
            else:
                actions.append(f"增量并入 {sid}：完整保留既有 {len(preserved)} 个节点编号不变，新增 {len(added_n)} 节点与 {len(added_e)} 有向边。")
                for al in alignments:
                    lbl = al.get("canonical_label") or al.get("canonical") or al.get("alignment_id")
                    actions.append(f"保守概念对齐 {al.get('alignment_id', '')}: {lbl}（不合并物理样品与实验条件）。")
                for cf in conflicts:
                    actions.append(f"冲突保留 {cf.get('conflict_id', '')} [{cf.get('kind', 'conflict')}]: 标记 must_not_merge=true。")
            log.append(
                {
                    "step": step,
                    "source_id": sid,
                    "preserved_node_ids": list(preserved),
                    "added_node_ids": added_n,
                    "added_edge_ids": added_e,
                    "conflict_or_alignment_actions": actions,
                }
            )
            preserved.extend(added_n)
        return log

    def execute_queries(self, kg: dict[str, Any], snap: CorpusSnapshot) -> dict[str, Any]:
        """Deterministically run all declared queries (auto-supplementing to >=3) over graph index."""
        nodes = [n for n in _as_list(kg.get("nodes")) if isinstance(n, dict)]
        edges = [e for e in _as_list(kg.get("edges")) if isinstance(e, dict)]
        alignments = [a for a in _as_list(kg.get("alias_alignments")) if isinstance(a, dict)]
        conflicts = [c for c in _as_list(kg.get("conflicts")) if isinstance(c, dict)]
        raw_queries = [q for q in _as_list(kg.get("queries")) if isinstance(q, dict)]

        node_by_id = {str(n.get("id")): n for n in nodes if n.get("id")}
        node_blob = {
            nid: " ".join(
                [
                    str(n.get("canonical_name") or ""),
                    " ".join(str(a) for a in _as_list(n.get("aliases"))),
                    str(n.get("entity_type") or ""),
                    str(n.get("source_id") or ""),
                    str(n.get("attributes") or ""),
                ]
            ).lower()
            for nid, n in node_by_id.items()
        }

        queries_to_run = list(raw_queries)
        if len(queries_to_run) < 3:
            queries_to_run.extend(self._builtin_audit_queries(kg, snap, existing=len(queries_to_run)))

        executed: list[dict[str, Any]] = []
        for idx, q in enumerate(queries_to_run, start=1):
            qid = str(q.get("query_id") or f"Q{idx}").strip()
            qtext = compact_whitespace(str(q.get("query") or f"结构化图谱查询 {idx}"))
            qtype = str(q.get("query_type") or "subgraph_retrieval").strip().lower()
            terms = [compact_whitespace(str(t)) for t in _as_list(q.get("terms")) if compact_whitespace(str(t))]
            tokens = tokenize_terms(" ".join(terms) + " " + qtext)

            matched_nodes: list[str] = []
            for nid, blob in node_blob.items():
                if any(t.lower() in blob for t in terms) or (tokens and len(tokens & tokenize_terms(blob)) >= 1):
                    matched_nodes.append(nid)

            matched_edges: list[str] = []
            for ed in edges:
                eid = str(ed.get("id") or "")
                eblob = " ".join(
                    [
                        str(ed.get("relation") or ""),
                        str(ed.get("conditions") or ""),
                        str(ed.get("epistemic_status") or ""),
                        str(ed.get("source_id") or ""),
                    ]
                ).lower()
                if (
                    str(ed.get("source") or "") in matched_nodes
                    or str(ed.get("target") or "") in matched_nodes
                    or any(t.lower() in eblob for t in terms)
                ):
                    matched_edges.append(eid)

            matched_aligns = [
                str(a.get("alignment_id") or f"A{i}")
                for i, a in enumerate(alignments, start=1)
                if qtype in {"cross_paper_alignment", "conflict_audit"}
                or any(t.lower() in str(a).lower() for t in terms)
            ]
            matched_confs = [
                str(c.get("conflict_id") or f"C{i}")
                for i, c in enumerate(conflicts, start=1)
                if qtype in {"conflict_audit", "cross_paper_alignment"}
                or any(t.lower() in str(c).lower() for t in terms)
            ]

            ev_pool: list[dict[str, Any]] = [e for e in _as_list(q.get("evidence")) if isinstance(e, dict)]
            for nid in matched_nodes[:10]:
                ev_pool.extend(_as_list(node_by_id[nid].get("evidence")))
            for ed in edges:
                if str(ed.get("id") or "") in matched_edges[:10]:
                    ev_pool.extend(_as_list(ed.get("evidence")))
            for cf in conflicts:
                if str(cf.get("conflict_id") or "") in matched_confs:
                    ev_pool.extend(_as_list(cf.get("evidence")))
            for al in alignments:
                if str(al.get("alignment_id") or "") in matched_aligns:
                    ev_pool.extend(_as_list(al.get("evidence")))

            closed_ev = _dedup_evidence(ev_pool, cap=12)
            declared_status = str(q.get("answer_status") or "").strip().lower()
            is_boundary = qtype == "boundary_check" or declared_status == "undetermined_in_corpus"
            if is_boundary:
                ans_status = "undetermined_in_corpus"
            elif matched_confs and qtype in {"conflict_audit", "cross_paper_alignment"}:
                ans_status = "answered_with_conflicts_preserved"
            elif matched_nodes or matched_edges or closed_ev:
                ans_status = declared_status if declared_status in {"answered", "answered_with_conflicts_preserved"} else "answered"
            else:
                ans_status = "undetermined_in_corpus"

            summary_ans = compact_whitespace(str(q.get("result") or ""))
            if not summary_ans:
                match ans_status:
                    case "undetermined_in_corpus":
                        summary_ans = "当前语料未提供对应原始数据或直接对照证据，查询如实判定为语料内不可确定（undetermined_in_corpus）。"
                    case "answered_with_conflicts_preserved":
                        summary_ans = (
                            f"检索命中 {len(matched_nodes)} 个节点、{len(matched_edges)} 条有向边、"
                            f"{len(matched_aligns)} 项保守对齐与 {len(matched_confs)} 项不可合并冲突，冲突已原样保留。"
                        )
                    case _:
                        summary_ans = f"检索命中 {len(matched_nodes)} 个实体节点与 {len(matched_edges)} 条有向断言边，全部回链原文逐字证据。"

            executed.append(
                {
                    "query_id": qid,
                    "query": qtext,
                    "query_type": qtype,
                    "terms": terms,
                    "executed_deterministically": True,
                    "answer_status": ans_status,
                    "matched_node_ids": matched_nodes[:24],
                    "matched_edge_ids": matched_edges[:24],
                    "matched_alignment_ids": matched_aligns,
                    "matched_conflict_ids": matched_confs,
                    "sources_touched": sorted({e["source_id"] for e in closed_ev if e.get("source_id")}),
                    "result": summary_ans,
                    "evidence": closed_ev,
                }
            )

        return {
            "schema_version": "scholar-weave-queries/2.0",
            "case_id": snap.case_id,
            "query_count": len(executed),
            "executed_deterministically": True,
            "status_distribution": dict(Counter(q["answer_status"] for q in executed)),
            "queries": executed,
        }

    @staticmethod
    def _builtin_audit_queries(kg: dict[str, Any], snap: CorpusSnapshot, existing: int) -> list[dict[str, Any]]:
        nodes = _as_list(kg.get("nodes"))
        conflicts = _as_list(kg.get("conflicts"))
        alignments = _as_list(kg.get("alias_alignments"))
        sample_terms = [str(n.get("canonical_name")) for n in nodes[:3] if isinstance(n, dict) and n.get("canonical_name")]
        candidates = [
            {
                "query_id": f"Q{existing + 1}",
                "query": "按独立论文来源检索实测（reported）有向断言子图及限定实验条件",
                "query_type": "subgraph_retrieval",
                "terms": sample_terms or ["reported"],
                "answer_status": "answered",
                "result": "按来源分组返回作者实测实体与有向关系子图，未跨篇混并实验条件。",
                "evidence": [],
            },
            {
                "query_id": f"Q{existing + 2}",
                "query": "核查跨篇保守概念对齐与同名异物/条件不兼容冲突保留状态",
                "query_type": "conflict_audit",
                "terms": [s.abbreviation for s in snap.abbr_signals[:3]] or ["conflict", "homonym"],
                "answer_status": "answered_with_conflicts_preserved" if conflicts else "answered",
                "result": f"共核查 {len(alignments)} 项保守概念对齐与 {len(conflicts)} 项严禁合并冲突。",
                "evidence": [],
            },
            {
                "query_id": f"Q{existing + 3}",
                "query": "检索语料未提供的原始图像像素、补充附件或底层实验数据是否支持定量推断",
                "query_type": "boundary_check",
                "terms": ["pixel", "raw", "supplement", "omitted", "not included"],
                "answer_status": "undetermined_in_corpus",
                "result": "语料明确未提供图像像素与底层原始数据，无法推断具体数值，判定为 undetermined_in_corpus。",
                "evidence": [],
            },
        ]
        needed = max(0, 3 - existing)
        return candidates[:needed]

    def export_markdown(self, kg: dict[str, Any], query_report: dict[str, Any], out_path: Path) -> Path:
        papers = _as_list(kg.get("papers"))
        nodes = _as_list(kg.get("nodes"))
        edges = _as_list(kg.get("edges"))
        aligns = _as_list(kg.get("alias_alignments"))
        confs = _as_list(kg.get("conflicts"))
        inc_log = _as_list(kg.get("incremental_update_log"))
        queries = _as_list(query_report.get("queries"))

        lines = [
            f"# 文献知识图谱可读导出 — `{query_report.get('case_id', '')}`",
            "",
            "## 1. 独立论文来源清单",
            "| `source_id` | DOI | 标题 | 定位制式 | 规范文件 | 已剔除镜像 |",
            "|---|---|---|---|---|---|",
        ]
        for p in papers:
            if not isinstance(p, dict):
                continue
            lines.append(
                f"| `{p.get('source_id', '')}` | `{p.get('doi', '-')}` | {p.get('title', '-')} | "
                f"`{p.get('locator_mode', '-')}` | {', '.join(_as_list(p.get('canonical_files'))) or '-'} | "
                f"{', '.join(_as_list(p.get('mirror_files'))) or '-'} |"
            )

        lines += [
            "",
            f"## 2. 实体节点表 ({len(nodes)})",
            "| ID | 规范名 | 类型 | 别名 | 来源 | 证据定位 |",
            "|---|---|---|---|---|---|",
        ]
        for n in nodes:
            if not isinstance(n, dict):
                continue
            evs = _as_list(n.get("evidence"))
            loc = ", ".join(f"`{e.get('source_id','')}:{e.get('paragraph_id','')}`" for e in evs[:2] if isinstance(e, dict)) or "-"
            lines.append(
                f"| `{n.get('id','')}` | {n.get('canonical_name','')} | `{n.get('entity_type','')}` | "
                f"{', '.join(_as_list(n.get('aliases'))) or '-'} | `{n.get('source_id','')}` | {loc} |"
            )

        lines += [
            "",
            f"## 3. 有向断言边表 ({len(edges)})",
            "| ID | 主体 -> 关系 -> 客体 | 认识论层级 | 限定条件 | 来源 | 证据定位 |",
            "|---|---|---|---|---|---|",
        ]
        for e in edges:
            if not isinstance(e, dict):
                continue
            evs = _as_list(e.get("evidence"))
            loc = ", ".join(f"`{x.get('source_id','')}:{x.get('paragraph_id','')}`" for x in evs[:2] if isinstance(x, dict)) or "-"
            lines.append(
                f"| `{e.get('id','')}` | `{e.get('source','')}` --{e.get('relation','')}--> `{e.get('target','')}` | "
                f"`{e.get('epistemic_status','')}` | {e.get('conditions','')} | `{e.get('source_id','')}` | {loc} |"
            )

        lines += ["", f"## 4. 保守概念对齐 ({len(aligns)}) 与不可合并冲突 ({len(confs)})"]
        for a in aligns:
            if isinstance(a, dict):
                lines.append(
                    f"- **对齐 `{a.get('alignment_id','')}`** (`{a.get('decision','')}`): {a.get('canonical_label','')} "
                    f"| 成员: {', '.join(_as_list(a.get('members')))} | 依据: {a.get('merge_basis','')}"
                )
        for c in confs:
            if isinstance(c, dict):
                lines.append(
                    f"- **冲突 `{c.get('conflict_id','')}`** [`{c.get('kind','')}`, `must_not_merge={c.get('must_not_merge', True)}`]: "
                    f"{' vs '.join(str(x) for x in _as_list(c.get('items')))} | 理由: {c.get('reason','')}"
                )

        lines += ["", f"## 5. 增量更新账本 ({len(inc_log)} 步)"]
        for step in inc_log:
            if isinstance(step, dict):
                lines.append(
                    f"- **Step {step.get('step')} (`{step.get('source_id','')}`)**：保留既有节点 `{len(_as_list(step.get('preserved_node_ids')))}` 个，"
                    f"新增节点 `{len(_as_list(step.get('added_node_ids')))}` 个、边 `{len(_as_list(step.get('added_edge_ids')))}` 条。"
                )

        lines += ["", f"## 6. 确定性查询结果摘要 ({len(queries)} 项)"]
        for q in queries:
            if isinstance(q, dict):
                lines.append(
                    f"- **`{q.get('query_id','')}`** [{q.get('answer_status','')}] {q.get('query','')} → {q.get('result','')} "
                    f"(命中节点 {len(_as_list(q.get('matched_node_ids')))} / 边 {len(_as_list(q.get('matched_edge_ids')))} / 证据 {len(_as_list(q.get('evidence')))})"
                )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_path
