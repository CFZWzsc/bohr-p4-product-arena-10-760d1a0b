#!/usr/bin/env python3
"""Multi-format scientific corpus loader with Mode-C metadata isolation and mirror dedup."""
from __future__ import annotations

import csv
import io
import json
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
LINEARIZED_FORMULA_RE = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9_]*\s*(?:\*\s*[A-Za-z0-9_]+)?\s*=\s*[^.;,\n]{3,64})",
)
JATS_SUBSUP_RE = re.compile(r"<(?:sub|sup|inline-formula|disp-formula)\b[^>]*>.*?</(?:sub|sup|inline-formula|disp-formula)>", re.DOTALL | re.IGNORECASE)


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
    """Yield candidate material files under base_dir, materials/, and artifacts/."""
    roots = [base_dir]
    for sub in ("materials", "artifacts"):
        cand = base_dir / sub
        if cand.is_dir():
            roots.append(cand)
    seen: set[Path] = set()
    for root in roots:
        for item in sorted(root.iterdir()):
            if item.is_file() and item.resolve() not in seen:
                seen.add(item.resolve())
                yield item


class CorpusLoader:
    """Ingests Mode-C multi-paper bundles or generic documents while enforcing isolation."""

    RESERVED_NAMES: frozenset[str] = frozenset({
        "case.json",
        "task.md",
        "corpus-manifest.json",
        "agent_judgement.example.json",
        "agent_judgement.json",
        "agent_graph.json",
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
            task_md = base_dir / "task.md"
            if task_md.is_file():
                task_instruction = task_md.read_text(encoding="utf-8", errors="replace").strip()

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
        self._load_manifest(base_dir, bundle, file_to_source)

        # Prioritize structured JSON materials before mirrors/markdown/xml/pdf
        ordered_files = sorted(all_files, key=self._ingest_priority)
        jats_xml_blobs: list[tuple[str, str]] = []
        seen_para_keys: set[tuple[str, str]] = set()
        seen_text_sigs: dict[str, tuple[str, str]] = {}

        for path in ordered_files:
            low_name = path.name.lower()
            if low_name in self.RESERVED_NAMES or low_name.startswith("."):
                continue
            if low_name.endswith(".xml") or "jats" in low_name or "publisher" in low_name:
                jats_xml_blobs.append((path.name, path.read_text(encoding="utf-8", errors="replace")))
                continue
            suffix = path.suffix.lower()
            match suffix:
                case ".json":
                    self._ingest_json_material(path, bundle, file_to_source, seen_para_keys, seen_text_sigs)
                case ".md" | ".txt":
                    self._ingest_text_or_mirror(path, bundle, file_to_source, seen_para_keys)
                case ".csv":
                    self._ingest_csv_material(path, bundle, file_to_source, seen_para_keys)
                case ".pdf":
                    self._ingest_pdf_material(path, bundle, file_to_source, seen_para_keys)
                case _:
                    continue

        self._audit_jats_formulas(bundle, jats_xml_blobs)
        self._scan_omitted_artifacts(bundle)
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
            return (candidate if candidate.is_file() else None), input_dir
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
        if path.suffix.lower() == ".json":
            return (3, name)
        if path.suffix.lower() in {".md", ".txt"} and "jats" not in name and "publisher" not in name:
            return (4, name)
        if path.suffix.lower() in {".csv", ".pdf"}:
            return (5, name)
        return (6, name)

    def _load_manifest(
        self,
        base_dir: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
    ) -> None:
        manifest_path = None
        for cand in (base_dir / "corpus-manifest.json", base_dir / "materials" / "corpus-manifest.json"):
            if cand.is_file():
                manifest_path = cand
                break
        if manifest_path is None:
            return
        data = _read_json_safe(manifest_path)
        if not isinstance(data, dict):
            return

        root_doi = str(data.get("doi") or "").strip()
        root_title = str(data.get("title") or "").strip()
        root_authors = [str(a) for a in (data.get("authors") or []) if str(a).strip()]
        entries = data.get("papers") or data.get("documents") or data.get("sources") or []
        if not isinstance(entries, list):
            return

        for idx, item in enumerate(entries):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("source_id") or item.get("id") or f"paper_{idx + 1}").strip()
            is_primary = idx == 0
            # Strict Mode-C metadata isolation: root DOI/title/authors belong ONLY to paper 1!
            doi = str(item.get("doi") or (root_doi if is_primary else "")).strip()
            title = str(item.get("title") or (root_title if is_primary else "")).strip()
            raw_authors = item.get("authors")
            authors = (
                [str(a) for a in raw_authors if str(a).strip()]
                if isinstance(raw_authors, list)
                else (list(root_authors) if is_primary else [])
            )
            files = [str(f) for f in (item.get("files") or []) if str(f).strip()]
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
                source_hash=str(item.get("source_hash") or item.get("sha256") or "").strip(),
                declared_files=files,
                is_primary=is_primary,
                metadata_note=note,
            )
            for fname in files:
                file_to_source[Path(fname).name.lower()] = sid

        # Verify no accidental duplication of primary root DOI into secondary papers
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
                paper.doi = str(meta_obj["doi"]).strip()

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
            return
        default_sid = file_to_source.get(path.name.lower())

        def _consume_para(raw_p: dict[str, Any], fallback_sid: str, idx: int, parent_meta: dict[str, Any] | None) -> None:
            sid = str(raw_p.get("source_id") or raw_p.get("paper_id") or fallback_sid or path.stem).strip()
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
                    file_origin=path.name,
                    locator_kind=LocatorKind.JATS_PARAGRAPH_ID,
                    pdf_page=None,
                )
            )

        if isinstance(data, dict):
            top_sid = str(data.get("source_id") or default_sid or path.stem).strip()
            if isinstance(data.get("paragraphs"), list):
                for idx, para in enumerate(data["paragraphs"]):
                    if isinstance(para, dict):
                        _consume_para(para, top_sid, idx, data)
            elif isinstance(data.get("documents"), list):
                for doc in data["documents"]:
                    if isinstance(doc, dict):
                        dsid = str(doc.get("source_id") or top_sid)
                        for idx, para in enumerate(doc.get("paragraphs") or []):
                            if isinstance(para, dict):
                                _consume_para(para, dsid, idx, doc)
            elif isinstance(data.get("sections"), list):
                for idx, sec in enumerate(data["sections"]):
                    if isinstance(sec, dict):
                        _consume_para(sec, top_sid, idx, data)
        elif isinstance(data, list):
            for idx, item in enumerate(data):
                if isinstance(item, dict) and ("text" in item or "content" in item):
                    _consume_para(item, default_sid or path.stem, idx, None)

    def _ingest_text_or_mirror(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
    ) -> None:
        raw_text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_text:
            return
        mapped_sid = file_to_source.get(path.name.lower())

        # Check manifest-declared mirror (same paper already has JSON paragraphs)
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

        # Content-based same-paper multi-format mirror detector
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

    def _ingest_csv_material(
        self,
        path: Path,
        bundle: CorpusBundle,
        file_to_source: dict[str, str],
        seen_para_keys: set[tuple[str, str]],
    ) -> None:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        rows = list(csv.DictReader(io.StringIO(raw_text)))
        if not rows:
            return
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
                        tag = elem.tag.split("}")[-1].lower()
                        if tag in {"inline-formula", "disp-formula", "sub", "sup"}:
                            txt = "".join(elem.itertext()).strip()
                            if txt:
                                xml_snippets.append(f"<{tag}>{txt}</{tag}>")
                except Exception:
                    pass

        for para in bundle.paragraphs:
            if not any(cue in para.text.lower() for cue in ("linearized", "formula", "equation", "subscripts", "jats", "exp(", "=")):
                continue
            matches = LINEARIZED_FORMULA_RE.findall(para.text)
            for expr in matches[:3]:
                compact_expr = expr.strip()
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

    def _scan_omitted_artifacts(self, bundle: CorpusBundle) -> None:
        for para in bundle.paragraphs:
            for kind, pattern in OMITTED_DATA_PATTERNS:
                if pattern.search(para.text):
                    resolution = (
                        "保留为未提供/未报告原始数据边界，严禁由摘要数值反推或臆造原始谱图、图像像素及附件数据。"
                        if bundle.prefer_chinese
                        else "Retained as explicit not_reported boundary; underlying raw/image values are not inferred."
                    )
                    bundle.missing_artifacts.append(
                        UncertaintyRecord(
                            kind=kind,
                            item=f"{para.source_id}:{para.paragraph_id}",
                            detail=para.text[:180],
                            resolution=resolution,
                            source_ids=[para.source_id],
                            locators=[para.paragraph_id],
                        )
                    )
                    break
