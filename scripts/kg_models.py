#!/usr/bin/env python3
"""Domain models, ontology typing tables, and dynamic output-contract resolver for LitKG Reified Builder."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class EntityKind(str, Enum):
    MATERIAL = "Material"
    METHOD = "Method"
    METRIC = "Metric"
    TASK = "Task"
    RESEARCHER = "Researcher"
    CONCLUSION = "Conclusion"
    CONDITION = "Condition"
    ONTOLOGY_CLASS = "OntologyClass"


class PredicateKind(str, Enum):
    USES = "uses"
    COMPARES = "compares"
    OUTPERFORMS = "outperforms"
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    PROMOTES = "promotes"
    INHIBITS = "inhibits"
    MEASURES = "measures"
    EVALUATES_ON = "evaluates_on"
    IS_A = "is_a"
    PART_OF = "part_of"
    CONDITION_DEPENDENT_ON = "condition_dependent_on"


class PolarityKind(str, Enum):
    PROMOTES = "promotes"
    INHIBITS = "inhibits"
    NEUTRAL = "neutral"
    NO_SIGNIFICANT_EFFECT = "no_significant_effect"


class CertaintyKind(str, Enum):
    HIGH = "high"
    MODERATE = "moderate"
    LOW = "low"
    UNCERTAIN = "uncertain"


class StanceKind(str, Enum):
    REPORTED = "reported"
    CITED_OTHER_WORK = "cited_other_work"
    INFERRED = "inferred"


class AlignmentOutcome(str, Enum):
    MERGED_CONCEPT_ONLY = "merged_concept_only"
    SEPARATED_HOMONYM = "separated_homonym"
    SEPARATED_SCOPE_BOUNDARY = "separated_scope_boundary"
    SINGLE_PAPER_ONLY = "single_paper_only"


class LocatorKind(str, Enum):
    JATS_PARAGRAPH_ID = "jats_paragraph_id"
    PDF_PAGE_LINE = "pdf_page_line"
    MARKDOWN_SECTION = "markdown_section"
    CSV_ROW = "csv_row"
    TEXT_PARAGRAPH = "text_paragraph"
    BIB_ENTRY = "bib_entry"


TAXONOMIC_PREDICATES: frozenset[str] = frozenset({
    PredicateKind.IS_A.value,
    PredicateKind.PART_OF.value,
})

ONTOLOGY_CUE_TABLE: tuple[tuple[EntityKind, str, tuple[str, ...]], ...] = (
    (
        EntityKind.MATERIAL,
        "ChEBI/MaterialsOntology",
        (
            "oxide", "cathode", "anode", "electrolyte", "alloy", "nitride",
            "carbide", "nasicon", "ceramic", "polymer", "membrane", "catalyst",
            "electrode", "composite", "perovskite", "carbon", "nanoparticle",
            "film", "crystal", "framework", "scaffold", "hydrogel", "buffer",
            "材料", "电极", "电解质", "催化剂", "合金", "薄膜",
        ),
    ),
    (
        EntityKind.METHOD,
        "EDAM/OBI_Method",
        (
            "diffraction", "spectroscopy", "microscopy", "theory", "xrd", "eis",
            "dft", "sem", "tem", "xps", "nmr", "ftir", "raman", "rietveld",
            "simulation", "regression", "assay", "chromatography", "sintering",
            "annealing", "physisorption", "titration", "voltammetry", "model",
            "方法", "表征", "模拟", "测算", "衍射", "阻抗",
        ),
    ),
    (
        EntityKind.METRIC,
        "UO/PATO_Metric",
        (
            "density", "conductivity", "overpotential", "capacity", "retention",
            "efficiency", "barrier", "energy", "diffusion", "surface area",
            "activity", "loading", "impedance", "resistance", "yield", "selectivity",
            "stability", "lifetime", "error", "accuracy", "rate", "voltage",
            "指标", "容量", "电导率", "过电位", "保持率", "比表面积",
        ),
    ),
    (
        EntityKind.TASK,
        "MeSH/ScientificTask",
        (
            "electrolysis", "hydrogenation", "storage", "desalination", "cycling",
            "synthesis", "catalysis", "adsorption", "transport", "intercalation",
            "separation", "diagnosis", "classification", "prediction", "battery",
            "任务", "储能", "催化", "循环", "析氢", "加氢",
        ),
    ),
)

DEFAULT_DOMAIN_BY_KIND: dict[EntityKind, str] = {
    EntityKind.MATERIAL: "ChEBI/MaterialsOntology",
    EntityKind.METHOD: "EDAM/OBI_Method",
    EntityKind.METRIC: "UO/PATO_Metric",
    EntityKind.TASK: "MeSH/ScientificTask",
    EntityKind.RESEARCHER: "PROV/Agent",
    EntityKind.CONCLUSION: "IAO/Claim",
    EntityKind.CONDITION: "OBI/ExperimentalCondition",
    EntityKind.ONTOLOGY_CLASS: "BFO/Class",
}

# Ordered specificity-first contract key semantic routing rules.
# Compound keys (e.g. knowledge_graph, provenance_and_changes, editable_source) precede generic roots.
CONTRACT_SEMANTIC_RULES: tuple[tuple[str, str], ...] = (
    ("provenance_and_changes", "change_log"),
    ("render_and_version_log", "change_log"),
    ("knowledge_graph", "result"),
    ("editable_source", "editable_sources"),
    ("page_evidence_map", "evidence_map"),
    ("evidence_map", "evidence_map"),
    ("content_map", "evidence_map"),
    ("compliance_check", "verification"),
    ("export_check", "verification"),
    ("graph_audit", "verification"),
    ("verification", "verification"),
    ("audit", "verification"),
    ("status_reason", "status_reason"),
    ("answer_status", "status"),
    ("unanswered_parts", "unanswered"),
    ("unanswered", "unanswered"),
    ("undetermined", "unanswered"),
    ("case_identifiers", "case_id"),
    ("case_id", "case_id"),
    ("status", "status"),
    ("state", "status"),
    ("query_result", "queries"),
    ("executed_quer", "queries"),
    ("queries", "queries"),
    ("query", "queries"),
    ("export", "exports"),
    ("artifact", "exports"),
    ("produced_file", "exports"),
    ("citation", "references"),
    ("reference", "references"),
    ("bibliograph", "references"),
    ("evidence", "evidence"),
    ("sources", "evidence"),
    ("source_map", "evidence"),
    ("anchor", "evidence"),
    ("provenance", "evidence"),
    ("locator", "evidence"),
    ("source", "source"),
    ("claim", "claims"),
    ("assertion", "claims"),
    ("conclusion", "claims"),
    ("finding", "claims"),
    ("uncertain", "uncertainties"),
    ("limit", "uncertainties"),
    ("open_question", "uncertainties"),
    ("human_review", "uncertainties"),
    ("human_confirm", "uncertainties"),
    ("conflict", "uncertainties"),
    ("exception", "uncertainties"),
    ("boundar", "uncertainties"),
    ("align", "alignments"),
    ("alias", "alignments"),
    ("entit", "entities"),
    ("node", "entities"),
    ("knowledge", "result"),
    ("relation", "relations"),
    ("edge", "relations"),
    ("triple", "relations"),
    ("answer", "queries"),
    ("qa", "queries"),
    ("question", "questions"),
    ("main_result", "result"),
    ("deliverable", "result"),
    ("report", "result"),
    ("output_text", "result"),
    ("graph", "result"),
    ("result", "result"),
    ("summary", "summary"),
    ("abstract", "summary"),
    ("overview", "summary"),
    ("preserved", "preserved"),
    ("retained", "preserved"),
    ("unchanged", "preserved"),
    ("coverage", "coverage"),
    ("scope", "coverage"),
    ("quality", "quality"),
    ("metric", "quality"),
    ("score", "quality"),
    ("statistic", "quality"),
    ("change", "change_log"),
    ("decision", "change_log"),
    ("modification", "change_log"),
    ("history", "change_log"),
    ("incremental", "change_log"),
    ("log", "change_log"),
    ("glossary", "glossary"),
    ("term", "glossary"),
    ("metadata", "metadata"),
    ("publication_info", "metadata"),
)


def detect_chinese_preference(task_instruction: str, output_contract: Any) -> bool:
    """Return True when the case instructions or contract schema are written in Chinese."""
    if re.search(r"[\u4e00-\u9fff]", task_instruction or ""):
        return True
    if isinstance(output_contract, dict):
        joined = " ".join(f"{k} {v}" for k, v in output_contract.items())
        return bool(re.search(r"[\u4e00-\u9fff]", joined))
    if isinstance(output_contract, list):
        return bool(re.search(r"[\u4e00-\u9fff]", " ".join(str(x) for x in output_contract)))
    return False


def deterministic_hash_id(prefix: str, seed: str, length: int = 8) -> str:
    """Create a reproducible identifier without randomness or wall-clock state."""
    normalized = re.sub(r"\s+", " ", seed.strip().lower()).encode("utf-8")
    digest = hashlib.blake2s(normalized, digest_size=8).hexdigest()[:length]
    return f"{prefix}_{digest}"


def classify_ontology_domain(kind: EntityKind, text: str) -> str:
    """Assign an ontology namespace cue grounded in surface terminology."""
    lowered = text.lower()
    for cue_kind, domain_tag, keywords in ONTOLOGY_CUE_TABLE:
        if cue_kind is kind and any(token in lowered for token in keywords):
            return domain_tag
    return DEFAULT_DOMAIN_BY_KIND.get(kind, "BFO/Entity")


def trim_on_word_boundary(text: str, limit: int) -> str:
    """Trim descriptive prose cleanly on a word/clause boundary with zero ellipsis."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned
    head = cleaned[:limit]
    if " " in head:
        head = head.rsplit(" ", 1)[0].strip(" ,;:-")
    return head or cleaned[:limit].strip()


