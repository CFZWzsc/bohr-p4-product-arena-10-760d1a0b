# Multi-Paper Corpus Isolation, Alignment Boundaries & Failure Modes

## 1. Mode-C Manifest Isolation (`scripts/corpus_loader.py`)

When `corpus-manifest.json` lists two or more independent papers (`primary-material.json`, `secondary-material.json`, plus combined index `material.json`):

- Root-level `doi`, `title`, and `authors` belong exclusively to the primary paper (`idx == 0`) and are never propagated onto secondary papers.
- `material.json` is merged deduplicated by `(source_id, paragraph_id)` and normalized text signature so paragraphs are never double-counted.
- Any Markdown or plain-text export mapped to an existing paper's `source_id` — or exhibiting `>= 0.50` 4-word shingle overlap with an already-ingested paper — is classified as a `same_paper_format_mirror` and excluded from `independent_paper_count`.

## 2. Homonym Preservation vs Conservative Concept Alignment

| Scenario | Required Graph Decision | Audit Trail |
|---|---|---|
| Same abbreviation expands to incompatible concepts/units across papers (e.g., `SED` = Specific Energy Density in `Wh kg-1` vs Surface Exchange Diffusion in `cm2 s-1`) | Keep two distinct `ConceptNode` entries (`separated_homonym`) | Record rationale + both papers' verbatim spans in `alignments` and `uncertainties` |
| Generic method or class term shared across independent papers (e.g., `XRD` in lab Cu-Kα vs synchrotron beamline) | Align concept node (`merged_concept_only`) while keeping instrument/sample/conditions strictly separated on paper-scoped reified edges | Populate `non_merge_boundary` explicitly stating physical samples and conditions are NOT equated |
| Co-mentioned variables with explicit statement of no controlled experiment | Reject causal edge creation; append to `rejected_cooccurrences` | Surface in `Q3_undetermined_and_boundaries` and `uncertainties` |

## 3. Locator Integrity, Linearized Math & Omitted Data

- **No Fabricated PDF Pages**: Structured JATS JSON corpora carry `locator_kind = "jats_paragraph_id"` and `pdf_page = null`. Only genuine `.pdf` inputs parsed via `fitz`/`pdfplumber`/`pypdf`/stdlib stream parser receive integer `pdf_page` values.
- **Linearized Equations**: Inline formulas with linearized subscripts/superscripts are cross-checked against bundled `secondary-publisher.xml` (or JATS `.txt` publisher markup) and logged in `formula_checks`.
- **Omitted Raw Data**: Mentions of unbundled raw spectra, image stacks, chromatograms, supplementary tables, or underlying clinical datasets are recorded as `unavailable_raw_artifact` boundaries; numerical values are never extrapolated from absent attachments.

## 4. Three-State & Degradation Handling (`scripts/run_skill_safe.py`)

- **Normal solvable input**: Emits contract-compliant positive status (`answered`/`complete`), all required artifacts, and compacted `result.json <= 20,500 B`.
- **Missing input path**: Exits `0` and writes a schema-valid `result.json` with `status = "input_error"` (or contract equivalent) and explicit recovery instructions.
- **Empty `{}` or scanned PDF without text layer**: Exits `0` and writes `status = "insufficient_evidence"` with diagnostic details in `uncertainties`; recommends platform OCR/render tools rather than guessing missing text.
