# Runtime Contract Shapes, Semantic Alias Routing & Byte Compaction Reference

## 1. Supported `output_contract` Input Shapes (`scripts/kg_models.py :: ContractResolver`)

At runtime `/input/case.json` may declare `output_contract` in any of five legal encodings; all five are normalized automatically without hardcoding field names:

1. **Flat mapping (`dict[str, str]`)**: `{"case_id": "...", "status": "answered|partial|...", "result": "..."}`.
2. **Typed spec mapping (`dict[str, dict]`)**: keys mapped to descriptor objects containing `description`, `type`, `enum`, or `type: "path"` deliverable targets.
3. **JSON Schema envelope**: `{"properties": {"key": {...}}, "required": [...]}`.
4. **Wrapped field list / dict**: `{"required_fields": [...]}` or `{"fields": [...] | {...}}`.
5. **Sequential field declaration (`list[str | dict]`)**: list of key strings or descriptor objects carrying `name` / `key` / `field`.

## 2. Precedence-Ordered Semantic Routing (`CONTRACT_SEMANTIC_RULES`)

When populating top-level keys of `/app/output/result.json`, compound keys are matched strictly BEFORE generic root stems so field types never collide:

| Substring Pattern (Evaluated Top-to-Bottom) | Target Semantic Pool | Emitted Value Shape |
|---|---|---|
| `provenance_and_changes`, `render_and_version_log` | `change_log` | Run/update mode, node/edge/query counts, incremental log |
| `knowledge_graph`, `knowledge` | `result` | Main deliverable object (precedes `edge` to avoid `knowlEDGE` shadowing) |
| `editable_source` | `editable_sources` | List of ingested input corpus files |
| `page_evidence_map`, `evidence_map`, `content_map` | `evidence_map` | Claim -> `(source_id, paragraph_id, verbatim_quote)` map |
| `compliance_check`, `export_check`, `graph_audit`, `verification`, `audit` | `verification` | Full formal M4 audit dictionary (DAG, dangling=0, quote rate) |
| `status_reason` | `status_reason` | Honest explanation string for current status |
| `answer_status`, `status`, `state` | `status` | Contract-valid status enum token (`answered` / `partial` / `insufficient_evidence` / `input_error`) |
| `unanswered_parts`, `unanswered`, `undetermined` | `unanswered` | Undetermined / omitted raw data / rejected co-occurrence list |
| `case_identifiers`, `case_id` | `case_id` | Exact unmodified `case_id` from `/input/case.json` |
| `query_result`, `executed_quer`, `queries`, `query`, `answer`, `qa` | `queries` | `>= 4` executed structured graph queries with evidence |
| `export`, `artifact`, `produced_file` | `exports` | List of all 6 companion deliverables written to `/app/output/` |
| `citation`, `reference`, `bibliograph` | `references` | Independent paper bibliographic records (DOI, title, authors) |
| `evidence`, `sources`, `source_map`, `anchor`, `provenance`, `locator` | `evidence` | Verified verbatim evidence anchors with `source_id` & locator |
| `source` | `source` | Corpus inventory: `files_read`, `characters`, `independent_papers` |
| `claim`, `assertion`, `conclusion`, `finding` | `claims` | Stance-tagged claims (`reported` / `cited_other_work` / `inferred`) |
| `uncertain`, `limit`, `open_question`, `human_review`, `conflict`, `exception`, `boundar` | `uncertainties` | Structured records `{kind, item, detail, resolution}` |
| `align`, `alias` | `alignments` | Conservative concept alignments & separated homonyms |
| `entit`, `node` | `entities` | Canonical extracted entity nodes |
| `relation`, `edge`, `triple` | `relations` | Condition-qualified directed edges |
| `question` | `questions` | Executed query statements |
| `knowledge_graph`, `main_result`, `deliverable`, `report`, `output_text`, `graph`, `result` | `result` | Grounded main deliverable object referencing all companion files |
| `summary`, `abstract`, `overview` | `summary` | Grounded synthesis text aligned with case language |
| `preserved`, `retained`, `unchanged` | `preserved` | Immutable verbatim fact anchors |
| `coverage`, `scope` | `coverage` | `files_read`, `files_not_read`, `paragraphs_read`, `mirrors_excluded` |
| `quality`, `metric`, `score`, `statistic` | `quality` | Quantitative audit metrics (nodes, edges, quote rate, DAG) |
| `change`, `decision`, `modification`, `history`, `incremental`, `log` | `change_log` | Build/overlay/incremental mutation log |
| `glossary`, `term` | `glossary` | Extracted abbreviations and disambiguated canonical forms |
| `metadata`, `publication_info` | `metadata` | Skill identity, schema version, deterministic flag |
| *(unmatched key)* | `generic` | Shape-aware list/dict/object grounded in verified evidence (never `null`) |

## 3. Byte-0 Key Hoisting & 5-Pass Lossless Compaction (`<= 20,200 B`)

1. `case_id`, `status`, and every key declared in `output_contract` are emitted FIRST at Byte 0 of `/app/output/result.json`.
2. Compaction ladder never modifies `verbatim_quote`, never inserts `"..."`, and never drops any contract key:
   - Pass 0: Pretty JSON if `<= 20,200 B`.
   - Pass 1: Compact JSON (`separators=(",", ":")`).
   - Pass 2: Drop duplicate `"quote"` alias inside `result.json` while keeping `"verbatim_quote"` intact (full dual keys remain in `knowledge-graph.json` and `query-results.json`).
   - Pass 3: Drop non-contract auxiliary top-level keys only.
   - Pass 4: Bound heavy list counts (`10 -> 8 -> 6 -> 4 -> 3 -> 2`).
   - Pass 5: Trim only non-verbatim narrative prose at clean word boundaries.
