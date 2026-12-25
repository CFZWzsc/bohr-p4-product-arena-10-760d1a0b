# 图谱结构、认识论分层与确定性查询说明

## 1. `knowledge-graph.json` 标准结构
```json
{
  "schema": "litgraph-kg/2.0",
  "papers": [{"source_id": "paper_a", "doi": "...", "title": "...", "canonical_files": ["..."], "duplicate_format_mirrors": []}],
  "nodes": [
    {
      "id": "E01",
      "canonical_name": "规范实体名",
      "aliases": ["缩写或别称"],
      "entity_type": "material|method|task|metric|finding|researcher",
      "source_id": "paper_a",
      "evidence": [{"source_id": "paper_a", "paragraph_id": "sec1-p1", "quote": "逐字原文片段"}]
    }
  ],
  "edges": [
    {
      "id": "R01",
      "source": "E01",
      "relation": "uses|compares|outperforms|supports|contradicts|measured_by",
      "target": "E02",
      "conditions": "适用温度、介质、样本量等限定条件",
      "epistemic_status": "reported|inferred|cited_other_work",
      "source_id": "paper_a",
      "evidence": [{"source_id": "paper_a", "paragraph_id": "sec2-p1", "quote": "逐字原文片段"}]
    }
  ],
  "alias_alignments": [
    {
      "alignment_id": "A01",
      "canonical_label": "跨篇概念规范名",
      "decision": "conservative_concept_only",
      "members": ["E02", "E07"],
      "merge_basis": "中文说明为何仅做概念层对齐而不合并具体实验条件",
      "evidence": [{"source_id": "paper_a", "paragraph_id": "sec1-p1", "quote": "逐字原文片段"}]
    }
  ],
  "conflicts": [
    {
      "conflict_id": "C01",
      "kind": "homonym|condition_mismatch|source_conflict",
      "items": ["对象A（来源1）", "对象B（来源2）"],
      "reason": "中文说明为何禁止合并",
      "must_not_merge": true,
      "evidence": [{"source_id": "paper_b", "paragraph_id": "sec1-p1", "quote": "逐字原文片段"}]
    }
  ],
  "queries": [
    {
      "query_id": "Q1",
      "query": "中文自然语言查询问题",
      "query_type": "subgraph_retrieval|conflict_audit|boundary_check",
      "terms": ["关键词1", "关键词2"],
      "answer_status": "answered|answered_with_conflicts_preserved|undetermined_in_corpus",
      "result": "中文查询结论摘要",
      "evidence": [{"source_id": "paper_a", "paragraph_id": "sec2-p1", "quote": "逐字原文片段"}]
    }
  ]
}
```

## 2. 认识论分层原则
- `reported`：本文作者在其自身实验或计算中直接观察并报告的事实关系。
- `cited_other_work`：作者在引言或相关工作中转述他人研究得出的观点，必须与本文结论隔离。
- `inferred`：基于原文多项记录审慎归纳的边界说明；单纯在同一段共现的两个变量（如记录了湿度但未做对照实验）**不得**建为因果或优劣边。

## 3. 确定性查询执行
`GraphQueryEngine` 会对 `knowledge-graph.json` 中的 `queries` 逐条做索引检索并闭合证据链，输出 `/app/output/query-results.json`。若图谱内声明不足 3 条查询，引擎将自动补齐来源分区、认识论分层与冲突盘点三项内置审计查询，确保始终实际执行 ≥3 项查询。