@dataclass(slots=True)
class PaperMeta:
    source_id: str
    doi: str = ""
    title: str = ""
    authors: list[str] = field(default_factory=list)
    license_name: str = ""
    source_hash: str = ""
    declared_files: list[str] = field(default_factory=list)
    is_primary: bool = False
    metadata_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ParagraphRecord:
    source_id: str
    paragraph_id: str
    section: str
    text: str
    file_origin: str
    locator_kind: LocatorKind = LocatorKind.JATS_PARAGRAPH_ID
    pdf_page: int | None = None

    def key(self) -> tuple[str, str]:
        return (self.source_id, self.paragraph_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "paragraph_id": self.paragraph_id,
            "section": self.section,
            "text": self.text,
            "file_origin": self.file_origin,
            "locator_kind": self.locator_kind.value,
            "pdf_page": self.pdf_page,
        }


@dataclass(slots=True)
class EvidenceAnchor:
    source_id: str
    locator: str
    locator_kind: LocatorKind
    verbatim_quote: str
    pdf_page: int | None = None
    verified: bool = True
    match_mode: str = "exact"

    def to_dict(self, include_quote_alias: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "source_id": self.source_id,
            "paragraph_id": self.locator,
            "locator": self.locator,
            "locator_kind": self.locator_kind.value,
            "pdf_page": self.pdf_page,
            "verbatim_quote": self.verbatim_quote,
            "verified": self.verified,
            "match_mode": self.match_mode,
        }
        if include_quote_alias:
            data["quote"] = self.verbatim_quote
        return data


