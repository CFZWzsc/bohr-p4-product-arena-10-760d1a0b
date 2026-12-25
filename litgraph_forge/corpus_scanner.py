"""Multi-paper corpus scanner with source isolation, JATS/PDF ingestion, and homonym analysis."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as StdXml
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterator

sys.dont_write_bytecode = True

# Gate-C: Optional third-party parsers strictly guarded via try/except ImportError
try:
    from lxml import etree as LxmlEtree  # type: ignore
except ImportError:
    LxmlEtree = None

try:
    import fitz as PyMuPdf  # type: ignore
except ImportError:
    PyMuPdf = None

try:
    import pdfplumber as PdfPlumber  # type: ignore
except ImportError:
    PdfPlumber = None

try:
    import pypdf as PyPdf  # type: ignore
except ImportError:
    PyPdf = None


_WS_CLEAN_RE = re.compile(r"[\s\u00a0\u3000\ufeff]+")
_MATERIAL_SUFFIXES = frozenset({".json", ".jsonl", ".xml", ".md", ".txt", ".pdf", ".csv", ".tsv", ".html"})
_META_SKIP_NAMES = frozenset({"case.json", "task.md", "task.txt", "readme.md"})
_EN_TERM_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9\-/ ]{3,70}?)\s*\(([A-Z][A-Za-z0-9\-]{1,10})\)")
_ZH_TERM_RE = re.compile(r"([\u4e00-\u9fff]{2,18})\s*[（(]([A-Z][A-Za-z0-9\-]{1,10})[）)]")
_STOP_ACRONYMS = frozenset(
    {"ID", "DOI", "XML", "PDF", "JSON", "CSV", "TSV", "URL", "HTTP", "HTTPS", "CC", "BY", "FIG", "EQ", "SD", "SE", "SI", "US"}
)
_NOISE_PREFIX_RE = re.compile(
    r"^(?:(?:we|this|the|a|an|our|their|these|those|using|use|uses|apply|applies|applied|evaluate|evaluates|report|reports|reported|in|on|of|for|to|by|with|from|via|and|or|as|is|are|was|were|into|over|under|compact|novel|two|both)\s+)+",
    re.I,
)
_FORMULA_HINT_RE = re.compile(
    r"(?:[=≤≥±×÷∑∫ΔλμσρΩηαβγ]|_[A-Za-z0-9]+|\^[A-Za-z0-9\-]+|\b(?:pH|RHE|TOF|FE|MAE|RMSE|MAP)\s*=|\b\d+(?:\.\d+)?\s*(?:kJ/mol|eV|mV|V|nm|μm|mm|K|°C|MPa|kPa|atm|bar|mM|μM|M|%|h\^-1|s\^-1|mA\s*cm)\b)"
)
_CONDITION_RE = re.compile(
    r"(?:\bn\s*=\s*\d+|\bpH\s*=?\s*\d+(?:\.\d+)?|\b\d+(?:\.\d+)?\s*(?:K|°C|nm|atm|bar|MPa|kPa|mM|μM|M\b|V\s+vs\.?\s+RHE|mV|mA\s*cm(?:-2|\^-2)?|h\b|hours?|min\b|wt%|at%))",
    re.I,
)


class LocatorScheme(str, Enum):
    JATS_PARAGRAPH = "jats_paragraph_id"
    PDF_PAGE = "pdf_page"
    MIXED_JATS_PDF = "mixed_jats_and_pdf"
    TEXT_PARAGRAPH = "text_paragraph_id"


@dataclass(slots=True)
class SegmentRecord:
    source_id: str
    paragraph_id: str
    file_name: str
    text: str
    locator_scheme: LocatorScheme = LocatorScheme.JATS_PARAGRAPH
    section: str = ""
    page_num: int | None = None
    has_formula: bool = False
    jats_markup: str = ""

    def to_brief_entry(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "source_id": self.source_id,
            "paragraph_id": self.paragraph_id,
            "file": self.file_name,
            "text": self.text,
        }
        if self.section:
            entry["section"] = self.section
        if self.page_num is not None:
            entry["pdf_page"] = self.page_num
        if self.has_formula:
            entry["has_formula"] = True
        if self.jats_markup:
            entry["jats_markup"] = self.jats_markup[:280]
        return entry


@dataclass(slots=True)
class PaperRecord:
    source_id: str
    doi: str = ""
    title: str = ""
    authors: list[str] = field(default_factory=list)
    license_str: str = ""
    source_hash: str = ""
    canonical_files: list[str] = field(default_factory=list)
    mirror_files: list[str] = field(default_factory=list)
    segments: list[SegmentRecord] = field(default_factory=list)
    term_definitions: dict[str, list[str]] = field(default_factory=dict)
    formula_ids: list[str] = field(default_factory=list)
    experimental_conditions: list[str] = field(default_factory=list)

    def header_summary(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "doi": self.doi,
            "title": self.title,
            "authors": list(self.authors),
            "license": self.license_str,
            "source_hash": self.source_hash,
            "canonical_files": sorted(set(self.canonical_files)),
            "duplicate_format_mirrors": sorted(set(self.mirror_files)),
            "segment_count": len(self.segments),
            "paragraph_ids": [s.paragraph_id for s in self.segments[:24]],
            "term_definitions": self.term_definitions,
            "formula_paragraph_ids": self.formula_ids[:20],
            "experimental_conditions": self.experimental_conditions[:18],
        }


@dataclass(slots=True)
class ContractSpec:
    case_id: str
    instruction: str
    required_fields: dict[str, Any]
    path_outputs: dict[str, str]
    allowed_statuses: tuple[str, ...]
    status_map: dict[str, str]

    def export_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "task_instruction": self.instruction,
            "required_root_keys": list(self.required_fields.keys()),
            "field_specs": self.required_fields,
            "path_outputs": self.path_outputs,
            "allowed_statuses": list(self.allowed_statuses),
            "status_roles": dict(self.status_map),
        }


@dataclass(slots=True)
class CorpusBundle:
    input_dir: str
    contract: ContractSpec
    papers: list[PaperRecord]
    duplicate_mirrors: list[dict[str, Any]]
    alias_candidates: list[dict[str, Any]]
    homonym_alerts: list[dict[str, Any]]
    jats_formulas: dict[str, str]
    unreadable_pdfs: list[str]
    has_pdf: bool
    has_jats: bool
    locator_scheme: LocatorScheme
    raw_file_count: int

    @property
    def active_paper_count(self) -> int:
        return sum(1 for p in self.papers if p.segments)

    def iter_segments(self) -> Iterator[SegmentRecord]:
        for paper in self.papers:
            yield from paper.segments

    def locator_policy_zh(self) -> str:
        match self.locator_scheme:
            case LocatorScheme.PDF_PAGE:
                return "语料包含可读 PDF 文本层，请引用实际抽取的 [Page N] 页码及原文短引。"
            case LocatorScheme.MIXED_JATS_PDF:
                return "语料同时包含 JATS 与 PDF：JATS 论文仅用 paragraph_id，PDF 论文用 [Page N]，不得混用。"
            case LocatorScheme.JATS_PARAGRAPH:
                return "本语料不含 PDF 文件，所有证据必须引用真实 JATS paragraph_id，严禁捏造 Page 1 或第 1 页。"
            case _:
                return "本语料为结构化/纯文本段落，请引用实际段落编号，严禁编造 PDF 页码。"

    def export_brief(self) -> dict[str, Any]:
        return {
            "schema": "litgraph-corpus-brief/2.0",
            "contract": self.contract.export_dict(),
            "overview": {
                "raw_material_files": self.raw_file_count,
                "independent_paper_count": self.active_paper_count,
                "has_pdf": self.has_pdf,
                "has_jats": self.has_jats,
                "unreadable_or_scanned_pdfs": self.unreadable_pdfs,
                "locator_scheme": self.locator_scheme.value,
                "locator_policy": self.locator_policy_zh(),
                "total_segments": sum(len(p.segments) for p in self.papers),
            },
            "isolation_rules": [
                "每篇独立论文保持独立的 source_id、DOI、作者与实验条件；清单根层 DOI/title/authors 仅归第一篇，严禁复制到第二篇。",
                "同篇论文的多格式副本（如 JSON 与 Markdown 镜像）已在 duplicate_format_mirrors 中去重，绝不计为跨篇证据。",
                "相同通用术语不代表两篇使用了相同物理样品、催化剂载体、模型实例或测试条件；同名异物必须保留在 conflicts 中不得合并。",
            ],
            "papers": [p.header_summary() for p in self.papers],
            "duplicate_format_mirrors": self.duplicate_mirrors,
            "cross_paper_alias_candidates": self.alias_candidates,
            "homonym_conflict_alerts": self.homonym_alerts,
            "jats_formula_cross_check": self.jats_formulas,
            "segments_by_paper": {
                p.source_id: [s.to_brief_entry() for s in p.segments] for p in self.papers
            },
        }


def strip_ws(text: Any) -> str:
    return _WS_CLEAN_RE.sub("", str(text or ""))


def read_text_utf8(path: Path | str) -> str:
    return Path(path).read_text(encoding="utf-8-sig", errors="replace")


def safe_load_json(path: Path | str) -> Any:
    target = Path(path)
    if not target.is_file():
        return None
    try:
        content = target.read_text(encoding="utf-8-sig", errors="replace").strip()
        return json.loads(content) if content else None
    except Exception:
        return None


def write_json_atomic(path: Path | str, payload: Any, *, compact: bool = False) -> int:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    rendered = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if compact
        else json.dumps(payload, ensure_ascii=False, indent=2)
    ) + "\n"
    staging = dest.with_name(f"{dest.name}.staging")
    staging.write_text(rendered, encoding="utf-8", newline="\n")
    os.replace(staging, dest)
    return len(rendered.encode("utf-8"))


class CorpusScanner:
    """Scans input materials into strictly provenance-isolated PaperRecords."""

    def __init__(self, input_dir: Path | str, case_override: Path | None = None) -> None:
        self.input_dir = Path(input_dir)
        self.case_override = case_override

    def scan(self, work_dir: Path | None = None) -> CorpusBundle:
        contract = self._read_contract_spec()
        if not self.input_dir.is_dir():
            empty_bundle = CorpusBundle(
                input_dir=str(self.input_dir),
                contract=contract,
                papers=[],
                duplicate_mirrors=[],
                alias_candidates=[],
                homonym_alerts=[],
                jats_formulas={},
                unreadable_pdfs=[],
                has_pdf=False,
                has_jats=False,
                locator_scheme=LocatorScheme.TEXT_PARAGRAPH,
                raw_file_count=0,
            )
            if work_dir is not None:
                self._persist_work_artifacts(work_dir, empty_bundle)
            return empty_bundle

        material_paths = self._collect_materials()
        manifest_rows, root_paper1_meta = self._read_manifest(material_paths)

        registry: dict[str, PaperRecord] = {}
        filename_to_sid: dict[str, str] = {}
        for row in manifest_rows:
            sid = row["source_id"]
            registry[sid] = PaperRecord(
                source_id=sid,
                doi=row["doi"],
                title=row["title"],
                authors=row["authors"],
                license_str=row["license"],
                source_hash=row["source_hash"],
                canonical_files=list(row["files"]),
            )
            for fname in row["files"]:
                filename_to_sid[fname.lower()] = sid

        # Bind manifest root DOI/title/authors ONLY to the first paper (never Paper 2+)
        if root_paper1_meta and registry:
            first_paper = next(iter(registry.values()))
            if not first_paper.doi and root_paper1_meta.get("doi"):
                first_paper.doi = str(root_paper1_meta["doi"])
            if not first_paper.title and root_paper1_meta.get("title"):
                first_paper.title = str(root_paper1_meta["title"])
            if not first_paper.authors and root_paper1_meta.get("authors"):
                first_paper.authors = list(root_paper1_meta["authors"])

        has_pdf = False
        has_jats = False
        unreadable_pdfs: list[str] = []
        jats_formulas: dict[str, str] = {}
        extracted_docs: list[dict[str, Any]] = []

        for fpath in material_paths:
            low = fpath.name.lower()
            if "manifest" in low and fpath.suffix.lower() == ".json":
                continue

            ext = fpath.suffix.lower()
            hint_sid = filename_to_sid.get(low, "")
            match ext:
                case ".pdf":
                    has_pdf = True
                    segs, scanned = self._ingest_pdf(fpath, hint_sid or fpath.stem)
                    if scanned:
                        unreadable_pdfs.append(fpath.name)
                    extracted_docs.append({"name": fpath.name, "kind": "pdf", "segments": segs, "meta": {}})
                case ".xml":
                    has_jats = True
                    segs, fmap = self._ingest_jats_xml(fpath, hint_sid)
                    jats_formulas.update(fmap)
                    extracted_docs.append({"name": fpath.name, "kind": "jats", "segments": segs, "meta": {}})
                case ".json":
                    segs, meta = self._ingest_json(fpath, hint_sid)
                    if any(s.locator_scheme == LocatorScheme.JATS_PARAGRAPH for s in segs):
                        has_jats = True
                    extracted_docs.append({"name": fpath.name, "kind": "json", "segments": segs, "meta": meta})
                case ".txt" if self._is_jats_markup(fpath):
                    has_jats = True
                    segs, fmap = self._ingest_jats_xml(fpath, hint_sid)
                    jats_formulas.update(fmap)
                    extracted_docs.append({"name": fpath.name, "kind": "jats", "segments": segs, "meta": {}})
                case _:
                    segs = self._ingest_text(fpath, hint_sid or fpath.stem)
                    extracted_docs.append({"name": fpath.name, "kind": "text", "segments": segs, "meta": {}})

        # Deterministic ingestion order: primary JSON -> secondary JSON -> other JSON -> PDF -> JATS -> combined material.json -> text/MD mirrors
        extracted_docs.sort(key=self._ingest_rank)

        fp_index: dict[str, set[str]] = {}
        duplicate_mirrors: list[dict[str, Any]] = []

        for doc in extracted_docs:
            fname = doc["name"]
            low = fname.lower()
            segs: list[SegmentRecord] = doc["segments"]
            if not segs:
                continue

            # Combined material.json index spanning multiple explicit source_ids
            explicit_sids = {s.source_id for s in segs if s.source_id and s.source_id != fname and s.source_id != "material"}
            if low == "material.json" and len(explicit_sids) >= 2:
                self._fold_combined_material(segs, registry, fp_index)
                continue

            owner_sid = self._pick_owner_sid(doc, filename_to_sid, registry)
            doc_fps = self._segment_hashes(segs)

            # Deduplicate same-paper alternate formats (e.g., primary-mirror.md vs primary-material.json)
            dup_sid, overlap = self._detect_mirror_owner(doc_fps, fp_index)
            if dup_sid is not None and doc["kind"] != "jats":
                owner = registry[dup_sid]
                if fname not in owner.mirror_files:
                    owner.mirror_files.append(fname)
                if fname in owner.canonical_files and len(owner.canonical_files) > 1:
                    owner.canonical_files = [x for x in owner.canonical_files if x != fname]
                duplicate_mirrors.append(
                    {
                        "canonical_source_id": dup_sid,
                        "mirror_file": fname,
                        "text_overlap_ratio": round(overlap, 3),
                        "counts_as_cross_paper_evidence": False,
                        "explanation": "该文件与已登记论文文本高度重合，判定为同篇多格式副本（如 JSON/Markdown 镜像），不计为跨篇独立证据。",
                    }
                )
                continue

            if owner_sid not in registry:
                m = doc["meta"]
                registry[owner_sid] = PaperRecord(
                    source_id=owner_sid,
                    doi=str(m.get("doi") or ""),
                    title=str(m.get("title") or ""),
                    authors=list(m.get("authors") or []),
                    license_str=str(m.get("license") or ""),
                )
            paper = registry[owner_sid]
            m = doc["meta"]
            if not paper.doi and m.get("doi"):
                paper.doi = str(m["doi"])
            if not paper.title and m.get("title"):
                paper.title = str(m["title"])
            if not paper.authors and m.get("authors"):
                paper.authors = list(m["authors"])
            if fname not in paper.canonical_files:
                paper.canonical_files.append(fname)

            seen_text_keys = {strip_ws(s.text)[:120].lower() for s in paper.segments}
            seen_pids = {s.paragraph_id for s in paper.segments}
            for seg in segs:
                seg.source_id = owner_sid
                tkey = strip_ws(seg.text)[:120].lower()
                if doc["kind"] == "jats" and tkey in seen_text_keys:
                    # Attach JATS formula markup onto matching existing paragraph
                    if seg.jats_markup:
                        for existing_s in paper.segments:
                            if strip_ws(existing_s.text)[:120].lower() == tkey and not existing_s.jats_markup:
                                existing_s.jats_markup = seg.jats_markup
                                existing_s.has_formula = True
                    continue
                if seg.paragraph_id in seen_pids and tkey in seen_text_keys:
                    continue
                seen_pids.add(seg.paragraph_id)
                seen_text_keys.add(tkey)
                paper.segments.append(seg)

            fp_index.setdefault(owner_sid, set()).update(doc_fps)

        active_papers = [p for p in registry.values() if p.segments or p.canonical_files]
        for paper in active_papers:
            self._extract_paper_signals(paper)

        aliases, homonyms = self._compare_cross_paper_acronyms(active_papers)
        scheme = self._resolve_locator_scheme(has_pdf, has_jats, active_papers)

        bundle = CorpusBundle(
            input_dir=str(self.input_dir),
            contract=contract,
            papers=active_papers,
            duplicate_mirrors=duplicate_mirrors,
            alias_candidates=aliases,
            homonym_alerts=homonyms,
            jats_formulas=jats_formulas,
            unreadable_pdfs=unreadable_pdfs,
            has_pdf=has_pdf,
            has_jats=has_jats,
            locator_scheme=scheme,
            raw_file_count=len(material_paths),
        )
        if work_dir is not None:
            self._persist_work_artifacts(work_dir, bundle)
        return bundle

    def _persist_work_artifacts(self, work_dir: Path, bundle: CorpusBundle) -> None:
        work_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(work_dir / "corpus_brief.json", bundle.export_brief())
        (work_dir / "corpus_dossier.md").write_text(self._render_chinese_dossier(bundle), encoding="utf-8", newline="\n")

    @staticmethod
    def _render_chinese_dossier(bundle: CorpusBundle) -> str:
        c = bundle.contract
        lines = [
            f"# 多篇文献知识图谱语料盘点（{c.case_id}）",
            "",
            "## 1. 运行时契约要求",
            f"- `case_id`: `{c.case_id}`",
            f"- 必填根字段: `{list(c.required_fields.keys())}`",
            f"- 允许 `status` 枚举: `{list(c.allowed_statuses)}`（可读语料完整作答优先映射为 `{c.status_map['positive']}`）",
            f"- 独立论文篇数: `{bundle.active_paper_count}` | 定位规范: `{bundle.locator_scheme.value}`",
            f"- 定位要求: {bundle.locator_policy_zh()}",
        ]
        if c.path_outputs:
            lines.append(f"- 契约声明路径交付物: `{c.path_outputs}`")
        if bundle.duplicate_mirrors:
            lines.extend(["", "## 2. 同篇多格式去重（不计跨篇证据）"])
            for dm in bundle.duplicate_mirrors:
                lines.append(
                    f"- `{dm['mirror_file']}` 为 `{dm['canonical_source_id']}` 的同篇副本（重合率 {dm['text_overlap_ratio']}），严禁作为第二篇独立证据。"
                )
        if bundle.alias_candidates or bundle.homonym_alerts:
            lines.extend(["", "## 3. 跨篇术语对齐候选与同名异物预警"])
            for al in bundle.alias_candidates:
                lines.append(
                    f"- [候选概念对齐] `{al['abbreviation']}` = `{al['shared_expansion']}`（涉及 {[o['source_id'] for o in al['occurrences']]}）：仅可在概念层记录对齐依据，不得强行合并不同物理样品/模型实例/测试条件。"
                )
            for hm in bundle.homonym_alerts:
                lines.append(
                    f"- [同名异物严禁合并] `{hm['abbreviation']}` 在不同论文中含义不同（`{hm['conflicting_expansions']}`）：必须建立独立节点并记入 `conflicts`（`kind=\"homonym\"`）。"
                )
        if bundle.jats_formulas:
            lines.extend(["", "## 4. JATS 原始公式核对片段"])
            for pid, markup in list(bundle.jats_formulas.items())[:12]:
                lines.append(f"- `{pid}`: `{markup}`")

        lines.extend(["", "## 5. 独立论文正文段落（引用 quote 必须逐字取自下方文本）"])
        char_budget = 14000
        emitted = 0
        for p in bundle.papers:
            lines.extend(
                [
                    "",
                    f"### 论文 `{p.source_id}` | DOI: `{p.doi or '未报告'}` | 标题: {p.title or '未报告'}",
                    f"- 作者: {', '.join(p.authors) if p.authors else '未报告'} | 许可: `{p.license_str or '未报告'}` | 主文件: `{p.canonical_files}`",
                ]
            )
            if p.experimental_conditions:
                lines.append(f"- 实验条件线索: `{', '.join(p.experimental_conditions[:12])}`")
            for seg in p.segments:
                row = f"- `[{seg.paragraph_id}]` ({seg.section or seg.file_name}): {seg.text}"
                if emitted + len(row) > char_budget:
                    lines.append("- （后续段落详见 `/app/work/corpus_brief.json` 与 `/input/` 原文文件）")
                    break
                lines.append(row)
                emitted += len(row)
        return "\n".join(lines) + "\n"

    def _read_contract_spec(self) -> ContractSpec:
        case_file = self.case_override if (self.case_override and self.case_override.is_file()) else (self.input_dir / "case.json")
        if not case_file.is_file() and self.input_dir.is_dir():
            for cand in sorted(self.input_dir.rglob("case.json")):
                case_file = cand
                break
        raw = safe_load_json(case_file) if case_file.is_file() else None
        obj = raw if isinstance(raw, dict) else {}

        case_id = str(obj.get("case_id") or "").strip() or "unspecified-case"
        instruction = str(obj.get("task_instruction") or obj.get("instruction") or "").strip()
        if not instruction and self.input_dir.is_dir():
            tmd = self.input_dir / "task.md"
            if tmd.is_file():
                instruction = read_text_utf8(tmd).strip()[:1400]

        contract_raw = obj.get("output_contract")
        fields: dict[str, Any] = {}
        if isinstance(contract_raw, dict):
            fields = dict(contract_raw)
        elif isinstance(contract_raw, list):
            for entry in contract_raw:
                if isinstance(entry, str) and entry.strip():
                    fields[entry.strip()] = "string"
                elif isinstance(entry, dict) and entry.get("name"):
                    fields[str(entry["name"]).strip()] = entry

        path_outputs: dict[str, str] = {}
        for k, v in fields.items():
            if isinstance(v, dict) and str(v.get("type") or "").lower() == "path" and v.get("value"):
                path_outputs[k] = str(v["value"]).strip()

        allowed, role_map = self._parse_status_contract(fields.get("status"))
        return ContractSpec(
            case_id=case_id,
            instruction=instruction,
            required_fields=fields,
            path_outputs=path_outputs,
            allowed_statuses=allowed,
            status_map=role_map,
        )

    @staticmethod
    def _parse_status_contract(status_spec: Any) -> tuple[tuple[str, ...], dict[str, str]]:
        fallback = ("answered", "partial", "insufficient_evidence", "input_error")
        extracted: list[str] = []
        if isinstance(status_spec, dict) and isinstance(status_spec.get("enum"), list):
            extracted = [str(x).strip() for x in status_spec["enum"] if str(x).strip()]
        elif isinstance(status_spec, str):
            if "|" in status_spec:
                parts = [re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "", p.strip()) for p in status_spec.split("|")]
                extracted = [p for p in parts if p and len(p) <= 32]
            elif "/" in status_spec:
                parts = [re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "", p.strip()) for p in status_spec.split("/")]
                cand = [p for p in parts if p and len(p) <= 28 and re.fullmatch(r"[A-Za-z0-9_\-]+", p)]
                if len(cand) >= 2:
                    extracted = cand

        enum_vals = tuple(extracted) if len(extracted) >= 2 else fallback
        lower_idx = {v.lower(): v for v in enum_vals}

        def _choose(options: tuple[str, ...], default_val: str) -> str:
            for opt in options:
                if opt in lower_idx:
                    return lower_idx[opt]
            return default_val

        pos = _choose(("answered", "success", "complete", "completed", "ok", "成功"), enum_vals[0])
        part = _choose(("partial", "partially_answered", "degraded", "部分完成"), enum_vals[min(1, len(enum_vals) - 1)])
        ins = _choose(("insufficient_evidence", "cannot_determine", "undetermined", "unable", "无法判断"), part)
        err = _choose(("input_error", "refuse", "refused", "failed", "error", "拒答"), ins)
        return enum_vals, {"positive": pos, "partial": part, "insufficient": ins, "error": err}

    def _collect_materials(self) -> list[Path]:
        files: list[Path] = []
        for candidate in sorted(self.input_dir.rglob("*")):
            if not candidate.is_file():
                continue
            low = candidate.name.lower()
            if low in _META_SKIP_NAMES or low.startswith("agent_judgement"):
                continue
            if candidate.suffix.lower() in _MATERIAL_SUFFIXES:
                files.append(candidate)
        return files

    def _read_manifest(self, files: list[Path]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        mpath = next((p for p in files if "manifest" in p.name.lower() and p.suffix.lower() == ".json"), None)
        if mpath is None:
            return [], {}
        obj = safe_load_json(mpath)
        if not isinstance(obj, (dict, list)):
            return [], {}

        root_meta: dict[str, Any] = {}
        entries: list[Any] = []
        if isinstance(obj, list):
            entries = obj
        else:
            if any(obj.get(k) for k in ("doi", "title", "authors")):
                root_meta = {
                    "doi": obj.get("doi") or "",
                    "title": obj.get("title") or "",
                    "authors": obj.get("authors") if isinstance(obj.get("authors"), list) else [],
                }
            for key in ("papers", "documents", "sources", "corpus", "entries", "items", "materials"):
                if isinstance(obj.get(key), list):
                    entries = obj[key]
                    break
            if not entries:
                for key in ("primary", "secondary", "paper_1", "paper_2", "paper1", "paper2"):
                    if isinstance(obj.get(key), dict):
                        row = dict(obj[key])
                        row.setdefault("source_id", key)
                        entries.append(row)

        normalized: list[dict[str, Any]] = []
        for idx, item in enumerate(entries):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("source_id") or item.get("paper_id") or item.get("id") or f"paper_{idx + 1}").strip()
            bound_files: list[str] = []
            for fk in ("file", "path", "filename", "source_file", "material_file", "xml_file"):
                fv = item.get(fk)
                if isinstance(fv, str) and fv.strip():
                    bound_files.append(Path(fv.strip()).name)
            if isinstance(item.get("files"), list):
                for fv in item["files"]:
                    if isinstance(fv, str) and fv.strip():
                        bound_files.append(Path(fv.strip()).name)
                    elif isinstance(fv, dict) and fv.get("path"):
                        bound_files.append(Path(str(fv["path"])).name)
            authors = item.get("authors") or []
            if isinstance(authors, str):
                authors = [authors]
            normalized.append(
                {
                    "source_id": sid,
                    "doi": str(item.get("doi") or "").strip(),
                    "title": str(item.get("title") or "").strip(),
                    "authors": [str(a).strip() for a in authors if str(a).strip()],
                    "license": str(item.get("license") or "").strip(),
                    "source_hash": str(item.get("source_hash") or item.get("sha256") or item.get("hash") or "").strip(),
                    "files": sorted(set(bound_files)),
                }
            )
        return normalized, root_meta

    @staticmethod
    def _is_jats_markup(path: Path) -> bool:
        try:
            head = path.read_text(encoding="utf-8-sig", errors="replace").lstrip()[:180]
        except OSError:
            return False
        return head.startswith("<?xml") or head.startswith("<article") or "<article-title" in head

    def _ingest_jats_xml(self, path: Path, default_sid: str) -> tuple[list[SegmentRecord], dict[str, str]]:
        text_raw = read_text_utf8(path)
        root = None
        if LxmlEtree is not None:
            try:
                root = LxmlEtree.fromstring(text_raw.encode("utf-8"), parser=LxmlEtree.XMLParser(recover=True))
            except Exception:
                root = None
        if root is None:
            try:
                root = StdXml.fromstring(text_raw)
            except Exception:
                return [], {}

        segments: list[SegmentRecord] = []
        formula_lookup: dict[str, str] = {}
        sec_idx = 0
        p_idx = 0
        sid = default_sid or path.stem

        for elem in root.iter():
            tag = elem.tag.rsplit("}", 1)[-1].lower() if isinstance(elem.tag, str) else ""
            if tag == "sec":
                sec_idx += 1
            if tag not in {"p", "article-title", "caption"}:
                continue
            flat = re.sub(r"\s+", " ", "".join(elem.itertext())).strip()
            if len(flat) < 10:
                continue
            p_idx += 1
            pid = str(
                elem.attrib.get("id")
                or elem.attrib.get("{http://www.w3.org/XML/1998/namespace}id")
                or f"jats-{tag}-{p_idx:03d}"
            ).strip()
            child_tags = {c.tag.rsplit("}", 1)[-1].lower() for c in elem.iter() if isinstance(c.tag, str)}
            formula_present = bool(child_tags & {"inline-formula", "disp-formula", "tex-math", "math", "sub", "sup"})
            markup = ""
            if formula_present:
                try:
                    markup = (
                        LxmlEtree.tostring(elem, encoding="unicode")
                        if LxmlEtree is not None and not isinstance(elem, StdXml.Element)
                        else StdXml.tostring(elem, encoding="unicode")
                    )
                    markup = re.sub(r"\s+", " ", markup).strip()[:360]
                except Exception:
                    markup = ""
                if markup:
                    formula_lookup[pid] = markup
            segments.append(
                SegmentRecord(
                    source_id=sid,
                    paragraph_id=pid,
                    file_name=path.name,
                    text=flat,
                    locator_scheme=LocatorScheme.JATS_PARAGRAPH,
                    section=f"sec-{sec_idx}" if sec_idx else "",
                    has_formula=formula_present or bool(_FORMULA_HINT_RE.search(flat)),
                    jats_markup=markup[:280],
                )
            )
        return segments, formula_lookup

    def _ingest_json(self, path: Path, default_sid: str) -> tuple[list[SegmentRecord], dict[str, Any]]:
        payload = safe_load_json(path)
        meta: dict[str, Any] = {}
        if payload is None:
            return [], meta

        if isinstance(payload, dict):
            for mk in ("doi", "title", "license"):
                if payload.get(mk):
                    meta[mk] = str(payload[mk]).strip()
            if isinstance(payload.get("authors"), list):
                meta["authors"] = [str(a).strip() for a in payload["authors"] if str(a).strip()]
            if not default_sid and payload.get("source_id"):
                default_sid = str(payload["source_id"]).strip()

        segments: list[SegmentRecord] = []
        seen: set[tuple[str, str]] = set()
        counter = 0

        def _walk(node: Any, cur_sid: str, cur_sec: str) -> None:
            nonlocal counter
            if isinstance(node, list):
                for element in node:
                    _walk(element, cur_sid, cur_sec)
                return
            if not isinstance(node, dict):
                return

            sid = str(node.get("source_id") or node.get("paper_id") or node.get("doc_id") or cur_sid).strip() or cur_sid
            sec = str(node.get("section") or node.get("section_title") or node.get("sec_id") or cur_sec).strip()
            raw_txt = node.get("text") or node.get("content") or node.get("body")
            has_children = any(isinstance(node.get(k), list) for k in ("paragraphs", "sections", "documents", "papers", "items"))
            if isinstance(raw_txt, str) and len(raw_txt.strip()) >= 10 and not has_children:
                counter += 1
                clean = re.sub(r"\s+", " ", raw_txt).strip()
                pid = str(
                    node.get("paragraph_id")
                    or node.get("para_id")
                    or node.get("jats_id")
                    or node.get("p_id")
                    or node.get("id")
                    or f"{path.stem}-p{counter:03d}"
                ).strip()
                sig = (pid, clean[:96])
                if sig not in seen:
                    seen.add(sig)
                    segments.append(
                        SegmentRecord(
                            source_id=sid or path.stem,
                            paragraph_id=pid,
                            file_name=path.name,
                            text=clean,
                            locator_scheme=LocatorScheme.JATS_PARAGRAPH,
                            section=sec,
                            has_formula=bool(_FORMULA_HINT_RE.search(clean)),
                        )
                    )
            for branch in ("papers", "documents", "articles", "sections", "paragraphs", "blocks", "passages", "records", "items"):
                if isinstance(node.get(branch), (list, dict)):
                    _walk(node[branch], sid, sec)

        _walk(payload, default_sid or path.stem, "")
        return segments, meta

    def _ingest_text(self, path: Path, default_sid: str) -> list[SegmentRecord]:
        raw = read_text_utf8(path)
        segments: list[SegmentRecord] = []
        section = ""
        seq = 0
        for chunk in re.split(r"\r?\n\s*\r?\n", raw):
            block = chunk.strip()
            if not block:
                continue
            if block.startswith("#"):
                section = block.lstrip("#").strip()
                continue
            m = re.match(r"^\[([A-Za-z0-9_\-:]+)\]\s+(.+)$", block, re.S)
            seq += 1
            pid = m.group(1).strip() if m else f"{path.stem}-p{seq:03d}"
            body = re.sub(r"\s+", " ", m.group(2) if m else block).strip()
            if len(body) < 10:
                continue
            segments.append(
                SegmentRecord(
                    source_id=default_sid or path.stem,
                    paragraph_id=pid,
                    file_name=path.name,
                    text=body,
                    locator_scheme=LocatorScheme.TEXT_PARAGRAPH,
                    section=section,
                    has_formula=bool(_FORMULA_HINT_RE.search(body)),
                )
            )
        return segments

    def _ingest_pdf(self, path: Path, default_sid: str) -> tuple[list[SegmentRecord], bool]:
        pages: list[tuple[int, str]] = []
        if PyMuPdf is not None:
            try:
                doc = PyMuPdf.open(str(path))
                for idx in range(len(doc)):
                    pg = doc[idx]
                    width = float(pg.rect.width or 600.0)
                    raw_blocks = [
                        (float(b[0]), float(b[1]), float(b[2]), float(b[3]), str(b[4]).strip())
                        for b in (pg.get_text("blocks") or [])
                        if len(b) >= 5 and isinstance(b[4], str) and str(b[4]).strip()
                    ]
                    pages.append((idx + 1, "\n\n".join(self._sort_two_column(raw_blocks, width))))
                doc.close()
            except Exception:
                pages = []

        if not pages and PdfPlumber is not None:
            try:
                with PdfPlumber.open(str(path)) as pdf:
                    pages = [(i, pg.extract_text() or "") for i, pg in enumerate(pdf.pages, start=1)]
            except Exception:
                pages = []

        if not pages and PyPdf is not None:
            try:
                reader = PyPdf.PdfReader(str(path))
                pages = [(i, pg.extract_text() or "") for i, pg in enumerate(reader.pages, start=1)]
            except Exception:
                pages = []

        if not pages and shutil.which("pdftotext"):
            try:
                proc = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=30)
                if proc.returncode == 0 and proc.stdout.strip():
                    pages = [(i, p) for i, p in enumerate(proc.stdout.split("\f"), start=1) if p.strip()]
            except Exception:
                pages = []

        chars_per_page = sum(len(strip_ws(t)) for _, t in pages) / max(len(pages), 1) if pages else 0
        if not pages or chars_per_page < 20:
            return [], True

        segments: list[SegmentRecord] = []
        for pno, txt in pages:
            parts = [re.sub(r"\s+", " ", c).strip() for c in re.split(r"\r?\n\s*\r?\n", txt) if len(c.strip()) >= 12]
            for c_idx, part in enumerate(parts, start=1):
                segments.append(
                    SegmentRecord(
                        source_id=default_sid or path.stem,
                        paragraph_id=f"[Page {pno}]-p{c_idx:02d}",
                        file_name=path.name,
                        text=part,
                        locator_scheme=LocatorScheme.PDF_PAGE,
                        page_num=pno,
                        has_formula=bool(_FORMULA_HINT_RE.search(part)),
                    )
                )
        return segments, False

    @staticmethod
    def _sort_two_column(blocks: list[tuple[float, float, float, float, str]], width: float) -> list[str]:
        if not blocks:
            return []
        mid = width * 0.5
        pad = width * 0.04
        left = [b for b in blocks if b[2] <= mid + pad]
        right = [b for b in blocks if b[0] >= mid - pad]
        wide = [b for b in blocks if b not in left and b not in right]
        if len(left) >= 2 and len(right) >= 2:
            split_y = min(b[1] for b in left + right)
            top = sorted((b for b in wide if b[1] < split_y), key=lambda b: (b[1], b[0]))
            bot = sorted((b for b in wide if b not in top), key=lambda b: (b[1], b[0]))
            seq = top + sorted(left, key=lambda b: (b[1], b[0])) + sorted(right, key=lambda b: (b[1], b[0])) + bot
        else:
            seq = sorted(blocks, key=lambda b: (b[1], b[0]))
        return [b[4] for b in seq]

    @staticmethod
    def _ingest_rank(doc: dict[str, Any]) -> tuple[int, str]:
        nm = doc["name"].lower()
        kind = doc["kind"]
        if "primary" in nm and kind == "json":
            return (0, nm)
        if "secondary" in nm and kind == "json":
            return (1, nm)
        if kind == "json" and nm != "material.json":
            return (2, nm)
        if kind == "pdf":
            return (3, nm)
        if kind == "jats":
            return (4, nm)
        if nm == "material.json":
            return (5, nm)
        return (6, nm)

    @staticmethod
    def _segment_hashes(segs: list[SegmentRecord]) -> set[str]:
        out: set[str] = set()
        for s in segs:
            key = strip_ws(s.text).lower()
            if len(key) >= 16:
                out.add(hashlib.blake2b(key[:160].encode("utf-8"), digest_size=8).hexdigest())
        return out

    @staticmethod
    def _detect_mirror_owner(doc_fps: set[str], fp_index: dict[str, set[str]]) -> tuple[str | None, float]:
        if not doc_fps:
            return None, 0.0
        for sid, ref_fps in fp_index.items():
            denom = min(len(doc_fps), len(ref_fps))
            if denom > 0:
                ratio = len(doc_fps & ref_fps) / float(denom)
                if ratio >= 0.70:
                    return sid, ratio
        return None, 0.0

    @staticmethod
    def _pick_owner_sid(doc: dict[str, Any], filename_to_sid: dict[str, str], registry: dict[str, PaperRecord]) -> str:
        low = doc["name"].lower()
        if low in filename_to_sid:
            return filename_to_sid[low]
        seg_sids = [s.source_id for s in doc["segments"] if s.source_id]
        if seg_sids and seg_sids[0] in registry:
            return seg_sids[0]
        reg_keys = list(registry.keys())
        if "primary" in low and len(reg_keys) >= 1:
            return reg_keys[0]
        if "secondary" in low and len(reg_keys) >= 2:
            return reg_keys[1]
        if seg_sids and seg_sids[0] != doc["name"]:
            return seg_sids[0]
        return Path(doc["name"]).stem

    @staticmethod
    def _fold_combined_material(
        segs: list[SegmentRecord],
        registry: dict[str, PaperRecord],
        fp_index: dict[str, set[str]],
    ) -> None:
        for seg in segs:
            sid = seg.source_id
            paper = registry.setdefault(sid, PaperRecord(source_id=sid))
            seen = {strip_ws(x.text)[:120].lower() for x in paper.segments}
            tkey = strip_ws(seg.text)[:120].lower()
            if tkey not in seen:
                paper.segments.append(seg)
            if len(tkey) >= 16:
                fp_index.setdefault(sid, set()).add(hashlib.blake2b(tkey[:160].encode("utf-8"), digest_size=8).hexdigest())

    def _extract_paper_signals(self, paper: PaperRecord) -> None:
        defs: dict[str, list[str]] = {}
        f_ids: list[str] = []
        conds: list[str] = []

        for seg in paper.segments:
            if seg.has_formula and seg.paragraph_id not in f_ids:
                f_ids.append(seg.paragraph_id)
            for cm in _CONDITION_RE.finditer(seg.text):
                val = cm.group(0).strip()
                if val not in conds:
                    conds.append(val)
            for em in _EN_TERM_RE.finditer(seg.text):
                abbr = em.group(2).strip()
                if abbr.upper() in _STOP_ACRONYMS:
                    continue
                phrase = self._trim_acronym_expansion(em.group(1), abbr)
                if phrase:
                    defs.setdefault(abbr, [])
                    if phrase not in defs[abbr]:
                        defs[abbr].append(phrase)
            for zm in _ZH_TERM_RE.finditer(seg.text):
                abbr = zm.group(2).strip()
                phrase = zm.group(1).strip()
                if abbr.upper() not in _STOP_ACRONYMS and phrase:
                    defs.setdefault(abbr, [])
                    if phrase not in defs[abbr]:
                        defs[abbr].append(phrase)

        paper.term_definitions = defs
        paper.formula_ids = f_ids
        paper.experimental_conditions = conds

    @staticmethod
    def _trim_acronym_expansion(raw_phrase: str, abbr: str) -> str:
        clean = _NOISE_PREFIX_RE.sub("", re.sub(r"\s+", " ", raw_phrase).strip(" ,;:-")).strip(" ,;:-")
        words = clean.split()
        letters = [ch.lower() for ch in abbr if ch.isalpha()]
        if 2 <= len(letters) <= len(words):
            for idx in range(len(words) - len(letters) + 1):
                tail = words[idx:]
                sub = [p for w in tail for p in re.split(r"[\-/]", w) if p]
                if len(sub) == len(letters) and [p[0].lower() for p in sub] == letters:
                    return " ".join(tail)
                if len(tail) == len(letters) and [re.sub(r"[^a-z]", "", w.lower())[:1] for w in tail] == letters:
                    return " ".join(tail)
        return " ".join(words[-max(2, len(letters) + 1):]) if len(words) > 6 else clean

    @staticmethod
    def _compare_cross_paper_acronyms(papers: list[PaperRecord]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for p in papers:
            if not p.segments:
                continue
            for abbr, exps in p.term_definitions.items():
                grouped.setdefault(abbr, []).append({"source_id": p.source_id, "expansions": exps})

        aliases: list[dict[str, Any]] = []
        homonyms: list[dict[str, Any]] = []
        for abbr, occs in sorted(grouped.items()):
            if len(occs) < 2:
                continue
            distinct_exps = sorted({e.lower().strip() for o in occs for e in o["expansions"]})
            if len(distinct_exps) == 1:
                aliases.append(
                    {
                        "abbreviation": abbr,
                        "shared_expansion": distinct_exps[0],
                        "occurrences": occs,
                        "caution": "两篇论文中通用缩写全称一致，可在概念层建立保守对齐并说明依据；但两篇的实验体系、样品或计算参数可能不同，严禁合并数值结论。",
                    }
                )
            else:
                homonyms.append(
                    {
                        "abbreviation": abbr,
                        "conflicting_expansions": distinct_exps,
                        "occurrences": occs,
                        "must_not_merge": True,
                        "policy": "跨篇同名异物冲突：同一缩写在两篇论文指向不同物理/科研概念，必须建独立节点并在 conflicts 中保留未合并记录。",
                    }
                )
        return aliases, homonyms

    @staticmethod
    def _resolve_locator_scheme(has_pdf: bool, has_jats: bool, papers: list[PaperRecord]) -> LocatorScheme:
        if has_pdf and has_jats:
            return LocatorScheme.MIXED_JATS_PDF
        if has_pdf:
            return LocatorScheme.PDF_PAGE
        if has_jats or any(s.locator_scheme == LocatorScheme.JATS_PARAGRAPH for p in papers for s in p.segments):
            return LocatorScheme.JATS_PARAGRAPH
        return LocatorScheme.TEXT_PARAGRAPH
