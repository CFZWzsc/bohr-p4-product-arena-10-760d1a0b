# M4 Reified Literature Knowledge Graph Specification

## 1. Canonical Entity & Ontology Typing

Every extracted node in `knowledge-graph.json` is anchored to verbatim spans in source text and assigned a controlled entity type plus an ontology domain cue (`scripts/kg_models.py`):

- `Material` -> `ChEBI/MaterialsOntology` (chemical compositions, layered oxides, ceramics, catalysts, electrolytes, membranes, named samples).
- `Method` -> `EDAM/OBI_Method` (analytical, characterization, computational, or synthesis methods such as XRD, EIS, DFT, Rietveld refinement).
- `Metric` -> `UO/PATO_Metric` (quantitative measurements with explicit units such as capacity retention, overpotential, ionic conductivity, surface exchange diffusion).
- `Task` -> `MeSH/ScientificTask` (scientific objective, reaction, or application).
- `Researcher` -> `PROV/Agent` (paper authors vs cited external literature authors, separated by `epistemic_stance`).
- `Conclusion` / `Condition` -> `IAO/Claim`, `OBI/ExperimentalCondition`. Ontology class tags are stored as node attributes (`ontology_class`, `ontology_domain`) rather than synthetic umbrella parent nodes; `is_a` / `part_of` edges are emitted strictly from text-grounded class/variant statements.

## 2. Reified (Qualified) Relation Model

Bare `(subject, predicate, object)` triples lose scientific validity across differing experimental conditions. Every edge produced by `scripts/reified_extractor.py` carries a mandatory `qualifiers` object:

- `condition`: temperature, pressure, electrolyte molarity, pH, gas atmosphere, cycle count, sintering profile, or replicate count `n`.
- `dose_or_parameter`: numeric measurements with physical units grounded in the cited sentence.
- `sample_scope`: originating paper `source_id` preventing silent pooling across independent physical samples.
- `polarity`: `promotes` | `inhibits` | `neutral` | `no_significant_effect`.
- `certainty`: `high` | `moderate` | `low` | `uncertain`.
- `epistemic_stance`: `reported` (primary author findings) | `cited_other_work` (review/background citation) | `inferred` (speculative/hedged statement).
- `source_conflict` & `conflict_note`: marks condition-dependent reversals or intra-source contradictions.

## 3. Formal Structural Invariants (`scripts/graph_verifier.py`)

Before emitting `/app/output/result.json`, the verifier enforces four hard invariants:

1. **Zero Dangling Edge Endpoints**: Any edge whose `subject_id` or `object_id` does not exist in `nodes` is quarantined into `kg-audit.json` (`dangling_endpoint_count == 0`).
2. **Strict Taxonomic DAG (`is_a` / `part_of`)**: Runs deterministic 3-color DFS over taxonomic edges; any detected cycle is logged with its exact node witness path and its closing back-edge is quarantined so `is_taxonomic_dag == true`.
3. **Verbatim Quote Verification**: Every `EvidenceAnchor` is checked against the indexed `(source_id, paragraph_id)` text. Exact and whitespace-normalized spans pass; minor formatting variations snap only within the cited paragraph; mismatches are honestly flagged `verified: false`.
4. **Connectivity & Coverage Reporting**: Undirected BFS computes connected components and isolated nodes without hiding orphans.

## 4. Agent Overlay Schema (`--agent-json`)

When the executing Agent reads the full corpus deeply, it may write `/app/work/agent_graph.json` and invoke `scripts/run_skill_safe.py --agent-json /app/work/agent_graph.json`:

```json
{
  "nodes": [
    {
      "node_id": "ent_custom_01",
      "canonical_name": "NFM-O3 cathode",
      "entity_type": "Material",
      "aliases": ["NaNi0.4Fe0.2Mn0.4O2"],
      "source_ids": ["paper_na_cathode"],
      "epistemic_stance": "reported",
      "provenance": [{"source_id": "paper_na_cathode", "paragraph_id": "nc-m1", "verbatim_quote": "..."}]
    }
  ],
  "edges": [
    {
      "subject_id": "ent_custom_01",
      "predicate": "outperforms",
      "object_id": "ent_ref_01",
      "qualifiers": {
        "condition": "25 °C at 0.5 C",
        "dose_or_parameter": "412 Wh kg-1",
        "polarity": "promotes",
        "certainty": "high",
        "epistemic_stance": "reported"
      },
      "evidence": [{"source_id": "paper_na_cathode", "paragraph_id": "nc-r1", "verbatim_quote": "..."}]
    }
  ],
  "alignments": [],
  "queries": [],
  "claims": [],
  "uncertainties": [],
  "deliverable": "Concise grounded synthesis",
  "contract_fields": {}
}
```

Agent-provided `deliverable`, `claims`, `queries`, and `contract_fields` are preserved verbatim without being overwritten by deterministic placeholders, while all evidence anchors and graph invariants remain verified.