@dataclass(slots=True)
class ConceptNode:
    node_id: str
    canonical_name: str
    entity_kind: EntityKind
    ontology_domain: str
    aliases: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)
    epistemic_stance: StanceKind = StanceKind.REPORTED
    provenance: list[EvidenceAnchor] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "canonical_name": self.canonical_name,
            "entity_type": self.entity_kind.value,
            "ontology_domain": self.ontology_domain,
            "aliases": self.aliases,
            "source_ids": self.source_ids,
            "epistemic_stance": self.epistemic_stance.value,
            "provenance": [anchor.to_dict() for anchor in self.provenance],
            "attributes": self.attributes,
        }


@dataclass(slots=True)
class ReifiedEdge:
    edge_id: str
    subject_id: str
    predicate: PredicateKind
    object_id: str
    direction: str = "directed"
    condition: str = "unspecified_in_sentence"
    dose_or_parameter: str = "not_reported"
    sample_scope: str = ""
    polarity: PolarityKind = PolarityKind.NEUTRAL
    certainty: CertaintyKind = CertaintyKind.MODERATE
    epistemic_stance: StanceKind = StanceKind.REPORTED
    source_conflict: bool = False
    conflict_note: str = ""
    evidence: list[EvidenceAnchor] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "subject_id": self.subject_id,
            "predicate": self.predicate.value,
            "object_id": self.object_id,
            "direction": self.direction,
            "qualifiers": {
                "condition": self.condition,
                "dose_or_parameter": self.dose_or_parameter,
                "sample_scope": self.sample_scope,
                "polarity": self.polarity.value,
                "certainty": self.certainty.value,
                "epistemic_stance": self.epistemic_stance.value,
                "source_conflict": self.source_conflict,
                "conflict_note": self.conflict_note,
            },
            "evidence": [anchor.to_dict() for anchor in self.evidence],
        }


