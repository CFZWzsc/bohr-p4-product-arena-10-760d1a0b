"""Core immutable domain types, controlled vocabularies, and pure helper utilities."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import re
from typing import Any

RESULT_BYTE_LIMIT = 22_528
MAX_QUOTE_CHARS = 300


class LocatorKind(str, Enum):
    JATS_PARAGRAPH = "jats_paragraph_id"
    PDF_PAGE = "pdf_page"
    TEXT_PARAGRAPH = "text_paragraph_id"


class StanceKind(str, Enum):
    REPORTED = "reported"
    CITED_OTHER = "cited_other_work"
    INFERRED = "inferred"


class ConflictType(str, Enum):
    HOMONYM = "homonym"
    CONDITION_MISMATCH = "condition_mismatch"
    SOURCE_CONFLICT = "source_conflict"
    COOCCURRENCE = "cooccurrence_not_causal"


class ContractSlot(str, Enum):
    CASE_ID = "case_id"
    STATUS = "status"
    STATUS_REASON = "status_reason"
    RESULT = "result"
    CLAIMS = "claims"
    EVIDENCE = "evidence"
    UNCERTAINTIES = "uncertainties"
    COVERAGE = "coverage"
    CHANGE_LOG = "change_log"
    GRAPH = "graph"
    QUERIES = "queries"
    ANSWERS = "answers"
    SUMMARY = "summary"
    GENERIC = "generic"


ALLOWED_ENTITY_TYPES: frozenset[str] = frozenset(
    {"researcher", "material", "method", "task", "metric", "finding"}
)
ALLOWED_RELATIONS: frozenset[str] = frozenset(
    {"uses", "evaluates", "compares", "outperforms", "supports", "contradicts", "measured_by", "depends_on"}
)
DEFAULT_STATUS_ENUM: tuple[str, ...] = (
    "answered",
    "partial",
    "insufficient_evidence",
    "input_error",
)


@dataclass(frozen=True, slots=True)
class ContractFieldSpec:
    name: str
    slot: ContractSlot
    raw_spec: Any
    expected_path: str | None = None


@dataclass(frozen=True, slots=True)
class FormulaTag:
    source_id: str
    file_name: str
    paragraph_id: str
    raw_markup: str
    plain_text: str


@dataclass(frozen=True, slots=True)
class TextPassage:
    source_id: str
    file_name: str
    paragraph_id: str
    section: str
    text: str
    is_mirror: bool = False
    locator_mode: LocatorKind = LocatorKind.TEXT_PARAGRAPH
    has_formula_hint: bool = False
    has_cited_cue: bool = False
    has_condition_cue: bool = False


@dataclass(frozen=True, slots=True)
class PaperUnit:
    source_id: str
    role: str
    doi: str
    title: str
    authors: tuple[str, ...]
    license_id: str
    manifest_hash: str
    canonical_files: tuple[str, ...]
    mirror_files: tuple[str, ...]
    locator_mode: LocatorKind
    passage_count: int


@dataclass(frozen=True, slots=True)
class MirrorLink:
    mirror_file: str
    canonical_file: str
    source_id: str
    overlap_ratio: float


@dataclass(frozen=True, slots=True)
class AbbrSignal:
    abbreviation: str
    kind: str  # "consistent_concept" | "homonym_collision"
    expansions_by_source: dict[str, tuple[str, ...]]
    guidance: str


@dataclass(frozen=True, slots=True)
class CorpusSnapshot:
    case_id: str
    task_instruction: str
    input_exists: bool
    case_valid: bool
    has_pdf: bool
    has_jats_xml: bool
    locator_mode: LocatorKind
    allowed_statuses: tuple[str, ...]
    contract_fields: tuple[ContractFieldSpec, ...]
    papers: tuple[PaperUnit, ...]
    passages: tuple[TextPassage, ...]
    mirrors: tuple[MirrorLink, ...]
    formula_tags: tuple[FormulaTag, ...]
    abbr_signals: tuple[AbbrSignal, ...]
    files_read: tuple[str, ...]
    unreadable_files: tuple[str, ...]
    root_metadata_bound_source: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class QuoteCheckOutcome:
    status: str  # "exact" | "realigned" | "unverified"
    source_id: str
    paragraph_id: str
    original_quote: str
    verified_quote: str
    similarity: float


@dataclass(frozen=True, slots=True)
class AuditNotice:
    code: str
    severity: str  # "info" | "warning" | "autofix"
    target: str
    detail: str


_WS_RE = re.compile(r"\s+")
_ALNUM_CJK_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def compact_whitespace(text: str) -> str:
    return _WS_RE.sub(" ", str(text or "")).strip()


def fold_for_match(text: str) -> str:
    cleaned = str(text or "").replace("\u3000", " ").replace("\u00a0", " ")
    return _WS_RE.sub("", cleaned).lower()


def content_digest(text: str, length: int = 16) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:length]


def tokenize_terms(text: str) -> set[str]:
    return set(_ALNUM_CJK_RE.findall(str(text or "").lower()))


def classify_contract_slot(field_name: str) -> ContractSlot:
    low = field_name.strip().lower()
    if low in {"case_id", "case_identifier", "case_identifiers"}:
        return ContractSlot.CASE_ID
    if low in {"status", "state", "answer_status", "run_status"}:
        return ContractSlot.STATUS
    if "status_reason" in low:
        return ContractSlot.STATUS_REASON
    if "change" in low or "modification" in low or "provenance_and_changes" in low or low.endswith("_log"):
        return ContractSlot.CHANGE_LOG
    if "coverage" in low or "scope" in low:
        return ContractSlot.COVERAGE
    if any(tok in low for tok in ("uncertain", "conflict", "limit", "open_question", "human_review", "boundary", "gap")):
        return ContractSlot.UNCERTAINTIES
    if any(tok in low for tok in ("claim", "assertion", "finding", "conclusion")):
        return ContractSlot.CLAIMS
    if any(tok in low for tok in ("evidence", "provenance", "anchor", "locator", "citation", "sources")):
        return ContractSlot.EVIDENCE
    if any(tok in low for tok in ("query", "queries")):
        return ContractSlot.QUERIES
    if any(tok in low for tok in ("graph", "triple", "node", "entity", "edge")):
        return ContractSlot.GRAPH
    if any(tok in low for tok in ("answer", "qa")):
        return ContractSlot.ANSWERS
    if any(tok in low for tok in ("result", "deliverable", "report", "output")):
        return ContractSlot.RESULT
    if any(tok in low for tok in ("summary", "overview", "abstract")):
        return ContractSlot.SUMMARY
    return ContractSlot.GENERIC


def extract_allowed_statuses(contract_fields: tuple[ContractFieldSpec, ...]) -> tuple[str, ...]:
    for spec in contract_fields:
        if spec.slot is not ContractSlot.STATUS:
            continue
        raw = spec.raw_spec
        if isinstance(raw, dict):
            enum_vals = raw.get("enum") or raw.get("values") or raw.get("allowed")
            if isinstance(enum_vals, list) and enum_vals:
                parsed = tuple(str(v).strip() for v in enum_vals if str(v).strip())
                if parsed:
                    return parsed
            raw = raw.get("description") or raw.get("value") or ""
        if isinstance(raw, str):
            chunks = [c.strip(" `'\"[]()") for c in re.split(r"[|/,;，；]", raw) if c.strip()]
            known = tuple(
                c for c in chunks
                if re.fullmatch(r"[a-z][a-z0-9_\-]{1,32}", c)
                and c in {
                    "answered", "partial", "insufficient_evidence", "input_error",
                    "complete", "completed", "success", "unsupported", "failed",
                    "cannot_determine", "refused",
                }
            )
            if len(known) >= 2:
                return known
    return DEFAULT_STATUS_ENUM
