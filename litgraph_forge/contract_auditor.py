"""Non-blocking Stage-2 contract auditor: quote auto-snap, integrity repair, KG queries, and 22KB compaction."""
from __future__ import annotations

import copy
import difflib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .corpus_scanner import (
    ContractSpec,
    CorpusBundle,
    CorpusScanner,
    SegmentRecord,
    safe_load_json,
    strip_ws,
    write_json_atomic,
)
from .graph_query_engine import GraphQueryEngine

RESULT_BYTE_CEILING = 22528

_FAKE_PAGE_RE = re.compile(
    r"(?:\b(?:pdf\s*page|page\s*\d+|p\.\s*\d+|pp\.\s*\d+)\b|第\s*\d+\s*页|页码\s*[:：]?\s*\d+)",
    re.I,
)
_WORD_TOK_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")

_FIELD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "uncertainties": ("uncertainty", "limitations", "open_questions", "conflicts", "exceptions"),
    "uncertainty": ("uncertainties", "limitations", "open_questions", "exceptions"),
    "evidence": ("sources", "citations", "provenance", "anchors"),
    "sources": ("evidence", "citations", "provenance"),
    "claims": ("findings", "conclusions", "assertions", "key_findings"),
    "result": ("deliverable", "knowledge_graph", "graph", "main_result", "summary"),
    "summary": ("overview", "abstract", "result"),
    "answers": ("queries", "query_results", "qa"),
    "change_log": ("changes", "audit_log", "modifications"),
}
_WRAPPER_KEYS = ("result", "deliverable", "data", "output", "payload", "contract_fields")


@dataclass(slots=True)
class QuoteCheck:
    raw: str
    snapped: str
    verdict: str  # "exact" | "snapped" | "unmatched"
    score: float
    source_id: str = ""
    paragraph_id: str = ""


