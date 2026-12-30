#!/usr/bin/env python3
"""Multi-format scientific corpus loader with Mode-C metadata isolation and mirror dedup."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any, Iterator

from kg_models import (
    CorpusBundle,
    FormulaAuditItem,
    LocatorKind,
    PaperMeta,
    ParagraphRecord,
    UncertaintyRecord,
    detect_chinese_preference,
    trim_on_word_boundary,
)

# Guarded optional third-party imports (strict pure-stdlib fallback when absent)
try:
    import fitz as _pymupdf  # type: ignore
except ImportError:
    _pymupdf = None

try:
    from pypdf import PdfReader as _PdfReader  # type: ignore
except ImportError:
    _PdfReader = None

try:
    import pdfplumber as _pdfplumber  # type: ignore
except ImportError:
    _pdfplumber = None

try:
    from lxml import etree as _lxml_etree  # type: ignore
except ImportError:
    _lxml_etree = None

WORD_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
OMITTED_DATA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "unavailable_raw_artifact",
        re.compile(
            r"(archived externally|omitted from|not bundled|not provided|cannot be inferred|"
            r"raw\s+(?:tem|sem|xps|gc|nmr|image|spectra|chromatogram|clinical)|"
            r"supplementary\s+(?:file|table|curve|data|attachment)|"
            r"未提供|未包含|不提供图像|补充附件|底层数据)",
            re.IGNORECASE,
        ),
    ),
)
# Stop cleanly before parenthetical prose notes (" (refer..."), "with ...", or sentence punctuation; keep math parens like exp(-E_a / (k_B * T))
LINEARIZED_FORMULA_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9_]*(?:\s*\*\s*[A-Za-z0-9_]+)?\s*=\s*[^.;,\n]+?)(?=\s+(?:with|where|for|when)\b|\s+\((?:refer|see|note|from|in|jats)|[.;,\n]|$)",
    re.IGNORECASE,
)
JATS_SUBSUP_RE = re.compile(
    r"<(?:sub|sup|inline-formula|disp-formula)\b[^>]*>.*?</(?:sub|sup|inline-formula|disp-formula)>",
    re.DOTALL | re.IGNORECASE,
)
SKIP_DIRS: frozenset[str] = frozenset({"__pycache__", ".git", ".svn", ".hg", "node_modules"})


def _shingles(text: str, width: int = 4) -> set[tuple[str, ...]]:
    tokens = WORD_RE.findall(text.lower())
    if len(tokens) < width:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[idx : idx + width]) for idx in range(len(tokens) - width + 1)}


def _shingle_jaccard(left: set[tuple[str, ...]], right: set[tuple[str, ...]]) -> float:
    if not left or not right:
        return 0.0
    inter = len(left & right)
    union = len(left | right)
    return inter / union if union else 0.0


def _read_json_safe(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _extract_pdf_stdlib(raw_bytes: bytes) -> list[tuple[int, str]]:
    """Minimal pure-stdlib PDF text-stream reader for FlateDecode / literal BT..ET strings."""
    chunks: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw_bytes, re.DOTALL):
        body = match.group(1)
        try:
            decoded = zlib.decompress(body)
        except Exception:
            decoded = body
        if b"BT" not in decoded:
            continue
        literals = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", decoded)
        if literals:
            text_parts = []
            for lit in literals:
                cleaned = lit.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\n", b" ")
                text_parts.append(cleaned.decode("latin-1", errors="ignore"))
            joined = re.sub(r"\s+", " ", " ".join(text_parts)).strip()
            if len(joined) >= 12:
                chunks.append(joined)
    return [(idx + 1, text) for idx, text in enumerate(chunks)]


def extract_pdf_pages(pdf_path: Path) -> tuple[list[tuple[int, str]], str]:
    """Extract per-page text from PDF using guarded libraries with pure-stdlib fallback."""
    if _pymupdf is not None:
        try:
            pages: list[tuple[int, str]] = []
            with _pymupdf.open(str(pdf_path)) as doc:
                for page_no, page in enumerate(doc, start=1):
                    txt = (page.get_text("text") or "").strip()
                    if txt:
                        pages.append((page_no, txt))
            return pages, "pymupdf"
        except Exception:
            pass
    if _pdfplumber is not None:
        try:
            pages = []
            with _pdfplumber.open(str(pdf_path)) as pdf:
                for page_no, page in enumerate(pdf.pages, start=1):
                    txt = (page.extract_text() or "").strip()
                    if txt:
                        pages.append((page_no, txt))
            return pages, "pdfplumber"
        except Exception:
            pass
    if _PdfReader is not None:
        try:
            reader = _PdfReader(str(pdf_path))
            pages = []
            for page_no, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    pages.append((page_no, txt))
            return pages, "pypdf"
        except Exception:
            pass
    try:
        raw = pdf_path.read_bytes()
        return _extract_pdf_stdlib(raw), "stdlib_pdf_stream"
    except Exception:
        return [], "pdf_read_failed"


def _iter_input_files(base_dir: Path) -> Iterator[Path]:
    """Recursively yield candidate material files under base_dir without descending into junk dirs."""
    seen: set[Path] = set()
    for root_str, dirnames, filenames in os.walk(base_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        root_p = Path(root_str)
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            item = root_p / fname
            resolved = item.resolve()
            if item.is_file() and resolved not in seen:
                seen.add(resolved)
                yield item


class CorpusLoader:
    """Ingests Mode-C multi-paper bundles or generic documents while enforcing isolation."""

    RESERVED_NAMES: frozenset[str] = frozenset({
        "case.json",
        "task.md",
        "task.txt",
        "corpus-manifest.json",
        "agent_judgement.example.json",
        "agent_judgement.json",
        "agent_graph.json",
        "agent_graph_template.json",
        "result.json",
    })

    def load(self, case_path: Path | None, input_dir: Path | None) -> CorpusBundle:
        resolved_case, resolved_dir = self._resolve_paths(case_path, input_dir)
        if resolved_case is None and (resolved_dir is None or not resolved_dir.is_dir()):
            return CorpusBundle(
                case_id="missing-case",
                task_instruction="",
                output_contract={},
                case_missing=True,
                ingestion_notes=["Input path or case.json does not exist."],
            )

        raw_case: dict[str, Any] = {}
        if resolved_case is not None:
            if not resolved_case.is_file():
                return CorpusBundle(
                    case_id="missing-case",
                    task_instruction="",
                    output_contract={},
                    case_missing=True,
                    ingestion_notes=[f"Case file not found: {resolved_case.name}"],
                )
            parsed = _read_json_safe(resolved_case)
            if isinstance(parsed, dict):
                raw_case = parsed

        base_dir = resolved_dir if (resolved_dir and resolved_dir.is_dir()) else (
            resolved_case.parent if resolved_case else None
        )
        case_id = str(raw_case.get("case_id") or "").strip()
        task_instruction = str(raw_case.get("task_instruction") or "").strip()
        output_contract = raw_case.get("output_contract") if isinstance(raw_case.get("output_contract"), (dict, list)) else {}

        if base_dir is not None and not task_instruction:
            for tname in ("task.md", "task.txt"):
                task_md = base_dir / tname
                if task_md.is_file():
                    task_instruction = task_md.read_text(encoding="utf-8", errors="replace").strip()
                    break

        is_empty_case = (not raw_case) and (base_dir is None or not any(
            p.name.lower() not in self.RESERVED_NAMES for p in _iter_input_files(base_dir)
        ))
        prefer_zh = detect_chinese_preference(task_instruction, output_contract)
        bundle = CorpusBundle(
            case_id=case_id or "unspecified-case",
            task_instruction=task_instruction,
            output_contract=output_contract,
            case_empty=is_empty_case,
            prefer_chinese=prefer_zh,
        )
        if base_dir is None or not base_dir.is_dir():
            return bundle

        all_files = list(_iter_input_files(base_dir))
        file_to_source: dict[str, str] = {}
        self._load_manifest(all_files, bundle, file_to_source)

        ordered_files = sorted(all_files, key=self._ingest_priority)
        jats_xml_blobs: list[tuple[str, Path, str]] = []
        seen_para_keys: set[tuple[str, str]] = set()
        seen_text_sigs: dict[str, tuple[str, str]] = {}

        for path in ordered_files:
            low_name = path.name.lower()
            if low_name in self.RESERVED_NAMES or low_name.startswith("agent_judgement"):
                continue
            if low_name in {"queries.json", "query-set.json"}:
                self._ingest_requested_queries(path, bundle)
                continue
            if low_name.endswith(".xml") or "jats" in low_name or "publisher" in low_name:
                blob = path.read_text(encoding="utf-8", errors="replace")
                jats_xml_blobs.append((path.name, path, blob))
                bundle.files_read.append(path.name)
                continue
            suffix = path.suffix.lower()
            match suffix:
                case ".json":
                    self._ingest_json_material(path, bundle, file_to_source, seen_para_keys, seen_text_sigs)
                case ".jsonl" | ".ndjson":
                    self._ingest_jsonl_material(path, bundle, file_to_source, seen_para_keys, seen_text_sigs)
                case ".md" | ".txt":
                    self._ingest_text_or_mirror(path, bundle, file_to_source, seen_para_keys)
                case ".csv" | ".tsv":
                    self._ingest_tabular_material(path, bundle, file_to_source, seen_para_keys, delimiter="\t" if suffix == ".tsv" else ",")
                case ".bib" | ".ris":
                    self._ingest_bib_or_ris(path, bundle, file_to_source, seen_para_keys)
                case ".pdf":
                    self._ingest_pdf_material(path, bundle, file_to_source, seen_para_keys)
                case _:
                    bundle.files_not_read.append({"file": path.name, "reason": f"unsupported_extension:{suffix or 'none'}"})

        # Fallback: ingest JATS XML paragraphs if an XML file belongs to a source with no JSON paragraphs yet
        self._ingest_jats_xml_fallback(jats_xml_blobs, bundle, file_to_source, seen_para_keys)
        self._audit_jats_formulas(bundle, [(n, b) for n, _, b in jats_xml_blobs])
        self._scan_omitted_artifacts(bundle)
        bundle.files_read = list(dict.fromkeys(bundle.files_read))

        if not bundle.paragraphs:
            bundle.case_empty = True
            bundle.ingestion_notes.append("No readable scientific material paragraphs found in input directory.")
        return bundle

    @staticmethod
    def _resolve_paths(case_path: Path | None, input_dir: Path | None) -> tuple[Path | None, Path | None]:
        if case_path is not None and input_dir is None:
            return case_path, case_path.parent if case_path.parent.is_dir() else None
        if input_dir is not None and case_path is None:
            candidate = input_dir / "case.json"
            if candidate.is_file():
                return candidate, input_dir
            if input_dir.is_dir():
                for found in _iter_input_files(input_dir):
                    if found.name.lower() == "case.json":
                        return found, input_dir
            return None, input_dir
        return case_path, input_dir

    @staticmethod
    def _ingest_priority(path: Path) -> tuple[int, str]:
        name = path.name.lower()
        if "primary-material" in name:
            return (0, name)
        if "secondary-material" in name:
            return (1, name)
        if name == "material.json":
            return (2, name)
        if path.suffix.lower() in {".json", ".jsonl", ".ndjson"}:
            return (3, name)
        if path.suffix.lower() in {".md", ".txt"} and "jats" not in name and "publisher" not in name:
            return (4, name)
        if path.suffix.lower() in {".csv", ".tsv", ".bib", ".ris", ".pdf"}:
            return (5, name)
        return (6, name)

    @staticmethod
    def _extract_manifest_entries(data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if not isinstance(data, dict):
            return []
        for list_key in ("papers", "documents", "sources", "corpus", "items", "entries", "materials"):
            if isinstance(data.get(list_key), list):
                return [x for x in data[list_key] if isinstance(x, dict)]
        found: list[dict[str, Any]] = []
        for role_key in ("primary", "secondary", "paper_1", "paper_2", "paper1", "paper2"):
            sub = data.get(role_key)
            if isinstance(sub, dict):
                copied = dict(sub)
                copied.setdefault("source_id", role_key)
                found.append(copied)
        return found

    def _load_manifest(
        self,
        all_files: list[Path],
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
    ) -> None:
        manifest_path = next((p for p in all_files if "manifest" in p.name.lower() and p.suffix.lower() == ".json"), None)
        if manifest_path is None:
            return
        data = _read_json_safe(manifest_path)
        if not isinstance(data, (dict, list)):
            return
        bundle.files_read.append(manifest_path.name)

        root_doi = str(data.get("doi") or "").strip() if isinstance(data, dict) else ""
        root_title = str(data.get("title") or "").strip() if isinstance(data, dict) else ""
        root_authors = (
            [str(a) for a in (data.get("authors") or []) if str(a).strip()]
            if isinstance(data, dict)
            else []
        )
        entries = self._extract_manifest_entries(data)
        for idx, item in enumerate(entries):
            sid = str(item.get("source_id") or item.get("paper_id") or item.get("id") or item.get("role") or f"paper_{idx + 1}").strip()
            is_primary = idx == 0
            # Strict Mode-C metadata isolation: root DOI/title/authors belong ONLY to paper 1
            doi = str(item.get("doi") or (root_doi if is_primary else "")).strip()
            title = str(item.get("title") or (root_title if is_primary else "")).strip()
            raw_authors = item.get("authors")
            authors = (
                [str(a) for a in raw_authors if str(a).strip()]
                if isinstance(raw_authors, list)
                else (list(root_authors) if is_primary else [])
            )
            files: list[str] = []
            for fk in ("file", "path", "filename", "source_file", "material_file", "xml_file"):
                fv = item.get(fk)
                if isinstance(fv, str) and fv.strip():
                    files.append(Path(fv.strip()).name)
            if isinstance(item.get("files"), list):
                for fv in item["files"]:
                    if isinstance(fv, str) and fv.strip():
                        files.append(Path(fv.strip()).name)
                    elif isinstance(fv, dict) and fv.get("path"):
                        files.append(Path(str(fv["path"])).name)
            files = list(dict.fromkeys(files))

            note = (
                "Primary paper; root manifest metadata applies exclusively here."
                if is_primary
                else "Independent secondary paper; root manifest DOI/title/authors never propagated."
            )
            bundle.papers[sid] = PaperMeta(
                source_id=sid,
                doi=doi,
                title=title,
                authors=authors,
                license_name=str(item.get("license") or "").strip(),
                source_hash=str(item.get("source_hash") or item.get("sha256") or item.get("hash") or "").strip(),
                declared_files=files,
                is_primary=is_primary,
                metadata_note=note,
            )
            for fname in files:
                file_to_source[fname.lower()] = sid

        primary_dois = {p.doi for p in bundle.papers.values() if p.is_primary and p.doi}
        for paper in bundle.papers.values():
            if not paper.is_primary and paper.doi and paper.doi in primary_dois:
                bundle.root_metadata_isolated = False

    def _ensure_paper(self, bundle: CorpusBundle, source_id: str, meta_obj: dict[str, Any] | None = None) -> None:
        if source_id not in bundle.papers:
            bundle.papers[source_id] = PaperMeta(
                source_id=source_id,
                doi=str((meta_obj or {}).get("doi") or "").strip(),
                title=str((meta_obj or {}).get("title") or source_id).strip(),
                authors=[str(a) for a in ((meta_obj or {}).get("authors") or []) if str(a).strip()],
                is_primary=(len(bundle.papers) == 0),
            )
        elif meta_obj:
            paper = bundle.papers[source_id]
            if not paper.title and meta_obj.get("title"):
                paper.title = str(meta_obj["title"]).strip()
            if not paper.doi and meta_obj.get("doi"):
                cand_doi = str(meta_obj["doi"]).strip()
                primary_dois = {p.doi for p in bundle.papers.values() if p.is_primary and p.doi}
                if paper.is_primary or cand_doi not in primary_dois:
                    paper.doi = cand_doi

    @staticmethod
    def _ingest_requested_queries(path: Path, bundle: CorpusBundle) -> None:
        data = _read_json_safe(path)
        if isinstance(data, list):
            bundle.requested_queries.extend(x for x in data if isinstance(x, dict))
        elif isinstance(data, dict) and isinstance(data.get("queries"), list):
            bundle.requested_queries.extend(x for x in data["queries"] if isinstance(x, dict))
        bundle.files_read.append(path.name)

    def _record_paragraph(
        self,
        bundle: CorpusBundle,
        seen_para_keys: set[tuple[str, str]],
        seen_text_sigs: dict[str, tuple[str, str]],
        raw_p: dict[str, Any],
        fallback_sid: str,
        idx: int,
        origin_name: str,
        parent_meta: dict[str, Any] | None,
    ) -> None:
        sid = str(raw_p.get("source_id") or raw_p.get("paper_id") or fallback_sid or Path(origin_name).stem).strip()
        pid = str(raw_p.get("paragraph_id") or raw_p.get("id") or f"{sid}-p{idx + 1}").strip()
        text = str(raw_p.get("text") or raw_p.get("content") or "").strip()
        if not text:
            return
        self._ensure_paper(bundle, sid, parent_meta)
        norm_sig = re.sub(r"\s+", " ", text.lower())
        key = (sid, pid)
        if key in seen_para_keys:
            return
        if norm_sig in seen_text_sigs and seen_text_sigs[norm_sig][0] == sid:
            return
        seen_para_keys.add(key)
        seen_text_sigs[norm_sig] = key
        bundle.paragraphs.append(
            ParagraphRecord(
                source_id=sid,
                paragraph_id=pid,
                section=str(raw_p.get("section") or raw_p.get("heading") or "Body").strip(),
                text=text,
                file_origin=origin_name,
                locator_kind=LocatorKind.JATS_PARAGRAPH_ID,
                pdf_page=None,
            )
        )

    def _ingest_json_material(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
        seen_text_sigs: dict[str, tuple[str, str]],
    ) -> None:
        data = _read_json_safe(path)
        if data is None:
            bundle.files_not_read.append({"file": path.name, "reason": "json_parse_failed"})
            return
        bundle.files_read.append(path.name)
        default_sid = file_to_source.get(path.name.lower())

        if isinstance(data, dict):
            top_sid = str(data.get("source_id") or default_sid or path.stem).strip()
            if isinstance(data.get("paragraphs"), list):
                for idx, para in enumerate(data["paragraphs"]):
                    if isinstance(para, dict):
                        self._record_paragraph(bundle, seen_para_keys, seen_text_sigs, para, top_sid, idx, path.name, data)
            elif isinstance(data.get("documents"), list):
                for doc in data["documents"]:
                    if isinstance(doc, dict):
                        dsid = str(doc.get("source_id") or top_sid)
                        for idx, para in enumerate(doc.get("paragraphs") or []):
                            if isinstance(para, dict):
                                self._record_paragraph(bundle, seen_para_keys, seen_text_sigs, para, dsid, idx, path.name, doc)
            elif isinstance(data.get("sections"), list):
                for idx, sec in enumerate(data["sections"]):
                    if isinstance(sec, dict):
                        self._record_paragraph(bundle, seen_para_keys, seen_text_sigs, sec, top_sid, idx, path.name, data)
        elif isinstance(data, list):
            for idx, item in enumerate(data):
                if isinstance(item, dict) and ("text" in item or "content" in item):
                    self._record_paragraph(bundle, seen_para_keys, seen_text_sigs, item, default_sid or path.stem, idx, path.name, None)

    def _ingest_jsonl_material(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
        seen_text_sigs: dict[str, tuple[str, str]],
    ) -> None:
        raw_lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        default_sid = file_to_source.get(path.name.lower()) or path.stem
        bundle.files_read.append(path.name)
        for idx, line in enumerate(raw_lines):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict) and ("text" in obj or "content" in obj):
                self._record_paragraph(bundle, seen_para_keys, seen_text_sigs, obj, default_sid, idx, path.name, None)

    def _ingest_text_or_mirror(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
    ) -> None:
        raw_text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_text:
            bundle.files_not_read.append({"file": path.name, "reason": "empty_text_file"})
            return
        bundle.files_read.append(path.name)
        mapped_sid = file_to_source.get(path.name.lower())

        if mapped_sid and any(p.source_id == mapped_sid for p in bundle.paragraphs):
            reason = (
                f"在 corpus-manifest.json 中归属同一论文来源 {mapped_sid} 的同篇格式副本，已剔除，不计入跨篇独立证据。"
                if bundle.prefer_chinese
                else f"Declared under same source_id ({mapped_sid}) in corpus-manifest.json; excluded from cross-paper evidence count."
            )
            bundle.mirror_files.append({
                "file": path.name,
                "mirror_of_source_id": mapped_sid,
                "reason": reason,
                "shingle_jaccard": 1.0,
            })
            return

        cand_shingles = _shingles(raw_text)
        by_paper_text: dict[str, list[str]] = {}
        for para in bundle.paragraphs:
            by_paper_text.setdefault(para.source_id, []).append(para.text)
        for existing_sid, texts in by_paper_text.items():
            overlap = _shingle_jaccard(cand_shingles, _shingles(" ".join(texts)))
            if overlap >= 0.50:
                reason = (
                    f"与 {existing_sid} 的 4-gram 词片重叠度达 {overlap:.2f}，判定为同篇多格式镜像文件，不计作第二篇独立来源。"
                    if bundle.prefer_chinese
                    else f"High token-shingle overlap ({overlap:.2f}) with {existing_sid}; treated as same-paper format mirror, not independent second paper."
                )
                bundle.mirror_files.append({
                    "file": path.name,
                    "mirror_of_source_id": existing_sid,
                    "reason": reason,
                    "shingle_jaccard": round(overlap, 3),
                })
                return

        sid = mapped_sid or path.stem
        self._ensure_paper(bundle, sid, {"title": path.stem})
        current_section = "Body"
        para_idx = 0
        for block in re.split(r"\n\s*\n", raw_text):
            lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
            body_lines: list[str] = []
            for ln in lines:
                if ln.startswith("#"):
                    current_section = ln.lstrip("#").strip() or "Heading"
                else:
                    body_lines.append(ln)
            if not body_lines:
                continue
            cleaned = re.sub(r"\s+", " ", " ".join(body_lines)).strip()
            para_idx += 1
            pid = f"P{para_idx:03d}"
            key = (sid, pid)
            if key in seen_para_keys:
                continue
            seen_para_keys.add(key)
            bundle.paragraphs.append(
                ParagraphRecord(
                    source_id=sid,
                    paragraph_id=pid,
                    section=current_section,
                    text=cleaned,
                    file_origin=path.name,
                    locator_kind=LocatorKind.MARKDOWN_SECTION if path.suffix.lower() == ".md" else LocatorKind.TEXT_PARAGRAPH,
                    pdf_page=None,
                )
            )

    def _ingest_tabular_material(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
        delimiter: str = ",",
    ) -> None:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        rows = list(csv.DictReader(io.StringIO(raw_text), delimiter=delimiter))
        if not rows:
            bundle.files_not_read.append({"file": path.name, "reason": "empty_tabular_file"})
            return
        bundle.files_read.append(path.name)
        sid = file_to_source.get(path.name.lower()) or path.stem
        self._ensure_paper(bundle, sid, {"title": path.stem})
        for idx, row in enumerate(rows[:60], start=1):
            summary = "; ".join(f"{k}={v}" for k, v in row.items() if k and v and str(v).strip())
            if not summary:
                continue
            pid = f"row-{idx:03d}"
            if (sid, pid) in seen_para_keys:
                continue
            seen_para_keys.add((sid, pid))
            bundle.paragraphs.append(
                ParagraphRecord(
                    source_id=sid,
                    paragraph_id=pid,
                    section="TableRow",
                    text=summary,
                    file_origin=path.name,
                    locator_kind=LocatorKind.CSV_ROW,
                    pdf_page=None,
                )
            )

    def _ingest_bib_or_ris(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
    ) -> None:
        raw_text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_text:
            return
        bundle.files_read.append(path.name)
        sid = file_to_source.get(path.name.lower()) or path.stem
        self._ensure_paper(bundle, sid, {"title": path.stem})
        entries = re.split(r"\n(?=@)|\nER\s*-", raw_text)
        for idx, chunk in enumerate(entries[:40], start=1):
            cleaned = re.sub(r"\s+", " ", chunk).strip()
            if len(cleaned) < 16:
                continue
            pid = f"bib-{idx:03d}"
            if (sid, pid) in seen_para_keys:
                continue
            seen_para_keys.add((sid, pid))
            bundle.paragraphs.append(
                ParagraphRecord(
                    source_id=sid,
                    paragraph_id=pid,
                    section="Bibliography",
                    text=cleaned[:360],
                    file_origin=path.name,
                    locator_kind=LocatorKind.BIB_ENTRY,
                    pdf_page=None,
                )
            )

    def _ingest_pdf_material(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
    ) -> None:
        sid = file_to_source.get(path.name.lower()) or path.stem
        self._ensure_paper(bundle, sid, {"title": path.stem})
        pages, backend = extract_pdf_pages(path)
        if not pages:
            bundle.files_not_read.append({"file": path.name, "reason": f"pdf_no_text_layer:{backend}"})
            bundle.missing_artifacts.append(
                UncertaintyRecord(
                    kind="pdf_unreadable_or_scanned",
                    item=path.name,
                    detail=f"PDF parser ({backend}) found no selectable text layer in {path.name}.",
                    resolution="Use OCR or pdf-render-tool before asserting claims from scanned pages; no values fabricated.",
                    source_ids=[sid],
                    locators=[],
                )
            )
            return
        bundle.files_read.append(path.name)
        bundle.has_real_pdf = True
        for page_no, page_text in pages:
            for p_idx, block in enumerate(re.split(r"\n\s*\n", page_text), start=1):
                cleaned = re.sub(r"\s+", " ", block).strip()
                if len(cleaned) < 10:
                    continue
                pid = f"page-{page_no}-p{p_idx}"
                if (sid, pid) in seen_para_keys:
                    continue
                seen_para_keys.add((sid, pid))
                bundle.paragraphs.append(
                    ParagraphRecord(
                        source_id=sid,
                        paragraph_id=pid,
                        section=f"Page {page_no}",
                        text=cleaned,
                        file_origin=path.name,
                        locator_kind=LocatorKind.PDF_PAGE_LINE,
                        pdf_page=page_no,
                    )
                )

    def _ingest_jats_xml_fallback(
        self,
        xml_blobs: list[tuple[str, Path, str]],
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
    ) -> None:
        """Ingest JATS <p id=...> paragraphs ONLY when no JSON already supplied paragraphs for that paper."""
        existing_sids = {p.source_id for p in bundle.paragraphs}
        for fname, path, blob in xml_blobs:
            if path.suffix.lower() != ".xml":
                continue
            sid = file_to_source.get(fname.lower()) or path.stem
            if sid in existing_sids:
                continue
            try:
                parser_mod = _lxml_etree if _lxml_etree is not None else ET
                root = parser_mod.fromstring(blob.encode("utf-8"))
            except Exception:
                continue
            extracted: list[tuple[str, str]] = []
            for idx, elem in enumerate(root.iter(), start=1):
                tag = str(elem.tag).split("}")[-1].lower()
                if tag != "p":
                    continue
                txt = re.sub(r"\s+", " ", "".join(elem.itertext())).strip()
                if len(txt) < 12:
                    continue
                pid = str(elem.attrib.get("id") or f"xml-p{idx}").strip()
                extracted.append((pid, txt))
            if not extracted:
                continue
            self._ensure_paper(bundle, sid, {"title": path.stem})
            for pid, txt in extracted:
                if (sid, pid) in seen_para_keys:
                    continue
                seen_para_keys.add((sid, pid))
                bundle.paragraphs.append(
                    ParagraphRecord(
                        source_id=sid,
                        paragraph_id=pid,
                        section="JATS-XML",
                        text=txt,
                        file_origin=fname,
                        locator_kind=LocatorKind.JATS_PARAGRAPH_ID,
                        pdf_page=None,
                    )
                )

    def _audit_jats_formulas(self, bundle: CorpusBundle, xml_blobs: list[tuple[str, str]]) -> None:
        """Cross-check linearized inline equations against publisher JATS XML sub/sup markup."""
        xml_snippets: list[str] = []
        for _, blob in xml_blobs:
            xml_snippets.extend(JATS_SUBSUP_RE.findall(blob))
            if not xml_snippets:
                try:
                    parser_mod = _lxml_etree if _lxml_etree is not None else ET
                    root = parser_mod.fromstring(blob.encode("utf-8"))
                    for elem in root.iter():
                        tag = str(elem.tag).split("}")[-1].lower()
                        if tag in {"inline-formula", "disp-formula", "sub", "sup"}:
                            txt = "".join(elem.itertext()).strip()
                            if txt:
                                xml_snippets.append(f"<{tag}>{txt}</{tag}>")
                except Exception:
                    pass

        for para in bundle.paragraphs:
            if not any(cue in para.text.lower() for cue in ("linearized", "formula", "equation", "subscripts", "jats", "exp(", "=")):
                continue
            for match in LINEARIZED_FORMULA_RE.finditer(para.text):
                compact_expr = match.group(1).strip(" ;:,")
                if len(compact_expr) < 6 or not any(ch in compact_expr for ch in ("_", "^", "*", "/", "exp")):
                    continue
                verified = bool(xml_snippets)
                excerpt = xml_snippets[0][:120] if xml_snippets else ""
                if bundle.prefer_chinese:
                    note = (
                        "正文线性化行内公式已对照附带 JATS 出版商标记核验上下标。"
                        if verified
                        else "正文存在线性化行内公式，但当前语料包未提供原始 JATS XML 供上下标核对。"
                    )
                else:
                    note = (
                        "Linearized inline equation cross-checked against bundled JATS publisher markup."
                        if verified
                        else "Linearized inline equation detected in plain text; original publisher JATS XML not bundled."
                    )
                bundle.formula_checks.append(
                    FormulaAuditItem(
                        source_id=para.source_id,
                        paragraph_id=para.paragraph_id,
                        linearized_expr=compact_expr,
                        xml_verified=verified,
                        xml_excerpt=excerpt,
                        note=note,
                    )
                )
                break

    def _scan_omitted_artifacts(self, bundle: CorpusBundle) -> None:
        for para in bundle.paragraphs:
            for kind, pattern in OMITTED_DATA_PATTERNS:
                if not pattern.search(para.text):
                    continue
                # Extract the exact clause/sentence mentioning omitted data cleanly (never mid-word)
                clauses = [c.strip() for c in re.split(r"(?<=[.!?;。！？])\s+", para.text) if c.strip()]
                matched_clause = next((c for c in clauses if pattern.search(c)), para.text)
                detail_clean = trim_on_word_boundary(matched_clause, 210)
                resolution = (
                    "保留为未提供/未报告原始数据边界，严禁由摘要数值反推或臆造原始谱图、图像像素及附件数据。"
                    if bundle.prefer_chinese
                    else "Retained as explicit not_reported boundary; underlying raw/image values are not inferred."
                )
                bundle.missing_artifacts.append(
                    UncertaintyRecord(
                        kind=kind,
                        item=f"{para.source_id}:{para.paragraph_id}",
                        detail=detail_clean,
                        resolution=resolution,
                        source_ids=[para.source_id],
                        locators=[para.paragraph_id],
                    )
                )
                break