@dataclass(slots=True)
class AlignmentRecord:
    group_key: str
    surface_term: str
    outcome: AlignmentOutcome
    node_ids: list[str]
    rationale: str
    non_merge_boundary: str
    evidence: list[EvidenceAnchor] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_key": self.group_key,
            "surface_term": self.surface_term,
            "decision": self.outcome.value,
            "node_ids": self.node_ids,
            "rationale": self.rationale,
            "non_merge_boundary": self.non_merge_boundary,
            "evidence": [anchor.to_dict() for anchor in self.evidence],
        }


@dataclass(slots=True)
class QueryAnswer:
    query_id: str
    title: str
    query_spec: str
    status: str
    summary: str
    matched_node_ids: list[str] = field(default_factory=list)
    matched_edge_ids: list[str] = field(default_factory=list)
    evidence: list[EvidenceAnchor] = field(default_factory=list)
    undetermined_notes: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "title": self.title,
            "query_spec": self.query_spec,
            "status": self.status,
            "summary": self.summary,
            "matched_node_ids": self.matched_node_ids,
            "matched_edge_ids": self.matched_edge_ids,
            "evidence": [anchor.to_dict() for anchor in self.evidence],
            "undetermined_notes": self.undetermined_notes,
        }


@dataclass(slots=True)
class FormulaAuditItem:
    source_id: str
    paragraph_id: str
    linearized_expr: str
    xml_verified: bool
    xml_excerpt: str
    note: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class UncertaintyRecord:
    kind: str
    item: str
    detail: str
    resolution: str
    source_ids: list[str] = field(default_factory=list)
    locators: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CorpusBundle:
    case_id: str
    task_instruction: str
    output_contract: dict[str, Any] | list[Any]
    papers: dict[str, PaperMeta] = field(default_factory=dict)
    paragraphs: list[ParagraphRecord] = field(default_factory=list)
    mirror_files: list[dict[str, Any]] = field(default_factory=list)
    formula_checks: list[FormulaAuditItem] = field(default_factory=list)
    missing_artifacts: list[UncertaintyRecord] = field(default_factory=list)
    ingestion_notes: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)
    files_not_read: list[dict[str, str]] = field(default_factory=list)
    requested_queries: list[dict[str, Any]] = field(default_factory=list)
    has_real_pdf: bool = False
    case_missing: bool = False
    case_empty: bool = False
    root_metadata_isolated: bool = True
    prefer_chinese: bool = False

    def paragraph_map(self) -> dict[tuple[str, str], ParagraphRecord]:
        return {p.key(): p for p in self.paragraphs}

    def total_chars(self) -> int:
        return sum(len(p.text) for p in self.paragraphs)


@dataclass(slots=True)
class GraphBundle:
    nodes: list[ConceptNode] = field(default_factory=list)
    edges: list[ReifiedEdge] = field(default_factory=list)
    alignments: list[AlignmentRecord] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    rejected_cooccurrences: list[dict[str, Any]] = field(default_factory=list)
    queries: list[QueryAnswer] = field(default_factory=list)
    uncertainties: list[UncertaintyRecord] = field(default_factory=list)
    claims: list[dict[str, Any]] = field(default_factory=list)
    incremental_log: dict[str, Any] = field(default_factory=dict)
    audit_report: dict[str, Any] = field(default_factory=dict)
    rejected_agent_entries: list[dict[str, Any]] = field(default_factory=list)
    adopted_existing_keys: list[str] = field(default_factory=list)
    agent_adopted: bool = False
    agent_contract_fields: dict[str, Any] = field(default_factory=dict)
    agent_deliverable: str | dict[str, Any] = ""


