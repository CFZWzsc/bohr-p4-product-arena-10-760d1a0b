"""Multi-format scientific corpus harvester with strict per-paper provenance isolation."""

from __future__ import annotations

from collections import defaultdict
import csv
import io
import json
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET

from .ontology import (
    AbbrSignal,
    ContractFieldSpec,
    CorpusSnapshot,
    FormulaTag,
    LocatorKind,
    MirrorLink,
    PaperUnit,
    TextPassage,
    classify_contract_slot,
    compact_whitespace,
    content_digest,
    extract_allowed_statuses,
    fold_for_match,
)

_ABBR_PATTERN = re.compile(r"\b([A-Za-z][A-Za-z0-9\-/ ]{3,72}?)\s*\(([A-Z][A-Za-z0-9\-]{1,10})\)")
_ABBR_STOP_WORDS = frozenset(
    {
        "we", "this", "the", "a", "an", "our", "their", "these", "those", "study", "paper",
        "work", "authors", "author", "using", "used", "use", "uses", "via", "from", "with",
        "by", "for", "of", "in", "on", "to", "and", "or", "whose", "which", "that", "after",
        "before", "during", "secretes", "quantified", "imaged", "designed", "fabricated",
        "evaluate", "evaluates", "applies", "apply", "estimate", "estimates", "near",
    }
)
_ABBR_IGNORE = frozenset({"ID", "DOI", "XML", "PDF", "JSON", "CSV", "TSV", "URL", "HTTP", "PSU", "PBS", "PH"})
_FORMULA_HINT = re.compile(
    r"([=≤≥±×÷∑∫ΔλμσρΩ]|_[A-Za-z0-9]+|\^[A-Za-z0-9\-]+|\b(?:ln|log|exp)\s*\()"
)
_CITED_CUE = re.compile(
    r"\b(?:earlier\s+stud(?:y|ies)|previous\s+(?:work|studies|reports?)|et\s+al\.|prior\s+work|reported\s+by|literature\s+suggests)\b",
    re.I,
)
_CONDITION_CUE = re.compile(
    r"\b(?:\d+(?:\.\d+)?\s*(?:°?C|K|min|h|hr|hours?|days?|nm|um|μm|mm|cm|mM|μM|uM|mg|kg|W/cm2|PSU|%|mmHg)|pH\s*\d|n\s*=\s*\d+)\b",
    re.I,
)
_XML_FORMULA_RE = re.compile(
    r"<(?:inline-formula|disp-formula)[^>]*>.*?</(?:inline-formula|disp-formula)>",
    re.S | re.I,
)
_XML_TAG_RE = re.compile(r"<[^>]+>")
_XML_PREFIX_RE = re.compile(r"<(/?)([A-Za-z_][\w.-]*):([A-Za-z_][\w.-]*)")


def _safe_read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig")
    except Exception:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None


def _safe_load_json(path: Path) -> Any | None:
    txt = _safe_read_text(path)
    if txt is None or not txt.strip():
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


def _extract_pdf_pages(path: Path) -> tuple[list[tuple[int, str]], bool]:
    """Return list of (1-based page_no, text) and readable flag using guarded optional imports."""
    pages: list[tuple[int, str]] = []
    # Tier 1: PyMuPDF (fitz)
    try:
        import fitz  # type: ignore

        with fitz.open(str(path)) as doc:
            for idx, page in enumerate(doc, start=1):
                txt = compact_whitespace(page.get_text("text") or "")
                if txt:
                    pages.append((idx, txt))
        return pages, bool(pages)
    except ImportError:
        pass
    except Exception:
        pass

    # Tier 2: pypdf
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(path))
        for idx, page in enumerate(reader.pages, start=1):
            txt = compact_whitespace(page.extract_text() or "")
            if txt:
                pages.append((idx, txt))
        return pages, bool(pages)
    except ImportError:
        pass
    except Exception:
        pass

    # Tier 3: pdfplumber
    try:
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(path)) as pdf:
            for idx, page in enumerate(pdf.pages, start=1):
                txt = compact_whitespace(page.extract_text() or "")
                if txt:
                    pages.append((idx, txt))
        return pages, bool(pages)
    except ImportError:
        pass
    except Exception:
        pass

    # Tier 4: pure-stdlib literal stream extractor fallback
    try:
        raw = path.read_bytes().decode("latin-1", errors="ignore")
        chunks = re.findall(r"\(([^()]{4,400})\)\s*Tj", raw)
        joined = compact_whitespace(" ".join(chunks))
        if len(joined) >= 24:
            pages.append((1, joined))
        return pages, bool(pages)
    except Exception:
        return [], False


