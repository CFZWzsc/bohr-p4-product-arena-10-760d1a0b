# M4 Reified Literature Knowledge Graph Specification

## 1. Canonical Entity & Ontology Typing

Every extracted node in `knowledge-graph.json` is anchored to verbatim spans in source text and assigned a controlled entity type plus an ontology domain cue (`scripts/kg_models.py`):

- `Material` -> `ChEBI/MaterialsOntology` (chemical compositions, layered oxides, ceramics, catalysts, electrolytes, membranes, per-paper named samples).
- `Method` -> `EDAM/OBI_Method` (analytical, characterization, computational, or synthesis methods such as XRD, EIS, DFT, Rietveld refinement).
- `Metric` -> `UO/PATO_Metric` (quantitative measurements with explicit units such as capacity retention, overpotential, ionic conductivity, surface exchange diffusion).
- `Task` -> `MeSH/ScientificTask` (scientific objective, reaction, or application).
- `Researcher` -> `PROV/Agent` (paper authors vs cited external literature authors with `et al.` intact, separated by `epistemic_stance`).
- `Conclusion` / `Condition` -> `IAO/Claim`, `OBI/ExperimentalCondition`. Ontology class tags are stored as node attributes (`ontology_class`, `ontology_domain`) rather than synthetic umbrella parent nodes; `is_a` / `part_of` edges are emitted strictly from text-grounded class/variant statements.

## 2. Reified (Qualified) Relation Model

Bare `(subject, predicate, object)` triples lose scientific validity across differing experimental conditions. Every edge produced by `scripts/reified_extractor.py` carries a mandatory `qualifiers` object:

- `condition`: temperature, pressure, electrolyte molarity, pH, gas atmosphere, cycle count, sintering profile, or replicate count `n`.
- `dose_or_parameter`: numeric measurements with compound physical units preserved intact (e.g., `mmol g-1 h-1`, `Wh kg-1`, `mS cm-1`, `cm2 s-1`).
- `sample_scope`: originating paper `source_id` preventing silent pooling across independent physical samples.
- `polarity`: `promotes` | `inhibits` | `neutral` | `no_significant_effect`.
- `certainty`: `high` | `moderate` | `low` | `uncertain`.
- `epistemic_stance`: `reported` (primary author findings) | `cited_other_work` (review/background citation) | `inferred` (speculative/hedged statement).
- `source_conflict` & `conflict_note`: marks condition-dependent reversals (split on `; however,`) or intra-source contradictions.
- Predicate discipline: `outperforms` strictly connects `Material`/`Method` comparisons (`Material -> Material`); `Material -> Metric` relations use `measures`, `promotes`, or `inhibits`.

## 3. Formal Structural Invariants (`scripts/graph_verifier.py`)

Before emitting `/app/output/result.json`, the verifier enforces six hard invariants:

1. **Zero Dangling Edge Endpoints**: Any edge whose `subject_id` or `object_id` does not exist in `nodes` is quarantined into `kg-audit.json` and `anomaly-report.json` (`dangling_endpoint_count == 0`).
2. **Strict Taxonomic DAG (`is_a` / `part_of`)**: Runs deterministic 3-color DFS over taxonomic edges; any detected cycle is logged with its exact node witness path and its closing back-edge is quarantined so `is_taxonomic_dag == true`.
3. **Verbatim Quote Verification**: Every `EvidenceAnchor` is checked against its indexed `(source_id, paragraph_id)` text. Exact and whitespace-normalized spans pass with zero `"..."` ellipsis; mismatches are flagged honestly (`verified: false`).
4. **Fake PDF Page Repair**: In non-PDF corpora, any agent-authored `Page N` / `p. N` locator is automatically resolved to the verified JATS `paragraph_id` (`pdf_page = null`).
5. **Paper-1 Root DOI Isolation Repair**: Non-primary nodes carrying Paper 1's DOI are automatically corrected to their own paper's DOI.
6. **Connectivity & Deterministic Query Execution**: Undirected BFS computes connected components and isolated nodes; custom/agent queries plus 4 built-in audit queries are deterministically executed into `query-results.json`.

## 4. Agent Overlay Schema (`--agent-json` or Preexisting Edited Outputs)

When the executing Agent reads the corpus deeply, it may write `/app/work/agent_graph.json` (or `/app/work/agent_judgement.json`) and invoke `scripts/run_skill_safe.py --input /input --work /app/work --out /app/output --agent-json /app/work/agent_graph.json`. Both native keys (`node_id`/`subject_id`/`object_id`/`alignments`/`verbatim_quote`) and common aliases (`id`/`source`/`target`/`alias_alignments`/`alias_groups`/`conflicts`/`quote`/`answers`) are accepted, verified verbatim, and merged cleanly without overwriting valid agent `deliverable` or `contract_fields`. Empty or null `contract_fields` entries are explicitly rejected and logged in `anomaly-report.json`.