class ContractResolver:
    """Interprets dict, list-of-str, list-of-dict, and JSON-Schema output_contract forms."""

    POSITIVE_CANDIDATES: tuple[str, ...] = ("answered", "complete", "completed", "ok", "success")
    MISSING_CANDIDATES: tuple[str, ...] = ("input_error", "missing_input", "error", "insufficient_evidence")
    EMPTY_CANDIDATES: tuple[str, ...] = ("insufficient_evidence", "missing_input", "input_error")
    PARTIAL_CANDIDATES: tuple[str, ...] = ("partial", "insufficient_evidence")

    def __init__(self, raw_contract: Any) -> None:
        self.raw_contract = raw_contract
        self.field_specs: dict[str, Any] = self._extract_specs(raw_contract)
        self.fields: dict[str, str] = {k: self._describe_spec(v) for k, v in self.field_specs.items()}
        self.path_outputs: dict[str, str] = self._extract_path_outputs(self.field_specs)
        self.allowed_statuses: tuple[str, ...] = self._parse_status_enum()

    @staticmethod
    def _extract_specs(raw: Any) -> dict[str, Any]:
        default_specs: dict[str, Any] = {
            "case_id": "string",
            "status": "answered|partial|insufficient_evidence|input_error",
            "result": "structured knowledge graph result",
            "claims": "evidence-backed claims",
            "evidence": "verbatim source anchors",
            "uncertainties": "unreported items and conflicts",
        }
        match raw:
            case dict() as mapping if mapping:
                if "properties" in mapping and isinstance(mapping["properties"], dict) and mapping["properties"]:
                    return {str(k): v for k, v in mapping["properties"].items() if str(k).strip()}
                if "required_fields" in mapping and isinstance(mapping["required_fields"], list):
                    return ContractResolver._from_sequence(mapping["required_fields"]) or default_specs
                if "fields" in mapping and isinstance(mapping["fields"], dict) and mapping["fields"]:
                    return {str(k): v for k, v in mapping["fields"].items() if str(k).strip()}
                if "fields" in mapping and isinstance(mapping["fields"], list):
                    return ContractResolver._from_sequence(mapping["fields"]) or default_specs
                return {str(k): v for k, v in mapping.items() if str(k).strip()}
            case list() as seq if seq:
                return ContractResolver._from_sequence(seq) or default_specs
            case _:
                return default_specs

    @staticmethod
    def _from_sequence(seq: list[Any]) -> dict[str, Any]:
        parsed: dict[str, Any] = {}
        for item in seq:
            if isinstance(item, str) and item.strip():
                parsed[item.strip()] = "required"
            elif isinstance(item, dict):
                key = item.get("name") or item.get("key") or item.get("field")
                if key and str(key).strip():
                    parsed[str(key).strip()] = item
        return parsed

    @staticmethod
    def _describe_spec(spec: Any) -> str:
        if isinstance(spec, dict):
            parts = [
                str(spec.get("description") or ""),
                str(spec.get("type") or ""),
                "|".join(str(x) for x in (spec.get("enum") or [])) if isinstance(spec.get("enum"), list) else "",
            ]
            return " ".join(p for p in parts if p).strip() or "required"
        return "" if spec is None else str(spec)

    @staticmethod
    def _extract_path_outputs(specs: dict[str, Any]) -> dict[str, str]:
        paths: dict[str, str] = {}
        for key, spec in specs.items():
            if isinstance(spec, dict) and str(spec.get("type") or "").lower() == "path":
                target = str(spec.get("path") or spec.get("filename") or f"{key}.json").strip()
                if target:
                    paths[key] = target
        return paths

    def _parse_status_enum(self) -> tuple[str, ...]:
        for key in ("status", "answer_status", "state"):
            if key not in self.field_specs:
                continue
            spec = self.field_specs[key]
            if isinstance(spec, dict) and isinstance(spec.get("enum"), list):
                tokens = tuple(str(x).strip() for x in spec["enum"] if str(x).strip())
                if tokens:
                    return tokens
            desc = self.fields.get(key, "")
            if "|" in desc or "/" in desc:
                tokens = [tok.strip().strip("'\"") for tok in re.split(r"[|,/;\s]+", desc) if tok.strip()]
                known = tuple(tok for tok in tokens if re.fullmatch(r"[a-z][a-z0-9_]{1,31}", tok))
                if known:
                    return known
        return ()

    @staticmethod
    def classify_key(key: str) -> str:
        low = (key or "").lower().strip()
        for needle, semantic in CONTRACT_SEMANTIC_RULES:
            if needle in low:
                return semantic
        return "generic"

    def resolve_status(self, state: str) -> str:
        """Select a contract-valid status token for state in {normal, missing, empty, partial}."""
        match state:
            case "normal":
                pool = self.POSITIVE_CANDIDATES
                fallback = "answered"
            case "missing":
                pool = self.MISSING_CANDIDATES
                fallback = "input_error"
            case "empty":
                pool = self.EMPTY_CANDIDATES
                fallback = "insufficient_evidence"
            case _:
                pool = self.PARTIAL_CANDIDATES
                fallback = "partial"
        if self.allowed_statuses:
            for candidate in pool:
                if candidate in self.allowed_statuses:
                    return candidate
            return self.allowed_statuses[0]
        return fallback