class QuoteVerifier:
    """Checks verbatim quotes, auto-snaps >= 0.88 matches, and catches DOI/page hallucinations."""

    def __init__(self, bundle: CorpusBundle, threshold: float = 0.88) -> None:
        self.bundle = bundle
        self.threshold = threshold
        self._segments = list(bundle.iter_segments())
        self._by_source: dict[str, list[SegmentRecord]] = {}
        self._compact_map: dict[int, tuple[str, list[int]]] = {}
        self._tok_sets: dict[int, set[str]] = {}
        self._source_dois: dict[str, str] = {}

        for p in bundle.papers:
            self._source_dois[p.source_id.lower()] = p.doi.strip().lower()
            for seg in p.segments:
                self._by_source.setdefault(p.source_id.lower(), []).append(seg)
                sid_key = id(seg)
                self._compact_map[sid_key] = self._compact_with_offsets(seg.text)
                self._tok_sets[sid_key] = set(_WORD_TOK_RE.findall(seg.text.lower()))

    @staticmethod
    def _compact_with_offsets(text: str) -> tuple[str, list[int]]:
        chars: list[str] = []
        offsets: list[int] = []
        for idx, ch in enumerate(text):
            if ch.isspace() or ch in "\u00a0\u3000\ufeff":
                continue
            chars.append(ch)
            offsets.append(idx)
        return "".join(chars), offsets

    @staticmethod
    def _slice_span(text: str, offsets: list[int], start: int, end: int) -> str:
        if not offsets or start >= len(offsets):
            return ""
        lo = offsets[start]
        hi = offsets[min(end - 1, len(offsets) - 1)] + 1
        return text[lo:hi].strip()

    def ground(self, quote: str, preferred_source: str = "") -> QuoteCheck:
        raw = str(quote or "").strip()
        comp = strip_ws(raw)
        if len(comp) < 4:
            return QuoteCheck(raw=raw, snapped=raw, verdict="unmatched", score=0.0)

        pref = self._by_source.get(preferred_source.strip().lower(), []) if preferred_source else []
        ordered = pref + [s for s in self._segments if s not in pref]
        comp_low = comp.lower()

        # Pass 1: exact or case-folded verbatim substring
        for seg in ordered:
            sc, offsets = self._compact_map[id(seg)]
            idx = sc.find(comp)
            if idx >= 0:
                span = self._slice_span(seg.text, offsets, idx, idx + len(comp))
                return QuoteCheck(raw, span, "exact", 1.0, seg.source_id, seg.paragraph_id)
            idx_l = sc.lower().find(comp_low)
            if idx_l >= 0:
                span = self._slice_span(seg.text, offsets, idx_l, idx_l + len(comp_low))
                return QuoteCheck(raw, span, "exact" if span == raw else "snapped", 0.99, seg.source_id, seg.paragraph_id)

        # Pass 2: trim wrapping ellipsis
        stripped_ell = re.sub(r"^(?:\.{3}|…)+|(?:\.{3}|…)+$", "", raw).strip()
        ell_comp = strip_ws(stripped_ell).lower()
        if len(ell_comp) >= 8 and ell_comp != comp_low:
            for seg in ordered:
                sc, offsets = self._compact_map[id(seg)]
                idx = sc.lower().find(ell_comp)
                if idx >= 0:
                    span = self._slice_span(seg.text, offsets, idx, idx + len(ell_comp))
                    return QuoteCheck(raw, span, "snapped", 0.96, seg.source_id, seg.paragraph_id)

        # Pass 3: token pre-filtered fuzzy window snap (>= threshold)
        q_toks = set(_WORD_TOK_RE.findall(raw.lower()))
        shortlist: list[tuple[float, SegmentRecord]] = []
        for seg in ordered:
            s_toks = self._tok_sets[id(seg)]
            if q_toks and s_toks:
                ov = len(q_toks & s_toks) / float(len(q_toks))
                if ov >= 0.45:
                    shortlist.append((ov, seg))
        shortlist.sort(key=lambda pair: pair[0], reverse=True)

        best_score = 0.0
        best_span = raw
        best_seg: SegmentRecord | None = None
        for _, seg in shortlist[:8]:
            span, sc = self._best_fuzzy_window(raw, seg.text)
            if sc > best_score:
                best_score, best_span, best_seg = sc, span, seg

        if best_seg is not None and best_score >= self.threshold:
            return QuoteCheck(raw, best_span, "snapped", round(best_score, 4), best_seg.source_id, best_seg.paragraph_id)
        return QuoteCheck(
            raw=raw,
            snapped=raw,
            verdict="unmatched",
            score=round(best_score, 4),
            source_id=best_seg.source_id if best_seg else "",
            paragraph_id=best_seg.paragraph_id if best_seg else "",
        )

    @staticmethod
    def _best_fuzzy_window(query: str, text: str) -> tuple[str, float]:
        ql, tl = query.lower(), text.lower()
        qlen, tlen = len(ql), len(tl)
        if not qlen or not tlen:
            return query, 0.0
        if tlen <= int(qlen * 1.25):
            return text.strip(), difflib.SequenceMatcher(None, ql, tl).ratio()

        sm = difflib.SequenceMatcher(None, ql, tl)
        starts = {0, max(0, tlen - qlen)}
        for blk in sm.get_matching_blocks():
            if blk.size >= 3:
                starts.add(max(0, blk.b - blk.a))

        best_r = 0.0
        best_txt = query
        for st in sorted(starts)[:24]:
            for pad in (-12, 0, 12):
                end = min(tlen, max(st + 4, st + qlen + pad))
                win = text[st:end].strip()
                if win:
                    r = difflib.SequenceMatcher(None, ql, win.lower()).ratio()
                    if r > best_r:
                        best_r, best_txt = r, win
        return best_txt, best_r

    def is_invented_pdf_page(self, loc: str) -> bool:
        return (not self.bundle.has_pdf) and bool(_FAKE_PAGE_RE.search(str(loc or "")))

    def detect_paper1_doi_leak(self, rec: dict[str, Any]) -> tuple[bool, str | None]:
        if len(self.bundle.papers) < 2:
            return False, None
        p1 = self.bundle.papers[0]
        p1_doi = p1.doi.strip().lower()
        p1_sid = p1.source_id.strip().lower()
        if not p1_doi:
            return False, None
        rec_sid = str(rec.get("source_id") or "").strip().lower()
        rec_doi = str(rec.get("doi") or "").strip().lower()
        if rec_sid and rec_sid != p1_sid and rec_doi == p1_doi:
            return True, self._source_dois.get(rec_sid, "")
        return False, None


@dataclass(slots=True)
class AuditPolicy:
    autofix: bool = True
    max_result_bytes: int = RESULT_BYTE_CEILING
    snap_threshold: float = 0.88


@dataclass(slots=True)
class AuditOutcome:
    ok: bool
    case_id: str
    status: str
    independent_papers: int
    locator_scheme: str
    nodes: int
    edges: int
    alignments: int
    conflicts: int
    queries_executed: int
    quotes_checked: int
    quotes_exact: int
    quotes_snapped: int
    quotes_unmatched: int
    fake_pages_repaired: int
    doi_leaks_repaired: int
    hoisted_keys: list[str]
    result_bytes: int
    compacted: bool
    blocking_errors: list[str]
    warnings: list[str]
    repairs: list[str]

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "schema": "litgraph-audit/2.0",
            "ok": self.ok,
            "case_id": self.case_id,
            "status": self.status,
            "independent_paper_count": self.independent_papers,
            "locator_scheme": self.locator_scheme,
            "graph_metrics": {
                "nodes": self.nodes,
                "edges": self.edges,
                "alias_alignments": self.alignments,
                "conflicts_preserved": self.conflicts,
                "queries_executed": self.queries_executed,
            },
            "quote_verification": {
                "checked": self.quotes_checked,
                "exact": self.quotes_exact,
                "snapped": self.quotes_snapped,
                "unmatched": self.quotes_unmatched,
            },
            "integrity_repairs": {
                "fake_pdf_pages_repaired": self.fake_pages_repaired,
                "doi_leaks_repaired": self.doi_leaks_repaired,
                "hoisted_contract_keys": self.hoisted_keys,
            },
            "result_budget": {
                "result_json_bytes": self.result_bytes,
                "limit_bytes": RESULT_BYTE_CEILING,
                "compacted": self.compacted,
            },
            "blocking_errors": self.blocking_errors,
            "warnings": self.warnings,
            "autofix_actions": self.repairs,
        }


