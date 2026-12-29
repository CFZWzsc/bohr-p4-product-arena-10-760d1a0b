---
name: litkg-reified-builder
description: 从两篇及以上独立科研论文与语料清单构建带条件限定关系、别名与同名异物处置、逐字来源锚点及可执行子图查询的文献知识图谱，并在落盘前完成无悬空边与分类环校验。
---

# 文献具象化知识图谱构建（LitKG Reified Builder）

## 1. 适用范围与运行契约

- **输入**：`/input/case.json`（含 `case_id`、`task_instruction`、`output_contract`）、`/input/task.md` 以及语料文件（`corpus-manifest.json`、`material.json`、`primary-material.json`、`secondary-material.json`、`secondary-publisher.xml` 或 `.md/.txt/.csv/.pdf`）。
- **契约与语言对齐**：先解析 `output_contract`（支持字典或字段列表），最终 `/app/output/result.json` 必须覆盖全部契约键并原样保留 `case_id`，体积压实至 `<= 20,500 B`；中文任务下摘要、断言、对齐理由与不确定性均使用自然中文表述，原文 `verbatim_quote` 保持论文原语言逐字完整子串（绝不截断加 `...`）。
- **状态决策**：正常语料完成核验后返回契约允许的正向态（`answered` / `complete`）；输入缺失返回 `input_error` / `missing_input`；空语料返回 `insufficient_evidence`；仅遇阻塞性未完成项时标 `partial`。

## 2. 科学图谱核心纪律（M4 标准）

1. **双篇隔离与镜像剔除**：`corpus-manifest.json` 根级 `doi`/`title`/`authors` 仅属第一篇，严禁套用至第二篇；同篇多格式副本（如 JSON 与 Markdown 镜像）经去重标记后不计入跨篇独立来源。
2. **实体消歧与同名异物保护**：仅抽取原文真实出现的 `Material`/`Method`/`Metric`/`Task`/`Researcher`/`Conclusion`（不构造空壳伞形分类节点）；跨篇通用方法仅概念层保守对齐并声明条件不可合并边界；同一缩写展开为不同物理概念或量纲时强制拆分为独立节点。
3. **具象化限定关系**：每条边携带 `condition`、`dose_or_parameter`、`polarity`、`certainty`、`epistemic_stance`（`reported` 作者实测 vs `cited_other_work` 他人综述转述 vs `inferred`）及 `source_conflict`。`outperforms` 仅用于材料/方法同类比较，材料到指标使用 `measures`/`promotes`/`inhibits`；未做对照的共现句严禁建因果边。
4. **逐字定位与防伪造**：节点与边绑定 `source_id`、JATS `paragraph_id`（无 PDF 时 `pdf_page=null`，严禁伪造页码）及未经篡改的原文短引；线性化公式对照 `secondary-publisher.xml` 核验；缺失谱图/图像像素/附件一律登记为未报告边界。
5. **形式化审计与查询**：自动核验零悬空边、文本实证 `is_a`/`part_of` 三色 DFS 无环、逐字引文命中率，并实际执行 ≥4 组子图查询。

## 3. 快速收敛工作流（无需翻阅脚本源码，6 步内收口）

```bash
# 步骤 1：初构确定性图谱，并在 /app/work/ 生成 corpus_brief.json 与 agent_graph_template.json
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --input /input --work /app/work --out /app/output

# 步骤 2：直接阅读 /app/work/corpus_brief.json 与原文，参照下方结构写入 /app/work/agent_graph.json
# 步骤 3：采纳 Agent 精读叠加层并核验引文/DAG/悬空边，压实 result.json <= 20.5KB
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --input /input --work /app/work --out /app/output --agent-json /app/work/agent_graph.json
```

`/app/work/agent_graph.json` 最小有效结构（亦可直接改写 `/app/work/agent_graph_template.json`）：

```json
{
  "case_id": "<原样case_id>",
  "nodes": [{"node_id": "ent_01", "canonical_name": "名称", "entity_type": "Material", "source_ids": ["p1"], "provenance": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "原文逐字片段"}]}],
  "edges": [{"subject_id": "ent_01", "predicate": "outperforms", "object_id": "ent_02", "qualifiers": {"condition": "条件", "dose_or_parameter": "量值", "polarity": "promotes", "certainty": "high", "epistemic_stance": "reported"}, "evidence": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "原文逐字片段"}]}],
  "alignments": [{"surface_term": "缩写", "decision": "separated_homonym", "node_ids": ["e1", "e2"], "rationale": "不合并依据", "non_merge_boundary": "边界", "evidence": []}],
  "queries": [{"query_id": "Q_custom", "title": "查询名", "query_spec": "语句", "status": "answered", "summary": "结论", "evidence": [], "undetermined_notes": []}],
  "claims": [{"text": "中文断言", "kind": "reported", "evidence": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "原文逐字片段"}]}],
  "uncertainties": [{"kind": "homonym_conflict", "item": "对象", "detail": "客观描述", "resolution": "处置"}],
  "deliverable": "中文综合结论（完整保留，不被脚本覆盖）",
  "contract_fields": {}
}
```

- 亦支持单案调用 `--case /input/case.json --output /app/output/result.json`、增量更新 `--prior-graph <path>` 与离线自检 `--selftest`；stdout 仅打印 `<= 1 KB` 紧凑 JSON。

## 4. 产物清单、异常退化与扩展参考

| 路径 | 职责与验收要点 |
|---|---|
| `/app/output/result.json` | 满足 `output_contract` 全部键与 `case_id`，`<= 20,500 B`，全部 `verbatim_quote` 零截断篡改 |
| `/app/output/knowledge-graph.json` | 全量规范实体、具象化边、对齐/同名异物决策、共现拦截及增量日志 |
| `/app/output/query-results.json` | 实际执行的 ≥4 组查询语句、命中子图、逐字证据及无法判定说明 |
| `/app/output/kg-audit.json` | 悬空边（0）、三色 DFS 分类 DAG、连通分量、引文核验率与元数据隔离审计 |
| `/app/output/graph-report.md` | 人类可复核的中文/双语图谱摘要报告 |

- **异常退化**：扫描 PDF 无文本层记录 `pdf_unreadable_or_scanned` 并提示调用 OCR/渲染工具；缺失或空输入仍退出码 `0` 写诚实状态；模块脚本：`scripts/run_skill_safe.py`、`scripts/kg_models.py`、`scripts/corpus_loader.py`、`scripts/reified_extractor.py`、`scripts/graph_verifier.py`；参考：`references/m4-reified-kg-spec.md`、`references/corpus-and-boundaries.md`、`assets/kg_contract_schema.json`、`examples/demo-case/`。
