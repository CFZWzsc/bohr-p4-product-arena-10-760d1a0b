#!/usr/bin/env python3
"""Domain models, ontology typing tables, and output-contract rules for LitKG Reified Builder."""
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "paragraph_id": self.locator,
            "locator": self.locator,
            "locator_kind": self.locator_kind.value,
            "pdf_page": self.pdf_page,
            "verbatim_quote": self.verbatim_quote,
            "verified": self.verified,
            "match_mode": self.match_mode,
        }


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
    has_real_pdf: bool = False
    case_missing: bool = False
    case_empty: bool = False
    root_metadata_isolated: bool = True
    prefer_chinese: bool = False

    def paragraph_map(self) -> dict[tuple[str, str], ParagraphRecord]:
        return {p.key(): p for p in self.paragraphs}


@dataclass(slots=True)
class GraphBundle:
    nodes: list[ConceptNode] = field(default_factory=list)
    edges: list[ReifiedEdge] = field(default_factory=list)
    alignments: list[AlignmentRecord] = field(default_factory=list)
    rejected_cooccurrences: list[dict[str, Any]] = field(default_factory=list)
    queries: list[QueryAnswer] = field(default_factory=list)
    uncertainties: list[UncertaintyRecord] = field(default_factory=list)
    claims: list[dict[str, Any]] = field(default_factory=list)
    incremental_log: dict[str, Any] = field(default_factory=dict)
    audit_report: dict[str, Any] = field(default_factory=dict)
    agent_adopted: bool = False
    agent_contract_fields: dict[str, Any] = field(default_factory=dict)
    agent_deliverable: str = ""


class ContractResolver:
    """Interprets arbitrary output_contract shapes and picks compliant status tokens."""

    POSITIVE_CANDIDATES: tuple[str, ...] = ("answered", "complete", "completed", "ok", "success")
    MISSING_CANDIDATES: tuple[str, ...] = ("input_error", "missing_input", "error", "insufficient_evidence")
    EMPTY_CANDIDATES: tuple[str, ...] = ("insufficient_evidence", "missing_input", "input_error")
    PARTIAL_CANDIDATES: tuple[str, ...] = ("partial", "insufficient_evidence")

    def __init__(self, raw_contract: Any) -> None:
        self.raw_contract = raw_contract
        self.fields: dict[str, str] = self._normalize_fields(raw_contract)
        self.allowed_statuses: tuple[str, ...] = self._parse_status_enum()

    @staticmethod
    def _normalize_fields(raw: Any) -> dict[str, str]:
        match raw:
            case dict() as mapping if mapping:
                if "required_fields" in mapping and isinstance(mapping["required_fields"], list):
                    return {str(k): "required" for k in mapping["required_fields"] if str(k).strip()}
                if "fields" in mapping and isinstance(mapping["fields"], dict):
                    return {str(k): str(v) for k, v in mapping["fields"].items()}
                if "fields" in mapping and isinstance(mapping["fields"], list):
                    return {str(k): "required" for k in mapping["fields"] if str(k).strip()}
                return {str(k): str(v) for k, v in mapping.items()}
            case list() as seq if seq:
                return {str(item): "required" for item in seq if str(item).strip()}
            case _:
                return {
                    "case_id": "string",
                    "status": "answered|partial|insufficient_evidence|input_error",
                    "result": "structured knowledge graph result",
                    "claims": "evidence-backed claims",
                    "evidence": "verbatim source anchors",
                    "uncertainties": "unreported items and conflicts",
                }

    def _parse_status_enum(self) -> tuple[str, ...]:
        desc = self.fields.get("status", "")
        if "|" in desc:
            tokens = [tok.strip().strip("'\"") for tok in re.split(r"[|,/;\s]+", desc) if tok.strip()]
            known = tuple(tok for tok in tokens if re.fullmatch(r"[a-z][a-z0-9_]{1,31}", tok))
            if known:
                return known
        return ()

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
