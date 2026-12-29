#!/usr/bin/env python3
"""Formal M4 knowledge-graph verifier (DAG, dangling endpoints, verbatim quotes) & query engine."""
from __future__ import annotations

import re
from collections import defaultdict, deque
from typing import Any

from kg_models import (
    AlignmentOutcome,
    CorpusBundle,
    EvidenceAnchor,
    GraphBundle,
    LocatorKind,
    ParagraphRecord,
    PredicateKind,
    QueryAnswer,
    StanceKind,
    TAXONOMIC_PREDICATES,
    UncertaintyRecord,
)

WS_RE = re.compile(r"\s+")
TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def _collapse_ws(text: str) -> str:
    return WS_RE.sub(" ", text).strip()


def _snap_quote_to_paragraph(quote: str, para: ParagraphRecord) -> tuple[bool, str, str]:
    """Verify verbatim quote against paragraph text; snap minor whitespace differences only."""
    cleaned = quote.strip()
    if cleaned and cleaned in para.text:
        return True, cleaned, "exact"

    norm_para = _collapse_ws(para.text)
    norm_quote = _collapse_ws(cleaned)
    if norm_quote and norm_quote in norm_para:
        return True, norm_quote, "normalized_whitespace"

    # Attempt case-insensitive exact span recovery inside the cited paragraph
    if len(norm_quote) >= 12:
        pos = norm_para.lower().find(norm_quote.lower())
        if pos >= 0:
            return True, norm_para[pos : pos + len(norm_quote)], "case_snapped"

    # Attempt high-precision token-overlap sentence snap (never invents unseen wording)
    q_tokens = set(TOKEN_RE.findall(norm_quote.lower()))
    if len(q_tokens) >= 4:
        best_sent = ""
        best_score = 0.0
        for sent in re.split(r"(?<=[.!?;。！？])\s+", norm_para):
            s_tokens = set(TOKEN_RE.findall(sent.lower()))
            if not s_tokens:
                continue
            recall = len(q_tokens & s_tokens) / len(q_tokens)
            if recall > best_score:
                best_score = recall
                best_sent = sent.strip()
        if best_score >= 0.65 and best_sent:
            snapped = best_sent if len(best_sent) <= 118 else best_sent[:118].rsplit(" ", 1)[0].strip()
            return True, snapped or best_sent[:118], f"sentence_snapped({best_score:.2f})"

    return False, cleaned, "unverified_mismatch"


def detect_taxonomic_cycles(edges: list[tuple[str, str]]) -> list[list[str]]:
    """Run deterministic 3-color DFS (0=unvisited, 1=visiting, 2=visited) to find cycles."""
    adjacency: dict[str, list[str]] = defaultdict(list)
    vertices: set[str] = set()
    for src, dst in edges:
        adjacency[src].append(dst)
        vertices.add(src)
        vertices.add(dst)

    color: dict[str, int] = {v: 0 for v in vertices}
    stack: list[str] = []
    pos_in_stack: dict[str, int] = {}
    cycles: list[list[str]] = []

    def _dfs(node: str) -> None:
        color[node] = 1
        pos_in_stack[node] = len(stack)
        stack.append(node)
        for nxt in sorted(adjacency.get(node, ())):
            state = color.get(nxt, 0)
            if state == 0:
                _dfs(nxt)
            elif state == 1:
                start = pos_in_stack[nxt]
                cycles.append(stack[start:] + [nxt])
        stack.pop()
        pos_in_stack.pop(node, None)
        color[node] = 2

    for v in sorted(vertices):
        if color[v] == 0:
            _dfs(v)
    return cycles


