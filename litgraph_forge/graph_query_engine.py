"""Deterministic knowledge-graph query engine with subgraph traversal and evidence closure."""
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .corpus_scanner import write_json_atomic

_TOKEN_EXTRACT_RE = re.compile(r"[A-Za-z0-9_\-\u4e00-\u9fff]{2,}")
_QUERY_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "which", "what", "where",
        "show", "find", "list", "query", "return", "match", "all", "between", "across",
        "哪些", "什么", "如何", "是否", "以及", "之间", "关于", "全部", "列出", "查询", "结果", "论文",
    }
)


class GraphQueryEngine:
    """Indexes knowledge-graph.json and executes >= 3 deterministic queries with evidence closure."""

    def __init__(self, graph: dict[str, Any]) -> None:
        self.graph = graph if isinstance(graph, dict) else {}
        self.nodes = [n for n in (self.graph.get("nodes") or []) if isinstance(n, dict)]
        self.edges = [e for e in (self.graph.get("edges") or []) if isinstance(e, dict)]
        self.alignments = [
            a
            for a in (
                self.graph.get("alias_alignments")
                or self.graph.get("alias_groups")
                or self.graph.get("entity_alignments")
                or []
            )
            if isinstance(a, dict)
        ]
        self.conflicts = [
            c
            for c in (self.graph.get("conflicts") or self.graph.get("non_merged_conflicts") or [])
            if isinstance(c, dict)
        ]

        self.node_map: dict[str, dict[str, Any]] = {}
        self.adj_out: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.adj_in: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.source_partition: dict[str, list[str]] = defaultdict(list)
        self._node_haystack: dict[str, str] = {}
        self._edge_haystack: dict[str, str] = {}
        self._index_graph()

    def _index_graph(self) -> None:
        for idx, node in enumerate(self.nodes):
            nid = str(node.get("id") or node.get("entity_id") or node.get("node_id") or f"E{idx + 1:02d}")
            self.node_map[nid] = node
            sid = self._owner_source(node)
            self.source_partition[sid].append(nid)
            self._node_haystack[nid] = json.dumps(node, ensure_ascii=False).lower()

        for idx, edge in enumerate(self.edges):
            eid = str(edge.get("id") or edge.get("edge_id") or f"R{idx + 1:02d}")
            head = str(edge.get("source") or edge.get("from") or edge.get("head") or "")
            tail = str(edge.get("target") or edge.get("to") or edge.get("tail") or "")
            if head:
                self.adj_out[head].append(edge)
            if tail:
                self.adj_in[tail].append(edge)
            self._edge_haystack[eid] = json.dumps(edge, ensure_ascii=False).lower()

    @staticmethod
    def _owner_source(record: dict[str, Any]) -> str:
        sid = str(record.get("source_id") or "").strip()
        if sid:
            return sid
        evs = record.get("evidence")
        if isinstance(evs, list) and evs and isinstance(evs[0], dict):
            return str(evs[0].get("source_id") or "unspecified").strip() or "unspecified"
        return "unspecified"

    @staticmethod
    def _gather_evidence(records: list[dict[str, Any]]) -> list[dict[str, str]]:
        seen: set[tuple[str, str, str]] = set()
        anchors: list[dict[str, str]] = []
        for rec in records:
            evs = rec.get("evidence")
            if isinstance(evs, dict):
                evs = [evs]
            if not isinstance(evs, list):
                continue
            for ev in evs:
                if not isinstance(ev, dict):
                    continue
                sid = str(ev.get("source_id") or rec.get("source_id") or "").strip()
                pid = str(ev.get("paragraph_id") or ev.get("location") or "").strip()
                quote = str(ev.get("quote") or "").strip()
                key = (sid, pid, quote[:88])
                if (sid or pid or quote) and key not in seen:
                    seen.add(key)
                    anchors.append({"source_id": sid, "paragraph_id": pid, "quote": quote})
        return anchors

    @staticmethod
    def _tokenize_query(spec: dict[str, Any]) -> list[str]:
        terms: list[str] = []
        raw_list = spec.get("terms") or spec.get("keywords") or []
        if isinstance(raw_list, list):
            for t in raw_list:
                tok = str(t or "").strip().lower()
                if len(tok) >= 2 and tok not in _QUERY_STOPWORDS and tok not in terms:
                    terms.append(tok)
        prompt = str(spec.get("query") or spec.get("question") or spec.get("statement") or "")
        for tok in _TOKEN_EXTRACT_RE.findall(prompt):
            low = tok.lower()
            if low not in _QUERY_STOPWORDS and low not in terms:
                terms.append(low)
        return terms[:20]

    def run_single(self, spec: dict[str, Any], seq: int) -> dict[str, Any]:
        qid = str(spec.get("query_id") or spec.get("id") or f"Q{seq + 1}")
        qtext = str(spec.get("query") or spec.get("question") or spec.get("statement") or "").strip()
        qkind = str(spec.get("query_type") or "structured_subgraph").strip()
        rel_f = str(spec.get("relation_filter") or "").strip().lower()
        src_f = str(spec.get("source_filter") or "").strip().lower()
        epi_f = str(spec.get("epistemic_filter") or "").strip().lower()
        terms = self._tokenize_query(spec)

        hit_nids: list[str] = []
        hit_nodes: list[dict[str, Any]] = []
        for nid, node in self.node_map.items():
            if src_f and self._owner_source(node).lower() != src_f:
                continue
            blob = self._node_haystack[nid]
            if not terms or any(t in blob for t in terms):
                hit_nids.append(nid)
                hit_nodes.append(node)

        nid_set = set(hit_nids)
        hit_eids: list[str] = []
        hit_edges: list[dict[str, Any]] = []
        for idx, edge in enumerate(self.edges):
            eid = str(edge.get("id") or edge.get("edge_id") or f"R{idx + 1:02d}")
            rel = str(edge.get("relation") or edge.get("type") or edge.get("predicate") or "").lower()
            epi = str(edge.get("epistemic_status") or edge.get("kind") or "reported").lower()
            head = str(edge.get("source") or edge.get("from") or edge.get("head") or "")
            tail = str(edge.get("target") or edge.get("to") or edge.get("tail") or "")
            if rel_f and rel_f not in rel:
                continue
            if epi_f and epi != epi_f:
                continue
            if src_f and self._owner_source(edge).lower() != src_f:
                continue
            if (head in nid_set or tail in nid_set) or (terms and any(t in self._edge_haystack[eid] for t in terms)):
                hit_eids.append(eid)
                hit_edges.append(edge)

        hit_conflicts = [
            c
            for c in self.conflicts
            if any(t in json.dumps(c, ensure_ascii=False).lower() for t in terms)
            or any(nid.lower() in json.dumps(c, ensure_ascii=False).lower() for nid in hit_nids[:15])
        ]
        hit_alignments = [
            a for a in self.alignments if any(t in json.dumps(a, ensure_ascii=False).lower() for t in terms)
        ]

        anchors = self._gather_evidence(hit_nodes[:20] + hit_edges[:20] + hit_conflicts[:6] + [spec])
        declared_st = str(spec.get("answer_status") or "").strip().lower()
        if declared_st in {"undetermined", "undetermined_in_corpus", "insufficient_evidence", "not_reported"}:
            verdict = "undetermined_in_corpus"
        elif not hit_nids and not hit_eids and not hit_conflicts and not anchors:
            verdict = "undetermined_in_corpus"
        elif hit_conflicts and any(str(c.get("kind") or "").lower() in {"homonym", "condition_mismatch", "source_conflict"} for c in hit_conflicts):
            verdict = "answered_with_conflicts_preserved"
        else:
            verdict = "answered"

        return {
            "query_id": qid,
            "query_type": qkind,
            "query": qtext,
            "terms": terms[:12],
            "executed_deterministically": True,
            "answer_status": verdict,
            "subgraph": {
                "node_ids": hit_nids[:25],
                "node_names": [
                    str(self.node_map[nid].get("canonical_name") or self.node_map[nid].get("name") or nid)
                    for nid in hit_nids[:25]
                ],
                "edge_ids": hit_eids[:25],
                "triples": [
                    {
                        "id": str(e.get("id") or ""),
                        "source": e.get("source") or e.get("from"),
                        "relation": e.get("relation") or e.get("type"),
                        "target": e.get("target") or e.get("to"),
                        "conditions": e.get("conditions") or "",
                        "epistemic_status": e.get("epistemic_status") or "reported",
                        "source_id": self._owner_source(e),
                    }
                    for e in hit_edges[:20]
                ],
            },
            "matched_alignments": len(hit_alignments),
            "matched_conflicts": len(hit_conflicts),
            "answer_summary": spec.get("result") or spec.get("answer") or "",
            "undetermined_reason": spec.get("undetermined_note")
            or (
                "语料中无直接原文证据回答该查询，不将空匹配或未提供数据推断为事实。"
                if verdict == "undetermined_in_corpus"
                else ""
            ),
            "evidence_closure": anchors[:24],
        }

    def execute_batch(self, extra_queries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        queue = [q for q in (self.graph.get("queries") or []) if isinstance(q, dict)]
        if extra_queries:
            known_ids = {str(q.get("query_id") or q.get("id") or "") for q in queue}
            for q in extra_queries:
                if isinstance(q, dict) and str(q.get("query_id") or q.get("id") or "") not in known_ids:
                    queue.append(q)

        outputs = [self.run_single(q, idx) for idx, q in enumerate(queue)]

        # Always guarantee >= 3 structured, deterministically executed queries
        builtins = (
            self._sys_query_provenance,
            self._sys_query_epistemic_relations,
            self._sys_query_alignment_conflicts,
        )
        for builder in builtins:
            if len(outputs) >= 3:
                break
            outputs.append(builder())

        return {
            "schema": "litgraph-query-results/2.0",
            "query_count": len(outputs),
            "indexed_nodes": len(self.nodes),
            "indexed_edges": len(self.edges),
            "queries": outputs,
        }

    def _sys_query_provenance(self) -> dict[str, Any]:
        return {
            "query_id": "Q_SYS_PROVENANCE",
            "query_type": "provenance_partition",
            "query": "按独立论文 source_id 分区检索实体与原文锚点，核验多篇来源严格隔离。",
            "executed_deterministically": True,
            "answer_status": "answered" if self.nodes else "undetermined_in_corpus",
            "nodes_by_source": {sid: nids[:25] for sid, nids in sorted(self.source_partition.items())},
            "evidence_closure": self._gather_evidence(self.nodes[:20])[:20],
        }

    def _sys_query_epistemic_relations(self) -> dict[str, Any]:
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for idx, edge in enumerate(self.edges[:30]):
            tier = str(edge.get("epistemic_status") or edge.get("kind") or "reported")
            grouped[tier].append(
                {
                    "edge_id": str(edge.get("id") or f"R{idx + 1:02d}"),
                    "source": edge.get("source") or edge.get("from"),
                    "relation": edge.get("relation") or edge.get("type"),
                    "target": edge.get("target") or edge.get("to"),
                    "conditions": edge.get("conditions") or "",
                    "source_id": self._owner_source(edge),
                }
            )
        return {
            "query_id": "Q_SYS_RELATIONS",
            "query_type": "epistemic_relation_stratification",
            "query": "按 reported / inferred / cited_other_work 分层检索所有有向科研关系及其适用条件。",
            "executed_deterministically": True,
            "answer_status": "answered" if self.edges else "undetermined_in_corpus",
            "edges_by_epistemic_tier": dict(grouped),
            "evidence_closure": self._gather_evidence(self.edges[:20])[:20],
        }

    def _sys_query_alignment_conflicts(self) -> dict[str, Any]:
        return {
            "query_id": "Q_SYS_CONFLICTS",
            "query_type": "alignment_and_conflict_inventory",
            "query": "检索跨篇保守别名对齐依据与被保留未合并的同名异物/条件差异冲突。",
            "executed_deterministically": True,
            "answer_status": "answered" if (self.alignments or self.conflicts) else "undetermined_in_corpus",
            "alias_alignments": self.alignments[:16],
            "conflicts": self.conflicts[:16],
            "evidence_closure": self._gather_evidence(self.alignments[:10] + self.conflicts[:10])[:20],
        }

    def execute_and_write(self, dest: Path, extra_queries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        result = self.execute_batch(extra_queries=extra_queries)
        write_json_atomic(dest, result)
        return result