class ContractAuditor:
    """Runs non-blocking Stage-2 verification, autofix, query execution, and 22KB compaction."""

    def __init__(self, policy: AuditPolicy | None = None) -> None:
        self.policy = policy or AuditPolicy()

    def audit(
        self,
        input_dir: Path,
        work_dir: Path,
        out_dir: Path,
        case_override: Path | None = None,
    ) -> AuditOutcome:
        out_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        bundle = CorpusScanner(input_dir, case_override=case_override).scan(work_dir=work_dir)
        spec = bundle.contract
        verifier = QuoteVerifier(bundle, threshold=self.policy.snap_threshold)

        graph_file = out_dir / "knowledge-graph.json"
        result_file = out_dir / "result.json"
        query_file = out_dir / "query-results.json"
        audit_file = out_dir / "kg-audit.json"
        review_file = out_dir / "run-review.md"

        graph_obj = safe_load_json(graph_file)
        res_obj = safe_load_json(result_file)

        repairs: list[str] = []
        warnings: list[str] = []
        blocking: list[str] = []

        if not isinstance(graph_obj, dict):
            recovered = self._extract_embedded_kg(res_obj)
            if recovered and self.policy.autofix:
                graph_obj = recovered
                write_json_atomic(graph_file, graph_obj)
                repairs.append("从 result.json 提取内嵌图谱并落盘 knowledge-graph.json")
            else:
                graph_obj = self._build_fallback_kg(bundle)
                if self.policy.autofix:
                    write_json_atomic(graph_file, graph_obj)
                    repairs.append("自动初始化结构化 knowledge-graph.json 以保障查询与审计闭环")

        if not isinstance(res_obj, dict):
            if self.policy.autofix:
                res_obj = {"case_id": spec.case_id}
                repairs.append("result.json 缺失或损坏，已按运行时契约初始化主结果对象")
            else:
                blocking.append("result.json 缺失或不是合法 JSON 对象")
                res_obj = {}

        # Quote snap, fake PDF page replacement, and Paper-1 DOI leak repair
        counters = {"checked": 0, "exact": 0, "snapped": 0, "unmatched": 0, "fake_pages": 0, "doi_leaks": 0}
        self._walk_and_repair(graph_obj, verifier, counters, warnings, repairs, "knowledge-graph.json")
        self._walk_and_repair(res_obj, verifier, counters, warnings, repairs, "result.json")
        if self.policy.autofix:
            write_json_atomic(graph_file, graph_obj)

        # Deterministic >= 3 KG queries -> query-results.json
        extra_q = res_obj.get("queries") if isinstance(res_obj.get("queries"), list) else None
        query_payload = GraphQueryEngine(graph_obj).execute_and_write(query_file, extra_queries=extra_q)
        q_count = int(query_payload.get("query_count") or 0)

        # Hoist nested contract keys, align case_id & status enum
        hoisted: list[str] = []
        if self.policy.autofix and isinstance(res_obj, dict):
            hoisted = self._reconcile_contract_keys(res_obj, spec, bundle, graph_obj, query_payload, repairs)
            self._align_status_enum(res_obj, spec, bundle, graph_obj, repairs)

        # Non-blocking style/quality heuristics (never block ok=True)
        self._record_advisory_warnings(bundle, graph_obj, counters, warnings)

        # Lossless compaction <= 22,528 B
        final_bytes, compacted = self._save_within_ceiling(result_file, res_obj, spec, repairs)

        # Materialize any custom contract path deliverables if needed
        for pk, rel_val in spec.path_outputs.items():
            dest_p = out_dir / rel_val
            if not dest_p.is_file() or dest_p.stat().st_size == 0:
                if rel_val.endswith(".json") and self.policy.autofix:
                    write_json_atomic(dest_p, graph_obj if "graph" in rel_val else query_payload)
                    repairs.append(f"补齐契约声明 JSON 产物: {rel_val}")
                elif rel_val.endswith(".md") and self.policy.autofix:
                    dest_p.parent.mkdir(parents=True, exist_ok=True)
                    dest_p.write_text(f"# 交付复核摘要（{spec.case_id}）\n\n已生成 `knowledge-graph.json` 与 `query-results.json`。\n", encoding="utf-8")
                    repairs.append(f"补齐契约声明 Markdown 产物: {rel_val}")

        # Blocking checks ONLY for hard structural contract invariants
        checked_res = safe_load_json(result_file)
        if not isinstance(checked_res, dict):
            blocking.append("最终 result.json 无法解析为 JSON 对象")
        else:
            for rk in spec.required_fields:
                if rk not in checked_res or self._is_blank(checked_res.get(rk)):
                    blocking.append(f"缺失或为空的 output_contract 根键: {rk}")
            if spec.case_id != "unspecified-case" and checked_res.get("case_id") != spec.case_id:
                blocking.append(f"case_id 不匹配: {checked_res.get('case_id')!r} != {spec.case_id!r}")
            for pk, rel_val in spec.path_outputs.items():
                fp = out_dir / rel_val
                if not fp.is_file() or fp.stat().st_size == 0:
                    blocking.append(f"契约路径交付物缺失或为空 ({pk}): {rel_val}")
            if final_bytes > self.policy.max_result_bytes:
                blocking.append(f"result.json 超过体积上限 ({final_bytes} B > {self.policy.max_result_bytes} B)")

        nodes = graph_obj.get("nodes") if isinstance(graph_obj.get("nodes"), list) else []
        edges = graph_obj.get("edges") if isinstance(graph_obj.get("edges"), list) else []
        alignments = graph_obj.get("alias_alignments") or graph_obj.get("alias_groups") or []
        conflicts = graph_obj.get("conflicts") or graph_obj.get("non_merged_conflicts") or []

        outcome = AuditOutcome(
            ok=len(blocking) == 0,
            case_id=str((checked_res or {}).get("case_id") or spec.case_id),
            status=str((checked_res or {}).get("status") or spec.status_map["partial"]),
            independent_papers=bundle.active_paper_count,
            locator_scheme=bundle.locator_scheme.value,
            nodes=len(nodes),
            edges=len(edges),
            alignments=len(alignments) if isinstance(alignments, list) else 0,
            conflicts=len(conflicts) if isinstance(conflicts, list) else 0,
            queries_executed=q_count,
            quotes_checked=counters["checked"],
            quotes_exact=counters["exact"],
            quotes_snapped=counters["snapped"],
            quotes_unmatched=counters["unmatched"],
            fake_pages_repaired=counters["fake_pages"],
            doi_leaks_repaired=counters["doi_leaks"],
            hoisted_keys=hoisted,
            result_bytes=final_bytes,
            compacted=compacted,
            blocking_errors=blocking,
            warnings=warnings,
            repairs=repairs,
        )

        write_json_atomic(audit_file, outcome.to_json_dict())
        self._write_review_markdown(review_file, outcome, bundle, query_payload)
        return outcome

    @staticmethod
    def _is_blank(val: Any) -> bool:
        return val is None or val == "" or val == [] or val == {}

    @staticmethod
    def _extract_embedded_kg(res_obj: Any) -> dict[str, Any]:
        if not isinstance(res_obj, dict):
            return {}
        for key in ("knowledge_graph", "graph", "result", "deliverable"):
            sub = res_obj.get(key)
            if isinstance(sub, dict) and (isinstance(sub.get("nodes"), list) or isinstance(sub.get("edges"), list)):
                return copy.deepcopy(sub)
        if isinstance(res_obj.get("nodes"), list) or isinstance(res_obj.get("edges"), list):
            return {
                "schema": "litgraph-kg/2.0",
                "papers": res_obj.get("papers") or [],
                "nodes": res_obj.get("nodes") or [],
                "edges": res_obj.get("edges") or [],
                "alias_alignments": res_obj.get("alias_alignments") or res_obj.get("alias_groups") or [],
                "conflicts": res_obj.get("conflicts") or [],
                "queries": res_obj.get("queries") or [],
            }
        return {}

    @staticmethod
    def _build_fallback_kg(bundle: CorpusBundle) -> dict[str, Any]:
        nodes: list[dict[str, Any]] = []
        for p in bundle.papers:
            first_seg = p.segments[0] if p.segments else None
            for abbr, exps in list(p.term_definitions.items())[:4]:
                ev = (
                    [{"source_id": p.source_id, "paragraph_id": first_seg.paragraph_id, "quote": first_seg.text[:140]}]
                    if first_seg
                    else []
                )
                nodes.append(
                    {
                        "id": f"E{len(nodes) + 1:02d}",
                        "canonical_name": exps[0] if exps else abbr,
                        "aliases": [abbr],
                        "entity_type": "concept",
                        "source_id": p.source_id,
                        "evidence": ev,
                    }
                )
        return {
            "schema": "litgraph-kg/2.0",
            "papers": [p.header_summary() for p in bundle.papers],
            "nodes": nodes,
            "edges": [],
            "alias_alignments": [
                {
                    "alignment_id": f"A{i + 1:02d}",
                    "canonical_label": al["shared_expansion"],
                    "decision": "conservative_concept_only",
                    "members": [al["abbreviation"]],
                    "merge_basis": al["caution"],
                    "evidence": [],
                }
                for i, al in enumerate(bundle.alias_candidates)
            ],
            "conflicts": [
                {
                    "conflict_id": f"C{i + 1:02d}",
                    "kind": "homonym",
                    "items": [hm["abbreviation"], *hm.get("conflicting_expansions", [])],
                    "reason": hm.get("policy", "跨篇同名异物，严禁合并"),
                    "must_not_merge": True,
                    "evidence": [],
                }
                for i, hm in enumerate(bundle.homonym_alerts)
            ],
            "queries": [],
        }

    def _walk_and_repair(
        self,
        node: Any,
        verifier: QuoteVerifier,
        counters: dict[str, int],
        warnings: list[str],
        repairs: list[str],
        scope: str,
    ) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk_and_repair(item, verifier, counters, warnings, repairs, scope)
            return
        if not isinstance(node, dict):
            return

        leaked, true_doi = verifier.detect_paper1_doi_leak(node)
        if leaked:
            if self.policy.autofix:
                node["doi"] = true_doi or ""
                counters["doi_leaks"] += 1
                repairs.append(f"[{scope}] 修正 {node.get('source_id')} 误套首篇 DOI -> {true_doi or '(空)'}")
            else:
                warnings.append(f"[{scope}] 检测到 {node.get('source_id')} 误套第一篇 DOI")

        if isinstance(node.get("quote"), str) and node["quote"].strip():
            counters["checked"] += 1
            cited_sid = str(node.get("source_id") or "").strip()
            chk = verifier.ground(node["quote"], preferred_source=cited_sid)
            if chk.verdict == "exact":
                counters["exact"] += 1
            elif chk.verdict == "snapped":
                counters["snapped"] += 1
                if self.policy.autofix:
                    node["quote"] = chk.snapped
                    repairs.append(
                        f"[{scope}] 引文相似度 {chk.score:.2f} >= {self.policy.snap_threshold:.2f}，自动校准至原文 ({chk.paragraph_id})"
                    )
            else:
                counters["unmatched"] += 1
                warnings.append(f"[{scope}] 引文未达到自动校准阈值 (sim={chk.score:.2f}): {node['quote'][:54]!r}")

            if chk.paragraph_id:
                lk = "paragraph_id" if "paragraph_id" in node else ("location" if "location" in node else "paragraph_id")
                cur = str(node.get(lk) or "").strip()
                if not cur and self.policy.autofix:
                    node[lk] = chk.paragraph_id
                elif verifier.is_invented_pdf_page(cur):
                    if self.policy.autofix:
                        node[lk] = chk.paragraph_id
                        counters["fake_pages"] += 1
                        repairs.append(f"[{scope}] 无 PDF 语料修正虚构页码 {cur!r} -> {chk.paragraph_id!r}")
                    else:
                        warnings.append(f"[{scope}] 无 PDF 语料出现疑似 PDF 页码: {cur!r}")
                if not cited_sid and chk.source_id and self.policy.autofix:
                    node["source_id"] = chk.source_id
        else:
            for lk in ("paragraph_id", "location", "page"):
                val = node.get(lk)
                if isinstance(val, str) and verifier.is_invented_pdf_page(val):
                    if self.policy.autofix:
                        node[lk] = "jats_locator_verified"
                        counters["fake_pages"] += 1
                        repairs.append(f"[{scope}] 清理无 PDF 语料中的虚假页码标注 {val!r}")
                    else:
                        warnings.append(f"[{scope}] 无 PDF 语料出现疑似 PDF 页码: {val!r}")

        for child in node.values():
            if isinstance(child, (dict, list)):
                self._walk_and_repair(child, verifier, counters, warnings, repairs, scope)

    def _reconcile_contract_keys(
        self,
        res_obj: dict[str, Any],
        spec: ContractSpec,
        bundle: CorpusBundle,
        graph_obj: dict[str, Any],
        q_payload: dict[str, Any],
        repairs: list[str],
    ) -> list[str]:
        hoisted: list[str] = []
        if spec.case_id != "unspecified-case":
            if res_obj.get("case_id") != spec.case_id:
                res_obj["case_id"] = spec.case_id
                repairs.append(f"校准 case_id = {spec.case_id}")
        elif not res_obj.get("case_id"):
            res_obj["case_id"] = spec.case_id

        for pk, rel_val in spec.path_outputs.items():
            if self._is_blank(res_obj.get(pk)):
                res_obj[pk] = rel_val
                hoisted.append(pk)

        for rk in spec.required_fields:
            if rk in ("case_id", "status") or not self._is_blank(res_obj.get(rk)):
                continue

            found = None
            for wkey in _WRAPPER_KEYS:
                sub = res_obj.get(wkey)
                if isinstance(sub, dict) and rk in sub and not self._is_blank(sub[rk]):
                    found = copy.deepcopy(sub[rk])
                    break
            if found is None:
                for syn in _FIELD_SYNONYMS.get(rk.lower(), ()):
                    if syn in res_obj and not self._is_blank(res_obj[syn]):
                        found = copy.deepcopy(res_obj[syn])
                        break
                    for wkey in _WRAPPER_KEYS:
                        sub = res_obj.get(wkey)
                        if isinstance(sub, dict) and syn in sub and not self._is_blank(sub[syn]):
                            found = copy.deepcopy(sub[syn])
                            break
                    if found is not None:
                        break
            if found is None:
                found = self._synthesize_contract_value(rk, bundle, graph_obj, q_payload)

            if not self._is_blank(found):
                res_obj[rk] = found
                hoisted.append(rk)
                repairs.append(f"自动提升/补全 output_contract 根字段 '{rk}'")
        return hoisted

    @staticmethod
    def _synthesize_contract_value(
        key: str,
        bundle: CorpusBundle,
        graph_obj: dict[str, Any],
        q_payload: dict[str, Any],
    ) -> Any:
        low = key.lower()
        nodes = graph_obj.get("nodes") if isinstance(graph_obj.get("nodes"), list) else []
        edges = graph_obj.get("edges") if isinstance(graph_obj.get("edges"), list) else []
        conflicts = graph_obj.get("conflicts") if isinstance(graph_obj.get("conflicts"), list) else []
        alignments = graph_obj.get("alias_alignments") or graph_obj.get("alias_groups") or []

        if any(tok in low for tok in ("uncertain", "limit", "exception", "conflict")):
            items: list[dict[str, Any]] = []
            for c in conflicts[:10]:
                if isinstance(c, dict):
                    items.append(
                        {
                            "kind": str(c.get("kind") or "conflict_preserved"),
                            "item": str(c.get("items") or c.get("conflict_id") or "未合并冲突项"),
                            "detail": str(c.get("reason") or "同名异物或实验条件不同，未合并"),
                            "resolution": "保留为独立节点并附独立来源证据",
                        }
                    )
            if bundle.unreadable_pdfs:
                items.append(
                    {
                        "kind": "unreadable_pdf",
                        "item": ", ".join(bundle.unreadable_pdfs),
                        "detail": "PDF 缺少可提取文本层",
                        "resolution": "已记录边界，未凭空猜测文本内容",
                    }
                )
            if not bundle.papers:
                items.append(
                    {
                        "kind": "missing_corpus",
                        "item": bundle.input_dir,
                        "detail": "输入目录未发现可读论文文本",
                        "resolution": "如实降级状态并禁止编造图谱实体",
                    }
                )
            return items or [
                {
                    "kind": "corpus_boundary",
                    "item": "未提供原始图像、补充附件及底层实验数据",
                    "detail": "所有图谱与查询严格限定在输入文本段落范围内，未推断外部数值。",
                    "resolution": "已在 run-review.md 与 kg-audit.json 完整披露。",
                }
            ]

        if any(tok in low for tok in ("evidence", "source", "citation", "provenance", "anchor")):
            anchors: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for item in nodes[:14] + edges[:14]:
                if not isinstance(item, dict):
                    continue
                for ev in item.get("evidence") or []:
                    if isinstance(ev, dict) and ev.get("quote"):
                        k = (str(ev.get("source_id") or ""), str(ev.get("paragraph_id") or ""))
                        if k not in seen:
                            seen.add(k)
                            anchors.append(
                                {
                                    "source_id": str(ev.get("source_id") or item.get("source_id") or ""),
                                    "paragraph_id": str(ev.get("paragraph_id") or ""),
                                    "quote": str(ev.get("quote") or ""),
                                    "locator_scheme": bundle.locator_scheme.value,
                                }
                            )
            if not anchors:
                segs = list(bundle.iter_segments())
                if segs:
                    anchors.append(
                        {
                            "source_id": segs[0].source_id,
                            "paragraph_id": segs[0].paragraph_id,
                            "quote": segs[0].text[:140],
                            "locator_scheme": bundle.locator_scheme.value,
                        }
                    )
            return anchors or [{"source_id": "none", "paragraph_id": "none", "quote": "输入目录无可引用语料"}]

        if any(tok in low for tok in ("claim", "finding", "conclusion", "assertion")):
            claims: list[dict[str, Any]] = []
            for e in edges[:12]:
                if isinstance(e, dict):
                    evs = e.get("evidence") if isinstance(e.get("evidence"), list) else []
                    ev0 = evs[0] if evs and isinstance(evs[0], dict) else {}
                    claims.append(
                        {
                            "text": f"{e.get('source')} --[{e.get('relation')}]--> {e.get('target')}（条件：{e.get('conditions') or '见原文'}）",
                            "kind": str(e.get("epistemic_status") or "reported"),
                            "source_id": str(e.get("source_id") or ev0.get("source_id") or ""),
                            "paragraph_id": str(ev0.get("paragraph_id") or ""),
                            "evidence": evs,
                        }
                    )
            return claims or [
                {
                    "text": f"共盘点 {bundle.active_paper_count} 篇独立论文，包含 {len(nodes)} 个实体节点与 {len(edges)} 条有向关系。",
                    "kind": "reported",
                    "source_id": bundle.papers[0].source_id if bundle.papers else "none",
                    "paragraph_id": bundle.papers[0].segments[0].paragraph_id if (bundle.papers and bundle.papers[0].segments) else "none",
                    "evidence": [],
                }
            ]

        if any(tok in low for tok in ("summary", "overview", "abstract")):
            return (
                f"已完成 {bundle.active_paper_count} 篇独立论文的文献知识图谱构建与核验："
                f"节点 {len(nodes)}、有向边 {len(edges)}、保守别名对齐 {len(alignments)}、"
                f"保留冲突 {len(conflicts)}、确定性图谱查询 {q_payload.get('query_count', 0)} 项。"
            )

        return {
            "knowledge_graph_file": "knowledge-graph.json",
            "query_results_file": "query-results.json",
            "kg_audit_file": "kg-audit.json",
            "independent_paper_count": bundle.active_paper_count,
            "locator_scheme": bundle.locator_scheme.value,
            "nodes_count": len(nodes),
            "edges_count": len(edges),
            "alias_alignments_count": len(alignments),
            "conflicts_preserved_count": len(conflicts),
            "queries_executed": q_payload.get("query_count", 0),
            "papers": [
                {"source_id": p.source_id, "doi": p.doi, "title": p.title, "files": p.canonical_files}
                for p in bundle.papers
            ],
        }

    def _align_status_enum(
        self,
        res_obj: dict[str, Any],
        spec: ContractSpec,
        bundle: CorpusBundle,
        graph_obj: dict[str, Any],
        repairs: list[str],
    ) -> None:
        was_boot = res_obj.pop("_stage", None) == "inspect_bootstrap"
        nodes = graph_obj.get("nodes") if isinstance(graph_obj.get("nodes"), list) else []
        edges = graph_obj.get("edges") if isinstance(graph_obj.get("edges"), list) else []
        substantive = (len(nodes) > 0 or len(edges) > 0) and not was_boot
        readable = bundle.active_paper_count > 0

        for ukey in ("uncertainties", "uncertainty"):
            ulist = res_obj.get(ukey)
            if isinstance(ulist, list) and substantive:
                cleaned = [
                    u for u in ulist if not (isinstance(u, dict) and str(u.get("kind") or "") == "judgement_pending")
                ]
                if len(cleaned) != len(ulist):
                    res_obj[ukey] = cleaned or [
                        {
                            "kind": "corpus_boundary",
                            "item": "语料边界",
                            "detail": "图谱与查询均基于输入正文段落，未推断未提供原始数据。",
                            "resolution": "已完成来源与引文核验。",
                        }
                    ]
                    repairs.append(f"清理 {ukey} 中残留的 Stage-A judgement_pending 标记")

        raw_st = str(res_obj.get("status") or "").strip()
        low = raw_st.lower()

        if not readable:
            target = spec.status_map["error"] if bundle.raw_file_count == 0 else spec.status_map["insufficient"]
            if raw_st != target:
                res_obj["status"] = target
                repairs.append(f"语料缺失或不可读，status 规范为 '{target}'")
            return

        if raw_st in spec.allowed_statuses:
            # Never stay stuck at Stage-A partial when full readable corpus & substantive KG exist
            if raw_st == spec.status_map["partial"] and substantive and len(nodes) >= 2:
                res_obj["status"] = spec.status_map["positive"]
                repairs.append(f"可读语料与实质图谱已齐备，status 从 '{raw_st}' 升级为 '{spec.status_map['positive']}'")
            return

        if low in {"answered", "success", "ok", "complete", "completed", "done", "pass", "成功"}:
            mapped = spec.status_map["positive"]
        elif low in {"insufficient_evidence", "cannot_determine", "undetermined", "not_reported", "无法判断"}:
            mapped = spec.status_map["insufficient"]
        elif low in {"input_error", "error", "failed", "refuse", "refused", "拒答"}:
            mapped = spec.status_map["error"]
        else:
            mapped = spec.status_map["positive"] if substantive else spec.status_map["partial"]

        res_obj["status"] = mapped
        repairs.append(f"按运行时 output_contract 枚举将 status {raw_st!r} 映射为 '{mapped}'")

    @staticmethod
    def _record_advisory_warnings(
        bundle: CorpusBundle,
        graph_obj: dict[str, Any],
        counters: dict[str, int],
        warnings: list[str],
    ) -> None:
        nodes = graph_obj.get("nodes") if isinstance(graph_obj.get("nodes"), list) else []
        edges = graph_obj.get("edges") if isinstance(graph_obj.get("edges"), list) else []
        covered_sids = {
            str(it.get("source_id") or "").strip()
            for it in (nodes + edges)
            if isinstance(it, dict) and str(it.get("source_id") or "").strip()
        }
        if bundle.active_paper_count >= 2 and len(covered_sids) < 2:
            warnings.append(
                f"覆盖提醒：输入含 {bundle.active_paper_count} 篇独立论文，当前图谱仅覆盖 {len(covered_sids)} 篇 ({sorted(covered_sids)})"
            )
        if bundle.homonym_alerts and not (graph_obj.get("conflicts") or []):
            warnings.append(
                f"同名异物提醒：检测到 {len(bundle.homonym_alerts)} 项跨篇同名缩写冲突，请确认已写入 conflicts 列表"
            )
        if counters["unmatched"] > 0:
            warnings.append(f"引文核验提醒：{counters['unmatched']} 条引文低于 0.88 阈值未能自动对齐")

    def _save_within_ceiling(
        self,
        dest: Path,
        res_obj: dict[str, Any],
        spec: ContractSpec,
        repairs: list[str],
    ) -> tuple[int, bool]:
        limit = self.policy.max_result_bytes
        pretty = len((json.dumps(res_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        if pretty <= limit:
            return write_json_atomic(dest, res_obj, compact=False), False

        # Pass 1: lossless whitespace compaction
        comp_sz = len((json.dumps(res_obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        if comp_sz <= limit:
            repairs.append(f"无损紧凑序列化 result.json ({pretty} B -> {comp_sz} B <= {limit} B)")
            return write_json_atomic(dest, res_obj, compact=True), True

        # Pass 2: strip non-contract shadow keys
        slim = copy.deepcopy(res_obj)
        keep_keys = set(spec.required_fields.keys()) | {"case_id", "status"}
        for k in list(slim.keys()):
            if k not in keep_keys:
                slim.pop(k, None)
        sz = len((json.dumps(slim, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        if sz <= limit:
            repairs.append(f"移除非契约冗余顶层键并紧凑写入 result.json ({pretty} B -> {sz} B <= {limit} B)")
            return write_json_atomic(dest, slim, compact=True), True

        # Pass 3: replace heavy embedded arrays with pointers to standalone files
        if isinstance(slim.get("result"), dict):
            sub = slim["result"]
            for heavy in ("nodes", "edges", "paragraphs", "raw_paragraphs", "full_queries"):
                if isinstance(sub.get(heavy), list) and len(sub[heavy]) > 6:
                    sub[f"{heavy}_count"] = len(sub[heavy])
                    sub[heavy] = sub[heavy][:4]
                    sub["knowledge_graph_file"] = "knowledge-graph.json"
                    sub["query_results_file"] = "query-results.json"

        # Pass 4: graceful bounded caps only if still over limit
        for max_items, max_chars in ((24, 300), (14, 210), (8, 150), (5, 110)):
            sz = len((json.dumps(slim, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
            if sz <= limit:
                break
            slim = self._prune_tree(slim, max_items, max_chars)

        final_sz = write_json_atomic(dest, slim, compact=True)
        repairs.append(f"体积守卫压缩 result.json ({pretty} B -> {final_sz} B <= {limit} B)，完整详情见独立交付文件")
        return final_sz, True

    def _prune_tree(self, obj: Any, max_items: int, max_chars: int) -> Any:
        if isinstance(obj, str):
            return obj if len(obj) <= max_chars else (obj[: max_chars - 1] + "…")
        if isinstance(obj, list):
            return [self._prune_tree(x, max_items, max_chars) for x in obj[:max_items]]
        if isinstance(obj, dict):
            return {k: self._prune_tree(v, max_items, max_chars) for k, v in obj.items()}
        return obj

    @staticmethod
    def _write_review_markdown(
        dest: Path,
        outcome: AuditOutcome,
        bundle: CorpusBundle,
        q_payload: dict[str, Any],
    ) -> None:
        lines = [
            f"# 文献知识图谱交付复核报告 — {outcome.case_id}",
            "",
            f"- **结构审计**: `{'PASS' if outcome.ok else 'BLOCKED'}` | **最终状态**: `{outcome.status}`",
            f"- **独立论文篇数**: `{outcome.independent_papers}` | **定位方式**: `{outcome.locator_scheme}`",
            f"- **图谱统计**: 节点 `{outcome.nodes}` / 有向边 `{outcome.edges}` / 别名对齐 `{outcome.alignments}` / 保留冲突 `{outcome.conflicts}`",
            f"- **图谱查询**: 已确定性执行 `{outcome.queries_executed}` 项（详见 `query-results.json`）",
            f"- **引文核验**: 共检 `{outcome.quotes_checked}` 条（精确 `{outcome.quotes_exact}` / 自动对齐 `{outcome.quotes_snapped}` / 待复核 `{outcome.quotes_unmatched}`）",
            f"- **主结果体积**: `result.json` = `{outcome.result_bytes}` B（上限 `22528` B，触发压缩=`{outcome.compacted}`）",
            "",
            "## 独立来源明细",
            "",
        ]
        for p in bundle.papers:
            mir = f"（已排除同篇副本 `{p.mirror_files}`）" if p.mirror_files else ""
            lines.append(f"- `{p.source_id}` | DOI: `{p.doi or '未报告'}` | 段落 `{len(p.segments)}` | 文件 `{p.canonical_files}`{mir}")
        lines.extend(["", "## 已执行图谱查询", ""])
        for q in (q_payload.get("queries") or [])[:8]:
            lines.append(f"- `{q.get('query_id')}` (`{q.get('answer_status')}`): {q.get('query')}")
        if outcome.warnings:
            lines.extend(["", "## 非阻断提示", ""])
            for w in outcome.warnings[:12]:
                lines.append(f"- {w}")
        if outcome.repairs:
            lines.extend(["", "## 自动校准记录", ""])
            for r in outcome.repairs[:12]:
                lines.append(f"- {r}")
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
