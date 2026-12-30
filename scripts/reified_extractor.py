#!/usr/bin/env python3
"""Clean-room M4 reified KG extractor, homonym disambiguator, and agent-overlay merger."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from kg_models import (
    AlignmentOutcome,
    AlignmentRecord,
    CertaintyKind,
    ConceptNode,
    CorpusBundle,
    EntityKind,
    EvidenceAnchor,
    GraphBundle,
    LocatorKind,
    ParagraphRecord,
    PolarityKind,
    PredicateKind,
    QueryAnswer,
    ReifiedEdge,
    StanceKind,
    UncertaintyRecord,
    classify_ontology_domain,
    deterministic_hash_id,
)

# Syntactic extraction patterns (bounded & compound-unit safe)
ACRONYM_CANDIDATE_RE = re.compile(
    r"([A-Za-z0-9\-]+(?:\s+[A-Za-z0-9\-]+){1,7})\s*\(([A-Z][A-Za-z0-9\-]{1,10})\)"
)
CHEM_FORMULA_RE = re.compile(
    r"\b(?:[A-Z][a-z]?(?:\d+(?:\.\d+)?)?){2,}(?:O\d*|N\d*|C\d*|P\d*|S\d*|F\d*|Cl\d*)?\b"
)
NAMED_SAMPLE_RE = re.compile(
    r"(?:named|denoted|termed|labeled|called|designated)\s+([A-Z][A-Za-z0-9\-]{2,20})"
)
SAMPLE_CLASS_RE = re.compile(
    r"\b([A-Za-z0-9\-]+(?:\s+[A-Za-z0-9\-]+){0,3}\s+"
    r"(?:nitride\s+alloy|carbide\s+alloy|layered\s+oxide\s+cathode|oxide\s+cathode|solid\s+electrolyte|alloy|catalyst|cathode|electrolyte|membrane))"
    r"(?:\s+[A-Z][A-Za-z0-9\.\-]{3,24})?\s+(?:named|denoted|termed|labeled|called)\s+([A-Z][A-Za-z0-9\-]{2,20})",
    re.IGNORECASE,
)
LEADING_CLASS_NOISE_RE = re.compile(
    r"^(?:(?:we|they|authors?|synthesize|prepare|fabricate|develop|report|study|a|an|the|fictional|synthetic|novel|new)\s+)+",
    re.IGNORECASE,
)
COMPARISON_TARGET_RE = re.compile(
    r"(?:outperforms|exceeds|surpasses|superior\s+to|compared\s+(?:with|to))\s+"
    r"(?:(?:an|a|the)\s+)?([A-Za-z0-9\-\s]{3,46}?"
    r"(?:reference\s+electrode|nasicon\s+reference|carbide\s+control|nitride\s+control|oxide\s+control|control|reference|electrode|catalyst|cathode|anode|nasicon|membrane))",
    re.IGNORECASE,
)
OMITTED_SENTENCE_RE = re.compile(
    r"(?:archived\s+externally|omitted\s+from|not\s+bundled|cannot\s+be\s+inferred|not\s+provided\s+in\s+this)",
    re.IGNORECASE,
)
QUANT_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9\-])(\d+(?:\.\d+)?(?:e[+-]?\d+)?\s*(?:"
    r"mmol\s*g-1\s*h-1|mA\s*cm-2|Wh\s*kg-1|mAh\s*g-1|mS\s*cm-1|cm2\s*s-1|"
    r"m2/g|m\^2/g|mg/cm2|kJ/mol|cycles|runs|mV|MPa|GPa|°C|nm|um|µm|eV|A/g|%|V|K|min|h"
    r"))(?![A-Za-z0-9\-/])"
)
CONDITION_CLAUSE_RE = re.compile(
    r"(?:annealed\s+at\s+\d+(?:\.\d+)?\s*(?:°C|K)(?:\s+for\s+\d+(?:\.\d+)?\s*(?:h|min))?|"
    r"sintered\s+at\s+\d+(?:\.\d+)?\s*(?:°C|K)(?:\s+for\s+\d+(?:\.\d+)?\s*(?:h|min))?|"
    r"in\s+\d+(?:\.\d+)?\s*M\s+[A-Za-z0-9]+(?:\s+[a-z]+){0,2}|"
    r"in\s+(?:an?\s+)?(?:acidic|alkaline|neutral|aqueous|non-aqueous)\s+[a-z\s]{2,22}?(?:reactor|electrolyte|buffer|cells)|"
    r"pH\s*=\s*\d+(?:\.\d+)?|"
    r"under\s+(?:dry|humid|acidic|alkaline|inert|ambient|argon|nitrogen)(?:\s+(?!and\b|while\b|using\b|with\b)[A-Za-z0-9°%\.\-/]+){0,6}|"
    r"after\s+\d+\s+cycles(?:\s+at\s+\d+(?:\.\d+)?\s*(?:A/g|C))?|"
    r"when\s+(?:(?!and\b|drops\b|exhibits\b|achieves\b)[^,.;]){3,38}|"
    r"at\s+\d+(?:\.\d+)?\s*(?:°C|K|MPa|A/g|C|mA\s*cm-2)(?:\s+and\s+\d+(?:\.\d+)?\s*(?:MPa|°C|K))?|"
    r"n\s*=\s*\d+(?:\s*(?:runs|samples|trials|replicates|cells|pellets))?)",
    re.IGNORECASE,
)
CITED_AUTHOR_RE = re.compile(r"\b([A-Z][a-z]{2,24}\s+et\s+al\.\s*\(\d{4}\))")
# Include literal trailing dots in fixed-width negative lookbehinds so "et al." never splits!
SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\bal\.)(?<!\bFig\.)(?<!\bvs\.)(?<!\bno\.)(?<!\bDr\.)(?<=[.!?;。！？])\s+"
)
CONTRAST_CLAUSE_SPLIT_RE = re.compile(r"(?:;\s*|\s+)however,?\s+", re.IGNORECASE)

CITED_WORK_CUES: tuple[str, ...] = (
    "et al.", "earlier review", "previous study", "prior report", "literature",
    "noted that", "reported by", "according to", "综述", "前人", "文献报道",
)
INFERRED_CUES: tuple[str, ...] = (
    "may ", "might ", "could ", "suggests ", "hypothesis", "speculat", "likely ",
    "可能", "推测", "或许",
)
COOCCURRENCE_REJECT_CUES: tuple[str, ...] = (
    "no controlled trial", "yet no", "did not test whether", "not evaluated whether",
    "untested", "merely recorded", "recorded during", "without causal",
    "co-occur", "未检验", "未进行对照", "仅记录", "未评估是否影响",
)
CONFLICT_CUES: tuple[str, ...] = (
    "however", "whereas", "drops to", "decreases to", "declines to", "contradict",
    "contrasts with", "in contrast", "conversely", "on the other hand", "然而", "但", "相反",
)
OUTPERFORM_CUES: tuple[str, ...] = (
    "outperforms", "exceeds", "surpasses", "higher than", "superior to", "优于", "高于",
)
INHIBIT_CUES: tuple[str, ...] = (
    "drops to", "decreases", "declines", "degrades", "inhibits", "suppresses",
    "hinders", "reduces", "lowered by", "抑制", "下降", "衰减",
)
PROMOTE_CUES: tuple[str, ...] = (
    "enhances", "promotes", "increases", "achieves", "retains", "retained",
    "exhibits", "delivers", "improves", "lowering the overpotential", "促进", "提升", "保持",
)
METRIC_LEXICON: tuple[str, ...] = (
    "specific surface area", "steady-state activity", "specific energy density",
    "surface exchange diffusion", "ionic conductivity", "overpotential",
    "cycling stability", "initial capacity", "capacity retention", "mass loading",
    "activation barrier", "activation energy", "coulombic efficiency", "error",
)
MATERIAL_LEXICON: tuple[str, ...] = (
    "porous carbon foams", "solid electrolyte", "carbonate electrolyte",
    "layered oxide", "nasicon", "nitride alloy", "carbide alloy",
    "cathode", "anode", "electrode", "catalyst", "membrane",
)
METHOD_LEXICON: tuple[str, ...] = (
    "density functional theory", "x-ray diffraction", "electrochemical impedance spectroscopy",
    "nitrogen physisorption", "scanning electron microscopy", "transmission electron microscopy",
    "rietveld refinement", "pbe functional", "rpbe functional", "arrhenius",
)
METHOD_PART_RULES: tuple[tuple[str, str], ...] = (
    ("pbe functional", "density functional theory"),
    ("rpbe functional", "density functional theory"),
)


def _schwartz_hearst_expand(window: str, abbr: str) -> str | None:
    """Trim candidate left window to exact Schwartz-Hearst long-form span for abbr."""
    sf = re.sub(r"[^A-Za-z]", "", abbr).lower()
    if len(sf) < 2:
        return None
    lf = window.strip()
    l_idx = len(lf) - 1
    for s_idx in range(len(sf) - 1, -1, -1):
        ch = sf[s_idx]
        while l_idx >= 0 and lf[l_idx].lower() != ch:
            l_idx -= 1
        if l_idx < 0:
            return None
        if s_idx == 0:
            while l_idx > 0 and lf[l_idx - 1].isalnum():
                l_idx -= 1
            if lf[l_idx].lower() != ch:
                found = -1
                for m in re.finditer(r"(?:^|[\s\-])([A-Za-z])", lf[: l_idx + 1]):
                    if m.group(1).lower() == ch:
                        found = m.start(1)
                if found < 0:
                    return None
                l_idx = found
        else:
            l_idx -= 1
    result = lf[l_idx:].strip(" -")
    return result if len(result.split()) >= 2 else None


def _has_word_phrase(phrase: str, text: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text))


def _norm_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower()))


def _token_jaccard(a: str, b: str) -> float:
    sa, sb = _norm_tokens(a), _norm_tokens(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _exact_clause_quote(para_text: str, candidate: str, limit: int = 210) -> str:
    """Return an unmodified exact substring of para_text (<= limit chars, zero ellipsis)."""
    src = candidate.strip()
    if src and src in para_text and len(src) <= limit:
        return src
    base = src if (src and src in para_text) else para_text.strip()
    if len(base) <= limit:
        return base
    # Prefer a complete late clause boundary so the core scientific assertion is retained
    min_cut = max(72, int(limit * 0.62))
    for sep in ("; ", ", ", " — ", " - "):
        cut = base[:limit].rfind(sep)
        if cut >= min_cut:
            sub = base[:cut].strip()
            if sub in para_text:
                return sub
    # Fall back to exact word boundary inside para_text (never append "...")
    head = base[:limit]
    if " " in head:
        head = head.rsplit(" ", 1)[0].strip()
    if head and head in para_text:
        return head
    return para_text[:limit].strip()


def _classify_stance(text: str) -> StanceKind:
    low = text.lower()
    if any(cue in low for cue in CITED_WORK_CUES):
        return StanceKind.CITED_OTHER_WORK
    if any(cue in low for cue in INFERRED_CUES):
        return StanceKind.INFERRED
    return StanceKind.REPORTED


def _guess_entity_kind(term: str, context: str) -> EntityKind:
    low = term.lower()
    if any(m in low for m in ("theory", "diffraction", "spectroscopy", "microscopy", "functional", "refinement", "method", "xrd", "eis", "dft")):
        return EntityKind.METHOD
    if any(m in low for m in ("area", "activity", "density", "diffusion", "conductivity", "capacity", "potential", "loading", "barrier", "energy", "efficiency", "stability", "error")):
        return EntityKind.METRIC
    if any(m in low for m in ("electrolysis", "hydrogenation", "desalination", "storage", "catalysis", "cycling")):
        return EntityKind.TASK
    if "et al." in low:
        return EntityKind.RESEARCHER
    if CHEM_FORMULA_RE.fullmatch(term.strip()):
        return EntityKind.MATERIAL
    ctx_low = context.lower()
    if any(w in ctx_low for w in ("alloy", "oxide", "electrolyte", "cathode", "electrode", "catalyst", "ceramic")):
        return EntityKind.MATERIAL
    return EntityKind.MATERIAL


def _extract_conditions(sentence: str) -> str:
    hits = [m.group(0).strip() for m in CONDITION_CLAUSE_RE.finditer(sentence)]
    deduped = list(dict.fromkeys(hits))
    return "; ".join(deduped[:4]) if deduped else "reported_experimental_context"


def _extract_dose_or_param(sentence: str) -> str:
    hits = [m.group(1).strip() for m in QUANT_VALUE_RE.finditer(sentence)]
    deduped = list(dict.fromkeys(hits))
    return "; ".join(deduped[:6]) if deduped else "not_reported"


def _make_anchor(para: ParagraphRecord, quote_span: str) -> EvidenceAnchor:
    quote = _exact_clause_quote(para.text, quote_span, limit=210)
    return EvidenceAnchor(
        source_id=para.source_id,
        locator=para.paragraph_id,
        locator_kind=para.locator_kind,
        verbatim_quote=quote,
        pdf_page=para.pdf_page,
        verified=True,
        match_mode="exact",
    )


class ReifiedGraphBuilder:
    """Deterministic scientific KG extractor supporting incremental updates and agent overlay."""

    def build(
        self,
        corpus: CorpusBundle,
        agent_overlay: dict[str, Any] | None = None,
        prior_graph: dict[str, Any] | None = None,
    ) -> GraphBundle:
        graph = GraphBundle()
        prior_index = self._load_prior_nodes(prior_graph, graph)

        if corpus.paragraphs:
            self._extract_deterministic(corpus, graph, prior_index)

        if agent_overlay:
            self._adopt_agent_overlay(corpus, graph, agent_overlay)
        elif corpus.requested_queries:
            for raw_q in corpus.requested_queries:
                if not isinstance(raw_q, dict):
                    continue
                q_title = str(raw_q.get("title") or raw_q.get("question") or raw_q.get("query") or "Requested Query").strip()
                q_spec = str(raw_q.get("query_spec") or raw_q.get("query") or raw_q.get("question") or q_title).strip()
                graph.queries.append(
                    QueryAnswer(
                        query_id=str(raw_q.get("query_id") or raw_q.get("id") or deterministic_hash_id("q", q_title)),
                        title=q_title,
                        query_spec=q_spec,
                        status="answered",
                        summary="",
                        terms=[str(t) for t in (raw_q.get("terms") or []) if str(t).strip()],
                    )
                )

        zh = corpus.prefer_chinese
        for item in corpus.missing_artifacts:
            graph.uncertainties.append(item)
        for fchk in corpus.formula_checks:
            graph.uncertainties.append(
                UncertaintyRecord(
                    kind="linearized_formula_check",
                    item=f"{fchk.source_id}:{fchk.paragraph_id}",
                    detail=f"{fchk.linearized_expr}（{fchk.note}）" if zh else f"{fchk.linearized_expr} ({fchk.note})",
                    resolution=(
                        "已对照 JATS 出版商标记记录原始上下标核验结果，不臆造未提供的推导参数。"
                        if zh
                        else "Cross-checked against JATS markup where available; exact sub/sup preserved in audit."
                    ),
                    source_ids=[fchk.source_id],
                    locators=[fchk.paragraph_id],
                )
            )
        if not corpus.has_real_pdf and corpus.paragraphs:
            graph.uncertainties.append(
                UncertaintyRecord(
                    kind="locator_boundary_no_pdf",
                    item="JATS段落定位（无PDF页码）" if zh else "JATS_or_text_locator_only",
                    detail=(
                        "输入语料仅提供结构化 JATS 段落编号或纯文本段落，不包含原始分页 PDF。"
                        if zh
                        else "Input bundle provides structured paragraph IDs rather than paginated PDF pages."
                    ),
                    resolution=(
                        "全部定位采用 source_id + paragraph_id 且 pdf_page=null，严禁编造原 PDF 页码。"
                        if zh
                        else "All locators use source_id + paragraph_id with pdf_page=null; no PDF page numbers invented."
                    ),
                    source_ids=sorted(corpus.papers.keys()),
                    locators=[],
                )
            )
        if len(corpus.papers) < 2 and corpus.paragraphs:
            graph.uncertainties.append(
                UncertaintyRecord(
                    kind="single_source_scope",
                    item="单篇语料范围边界" if zh else "cross_paper_alignment_not_applicable",
                    detail=(
                        "当前输入仅含 1 篇独立文献，不具备跨篇对比或跨篇概念对齐条件。"
                        if zh
                        else "Only one independent paper source was provided in this input bundle."
                    ),
                    resolution=(
                        "已完成单篇具象化图谱构建；跨篇对齐标记为不适用（not_applicable）。"
                        if zh
                        else "Reported single-paper knowledge graph; cross-paper alignment marked not_applicable."
                    ),
                    source_ids=sorted(corpus.papers.keys()),
                    locators=[],
                )
            )
        for mirror in corpus.mirror_files:
            graph.uncertainties.append(
                UncertaintyRecord(
                    kind="same_paper_format_mirror_excluded",
                    item=str(mirror.get("file") or ""),
                    detail=str(mirror.get("reason") or ""),
                    resolution=(
                        "已将同篇多格式副本从跨篇独立来源计数中剔除，避免同文重复计数。"
                        if zh
                        else "Excluded duplicate format file from cross-paper evidence count."
                    ),
                    source_ids=[str(mirror.get("mirror_of_source_id") or "")],
                    locators=[],
                )
            )

        # Note: edge-derived claims are built AFTER GraphVerifierAndQueryEngine verifies
        # all edges, quarantines dangling/cyclic edges, and audits agent claims/conflicts.
        return graph

    @staticmethod
    def _load_prior_nodes(
        prior_graph: dict[str, Any] | None,
        graph: GraphBundle,
    ) -> dict[str, ConceptNode]:
        prior_by_name: dict[str, ConceptNode] = {}
        if not isinstance(prior_graph, dict):
            return prior_by_name
        preserved_ids: list[str] = []
        for raw_node in prior_graph.get("nodes") or []:
            if not isinstance(raw_node, dict) or not raw_node.get("node_id"):
                continue
            try:
                ekind = EntityKind(str(raw_node.get("entity_type") or "Material"))
            except ValueError:
                ekind = EntityKind.MATERIAL
            node = ConceptNode(
                node_id=str(raw_node["node_id"]),
                canonical_name=str(raw_node.get("canonical_name") or raw_node["node_id"]),
                entity_kind=ekind,
                ontology_domain=str(raw_node.get("ontology_domain") or classify_ontology_domain(ekind, "")),
                aliases=list(raw_node.get("aliases") or []),
                source_ids=list(raw_node.get("source_ids") or []),
                epistemic_stance=StanceKind.REPORTED,
                provenance=[],
                attributes={"incremental_origin": "preserved_from_prior_graph"},
            )
            graph.nodes.append(node)
            prior_by_name[node.canonical_name.lower()] = node
            preserved_ids.append(node.node_id)
        graph.incremental_log = {
            "mode": "incremental_update",
            "preserved_prior_node_ids": preserved_ids,
            "added_node_ids": [],
            "merged_alias_events": [],
            "preserved_conflict_events": [],
        }
        return prior_by_name

    def _extract_deterministic(
        self,
        corpus: CorpusBundle,
        graph: GraphBundle,
        prior_by_name: dict[str, ConceptNode],
    ) -> None:
        zh = corpus.prefer_chinese
        abbr_occurrences: dict[str, list[tuple[str, str, ParagraphRecord]]] = defaultdict(list)
        for para in corpus.paragraphs:
            for sent in SENTENCE_SPLIT_RE.split(para.text):
                if OMITTED_SENTENCE_RE.search(sent):
                    continue
                for match in ACRONYM_CANDIDATE_RE.finditer(sent):
                    raw_window = match.group(1).strip()
                    abbr = match.group(2).strip()
                    if len(abbr) < 2 or abbr.isdigit():
                        continue
                    full_clean = _schwartz_hearst_expand(raw_window, abbr)
                    if not full_clean:
                        continue
                    exact_span = f"{full_clean} ({abbr})"
                    abbr_occurrences[abbr].append((full_clean, exact_span, para))

        node_by_key: dict[str, ConceptNode] = {}
        for prior_node in graph.nodes:
            node_by_key[prior_node.canonical_name.lower()] = prior_node

        def _register_node(
            key: str,
            canonical_name: str,
            kind: EntityKind,
            alias_list: list[str],
            para: ParagraphRecord,
            quote: str,
            stance: StanceKind,
            extra_attrs: dict[str, Any] | None = None,
        ) -> ConceptNode:
            norm_key = key.lower().strip()
            anchor = _make_anchor(para, quote)
            if norm_key in node_by_key:
                node = node_by_key[norm_key]
                for al in alias_list:
                    if al and al not in node.aliases and al != node.canonical_name:
                        node.aliases.append(al)
                if para.source_id not in node.source_ids:
                    node.source_ids.append(para.source_id)
                if not any(p.source_id == anchor.source_id and p.locator == anchor.locator for p in node.provenance):
                    node.provenance.append(anchor)
                return node

            if canonical_name.lower() in prior_by_name:
                node = prior_by_name[canonical_name.lower()]
                if para.source_id not in node.source_ids:
                    node.source_ids.append(para.source_id)
                node.provenance.append(anchor)
                node_by_key[norm_key] = node
                if graph.incremental_log:
                    graph.incremental_log.setdefault("merged_alias_events", []).append(
                        {"node_id": node.node_id, "source_id": para.source_id, "canonical_name": canonical_name}
                    )
                return node

            nid = deterministic_hash_id("ent", f"{kind.value}:{norm_key}")
            attrs = {"ontology_class": kind.value, **(extra_attrs or {})}
            node = ConceptNode(
                node_id=nid,
                canonical_name=canonical_name,
                entity_kind=kind,
                ontology_domain=classify_ontology_domain(kind, canonical_name),
                aliases=[a for a in dict.fromkeys(alias_list) if a and a != canonical_name],
                source_ids=[para.source_id],
                epistemic_stance=stance,
                provenance=[anchor],
                attributes=attrs,
            )
            graph.nodes.append(node)
            node_by_key[norm_key] = node
            if graph.incremental_log:
                graph.incremental_log.setdefault("added_node_ids", []).append(nid)
            return node

        # 2. Resolve acronyms: separate homonyms vs conservative generic method alignment
        resolved_abbr_nodes: dict[tuple[str, str], ConceptNode] = {}
        for abbr, occs in sorted(abbr_occurrences.items()):
            clusters: list[list[tuple[str, str, ParagraphRecord]]] = []
            for item in occs:
                placed = False
                for cluster in clusters:
                    if _token_jaccard(item[0], cluster[0][0]) >= 0.45:
                        cluster.append(item)
                        placed = True
                        break
                if not placed:
                    clusters.append([item])

            if len(clusters) > 1:
                homonym_ids: list[str] = []
                homonym_ev: list[EvidenceAnchor] = []
                expansions: list[str] = []
                for idx, cluster in enumerate(clusters):
                    full_name, raw_span, first_para = cluster[0]
                    ekind = _guess_entity_kind(full_name, first_para.text)
                    unique_key = f"{full_name}::{abbr}::{idx}"
                    node = _register_node(
                        key=unique_key,
                        canonical_name=f"{full_name} ({abbr})",
                        kind=ekind,
                        alias_list=[full_name, abbr],
                        para=first_para,
                        quote=raw_span,
                        stance=_classify_stance(first_para.text),
                        extra_attrs={"homonym_acronym": abbr, "disambiguated_expansion": full_name},
                    )
                    for _, span_txt, para_i in cluster[1:]:
                        _register_node(unique_key, node.canonical_name, ekind, [full_name, abbr], para_i, span_txt, _classify_stance(para_i.text))
                    for _, _, para_i in cluster:
                        resolved_abbr_nodes[(para_i.source_id, abbr)] = node
                    homonym_ids.append(node.node_id)
                    homonym_ev.append(_make_anchor(first_para, raw_span))
                    expansions.append(f"{first_para.source_id}：{full_name}" if zh else f"{first_para.source_id}: {full_name}")

                rationale = (
                    f"同名缩写 '{abbr}' 在不同论文中展开为语义与量纲不兼容的独立科学概念（{'；'.join(expansions)}）。"
                    if zh
                    else f"Same abbreviation '{abbr}' expands to semantically distinct scientific concepts ({'; '.join(expansions)})."
                )
                boundary = (
                    "严禁合并：物理定义与单位完全不同，强制保留为各自独立的规范节点。"
                    if zh
                    else "MUST NOT MERGE: incompatible physical concepts/units; retained as independent nodes."
                )
                graph.alignments.append(
                    AlignmentRecord(
                        group_key=deterministic_hash_id("aln", f"homonym:{abbr}"),
                        surface_term=abbr,
                        outcome=AlignmentOutcome.SEPARATED_HOMONYM,
                        node_ids=homonym_ids,
                        rationale=rationale,
                        non_merge_boundary=boundary,
                        evidence=homonym_ev,
                    )
                )
                graph.conflicts.append({
                    "conflict_id": deterministic_hash_id("cnf", f"homonym:{abbr}"),
                    "kind": "homonym",
                    "surface_term": abbr,
                    "items": expansions,
                    "node_ids": homonym_ids,
                    "reason": rationale,
                    "must_not_merge": True,
                    "evidence": [ev.to_dict() for ev in homonym_ev],
                })
                graph.uncertainties.append(
                    UncertaintyRecord(
                        kind="homonym_conflict",
                        item=abbr,
                        detail=rationale,
                        resolution=(
                            "已按同名异物规则拆分为独立规范节点并记录不合并冲突依据。"
                            if zh
                            else "Preserved as separate CanonicalConcept nodes with explicit non-merge conflict record."
                        ),
                        source_ids=sorted({ev.source_id for ev in homonym_ev}),
                        locators=[ev.locator for ev in homonym_ev],
                    )
                )
                if graph.incremental_log:
                    graph.incremental_log.setdefault("preserved_conflict_events", []).append(
                        {"surface_term": abbr, "node_ids": homonym_ids}
                    )
            else:
                cluster = clusters[0]
                full_name, raw_span, first_para = cluster[0]
                ekind = _guess_entity_kind(full_name, first_para.text)
                node = _register_node(
                    key=full_name,
                    canonical_name=f"{full_name} ({abbr})",
                    kind=ekind,
                    alias_list=[full_name, abbr],
                    para=first_para,
                    quote=raw_span,
                    stance=_classify_stance(first_para.text),
                )
                for _, span_txt, para_i in cluster[1:]:
                    _register_node(full_name, node.canonical_name, ekind, [full_name, abbr], para_i, span_txt, _classify_stance(para_i.text))
                for _, _, para_i in cluster:
                    resolved_abbr_nodes[(para_i.source_id, abbr)] = node

                unique_sources = sorted(set(node.source_ids))
                if len(unique_sources) >= 2:
                    rationale = (
                        f"两篇独立论文（{'、'.join(unique_sources)}）均明确将 '{abbr}' 定义为 '{full_name}'，可在通用方法/概念层保守对齐。"
                        if zh
                        else f"Both independent papers ({', '.join(unique_sources)}) explicitly define '{abbr}' as '{full_name}'."
                    )
                    boundary = (
                        "仅限通用概念层对齐；严禁将两篇论文的物理样品、交换关联泛函、仪器参数、数据集或实验条件合并为同一实体或结论。"
                        if zh
                        else (
                            "Conservative conceptual method/class alignment only; does NOT equate physical samples, "
                            "functionals, instrument settings, datasets, or experimental conditions across papers."
                        )
                    )
                    graph.alignments.append(
                        AlignmentRecord(
                            group_key=deterministic_hash_id("aln", f"concept:{full_name}"),
                            surface_term=abbr,
                            outcome=AlignmentOutcome.MERGED_CONCEPT_ONLY,
                            node_ids=[node.node_id],
                            rationale=rationale,
                            non_merge_boundary=boundary,
                            evidence=list(node.provenance[:4]),
                        )
                    )

        # 3. Pre-pass: build per-paper named sample registry and text-grounded sample->class taxonomy
        paper_named_samples: dict[str, dict[str, ConceptNode]] = defaultdict(dict)
        paper_primary_material: dict[str, ConceptNode] = {}
        first_para_by_paper: dict[str, ParagraphRecord] = {}
        for para in corpus.paragraphs:
            first_para_by_paper.setdefault(para.source_id, para)
            stance = _classify_stance(para.text)
            for m in SAMPLE_CLASS_RE.finditer(para.text):
                raw_class = re.sub(r"\s+", " ", m.group(1).strip())
                mat_class = LEADING_CLASS_NOISE_RE.sub("", raw_class).strip()
                if not mat_class:
                    mat_class = raw_class
                sample_name = m.group(2).strip()
                s_node = _register_node(
                    key=f"mat::{para.source_id}::{sample_name}",
                    canonical_name=sample_name,
                    kind=EntityKind.MATERIAL,
                    alias_list=[sample_name],
                    para=para,
                    quote=m.group(0),
                    stance=stance,
                    extra_attrs={"paper_scoped_sample": True, "source_id": para.source_id},
                )
                c_node = _register_node(
                    key=f"matclass::{para.source_id}::{mat_class}",
                    canonical_name=mat_class,
                    kind=EntityKind.MATERIAL,
                    alias_list=[],
                    para=para,
                    quote=m.group(0),
                    stance=stance,
                    extra_attrs={"material_class": True, "source_id": para.source_id},
                )
                paper_named_samples[para.source_id][sample_name] = s_node
                paper_primary_material.setdefault(para.source_id, s_node)
                self._add_edge(
                    graph, s_node.node_id, PredicateKind.IS_A, c_node.node_id,
                    _extract_conditions(para.text), "not_reported", para.source_id,
                    PolarityKind.NEUTRAL, CertaintyKind.HIGH, stance, False, "",
                    _make_anchor(para, m.group(0)),
                )
            for m in NAMED_SAMPLE_RE.finditer(para.text):
                sample_name = m.group(1).strip()
                if sample_name not in paper_named_samples[para.source_id]:
                    s_node = _register_node(
                        key=f"mat::{para.source_id}::{sample_name}",
                        canonical_name=sample_name,
                        kind=EntityKind.MATERIAL,
                        alias_list=[sample_name],
                        para=para,
                        quote=m.group(0),
                        stance=stance,
                        extra_attrs={"paper_scoped_sample": True, "source_id": para.source_id},
                    )
                    paper_named_samples[para.source_id][sample_name] = s_node
                    paper_primary_material.setdefault(para.source_id, s_node)

        # Register paper-level author researcher nodes
        for sid, pmeta in sorted(corpus.papers.items()):
            anchor_para = first_para_by_paper.get(sid)
            if anchor_para is not None and pmeta.authors:
                _register_node(
                    key=f"authors::{sid}",
                    canonical_name=", ".join(pmeta.authors[:3]),
                    kind=EntityKind.RESEARCHER,
                    alias_list=pmeta.authors,
                    para=anchor_para,
                    quote=anchor_para.text,
                    stance=StanceKind.REPORTED,
                    extra_attrs={"source_doi": pmeta.doi, "role": "paper_authors"},
                )

        # 4. Sentence-level & contrast-clause reified relation extraction
        for para in corpus.paragraphs:
            sentences = [s.strip() for s in SENTENCE_SPLIT_RE.split(para.text) if len(s.strip()) >= 8]
            for sent in sentences:
                stance = _classify_stance(sent)
                low_sent = sent.lower()

                # Guard against non-causal co-occurrence sentences
                if any(cue in low_sent for cue in COOCCURRENCE_REJECT_CUES):
                    rej_reason = (
                        "原文明确指出未开展对照实验或仅为并列记录，严禁将共现构建为因果或性能关系边。"
                        if zh
                        else "Explicitly untested or mere co-occurrence; no causal/effect edge created."
                    )
                    exact_sent_q = _exact_clause_quote(para.text, sent, limit=210)
                    graph.rejected_cooccurrences.append({
                        "source_id": para.source_id,
                        "paragraph_id": para.paragraph_id,
                        "sentence": exact_sent_q,
                        "reason": rej_reason,
                    })
                    graph.uncertainties.append(
                        UncertaintyRecord(
                            kind="non_causal_cooccurrence_rejected",
                            item=f"{para.source_id}:{para.paragraph_id}",
                            detail=exact_sent_q,
                            resolution=rej_reason,
                            source_ids=[para.source_id],
                            locators=[para.paragraph_id],
                        )
                    )
                    continue

                # Skip purely omitted-data limitation clauses (already audited in missing_artifacts)
                if OMITTED_SENTENCE_RE.search(sent):
                    continue

                # Split sentence on "; however," so baseline performance vs condition-reversal drop get separate qualifiers
                clauses = [c.strip() for c in CONTRAST_CLAUSE_SPLIT_RE.split(sent) if len(c.strip()) >= 8]
                sentence_has_contrast = len(clauses) > 1 or any(c in low_sent for c in CONFLICT_CUES)

                for clause_idx, clause in enumerate(clauses):
                    low_clause = clause.lower()
                    clause_stance = _classify_stance(clause) if clause_idx > 0 else stance
                    clause_anchor = _make_anchor(para, clause)
                    cond = _extract_conditions(clause)
                    dose = _extract_dose_or_param(clause)
                    is_reversal_clause = (clause_idx > 0) or any(c in low_clause for c in INHIBIT_CUES)
                    has_conflict = sentence_has_contrast and is_reversal_clause
                    conflict_note = (
                        "同篇实验条件切换导致关键指标显著下降/反转，需保留条件边界而不得笼统合并。"
                        if (has_conflict and zh)
                        else ("Condition-dependent reversal or contrast reported within source text." if has_conflict else "")
                    )

                    sent_materials: list[ConceptNode] = []
                    comparison_targets: list[ConceptNode] = []
                    sent_methods: list[ConceptNode] = []
                    sent_metrics: list[ConceptNode] = []

                    # 4a. Scan per-paper registered named samples FIRST before generic lexicon!
                    for sample_name, snode in paper_named_samples.get(para.source_id, {}).items():
                        if re.search(rf"(?<![A-Za-z0-9]){re.escape(sample_name)}(?![A-Za-z0-9])", clause):
                            if para.source_id not in snode.source_ids:
                                snode.source_ids.append(para.source_id)
                            sent_materials.append(snode)

                    # Chemical formulas in this clause
                    for m in CHEM_FORMULA_RE.finditer(clause):
                        formula = m.group(0).strip()
                        if len(formula) < 3 or formula in {"KOH", "MPa", "GPa", "Table", "Figure", "Phase"}:
                            continue
                        if not any(ch.isdigit() for ch in formula):
                            continue
                        fnode = _register_node(
                            key=f"chem::{para.source_id}::{formula}",
                            canonical_name=formula,
                            kind=EntityKind.MATERIAL,
                            alias_list=[formula],
                            para=para,
                            quote=clause,
                            stance=clause_stance,
                            extra_attrs={"chemical_formula": formula},
                        )
                        if fnode not in sent_materials:
                            sent_materials.append(fnode)
                        paper_primary_material.setdefault(para.source_id, fnode)

                    # Comparison baseline/control target ("outperforms a bare Co reference electrode")
                    for cm in COMPARISON_TARGET_RE.finditer(clause):
                        target_phrase = re.sub(r"\s+", " ", cm.group(1).strip())
                        tnode = _register_node(
                            key=f"ctrl::{para.source_id}::{target_phrase}",
                            canonical_name=target_phrase,
                            kind=EntityKind.MATERIAL,
                            alias_list=[],
                            para=para,
                            quote=clause,
                            stance=clause_stance,
                            extra_attrs={"role": "comparison_baseline", "source_id": para.source_id},
                        )
                        if tnode not in comparison_targets:
                            comparison_targets.append(tnode)

                    # Fallback to generic MATERIAL_LEXICON ONLY if no named sample or formula matched
                    if not sent_materials:
                        for term in MATERIAL_LEXICON:
                            if _has_word_phrase(term, low_clause):
                                n = _register_node(
                                    key=f"mat::{para.source_id}::{term}",
                                    canonical_name=term,
                                    kind=EntityKind.MATERIAL,
                                    alias_list=[],
                                    para=para,
                                    quote=clause,
                                    stance=clause_stance,
                                )
                                sent_materials.append(n)
                                paper_primary_material.setdefault(para.source_id, n)
                                break

                    # Previously resolved acronyms appearing in this clause
                    for (sid, abbr), anode in resolved_abbr_nodes.items():
                        if sid == para.source_id and re.search(rf"\b{re.escape(abbr)}\b", clause):
                            if anode.entity_kind is EntityKind.METHOD and anode not in sent_methods:
                                sent_methods.append(anode)
                            elif anode.entity_kind is EntityKind.METRIC and anode not in sent_metrics:
                                sent_metrics.append(anode)
                            elif anode.entity_kind is EntityKind.MATERIAL and anode not in sent_materials:
                                sent_materials.append(anode)

                    # Lexicon methods (strict word boundary)
                    for mterm in METHOD_LEXICON:
                        if _has_word_phrase(mterm, low_clause) and not any(mterm in x.canonical_name.lower() for x in sent_methods):
                            n = _register_node(
                                key=f"method::{mterm}",
                                canonical_name=mterm,
                                kind=EntityKind.METHOD,
                                alias_list=[],
                                para=para,
                                quote=clause,
                                stance=clause_stance,
                            )
                            sent_methods.append(n)

                    # Grounded method part_of (e.g., pbe functional --part_of--> Density Functional Theory)
                    for sub_m, parent_m in METHOD_PART_RULES:
                        child_node = next((x for x in sent_methods if sub_m in x.canonical_name.lower()), None)
                        parent_node = next((x for x in sent_methods if parent_m in x.canonical_name.lower()), None)
                        if child_node is not None and parent_node is not None and child_node.node_id != parent_node.node_id:
                            self._add_edge(
                                graph, child_node.node_id, PredicateKind.PART_OF, parent_node.node_id,
                                cond, "not_reported", para.source_id, PolarityKind.NEUTRAL,
                                CertaintyKind.HIGH, clause_stance, False, "", clause_anchor,
                            )

                    # Lexicon metrics (strict word boundary)
                    for met in METRIC_LEXICON:
                        if _has_word_phrase(met, low_clause) and not any(met in x.canonical_name.lower() for x in sent_metrics):
                            n = _register_node(
                                key=f"metric::{para.source_id}::{met}",
                                canonical_name=met,
                                kind=EntityKind.METRIC,
                                alias_list=[],
                                para=para,
                                quote=clause,
                                stance=clause_stance,
                            )
                            sent_metrics.append(n)

                    # Cited researchers in literature-review clauses (et al. intact!)
                    cited_nodes: list[ConceptNode] = []
                    for cm in CITED_AUTHOR_RE.finditer(clause):
                        cname = cm.group(1).strip()
                        cnode = _register_node(
                            key=f"cited::{cname}",
                            canonical_name=cname,
                            kind=EntityKind.RESEARCHER,
                            alias_list=[],
                            para=para,
                            quote=clause,
                            stance=StanceKind.CITED_OTHER_WORK,
                            extra_attrs={"citation_type": "other_work"},
                        )
                        cited_nodes.append(cnode)

                    subj = sent_materials[0] if sent_materials else paper_primary_material.get(para.source_id)
                    if subj is not None:
                        # Material -> Comparison Baseline (STRICTLY Material -> Material for OUTPERFORMS!)
                        for target_mat in comparison_targets:
                            if target_mat.node_id == subj.node_id:
                                continue
                            pred = PredicateKind.OUTPERFORMS if any(c in low_clause for c in OUTPERFORM_CUES) else PredicateKind.COMPARES
                            self._add_edge(
                                graph, subj.node_id, pred, target_mat.node_id,
                                cond, dose, para.source_id, PolarityKind.PROMOTES,
                                CertaintyKind.HIGH if clause_stance is StanceKind.REPORTED else CertaintyKind.MODERATE,
                                clause_stance, False, "", clause_anchor,
                            )

                        # Formula / co-sample link (e.g., NaNi0.4Fe0.2Mn0.4O2 --part_of--> NFM-O3)
                        for other_mat in sent_materials[1:3]:
                            if other_mat.node_id == subj.node_id or other_mat in comparison_targets:
                                continue
                            self._add_edge(
                                graph, other_mat.node_id, PredicateKind.PART_OF, subj.node_id,
                                cond, "not_reported", para.source_id, PolarityKind.NEUTRAL,
                                CertaintyKind.HIGH, clause_stance, False, "", clause_anchor,
                            )

                        # Material -> Method (USES)
                        for meth in sent_methods[:3]:
                            self._add_edge(
                                graph, subj.node_id, PredicateKind.USES, meth.node_id,
                                cond, dose, para.source_id, PolarityKind.NEUTRAL,
                                CertaintyKind.HIGH if clause_stance is StanceKind.REPORTED else CertaintyKind.MODERATE,
                                clause_stance, False, "", clause_anchor,
                            )

                        # Material -> Metric (NEVER OUTPERFORMS! Only MEASURES / PROMOTES / INHIBITS)
                        for met in sent_metrics[:3]:
                            if any(c in low_clause for c in INHIBIT_CUES):
                                pred = PredicateKind.INHIBITS
                                pol = PolarityKind.INHIBITS
                            elif any(c in low_clause for c in PROMOTE_CUES) or any(c in low_clause for c in OUTPERFORM_CUES):
                                pred = PredicateKind.MEASURES
                                pol = PolarityKind.PROMOTES
                            else:
                                pred = PredicateKind.MEASURES
                                pol = PolarityKind.NEUTRAL

                            self._add_edge(
                                graph, subj.node_id, pred, met.node_id,
                                cond, dose, para.source_id, pol,
                                CertaintyKind.HIGH if (clause_stance is StanceKind.REPORTED and dose != "not_reported") else CertaintyKind.MODERATE,
                                clause_stance, has_conflict, conflict_note, clause_anchor,
                            )

                        # Condition-reversal node & edge when contrast clause inhibits metric
                        if has_conflict and sent_metrics:
                            cond_node = _register_node(
                                key=f"cond::{para.source_id}::{para.paragraph_id}",
                                canonical_name=f"ConditionShift[{cond[:44]}]",
                                kind=EntityKind.CONDITION,
                                alias_list=[],
                                para=para,
                                quote=clause,
                                stance=clause_stance,
                            )
                            self._add_edge(
                                graph, sent_metrics[0].node_id, PredicateKind.CONDITION_DEPENDENT_ON, cond_node.node_id,
                                cond, dose, para.source_id, PolarityKind.INHIBITS,
                                CertaintyKind.HIGH, clause_stance, True, conflict_note, clause_anchor,
                            )

                    # Link cited review claims explicitly to cited author & target material
                    if clause_stance is StanceKind.CITED_OTHER_WORK and subj is not None:
                        conc_node = _register_node(
                            key=f"cited_claim::{para.source_id}::{para.paragraph_id}",
                            canonical_name=f"CitedReviewClaim[{para.paragraph_id}]",
                            kind=EntityKind.CONCLUSION,
                            alias_list=[],
                            para=para,
                            quote=clause,
                            stance=StanceKind.CITED_OTHER_WORK,
                        )
                        cite_note = (
                            "外部综述/前人文献转述，不作为本论文直接实验证据。"
                            if zh
                            else "Literature paraphrase from external review; distinct from primary experimental findings."
                        )
                        self._add_edge(
                            graph, conc_node.node_id, PredicateKind.COMPARES, subj.node_id,
                            cond, dose, para.source_id, PolarityKind.NEUTRAL,
                            CertaintyKind.LOW, StanceKind.CITED_OTHER_WORK, False, cite_note, clause_anchor,
                        )
                        for cnode in cited_nodes:
                            self._add_edge(
                                graph, cnode.node_id, PredicateKind.SUPPORTS, conc_node.node_id,
                                cond, "not_reported", para.source_id, PolarityKind.NEUTRAL,
                                CertaintyKind.LOW, StanceKind.CITED_OTHER_WORK, False, cite_note, clause_anchor,
                            )

        # Link paper author researcher nodes to their paper's primary material
        for node in list(graph.nodes):
            if node.entity_kind is EntityKind.RESEARCHER and node.epistemic_stance is StanceKind.REPORTED and node.source_ids:
                target = paper_primary_material.get(node.source_ids[0])
                if target is not None and node.provenance:
                    self._add_edge(
                        graph, node.node_id, PredicateKind.EVALUATES_ON, target.node_id,
                        "paper_authorship", "not_reported", node.source_ids[0],
                        PolarityKind.NEUTRAL, CertaintyKind.HIGH, StanceKind.REPORTED, False, "", node.provenance[0],
                    )

        # Cross-paper conservative alignment for repeated generic method names without acronym defs
        method_groups: dict[str, list[ConceptNode]] = defaultdict(list)
        for node in graph.nodes:
            if node.entity_kind is EntityKind.METHOD and len(set(node.source_ids)) >= 2:
                already = any(node.node_id in a.node_ids for a in graph.alignments)
                if not already:
                    method_groups[node.canonical_name.lower()].append(node)
        for mname, mnodes in sorted(method_groups.items()):
            node = mnodes[0]
            sids_sorted = sorted(set(node.source_ids))
            graph.alignments.append(
                AlignmentRecord(
                    group_key=deterministic_hash_id("aln", f"generic_method:{mname}"),
                    surface_term=node.canonical_name,
                    outcome=AlignmentOutcome.MERGED_CONCEPT_ONLY,
                    node_ids=[node.node_id],
                    rationale=(
                        f"通用科研方法术语 '{node.canonical_name}' 在独立论文 {'、'.join(sids_sorted)} 中共同出现，仅在概念层对齐。"
                        if zh
                        else f"Shared generic scientific method term '{node.canonical_name}' appears across independent papers {sids_sorted}."
                    ),
                    non_merge_boundary=(
                        "仅对齐通用方法概念；两篇论文的实验参数、物理样品与测试体系分别绑定在各自具象化关系边上，严禁混并。"
                        if zh
                        else "Aligned at concept level only; experimental parameters, samples, and setups remain paper-scoped on reified edges."
                    ),
                    evidence=list(node.provenance[:4]),
                )
            )

    @staticmethod
    def _add_edge(
        graph: GraphBundle,
        subject_id: str,
        predicate: PredicateKind,
        object_id: str,
        condition: str,
        dose: str,
        sample_scope: str,
        polarity: PolarityKind,
        certainty: CertaintyKind,
        stance: StanceKind,
        source_conflict: bool,
        conflict_note: str,
        anchor: EvidenceAnchor,
    ) -> None:
        if subject_id == object_id:
            return
        eid = deterministic_hash_id(
            "rel",
            f"{subject_id}|{predicate.value}|{object_id}|{sample_scope}|{anchor.locator}|{polarity.value}",
        )
        if any(e.edge_id == eid for e in graph.edges):
            return
        graph.edges.append(
            ReifiedEdge(
                edge_id=eid,
                subject_id=subject_id,
                predicate=predicate,
                object_id=object_id,
                direction="directed",
                condition=condition,
                dose_or_parameter=dose,
                sample_scope=sample_scope,
                polarity=polarity,
                certainty=certainty,
                epistemic_stance=stance,
                source_conflict=source_conflict,
                conflict_note=conflict_note,
                evidence=[anchor],
            )
        )

    def _adopt_agent_overlay(
        self,
        corpus: CorpusBundle,
        graph: GraphBundle,
        overlay: dict[str, Any],
    ) -> None:
        """Adopt DeepSeek agent reasoning cleanly without replacing it with empty stubs."""
        graph.agent_adopted = True
        default_sid = next(iter(corpus.papers.keys()), "paper_1")
        default_loc = corpus.paragraphs[0].paragraph_id if corpus.paragraphs else "P001"
        lkind = LocatorKind.PDF_PAGE_LINE if corpus.has_real_pdf else LocatorKind.JATS_PARAGRAPH_ID

        def _parse_ev_list(raw_ev: Any) -> list[EvidenceAnchor]:
            anchors: list[EvidenceAnchor] = []
            items = raw_ev if isinstance(raw_ev, list) else ([raw_ev] if isinstance(raw_ev, dict) else [])
            for ev in items:
                if not isinstance(ev, dict):
                    continue
                sid = str(ev.get("source_id") or default_sid).strip()
                loc = str(ev.get("paragraph_id") or ev.get("locator") or default_loc).strip()
                quote = str(ev.get("verbatim_quote") or ev.get("quote") or "").strip()
                pdf_p = ev.get("pdf_page") if corpus.has_real_pdf and isinstance(ev.get("pdf_page"), int) else None
                anchors.append(
                    EvidenceAnchor(
                        source_id=sid,
                        locator=loc,
                        locator_kind=lkind,
                        verbatim_quote=quote,
                        pdf_page=pdf_p,
                        verified=False,
                        match_mode="pending_verify",
                    )
                )
            return anchors

        existing_ids = {n.node_id for n in graph.nodes}
        for raw_n in overlay.get("nodes") or overlay.get("entities") or []:
            if not isinstance(raw_n, dict):
                continue
            cname = str(raw_n.get("canonical_name") or raw_n.get("name") or "").strip()
            if not cname:
                continue
            nid = str(
                raw_n.get("node_id") or raw_n.get("id") or raw_n.get("entity_id")
                or deterministic_hash_id("ent", f"agent:{cname}")
            ).strip()
            if nid in existing_ids:
                continue
            raw_type = str(raw_n.get("entity_type") or raw_n.get("type") or "Material").strip()
            try:
                ekind = EntityKind(raw_type)
            except ValueError:
                ekind = next(
                    (ek for ek in EntityKind if ek.value.lower() == raw_type.lower()),
                    _guess_entity_kind(cname, ""),
                )
            try:
                stance = StanceKind(str(raw_n.get("epistemic_stance") or raw_n.get("epistemic_status") or "reported").lower())
            except ValueError:
                stance = StanceKind.REPORTED
            anchors = _parse_ev_list(raw_n.get("provenance") or raw_n.get("evidence"))
            sids = [str(s) for s in (raw_n.get("source_ids") or []) if str(s).strip()]
            if not sids and raw_n.get("source_id"):
                sids = [str(raw_n["source_id"]).strip()]
            if not sids:
                sids = sorted({a.source_id for a in anchors}) or [default_sid]
            extra_attrs = dict(raw_n.get("attributes")) if isinstance(raw_n.get("attributes"), dict) else {}
            if raw_n.get("doi"):
                extra_attrs["source_doi"] = str(raw_n["doi"]).strip()
            graph.nodes.append(
                ConceptNode(
                    node_id=nid,
                    canonical_name=cname,
                    entity_kind=ekind,
                    ontology_domain=str(raw_n.get("ontology_domain") or classify_ontology_domain(ekind, cname)),
                    aliases=[str(a) for a in (raw_n.get("aliases") or []) if str(a).strip()],
                    source_ids=sids,
                    epistemic_stance=stance,
                    provenance=anchors,
                    attributes={"authored_by": "agent_overlay", **extra_attrs},
                )
            )
            existing_ids.add(nid)

        existing_eids = {e.edge_id for e in graph.edges}
        for raw_e in overlay.get("edges") or overlay.get("relations") or []:
            if not isinstance(raw_e, dict):
                continue
            subj = str(raw_e.get("subject_id") or raw_e.get("source") or raw_e.get("from") or raw_e.get("head") or "").strip()
            obj = str(raw_e.get("object_id") or raw_e.get("target") or raw_e.get("to") or raw_e.get("tail") or "").strip()
            if not subj or not obj:
                continue
            quals = raw_e.get("qualifiers") if isinstance(raw_e.get("qualifiers"), dict) else raw_e
            raw_pred = str(raw_e.get("predicate") or raw_e.get("relation") or "uses").lower().strip()
            if raw_pred == "measured_by":
                raw_pred = "measures"
            try:
                pred = PredicateKind(raw_pred)
            except ValueError:
                pred = PredicateKind.USES
            try:
                pol = PolarityKind(str(quals.get("polarity") or "neutral").lower())
            except ValueError:
                pol = PolarityKind.NEUTRAL
            try:
                cert = CertaintyKind(str(quals.get("certainty") or "moderate").lower())
            except ValueError:
                cert = CertaintyKind.MODERATE
            try:
                stance = StanceKind(str(quals.get("epistemic_stance") or quals.get("epistemic_status") or "reported").lower())
            except ValueError:
                stance = StanceKind.REPORTED
            eid = str(raw_e.get("edge_id") or raw_e.get("id") or deterministic_hash_id("rel", f"agent:{subj}|{pred.value}|{obj}")).strip()
            if eid in existing_eids:
                continue
            graph.edges.append(
                ReifiedEdge(
                    edge_id=eid,
                    subject_id=subj,
                    predicate=pred,
                    object_id=obj,
                    direction=str(raw_e.get("direction") or "directed"),
                    condition=str(quals.get("condition") or quals.get("conditions") or "agent_specified"),
                    dose_or_parameter=str(quals.get("dose_or_parameter") or quals.get("dose") or "not_reported"),
                    sample_scope=str(quals.get("sample_scope") or raw_e.get("source_id") or default_sid),
                    polarity=pol,
                    certainty=cert,
                    epistemic_stance=stance,
                    source_conflict=bool(quals.get("source_conflict", False)),
                    conflict_note=str(quals.get("conflict_note") or ""),
                    evidence=_parse_ev_list(raw_e.get("evidence")),
                )
            )
            existing_eids.add(eid)

        for raw_a in overlay.get("alignments") or overlay.get("alias_alignments") or overlay.get("alias_groups") or []:
            if not isinstance(raw_a, dict):
                continue
            raw_dec = str(raw_a.get("decision") or raw_a.get("outcome") or "merged_concept_only").lower().strip()
            if raw_dec == "conservative_concept_only":
                raw_dec = "merged_concept_only"
            try:
                out = AlignmentOutcome(raw_dec)
            except ValueError:
                out = AlignmentOutcome.MERGED_CONCEPT_ONLY
            surf = str(raw_a.get("surface_term") or raw_a.get("canonical_label") or raw_a.get("canonical") or "").strip()
            graph.alignments.append(
                AlignmentRecord(
                    group_key=str(raw_a.get("group_key") or raw_a.get("alignment_id") or deterministic_hash_id("aln", surf or "term")),
                    surface_term=surf,
                    outcome=out,
                    node_ids=[str(x) for x in (raw_a.get("node_ids") or raw_a.get("members") or [])],
                    rationale=str(raw_a.get("rationale") or raw_a.get("merge_basis") or ""),
                    non_merge_boundary=str(raw_a.get("non_merge_boundary") or "Concept-level alignment only; paper-scoped conditions preserved."),
                    evidence=_parse_ev_list(raw_a.get("evidence")),
                )
            )

        for raw_cf in overlay.get("conflicts") or overlay.get("non_merged_conflicts") or []:
            if not isinstance(raw_cf, dict):
                continue
            evs = _parse_ev_list(raw_cf.get("evidence"))
            cf_kind = str(raw_cf.get("kind") or "homonym").strip()
            cf_items = [str(x) for x in (raw_cf.get("items") or []) if str(x).strip()]
            cf_reason = str(raw_cf.get("reason") or raw_cf.get("detail") or "Preserved unmerged conflict.").strip()
            graph.conflicts.append({
                "conflict_id": str(raw_cf.get("conflict_id") or deterministic_hash_id("cnf", cf_reason)),
                "kind": cf_kind,
                "items": cf_items,
                "reason": cf_reason,
                "must_not_merge": bool(raw_cf.get("must_not_merge", True)),
                "evidence": [a.to_dict() for a in evs],
            })

        all_raw_queries = list(overlay.get("queries") or []) + list(overlay.get("answers") or []) + list(corpus.requested_queries or [])
        for raw_q in all_raw_queries:
            if not isinstance(raw_q, dict):
                continue
            q_title = str(raw_q.get("title") or raw_q.get("question") or raw_q.get("query") or "Agent Query").strip()
            q_spec = str(raw_q.get("query_spec") or raw_q.get("query") or raw_q.get("question") or q_title).strip()
            q_terms = [str(t) for t in (raw_q.get("terms") or []) if str(t).strip()]
            graph.queries.append(
                QueryAnswer(
                    query_id=str(raw_q.get("query_id") or raw_q.get("id") or deterministic_hash_id("q", q_title)),
                    title=q_title,
                    query_spec=q_spec,
                    status=str(raw_q.get("status") or raw_q.get("answer_status") or "answered"),
                    summary=str(raw_q.get("summary") or raw_q.get("answer") or raw_q.get("result") or ""),
                    matched_node_ids=[str(x) for x in (raw_q.get("matched_node_ids") or [])],
                    matched_edge_ids=[str(x) for x in (raw_q.get("matched_edge_ids") or [])],
                    evidence=_parse_ev_list(raw_q.get("evidence")),
                    undetermined_notes=[str(x) for x in (raw_q.get("undetermined_notes") or [])],
                    terms=q_terms,
                )
            )

        for raw_c in overlay.get("claims") or []:
            if isinstance(raw_c, dict) and str(raw_c.get("text") or "").strip():
                evs = _parse_ev_list(raw_c.get("evidence"))
                graph.claims.append({
                    "claim_id": str(raw_c.get("claim_id") or deterministic_hash_id("clm", str(raw_c["text"]))),
                    "text": str(raw_c["text"]).strip(),
                    "kind": str(raw_c.get("kind") or "reported"),
                    "source_id": evs[0].source_id if evs else default_sid,
                    "location": evs[0].locator if evs else default_loc,
                    "evidence": [a.to_dict() for a in evs],
                })

        for raw_u in overlay.get("uncertainties") or overlay.get("uncertainty") or []:
            if isinstance(raw_u, dict) and str(raw_u.get("item") or raw_u.get("detail") or "").strip():
                graph.uncertainties.append(
                    UncertaintyRecord(
                        kind=str(raw_u.get("kind") or "agent_uncertainty"),
                        item=str(raw_u.get("item") or "unspecified"),
                        detail=str(raw_u.get("detail") or ""),
                        resolution=str(raw_u.get("resolution") or "Recorded for manual verification."),
                        source_ids=[str(s) for s in (raw_u.get("source_ids") or [])],
                        locators=[str(l) for l in (raw_u.get("locators") or [])],
                    )
                )

        if isinstance(overlay.get("contract_fields"), dict):
            accepted_cf: dict[str, Any] = {}
            for k, v in overlay["contract_fields"].items():
                if v is None or v == "" or v == [] or v == {}:
                    graph.rejected_agent_entries.append({
                        "kind": "judgement_field_empty",
                        "item": str(k),
                        "detail": f"Agent contract_fields['{k}'] was null or empty and rejected.",
                        "resolution": "Kept grounded deterministic value instead.",
                    })
                    continue
                accepted_cf[str(k)] = v
            graph.agent_contract_fields = accepted_cf

        raw_deliv = overlay.get("deliverable")
        if isinstance(raw_deliv, str) and raw_deliv.strip():
            graph.agent_deliverable = raw_deliv.strip()
        elif isinstance(raw_deliv, dict) and raw_deliv:
            graph.agent_deliverable = raw_deliv
        elif isinstance(overlay.get("summary"), str) and overlay["summary"].strip():
            graph.agent_deliverable = overlay["summary"].strip()

    @staticmethod
    def build_claims_summary(graph: GraphBundle, prefer_zh: bool = False) -> None:
        node_lookup = {n.node_id: n for n in graph.nodes}
        seen_texts = {c.get("text", "") for c in graph.claims}
        pred_zh: dict[PredicateKind, str] = {
            PredicateKind.OUTPERFORMS: "优于",
            PredicateKind.COMPARES: "比较/涉及",
            PredicateKind.USES: "采用方法",
            PredicateKind.MEASURES: "实测指标",
            PredicateKind.PROMOTES: "促进",
            PredicateKind.INHIBITS: "受抑制/下降于",
            PredicateKind.CONDITION_DEPENDENT_ON: "显著依赖于条件",
            PredicateKind.SUPPORTS: "提出/转述",
            PredicateKind.CONTRADICTS: "矛盾于",
        }
        stance_zh: dict[StanceKind, str] = {
            StanceKind.REPORTED: "作者实测",
            StanceKind.CITED_OTHER_WORK: "他人综述转述",
            StanceKind.INFERRED: "推测性表述",
        }
        # Prioritize outperforms / inhibits / condition_dependent / measures before uses
        priority = {
            PredicateKind.OUTPERFORMS: 0,
            PredicateKind.INHIBITS: 1,
            PredicateKind.CONDITION_DEPENDENT_ON: 2,
            PredicateKind.MEASURES: 3,
            PredicateKind.COMPARES: 4,
            PredicateKind.SUPPORTS: 5,
            PredicateKind.USES: 6,
        }
        ordered_edges = sorted(graph.edges, key=lambda e: priority.get(e.predicate, 9))
        for edge in ordered_edges:
            if edge.predicate in {PredicateKind.IS_A, PredicateKind.PART_OF, PredicateKind.EVALUATES_ON}:
                continue
            subj = node_lookup.get(edge.subject_id)
            obj = node_lookup.get(edge.object_id)
            if subj is None or obj is None or not edge.evidence:
                continue
            ev = edge.evidence[0]
            if prefer_zh:
                p_lbl = pred_zh.get(edge.predicate, edge.predicate.value)
                s_lbl = stance_zh.get(edge.epistemic_stance, edge.epistemic_stance.value)
                val_part = f"；量值：{edge.dose_or_parameter}" if edge.dose_or_parameter != "not_reported" else ""
                if edge.predicate is PredicateKind.INHIBITS and obj.entity_kind is EntityKind.METRIC:
                    text = (
                        f"【{ev.source_id}@{ev.locator}·{s_lbl}】{subj.canonical_name} 的 {obj.canonical_name} 显著下降/受抑制"
                        f"（条件：{edge.condition}{val_part}）。"
                    )
                else:
                    text = (
                        f"【{ev.source_id}@{ev.locator}·{s_lbl}】{subj.canonical_name} {p_lbl} {obj.canonical_name}"
                        f"（条件：{edge.condition}{val_part}）。"
                    )
            else:
                text = (
                    f"[{ev.source_id}@{ev.locator}] {subj.canonical_name} --{edge.predicate.value}({edge.polarity.value})--> "
                    f"{obj.canonical_name} [condition={edge.condition}; value={edge.dose_or_parameter}]"
                )
            if text in seen_texts:
                continue
            seen_texts.add(text)
            graph.claims.append({
                "claim_id": deterministic_hash_id("clm", edge.edge_id),
                "text": text,
                "kind": edge.epistemic_stance.value,
                "source_id": ev.source_id,
                "location": ev.locator,
                "evidence": [ev.to_dict()],
            })


def load_optional_json(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8-sig"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