def _extract_docx_text(path: Path) -> list[str]:
    try:
        import docx  # type: ignore

        document = docx.Document(str(path))
        return [compact_whitespace(p.text) for p in document.paragraphs if compact_whitespace(p.text)]
    except ImportError:
        return []
    except Exception:
        return []


def _extract_xlsx_rows(path: Path) -> list[str]:
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
        lines: list[str] = []
        for sheet in wb.worksheets[:4]:
            for row in sheet.iter_rows(max_row=80, values_only=True):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if cells:
                    lines.append(f"[{sheet.title}] " + " | ".join(cells))
        wb.close()
        return lines
    except ImportError:
        return []
    except Exception:
        return []


def _parse_jats_markup(
    raw_xml: str, source_id: str, rel_name: str
) -> tuple[list[TextPassage], list[FormulaTag]]:
    """Parse JATS XML (or JATS XML text snippet) into passages + original formula markup."""
    passages: list[TextPassage] = []
    formulas: list[FormulaTag] = []

    sanitized = _XML_PREFIX_RE.sub(r"<\1\3", raw_xml)
    root: ET.Element | None = None
    try:
        root = ET.fromstring(sanitized)
    except ET.ParseError:
        try:
            from lxml import etree as lxml_et  # type: ignore

            parser = lxml_et.XMLParser(recover=True)
            lroot = lxml_et.fromstring(raw_xml.encode("utf-8", errors="replace"), parser=parser)
            root = ET.fromstring(_XML_PREFIX_RE.sub(r"<\1\3", lxml_et.tostring(lroot, encoding="unicode")))
        except ImportError:
            root = None
        except Exception:
            root = None

    if root is not None:
        counter = 0
        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag not in {"p", "article-title"}:
                continue
            plain = compact_whitespace("".join(elem.itertext()))
            if len(plain) < 6:
                continue
            counter += 1
            pid = (elem.attrib.get("id") or f"{source_id}-xml-p{counter}").strip()
            raw_elem = ET.tostring(elem, encoding="unicode")
            for fm in _XML_FORMULA_RE.findall(raw_elem):
                formulas.append(
                    FormulaTag(
                        source_id=source_id,
                        file_name=rel_name,
                        paragraph_id=pid,
                        raw_markup=compact_whitespace(fm)[:260],
                        plain_text=compact_whitespace(_XML_TAG_RE.sub(" ", fm))[:200],
                    )
                )
            passages.append(
                TextPassage(
                    source_id=source_id,
                    file_name=rel_name,
                    paragraph_id=pid,
                    section="JATS",
                    text=plain,
                    locator_mode=LocatorKind.JATS_PARAGRAPH,
                    has_formula_hint=bool(_FORMULA_HINT.search(plain) or _XML_FORMULA_RE.search(raw_elem)),
                    has_cited_cue=bool(_CITED_CUE.search(plain)),
                    has_condition_cue=bool(_CONDITION_CUE.search(plain)),
                )
            )
    else:
        for idx, m in enumerate(re.finditer(r"<p(?:\s+[^>]*id=[\"']([^\"']+)[\"'][^>]*)?>(.*?)</p>", raw_xml, re.S | re.I), start=1):
            pid = (m.group(1) or f"{source_id}-xml-p{idx}").strip()
            body = m.group(2)
            plain = compact_whitespace(_XML_TAG_RE.sub(" ", body))
            if len(plain) < 6:
                continue
            for fm in _XML_FORMULA_RE.findall(body):
                formulas.append(
                    FormulaTag(
                        source_id=source_id,
                        file_name=rel_name,
                        paragraph_id=pid,
                        raw_markup=compact_whitespace(fm)[:260],
                        plain_text=compact_whitespace(_XML_TAG_RE.sub(" ", fm))[:200],
                    )
                )
            passages.append(
                TextPassage(
                    source_id=source_id,
                    file_name=rel_name,
                    paragraph_id=pid,
                    section="JATS",
                    text=plain,
                    locator_mode=LocatorKind.JATS_PARAGRAPH,
                    has_formula_hint=bool(_FORMULA_HINT.search(plain) or _XML_FORMULA_RE.search(body)),
                    has_cited_cue=bool(_CITED_CUE.search(plain)),
                    has_condition_cue=bool(_CONDITION_CUE.search(plain)),
                )
            )
    return passages, formulas