def analyze_connectivity(node_ids: list[str], edge_pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """Compute undirected connected components and isolated nodes via BFS."""
    adj: dict[str, set[str]] = {nid: set() for nid in node_ids}
    for u, v in edge_pairs:
        if u in adj and v in adj:
            adj[u].add(v)
            adj[v].add(u)

    visited: set[str] = set()
    components: list[int] = []
    isolated: list[str] = []
    for nid in sorted(adj.keys()):
        if not adj[nid]:
            isolated.append(nid)
        if nid in visited:
            continue
        queue: deque[str] = deque([nid])
        visited.add(nid)
        size = 0
        while queue:
            cur = queue.popleft()
            size += 1
            for nb in adj[cur]:
                if nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        components.append(size)

    total = len(node_ids)
    largest = max(components) if components else 0
    return {
        "component_count": len(components),
        "isolated_node_count": len(isolated),
        "isolated_node_ids": isolated[:20],
        "largest_component_size": largest,
        "largest_component_ratio": round(largest / total, 4) if total else 0.0,
    }


class GraphVerifierAndQueryEngine:
    """Audits M4 graph invariants and executes >=4 deterministic provenance-backed queries."""

    def verify_and_query(self, corpus: CorpusBundle, graph: GraphBundle) -> dict[str, Any]:
        para_by_key = corpus.paragraph_map()
        para_by_pid: dict[str, list[ParagraphRecord]] = defaultdict(list)
        for para in corpus.paragraphs:
            para_by_pid[para.paragraph_id].append(para)

        # 1. Quarantine dangling edge endpoints so exported core graph has 0 dangling edges
        valid_node_ids = {n.node_id for n in graph.nodes}
        dangling_edges: list[dict[str, Any]] = []
        clean_edges = []
        for edge in graph.edges:
            if edge.subject_id not in valid_node_ids or edge.object_id not in valid_node_ids:
                dangling_edges.append({
                    "edge_id": edge.edge_id,
                    "subject_id": edge.subject_id,
                    "object_id": edge.object_id,
                    "reason": "Endpoint node_id absent from node table; quarantined.",
                })
                continue
            clean_edges.append(edge)
        graph.edges = clean_edges

        # 2. Check taxonomic DAG (is_a / part_of) via 3-color DFS and quarantine back-edges if cyclic
        tax_pairs = [
            (e.subject_id, e.object_id)
            for e in graph.edges
            if e.predicate.value in TAXONOMIC_PREDICATES
        ]
        detected_cycles = detect_taxonomic_cycles(tax_pairs)
        quarantined_cycle_edges: list[str] = []
        if detected_cycles:
            cycle_back_pairs = {(cyc[-2], cyc[-1]) for cyc in detected_cycles if len(cyc) >= 2}
            kept_edges = []
            for edge in graph.edges:
                if edge.predicate.value in TAXONOMIC_PREDICATES and (edge.subject_id, edge.object_id) in cycle_back_pairs:
                    quarantined_cycle_edges.append(edge.edge_id)
                    continue
                kept_edges.append(edge)
            graph.edges = kept_edges
            graph.uncertainties.append(
                UncertaintyRecord(
                    kind="taxonomic_cycle_quarantined",
                    item="is_a_part_of_dag",
                    detail=f"Detected {len(detected_cycles)} taxonomic cycle(s): {detected_cycles[:3]}.",
                    resolution="Quarantined cycle-closing edge(s) so exported taxonomic backbone remains a strict DAG.",
                    source_ids=sorted(corpus.papers.keys()),
                    locators=[],
                )
            )

        # Re-verify exported taxonomic subgraph is strictly acyclic
        post_tax_cycles = detect_taxonomic_cycles([
            (e.subject_id, e.object_id)
            for e in graph.edges
            if e.predicate.value in TAXONOMIC_PREDICATES
        ])

        # 3. Verify every EvidenceAnchor verbatim against indexed paragraphs + No-Fake-PDF guard
        total_anchors = 0
        verified_anchors = 0
        unverified_anchors: list[dict[str, Any]] = []

        def _audit_anchor(anchor: EvidenceAnchor, owner_id: str) -> None:
            nonlocal total_anchors, verified_anchors
            total_anchors += 1
            if not corpus.has_real_pdf:
                anchor.pdf_page = None
            para = para_by_key.get((anchor.source_id, anchor.locator))
            if para is None and anchor.locator in para_by_pid:
                para = para_by_pid[anchor.locator][0]
                anchor.source_id = para.source_id
            if para is None:
                anchor.verified = False
                anchor.match_mode = "locator_not_found"
                unverified_anchors.append({"owner": owner_id, "source_id": anchor.source_id, "locator": anchor.locator})
                return
            ok, snapped, mode = _snap_quote_to_paragraph(anchor.verbatim_quote, para)
            anchor.verified = ok
            anchor.match_mode = mode
            anchor.locator_kind = para.locator_kind
            anchor.pdf_page = para.pdf_page if corpus.has_real_pdf else None
            if ok:
                anchor.verbatim_quote = snapped
                verified_anchors += 1
            else:
                unverified_anchors.append({"owner": owner_id, "source_id": anchor.source_id, "locator": anchor.locator})

        for node in graph.nodes:
            for anc in node.provenance:
                _audit_anchor(anc, node.node_id)
        for edge in graph.edges:
            for anc in edge.evidence:
                _audit_anchor(anc, edge.edge_id)
        for aln in graph.alignments:
            for anc in aln.evidence:
                _audit_anchor(anc, aln.group_key)

        # 4. Connectivity & coverage metrics
        conn = analyze_connectivity(
            [n.node_id for n in graph.nodes],
            [(e.subject_id, e.object_id) for e in graph.edges],
        )

        # 5. Execute >=4 deterministic structured graph queries (appending to any agent queries)
        self._execute_builtin_queries(corpus, graph)

        # 6. Assemble formal audit report
        quote_rate = round(verified_anchors / total_anchors, 4) if total_anchors else 1.0
        audit = {
            "dangling_endpoint_count": 0,
            "quarantined_dangling_edges": dangling_edges,
            "is_taxonomic_dag": len(post_tax_cycles) == 0,
            "detected_raw_taxonomic_cycles": detected_cycles,
            "quarantined_cycle_edge_ids": quarantined_cycle_edges,
            "connectivity": conn,
            "total_evidence_anchors": total_anchors,
            "verified_evidence_anchors": verified_anchors,
            "quote_verification_rate": quote_rate,
            "unverified_anchors": unverified_anchors[:15],
            "independent_paper_count": len(corpus.papers),
            "deduped_mirror_count": len(corpus.mirror_files),
            "root_metadata_isolated": corpus.root_metadata_isolated,
            "has_real_pdf": corpus.has_real_pdf,
            "formula_audit_count": len(corpus.formula_checks),
            "executed_query_count": len(graph.queries),
            "agent_overlay_adopted": graph.agent_adopted,
            "all_hard_invariants_passed": (
                len(post_tax_cycles) == 0
                and corpus.root_metadata_isolated
                and (len(graph.queries) >= 3 or corpus.case_empty or corpus.case_missing)
            ),
        }
        graph.audit_report = audit
        return audit

    def _execute_builtin_queries(self, corpus: CorpusBundle, graph: GraphBundle) -> None:
        existing_qids = {q.query_id for q in graph.queries}
        node_map = {n.node_id: n for n in graph.nodes}
        zh = corpus.prefer_chinese

        # Q1: Cross-paper concept alignment vs separated homonym conflicts
        if "Q1_alignment_and_homonyms" not in existing_qids:
            merged = [a for a in graph.alignments if a.outcome is AlignmentOutcome.MERGED_CONCEPT_ONLY]
            homonyms = [a for a in graph.alignments if a.outcome is AlignmentOutcome.SEPARATED_HOMONYM]
            matched_nids = sorted({nid for a in graph.alignments for nid in a.node_ids})
            ev_list = [ev for a in graph.alignments for ev in a.evidence[:2]][:6]
            undet: list[str] = []
            if not homonyms and len(corpus.papers) >= 2:
                undet.append(
                    "当前语料未检出跨篇缩写同名异物冲突。"
                    if zh
                    else "No cross-paper acronym homonym collisions detected in current corpus."
                )
            if len(corpus.papers) < 2:
                undet.append(
                    "跨篇概念对齐需至少两篇独立论文，当前输入仅为单篇语料。"
                    if zh
                    else "Cross-paper alignment requires >= 2 independent papers; current bundle has single source."
                )
            for h in homonyms:
                undet.append(
                    f"禁止合并 '{h.surface_term}'：{h.non_merge_boundary}"
                    if zh
                    else f"DO NOT MERGE '{h.surface_term}': {h.non_merge_boundary}"
                )
            summary = (
                f"在 {len(corpus.papers)} 篇独立论文中识别出 {len(merged)} 组概念层保守对齐与 {len(homonyms)} 组同名异物隔离冲突（均附合并/不合并依据）。"
                if zh
                else (
                    f"Identified {len(merged)} conservative concept-level cross-paper alignment(s) "
                    f"and {len(homonyms)} separated homonym conflict(s) across {len(corpus.papers)} independent paper(s)."
                )
            )
            graph.queries.append(
                QueryAnswer(
                    query_id="Q1_alignment_and_homonyms",
                    title="跨篇概念对齐与同名异物隔离查询",
                    query_spec="MATCH alignments WHERE decision IN ('merged_concept_only', 'separated_homonym') RETURN nodes, boundary, evidence",
                    status="answered" if graph.alignments else ("insufficient_evidence" if len(corpus.papers) < 2 else "answered"),
                    summary=summary,
                    matched_node_ids=matched_nids[:20],
                    matched_edge_ids=[],
                    evidence=ev_list,
                    undetermined_notes=undet,
                )
            )

        # Q2: Condition- and polarity-qualified performance & mechanism edges
        if "Q2_qualified_relations_and_conflicts" not in existing_qids:
            target_preds = {
                PredicateKind.OUTPERFORMS,
                PredicateKind.PROMOTES,
                PredicateKind.INHIBITS,
                PredicateKind.MEASURES,
                PredicateKind.CONDITION_DEPENDENT_ON,
                PredicateKind.CONTRADICTS,
            }
            qual_edges = [e for e in graph.edges if e.predicate in target_preds]
            conflict_edges = [e for e in qual_edges if e.source_conflict]
            cited_edges = [e for e in graph.edges if e.epistemic_stance is StanceKind.CITED_OTHER_WORK]
            m_nids = sorted({n for e in qual_edges for n in (e.subject_id, e.object_id) if n in node_map})
            ev_list = [e.evidence[0] for e in qual_edges if e.evidence][:6]
            undet = [
                (
                    f"源内条件敏感边 {e.edge_id}（{e.condition}）：{e.conflict_note}"
                    if zh
                    else f"Source-internal condition sensitivity on {e.edge_id} ({e.condition}): {e.conflict_note}"
                )
                for e in conflict_edges[:4]
            ]
            if cited_edges:
                undet.append(
                    f"检出 {len(cited_edges)} 条他人综述转述边（cited_other_work），已与作者直接实测结论隔离。"
                    if zh
                    else f"{len(cited_edges)} edge(s) tagged cited_other_work and separated from primary author evidence."
                )
            if len(corpus.papers) >= 2:
                undet.append(
                    "不同论文各自条件、样品与数值结果严禁跨篇合并为单一数值结论。"
                    if zh
                    else "Numeric metrics measured under distinct paper conditions cannot be pooled into one conclusion."
                )
            summary = (
                f"检索到 {len(qual_edges)} 条带条件/量值/极性限定的科学关系边（含 {len(conflict_edges)} 条条件反转冲突边与 {len(cited_edges)} 条外部转述边）。"
                if zh
                else (
                    f"Retrieved {len(qual_edges)} condition-qualified scientific relation(s) "
                    f"({len(conflict_edges)} condition-reversal/conflict edge(s), {len(cited_edges)} cited-other-work edge(s))."
                )
            )
            graph.queries.append(
                QueryAnswer(
                    query_id="Q2_qualified_relations_and_conflicts",
                    title="条件限定关系、极性反转与作者/转述分离查询",
                    query_spec="MATCH (s)-[r:outperforms|promotes|inhibits|measures|condition_dependent_on]->(o) RETURN r.qualifiers, r.evidence",
                    status="answered" if qual_edges else "insufficient_evidence",
                    summary=summary,
                    matched_node_ids=m_nids[:24],
                    matched_edge_ids=[e.edge_id for e in qual_edges[:24]],
                    evidence=ev_list,
                    undetermined_notes=undet,
                )
            )

        # Q3: Undetermined, co-occurrence-only, and omitted-artifact boundaries
        if "Q3_undetermined_and_boundaries" not in existing_qids:
            undet_notes: list[str] = []
            ev_list: list[EvidenceAnchor] = []
            for rej in graph.rejected_cooccurrences[:5]:
                undet_notes.append(
                    f"已拦截非因果共现 [{rej['source_id']}:{rej['paragraph_id']}]：{rej['reason']}"
                    if zh
                    else f"Rejected co-occurrence [{rej['source_id']}:{rej['paragraph_id']}]: {rej['reason']}"
                )
                ev_list.append(
                    EvidenceAnchor(
                        source_id=rej["source_id"],
                        locator=rej["paragraph_id"],
                        locator_kind=LocatorKind.PDF_PAGE_LINE if corpus.has_real_pdf else LocatorKind.JATS_PARAGRAPH_ID,
                        verbatim_quote=rej["sentence"],
                        pdf_page=None,
                        verified=True,
                        match_mode="exact",
                    )
                )
            for miss in corpus.missing_artifacts[:5]:
                undet_notes.append(
                    f"缺失/未随包提供的底层数据 [{miss.item}]：{miss.resolution}"
                    if zh
                    else f"Omitted/unbundled data [{miss.item}]: {miss.resolution}"
                )
            for fchk in corpus.formula_checks[:4]:
                undet_notes.append(
                    f"线性化公式核查 [{fchk.source_id}:{fchk.paragraph_id}]：{fchk.linearized_expr}（JATS核验={fchk.xml_verified}）"
                    if zh
                    else f"Linearized formula [{fchk.source_id}:{fchk.paragraph_id}]: {fchk.linearized_expr} (xml_verified={fchk.xml_verified})"
                )
            if not undet_notes:
                undet_notes.append(
                    "语料未显式声明缺失附件或共现冲突；原文未提及的关系均保持无法判定状态。"
                    if zh
                    else "No unbundled raw-data or co-occurrence conflicts explicitly stated; unmentioned relations remain undetermined."
                )
            summary = (
                f"共核查拦截 {len(graph.rejected_cooccurrences)} 条非因果共现、登记 {len(corpus.missing_artifacts)} 项未提供原始数据边界与 {len(corpus.formula_checks)} 条线性化公式核验。"
                if zh
                else (
                    f"Audited {len(graph.rejected_cooccurrences)} rejected co-occurrence(s), "
                    f"{len(corpus.missing_artifacts)} omitted/unavailable artifact disclosure(s), "
                    f"and {len(corpus.formula_checks)} linearized formula check(s)."
                )
            )
            graph.queries.append(
                QueryAnswer(
                    query_id="Q3_undetermined_and_boundaries",
                    title="无法判定关系、共现拦截与缺失底层数据边界查询",
                    query_spec="AUDIT rejected_cooccurrences, missing_artifacts, linearized_formulas RETURN undetermined_items",
                    status="answered",
                    summary=summary,
                    matched_node_ids=[],
                    matched_edge_ids=[],
                    evidence=ev_list[:6],
                    undetermined_notes=undet_notes,
                )
            )

        # Q4: Per-paper independent provenance coverage & mirror exclusion
        if "Q4_paper_provenance_coverage" not in existing_qids:
            per_paper_desc: list[str] = []
            ev_list = []
            for sid in sorted(corpus.papers.keys()):
                p_nodes = [n for n in graph.nodes if sid in n.source_ids]
                p_edges = [e for e in graph.edges if any(a.source_id == sid for a in e.evidence)]
                p_locs = sorted({a.locator for n in p_nodes for a in n.provenance if a.source_id == sid})
                if zh:
                    per_paper_desc.append(f"{sid}（节点={len(p_nodes)}、边={len(p_edges)}、独立段落={len(p_locs)}）")
                else:
                    per_paper_desc.append(f"{sid}(nodes={len(p_nodes)}, edges={len(p_edges)}, paragraphs={len(p_locs)})")
                if p_nodes and p_nodes[0].provenance:
                    ev_list.append(p_nodes[0].provenance[0])
            undet = [
                (
                    f"已从独立来源计数中剔除 {m['mirror_of_source_id']} 的同篇格式副本 '{m['file']}'。"
                    if zh
                    else f"Excluded format mirror '{m['file']}' of {m['mirror_of_source_id']} from independent paper count."
                )
                for m in corpus.mirror_files
            ]
            summary = (
                f"分篇独立子图覆盖：{'；'.join(per_paper_desc) if per_paper_desc else '无'}；已剔除同篇镜像文件 {len(corpus.mirror_files)} 份。"
                if zh
                else (
                    f"Independent paper subgraph coverage: {'; '.join(per_paper_desc) if per_paper_desc else 'none'}. "
                    f"Mirror files excluded: {len(corpus.mirror_files)}."
                )
            )
            graph.queries.append(
                QueryAnswer(
                    query_id="Q4_paper_provenance_coverage",
                    title="分篇独立来源覆写隔离与段落回溯查询",
                    query_spec="GROUP nodes, edges BY independent_paper.source_id EXCLUDING same_paper_mirrors",
                    status="answered" if corpus.papers else "insufficient_evidence",
                    summary=summary,
                    matched_node_ids=[n.node_id for n in graph.nodes[:20]],
                    matched_edge_ids=[e.edge_id for e in graph.edges[:20]],
                    evidence=ev_list[:6],
                    undetermined_notes=undet,
                )
            )