def _normalize_abbr_expansion(raw_phrase: str, abbr: str) -> str:
    tokens = [t for t in re.split(r"\s+", raw_phrase.strip(" ,;:-")) if t]
    while tokens and tokens[0].lower().strip(",;:-") in _ABBR_STOP_WORDS:
        tokens.pop(0)
    letters = [c.lower() for c in abbr if c.isalpha()]
    if 2 <= len(letters) <= len(tokens):
        for start in range(len(tokens) - len(letters) + 1):
            window = tokens[start:]
            initials = [re.sub(r"[^a-zA-Z]", "", w)[:1].lower() for w in window]
            if len(window) == len(letters) and initials == letters:
                return " ".join(window)
            split_sub = [part for w in window for part in re.split(r"[\-/]", w) if part]
            if len(split_sub) == len(letters) and [p[0].lower() for p in split_sub] == letters:
                return " ".join(window)
    return " ".join(tokens[-max(2, len(letters) + 1) :]) if len(tokens) > 6 else " ".join(tokens)


def _parse_contract_fields(case_obj: dict[str, Any]) -> tuple[ContractFieldSpec, ...]:
    raw = case_obj.get("output_contract")
    specs: list[ContractFieldSpec] = []
    match raw:
        case dict() as mapping:
            for key, val in mapping.items():
                k = str(key).strip()
                if not k:
                    continue
                exp_path = None
                if isinstance(val, dict) and val.get("type") == "path" and val.get("value"):
                    exp_path = str(val["value"]).strip()
                specs.append(ContractFieldSpec(name=k, slot=classify_contract_slot(k), raw_spec=val, expected_path=exp_path))
        case list() as items:
            for entry in items:
                if isinstance(entry, dict) and entry.get("name"):
                    k = str(entry["name"]).strip()
                    exp_path = str(entry["value"]).strip() if entry.get("type") == "path" and entry.get("value") else None
                    specs.append(ContractFieldSpec(name=k, slot=classify_contract_slot(k), raw_spec=entry, expected_path=exp_path))
                elif isinstance(entry, str) and entry.strip():
                    k = entry.strip()
                    specs.append(ContractFieldSpec(name=k, slot=classify_contract_slot(k), raw_spec="string"))
        case _:
            pass
    return tuple(specs)


def _parse_manifest_entries(manifest_obj: Any) -> tuple[list[dict[str, Any]], str | None]:
    """Extract per-paper metadata from corpus-manifest.json; root fields bind ONLY to paper 1."""
    raw_items: list[dict[str, Any]] = []
    root_meta: dict[str, Any] = {}
    match manifest_obj:
        case list() as lst:
            raw_items = [x for x in lst if isinstance(x, dict)]
        case dict() as dct:
            root_meta = {
                "doi": str(dct.get("doi") or "").strip(),
                "title": str(dct.get("title") or "").strip(),
                "authors": dct.get("authors") if isinstance(dct.get("authors"), list) else [],
            }
            for key in ("papers", "documents", "sources", "corpus", "items", "entries", "materials"):
                if isinstance(dct.get(key), list):
                    raw_items = [x for x in dct[key] if isinstance(x, dict)]
                    break
            if not raw_items:
                for role_key in ("primary", "secondary", "paper_1", "paper_2", "paper1", "paper2"):
                    if isinstance(dct.get(role_key), dict):
                        item = dict(dct[role_key])
                        item.setdefault("source_id", role_key)
                        item.setdefault("role", role_key)
                        raw_items.append(item)
        case _:
            return [], None

    parsed: list[dict[str, Any]] = []
    root_bound_sid: str | None = None
    for idx, item in enumerate(raw_items):
        sid = str(item.get("source_id") or item.get("paper_id") or item.get("id") or f"paper_{idx + 1}").strip()
        role = str(item.get("role") or ("primary" if idx == 0 else "secondary")).strip()
        doi = str(item.get("doi") or "").strip()
        title = str(item.get("title") or "").strip()
        authors = item.get("authors") if isinstance(item.get("authors"), list) else []
        if idx == 0:
            root_bound_sid = sid
            doi = doi or root_meta.get("doi", "")
            title = title or root_meta.get("title", "")
            authors = authors or root_meta.get("authors", [])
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
        parsed.append(
            {
                "source_id": sid,
                "role": role,
                "doi": doi,
                "title": title,
                "authors": tuple(str(a).strip() for a in authors if str(a).strip()),
                "license_id": str(item.get("license") or "").strip(),
                "manifest_hash": str(item.get("sha256") or item.get("hash") or "").strip(),
                "files": sorted(set(files)),
            }
        )
    return parsed, root_bound_sid


class CorpusHarvester:
    """Stateless reader converting an /input directory into an immutable CorpusSnapshot."""

    _SKIP_NAMES = frozenset({"case.json", "task.md", "corpus-manifest.json"})

    def harvest(self, input_path: Path, explicit_case: Path | None = None) -> CorpusSnapshot:
        case_file = explicit_case if explicit_case is not None else (input_path / "case.json")
        input_exists = input_path.is_dir() or (explicit_case is not None and explicit_case.is_file())
        if not input_exists:
            return CorpusSnapshot(
                case_id="MISSING_INPUT",
                task_instruction="",
                input_exists=False,
                case_valid=False,
                has_pdf=False,
                has_jats_xml=False,
                locator_mode=LocatorKind.TEXT_PARAGRAPH,
                allowed_statuses=("answered", "partial", "insufficient_evidence", "input_error"),
                contract_fields=(),
                papers=(),
                passages=(),
                mirrors=(),
                formula_tags=(),
                abbr_signals=(),
                files_read=(),
                unreadable_files=(),
                notes=("输入目录或 case.json 不存在，无法执行语料勘测。",),
            )

        base_dir = input_path if input_path.is_dir() else case_file.parent
        raw_case = _safe_load_json(case_file) if case_file.is_file() else None
        case_valid = isinstance(raw_case, dict)
        case_dict = raw_case if isinstance(raw_case, dict) else {}
        case_id = str(case_dict.get("case_id") or "UNSPECIFIED_CASE").strip()
        task_instr = compact_whitespace(str(case_dict.get("task_instruction") or ""))
        contract_fields = _parse_contract_fields(case_dict)
        allowed_statuses = extract_allowed_statuses(contract_fields)

        all_files = sorted(
            p for p in base_dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith(".")
        )
        files_read: list[str] = []
        unreadable: list[str] = []
        notes: list[str] = []

        if case_file.is_file():
            files_read.append(case_file.relative_to(base_dir).as_posix() if case_file.is_relative_to(base_dir) else case_file.name)

        task_md = base_dir / "task.md"
        if task_md.is_file():
            t_txt = _safe_read_text(task_md)
            if t_txt is not None:
                files_read.append("task.md")
                if not task_instr:
                    task_instr = compact_whitespace(t_txt[:600])

        manifest_entries: list[dict[str, Any]] = []
        root_bound_sid: str | None = None
        for fp in all_files:
            if "manifest" in fp.name.lower() and fp.suffix.lower() == ".json":
                m_obj = _safe_load_json(fp)
                if m_obj is not None:
                    files_read.append(fp.relative_to(base_dir).as_posix())
                    manifest_entries, root_bound_sid = _parse_manifest_entries(m_obj)
                    break

        file_to_source: dict[str, str] = {}
        paper_meta: dict[str, dict[str, Any]] = {}
        for ent in manifest_entries:
            sid = ent["source_id"]
            paper_meta[sid] = dict(ent)
            for fn in ent["files"]:
                file_to_source[fn.lower()] = sid

        has_pdf = any(fp.suffix.lower() == ".pdf" for fp in all_files)
        has_jats_xml = any(
            fp.suffix.lower() == ".xml" or ("jats" in fp.name.lower() and fp.suffix.lower() == ".txt")
            for fp in all_files
        )

        # Ingest each material file into raw passages grouped by file
        file_passages: dict[str, list[TextPassage]] = {}
        formula_tags: list[FormulaTag] = []

        for fp in all_files:
            rel = fp.relative_to(base_dir).as_posix()
            low_name = fp.name.lower()
            if low_name in self._SKIP_NAMES or "manifest" in low_name:
                continue

            default_sid = self._resolve_default_source(low_name, file_to_source, manifest_entries)
            ext = fp.suffix.lower()
            extracted: list[TextPassage] = []

            match ext:
                case ".json":
                    obj = _safe_load_json(fp)
                    if obj is None:
                        unreadable.append(rel)
                        continue
                    files_read.append(rel)
                    extracted = self._passages_from_json(obj, default_sid, rel, paper_meta)
                case ".xml":
                    txt = _safe_read_text(fp)
                    if txt is None:
                        unreadable.append(rel)
                        continue
                    files_read.append(rel)
                    extracted, ftags = _parse_jats_markup(txt, default_sid, rel)
                    formula_tags.extend(ftags)
                case ".txt" | ".md" | ".rst":
                    txt = _safe_read_text(fp)
                    if txt is None:
                        unreadable.append(rel)
                        continue
                    files_read.append(rel)
                    if "<article" in txt or "<inline-formula" in txt or "<disp-formula" in txt:
                        extracted, ftags = _parse_jats_markup(txt, default_sid, rel)
                        formula_tags.extend(ftags)
                    else:
                        extracted = self._passages_from_plain(txt, default_sid, rel)
                case ".csv" | ".tsv":
                    txt = _safe_read_text(fp)
                    if txt is None:
                        unreadable.append(rel)
                        continue
                    files_read.append(rel)
                    extracted = self._passages_from_table(txt, default_sid, rel, "\t" if ext == ".tsv" else ",")
                case ".pdf":
                    pages, ok = _extract_pdf_pages(fp)
                    if not ok:
                        unreadable.append(rel)
                        notes.append(f"PDF 文件 {rel} 未提取到文本层（可能为扫描件），需借助 ocr-tool/pdf-render-tool 或如实登记边界。")
                        continue
                    files_read.append(rel)
                    for pg_no, pg_txt in pages:
                        extracted.append(
                            TextPassage(
                                source_id=default_sid,
                                file_name=rel,
                                paragraph_id=f"[Page {pg_no}]",
                                section=f"Page {pg_no}",
                                text=pg_txt,
                                locator_mode=LocatorKind.PDF_PAGE,
                                has_formula_hint=bool(_FORMULA_HINT.search(pg_txt)),
                                has_cited_cue=bool(_CITED_CUE.search(pg_txt)),
                                has_condition_cue=bool(_CONDITION_CUE.search(pg_txt)),
                            )
                        )
                case ".docx":
                    lines = _extract_docx_text(fp)
                    if not lines:
                        unreadable.append(rel)
                        continue
                    files_read.append(rel)
                    extracted = [
                        TextPassage(
                            source_id=default_sid,
                            file_name=rel,
                            paragraph_id=f"{default_sid}-docx-p{i}",
                            section="DOCX",
                            text=ln,
                            locator_mode=LocatorKind.TEXT_PARAGRAPH,
                            has_formula_hint=bool(_FORMULA_HINT.search(ln)),
                            has_cited_cue=bool(_CITED_CUE.search(ln)),
                            has_condition_cue=bool(_CONDITION_CUE.search(ln)),
                        )
                        for i, ln in enumerate(lines, start=1)
                    ]
                case ".xlsx":
                    lines = _extract_xlsx_rows(fp)
                    if not lines:
                        unreadable.append(rel)
                        continue
                    files_read.append(rel)
                    extracted = [
                        TextPassage(
                            source_id=default_sid,
                            file_name=rel,
                            paragraph_id=f"{default_sid}-xlsx-r{i}",
                            section="XLSX",
                            text=ln,
                            locator_mode=LocatorKind.TEXT_PARAGRAPH,
                        )
                        for i, ln in enumerate(lines, start=1)
                    ]
                case _:
                    continue

            if extracted:
                file_passages[rel] = extracted

        # Detect same-paper multi-format mirror files (e.g. primary-export.md mirroring primary-material.json)
        mirrors, mirror_file_set = self._detect_mirrors(file_passages)

        # Deduplicate passages (e.g. aggregate material.json overlapping with primary/secondary JSON)
        # Priority: non-mirror specific paper files before aggregate material.json before mirror files
        ordered_files = sorted(
            file_passages.keys(),
            key=lambda fn: (
                2 if fn in mirror_file_set else (1 if Path(fn).name.lower() == "material.json" else 0),
                0 if fn.lower().endswith(".json") else 1,
                fn,
            ),
        )

        final_passages: list[TextPassage] = []
        seen_keys: set[tuple[str, str]] = set()
        seen_digests_by_source: dict[str, set[str]] = defaultdict(set)
        source_canon_files: dict[str, list[str]] = defaultdict(list)
        source_mirror_files: dict[str, list[str]] = defaultdict(list)

        for fn in ordered_files:
            is_mir = fn in mirror_file_set
            for p in file_passages[fn]:
                if is_mir:
                    if fn not in source_mirror_files[p.source_id]:
                        source_mirror_files[p.source_id].append(fn)
                    continue
                if fn not in source_canon_files[p.source_id]:
                    source_canon_files[p.source_id].append(fn)
                digest = content_digest(fold_for_match(p.text)[:240])
                pair = (p.source_id, p.paragraph_id)
                if pair in seen_keys or digest in seen_digests_by_source[p.source_id]:
                    continue
                seen_keys.add(pair)
                seen_digests_by_source[p.source_id].add(digest)
                final_passages.append(p)

        # Build independent PaperUnit catalog
        all_source_ids = list(paper_meta.keys())
        for p in final_passages:
            if p.source_id not in all_source_ids:
                all_source_ids.append(p.source_id)

        global_loc = (
            LocatorKind.PDF_PAGE
            if has_pdf
            else (LocatorKind.JATS_PARAGRAPH if (has_jats_xml or any(p.locator_mode is LocatorKind.JATS_PARAGRAPH for p in final_passages)) else LocatorKind.TEXT_PARAGRAPH)
        )

        paper_units: list[PaperUnit] = []
        for idx, sid in enumerate(all_source_ids):
            meta = paper_meta.get(sid, {})
            src_passages = [p for p in final_passages if p.source_id == sid]
            if not src_passages and sid not in paper_meta:
                continue
            p_loc = (
                LocatorKind.PDF_PAGE
                if any(p.locator_mode is LocatorKind.PDF_PAGE for p in src_passages)
                else (LocatorKind.JATS_PARAGRAPH if has_jats_xml or any(p.locator_mode is LocatorKind.JATS_PARAGRAPH for p in src_passages) else LocatorKind.TEXT_PARAGRAPH)
            )
            paper_units.append(
                PaperUnit(
                    source_id=sid,
                    role=str(meta.get("role") or ("primary" if idx == 0 else "secondary")),
                    doi=str(meta.get("doi") or ""),
                    title=str(meta.get("title") or ""),
                    authors=tuple(meta.get("authors") or ()),
                    license_id=str(meta.get("license_id") or ""),
                    manifest_hash=str(meta.get("manifest_hash") or ""),
                    canonical_files=tuple(sorted(set(source_canon_files.get(sid, [])))),
                    mirror_files=tuple(sorted(set(source_mirror_files.get(sid, [])))),
                    locator_mode=p_loc,
                    passage_count=len(src_passages),
                )
            )

        abbr_signals = self._scan_abbreviations(final_passages)

        return CorpusSnapshot(
            case_id=case_id,
            task_instruction=task_instr,
            input_exists=True,
            case_valid=case_valid,
            has_pdf=has_pdf,
            has_jats_xml=has_jats_xml,
            locator_mode=global_loc,
            allowed_statuses=allowed_statuses,
            contract_fields=contract_fields,
            papers=tuple(paper_units),
            passages=tuple(final_passages),
            mirrors=tuple(mirrors),
            formula_tags=tuple(formula_tags),
            abbr_signals=tuple(abbr_signals),
            files_read=tuple(sorted(set(files_read))),
            unreadable_files=tuple(sorted(set(unreadable))),
            root_metadata_bound_source=root_bound_sid,
            notes=tuple(notes),
        )

    @staticmethod
    def _resolve_default_source(
        low_name: str,
        file_to_source: dict[str, str],
        manifest_entries: list[dict[str, Any]],
    ) -> str:
        if low_name in file_to_source:
            return file_to_source[low_name]
        if "primary" in low_name and manifest_entries:
            return manifest_entries[0]["source_id"]
        if "secondary" in low_name and len(manifest_entries) >= 2:
            return manifest_entries[1]["source_id"]
        return Path(low_name).stem

    @staticmethod
    def _passages_from_json(
        obj: Any,
        default_sid: str,
        rel_name: str,
        paper_meta: dict[str, dict[str, Any]],
    ) -> list[TextPassage]:
        passages: list[TextPassage] = []
        doc_sid = default_sid
        if isinstance(obj, dict):
            if obj.get("source_id"):
                doc_sid = str(obj["source_id"]).strip()
            if doc_sid not in paper_meta and (obj.get("doi") or obj.get("title")):
                paper_meta[doc_sid] = {
                    "source_id": doc_sid,
                    "role": "primary" if not paper_meta else "secondary",
                    "doi": str(obj.get("doi") or "").strip(),
                    "title": str(obj.get("title") or "").strip(),
                    "authors": tuple(obj.get("authors") or ()) if isinstance(obj.get("authors"), list) else (),
                    "license_id": str(obj.get("license") or "").strip(),
                    "manifest_hash": "",
                    "files": [Path(rel_name).name],
                }
            candidates = (
                obj.get("paragraphs")
                or obj.get("passages")
                or obj.get("sections")
                or obj.get("blocks")
                or obj.get("chunks")
                or obj.get("items")
            )
            if isinstance(candidates, list):
                for idx, item in enumerate(candidates, start=1):
                    if isinstance(item, dict):
                        txt = compact_whitespace(
                            str(item.get("text") or item.get("content") or item.get("body") or "")
                        )
                        if not txt:
                            continue
                        sid = str(item.get("source_id") or item.get("paper_id") or doc_sid).strip()
                        pid = str(item.get("paragraph_id") or item.get("id") or f"{sid}-p{idx}").strip()
                        sec = str(item.get("section") or item.get("heading") or "Body").strip()
                        loc = LocatorKind.JATS_PARAGRAPH if item.get("paragraph_id") else LocatorKind.TEXT_PARAGRAPH
                        passages.append(
                            TextPassage(
                                source_id=sid,
                                file_name=rel_name,
                                paragraph_id=pid,
                                section=sec,
                                text=txt,
                                locator_mode=loc,
                                has_formula_hint=bool(_FORMULA_HINT.search(txt)),
                                has_cited_cue=bool(_CITED_CUE.search(txt)),
                                has_condition_cue=bool(_CONDITION_CUE.search(txt)),
                            )
                        )
                    elif isinstance(item, str) and compact_whitespace(item):
                        txt = compact_whitespace(item)
                        passages.append(
                            TextPassage(
                                source_id=doc_sid,
                                file_name=rel_name,
                                paragraph_id=f"{doc_sid}-p{idx}",
                                section="Body",
                                text=txt,
                                has_formula_hint=bool(_FORMULA_HINT.search(txt)),
                                has_cited_cue=bool(_CITED_CUE.search(txt)),
                                has_condition_cue=bool(_CONDITION_CUE.search(txt)),
                            )
                        )
            elif obj.get("text") or obj.get("content"):
                txt = compact_whitespace(str(obj.get("text") or obj.get("content")))
                if txt:
                    passages.append(
                        TextPassage(
                            source_id=doc_sid,
                            file_name=rel_name,
                            paragraph_id=str(obj.get("paragraph_id") or f"{doc_sid}-p1"),
                            section="Body",
                            text=txt,
                            has_formula_hint=bool(_FORMULA_HINT.search(txt)),
                            has_cited_cue=bool(_CITED_CUE.search(txt)),
                            has_condition_cue=bool(_CONDITION_CUE.search(txt)),
                        )
                    )
        elif isinstance(obj, list):
            for idx, item in enumerate(obj, start=1):
                if isinstance(item, dict):
                    txt = compact_whitespace(str(item.get("text") or item.get("content") or ""))
                    if not txt:
                        continue
                    sid = str(item.get("source_id") or item.get("paper_id") or doc_sid).strip()
                    pid = str(item.get("paragraph_id") or item.get("id") or f"{sid}-p{idx}").strip()
                    sec = str(item.get("section") or "Body").strip()
                    loc = LocatorKind.JATS_PARAGRAPH if item.get("paragraph_id") else LocatorKind.TEXT_PARAGRAPH
                    passages.append(
                        TextPassage(
                            source_id=sid,
                            file_name=rel_name,
                            paragraph_id=pid,
                            section=sec,
                            text=txt,
                            locator_mode=loc,
                            has_formula_hint=bool(_FORMULA_HINT.search(txt)),
                            has_cited_cue=bool(_CITED_CUE.search(txt)),
                            has_condition_cue=bool(_CONDITION_CUE.search(txt)),
                        )
                    )
        return passages

    @staticmethod
    def _passages_from_plain(raw_text: str, source_id: str, rel_name: str) -> list[TextPassage]:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", raw_text) if b.strip()]
        out: list[TextPassage] = []
        current_section = "Body"
        seq = 0
        for blk in blocks:
            if blk.startswith("#"):
                current_section = blk.lstrip("#").strip() or current_section
                continue
            txt = compact_whitespace(blk)
            if len(txt) < 8:
                continue
            seq += 1
            out.append(
                TextPassage(
                    source_id=source_id,
                    file_name=rel_name,
                    paragraph_id=f"{source_id}-md-p{seq}",
                    section=current_section,
                    text=txt,
                    locator_mode=LocatorKind.TEXT_PARAGRAPH,
                    has_formula_hint=bool(_FORMULA_HINT.search(txt)),
                    has_cited_cue=bool(_CITED_CUE.search(txt)),
                    has_condition_cue=bool(_CONDITION_CUE.search(txt)),
                )
            )
        return out

    @staticmethod
    def _passages_from_table(raw_text: str, source_id: str, rel_name: str, delim: str) -> list[TextPassage]:
        reader = csv.reader(io.StringIO(raw_text), delimiter=delim)
        rows = [r for r in reader if any(c.strip() for c in r)]
        if not rows:
            return []
        header = [c.strip() for c in rows[0]]
        out: list[TextPassage] = []
        for idx, row in enumerate(rows[1:81], start=1):
            pairs = [f"{header[i] if i < len(header) else f'col{i+1}'}={c.strip()}" for i, c in enumerate(row) if c.strip()]
            if not pairs:
                continue
            txt = "; ".join(pairs)
            out.append(
                TextPassage(
                    source_id=source_id,
                    file_name=rel_name,
                    paragraph_id=f"{source_id}-row-{idx}",
                    section="Table",
                    text=txt,
                    locator_mode=LocatorKind.TEXT_PARAGRAPH,
                    has_condition_cue=bool(_CONDITION_CUE.search(txt)),
                )
            )
        return out

    @staticmethod
    def _detect_mirrors(file_passages: dict[str, list[TextPassage]]) -> tuple[list[MirrorLink], set[str]]:
        """Identify multi-format mirror copies of the same paper (JSON preferred over MD/TXT)."""
        file_fps: dict[str, set[str]] = {}
        file_sids: dict[str, set[str]] = {}
        for fn, plist in file_passages.items():
            file_fps[fn] = {content_digest(fold_for_match(p.text)[:200]) for p in plist if len(p.text) >= 24}
            file_sids[fn] = {p.source_id for p in plist}

        def _rank(fn: str) -> tuple[int, int, str]:
            low = fn.lower()
            is_agg = 1 if Path(low).name == "material.json" else 0
            ext_pri = 0 if low.endswith(".json") else (1 if low.endswith(".xml") else 2)
            return (is_agg, ext_pri, low)

        names = sorted(file_passages.keys(), key=_rank)
        mirrors: list[MirrorLink] = []
        mirror_set: set[str] = set()
        for i, canon in enumerate(names):
            if canon in mirror_set or not file_fps[canon]:
                continue
            for cand in names[i + 1 :]:
                if cand in mirror_set or not file_fps[cand]:
                    continue
                if Path(cand).name.lower() == "material.json":
                    continue
                inter = len(file_fps[canon] & file_fps[cand])
                denom = min(len(file_fps[canon]), len(file_fps[cand]))
                if denom == 0:
                    continue
                ratio = inter / float(denom)
                if ratio >= 0.68:
                    mirror_set.add(cand)
                    sid = sorted(file_sids[canon])[0] if file_sids[canon] else "unknown"
                    mirrors.append(
                        MirrorLink(
                            mirror_file=cand,
                            canonical_file=canon,
                            source_id=sid,
                            overlap_ratio=round(ratio, 3),
                        )
                    )
        return mirrors, mirror_set

    @staticmethod
    def _scan_abbreviations(passages: list[TextPassage]) -> list[AbbrSignal]:
        by_abbr: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for p in passages:
            for m in _ABBR_PATTERN.finditer(p.text):
                abbr = m.group(2).strip()
                if abbr.upper() in _ABBR_IGNORE or len(abbr) < 2:
                    continue
                full = _normalize_abbr_expansion(m.group(1), abbr)
                if full and 1 <= len(full.split()) <= 8:
                    by_abbr[abbr][p.source_id].add(full)

        signals: list[AbbrSignal] = []
        for abbr, src_map in sorted(by_abbr.items()):
            if len(src_map) < 2:
                continue
            normalized_set = {f.lower() for forms in src_map.values() for f in forms}
            frozen_map = {sid: tuple(sorted(forms)) for sid, forms in sorted(src_map.items())}
            if len(normalized_set) == 1:
                signals.append(
                    AbbrSignal(
                        abbreviation=abbr,
                        kind="consistent_concept",
                        expansions_by_source=frozen_map,
                        guidance="两篇全称一致，可在 alias_alignments 中建 conservative_concept_only 概念对齐，但须保持各自样品、染色/参数与实验条件分离。",
                    )
                )
            else:
                signals.append(
                    AbbrSignal(
                        abbreviation=abbr,
                        kind="homonym_collision",
                        expansions_by_source=frozen_map,
                        guidance="跨篇同名异物风险：两篇全称展开不同，严禁合并！必须分建独立节点并在 conflicts 中记录 kind='homonym' 与 must_not_merge=true。",
                    )
                )
        return signals
