---
name: scholar-weave-kg
description: 针对两篇及以上独立科研论文构建可回溯文献知识图谱：实现来源元数据隔离、同篇多格式镜像剔除、保守实体对齐与同名异物冲突留痕、区分作者实测与转述的有向关系断言、增量更新编号保持及确定性可回溯图谱查询。
---

# 文献织图（ScholarWeave KG）

本技能围绕多篇独立科研论文构建强证据、可复核的文献知识图谱，核心确保**抽得准、连得对、对得齐、查得到且回得去**。所有实质节点、有向边、对齐依据、冲突留痕与查询结果均锚定至独立论文 `source_id`、真实 JATS `paragraph_id`（有真实 PDF 时锚定 `[Page N]`）及连续逐字原文短引。

## 触发边界与操作铁律

- **应调用**：输入含多篇论文文本及清单（`corpus-manifest.json`、`primary-material.json`、`secondary-material.json`、`material.json`、JATS XML 或 PDF），需抽取实体与有向关系、辨析别名与同名冲突、记录增量更新并执行 ≥3 项图谱查询。
- **核心事实红线**：
  1. 清单根层 `doi`/`title`/`authors` 仅归属首篇，严禁复制到第二篇；同篇多格式镜像（如 JSON 与 Markdown 副本）不计跨篇证据。
  2. 通用术语相同不代表物理样品、模型实例、数据集或实验条件相同；同名异物缩写与条件冲突必须拆分独立节点并标注 `must_not_merge: true`。
  3. 仅对原文直接陈述的关系连边，明确区分作者实测（`reported`）、引述他人（`cited_other_work`）与附前提归纳（`inferred`）；绝不将段落共现写成因果或优劣边。
  4. 无真实 PDF 时仅用 JATS `paragraph_id`，严禁编造 `Page 1`/`第1页`；线性化行内公式对照原 XML 核验；未提供的图像像素、附件与底层数据如实登记不确定边界。
- **零探索高效纪律**：首轮立刻执行第 1 步；全程**严禁**调用 `cat`/`ls` 或多行 `python3 -c`，**严禁**读取 `scripts/*.py`、`scholar_weave/*.py` 或 `assets/*.json`（核心结构已完整列于下文）；除卷宗明确提示段落折叠外亦不重复读 `corpus_map.json`；读写文件统一使用 `read_file` 与 `write_file`。

## 四步闭环流程（严格 5–6 轮内完成收官）

### 第 1 步（Turn 1 立刻执行）— 语料勘测与来源隔离
```bash
python3 -B /skills/weekly-skill/scripts/weave_cli.py survey --input /input --work /app/work
```
只读盘点 `/input`（首轮不预写空或 `partial` 状态的 `result.json`），解析运行时 `output_contract` 与 `status` 枚举，完成来源隔离、镜像剔除、跨篇缩写/同名异物预警与 JATS 公式摘录，写出中文卷宗 `/app/work/dossier.md`。

### 第 2 步（Turn 2 单轮阅读）— 通读中文勘测卷宗
直接调用 `read_file` 读 `/app/work/dossier.md`（已包含全部元信息、契约键与原文段落；仅当卷宗声明有折叠段落时再补充读 `/app/work/corpus_map.json`），核清 `case_id`、必填根键、定位制式、对齐候选与同名冲突后立刻进入第 3 步。

### 第 3 步（Turn 3–4 并行或依次直写）— 写出中文图谱与契约主结果
所有中文阐释、适用条件、合并依据、冲突理由、查询语句与边界说明均用自然中文撰写，每条 `quote` 须**逐字原样复制**自卷宗原文（≤300 字符，严禁省略号拼接或改写）：

1. 用 `write_file` 写入 `/app/output/knowledge-graph.json`，顶层包含 8 个字段：
   - `schema_version`：固定 `"scholar-weave-kg/2.0"`
   - `papers`：`[{"source_id","doi","title","authors":[],"license","locator_mode","canonical_files":[],"mirror_files":[]}]`
   - `nodes`：`[{"id":"E01","canonical_name","aliases":[],"entity_type":"researcher|material|method|task|metric|finding","source_id","evidence":[{"source_id","paragraph_id","quote"}]}]`
   - `edges`：`[{"id":"R01","source":"E01","relation":"uses|evaluates|compares|outperforms|supports|contradicts|measured_by|depends_on","target":"E02","conditions","epistemic_status":"reported|cited_other_work|inferred","source_id","evidence":[...]}]`
   - `alias_alignments`：`[{"alignment_id":"A01","canonical_label","decision":"conservative_concept_only|deferred|rejected","members":["E.."],"merge_basis","scope_boundary","evidence":[...]}]`
   - `conflicts`：`[{"conflict_id":"C01","kind":"homonym|condition_mismatch|source_conflict|cooccurrence_not_causal","items":[...],"reason","must_not_merge":true,"evidence":[...]}]`
   - `incremental_update_log`：`[{"step":1,"source_id","preserved_node_ids":[],"added_node_ids":[...],"added_edge_ids":[...],"conflict_or_alignment_actions":[...]}]`
   - `queries`：≥3 条真实查询（含子图检索、对齐/冲突审计及未提供数据边界查询），每项含 `query_id`、`query`、`query_type`（`subgraph_retrieval|cross_paper_alignment|conflict_audit|epistemic_filter|boundary_check`）、`terms`、`answer_status`（`answered|answered_with_conflicts_preserved|undetermined_in_corpus`）、`result`、`evidence`。
2. 用 `write_file` 写入 `/app/output/result.json`（严格控容 `<= 22,528` 字节）：
   - 顶层原样回填 `case_id` 与 `output_contract` 声明的**每一个根键**（严禁空值或藏入嵌套对象）；语料有效且图谱与查询齐备时，`status` 直接填契约正向枚举（如 `"answered"`）；
   - `result` 综述两篇独立来源、保守对齐、未合并冲突、增量更新与查询结论并列明交付文件；`claims` 与 `evidence` 全量挂载独立论文逐字锚点；`uncertainties` 按四要素（`kind`/`item`/`detail`/`resolution`）写清同名冲突、公式 XML 核对与缺失原始数据边界。

### 第 4 步（Turn 5 终审收官）— 非阻断图谱校验、确定性查询与契约定稿
```bash
python3 -B /skills/weekly-skill/scripts/weave_cli.py verify --input /input --work /app/work --out /app/output --autofix
```
命令始终安全收口（退出码 0），确定性执行 ≥3 项查询产出 `/app/output/query-results.json`、导出 `/app/output/graph-export.md`、逐条核验并贴合近似引文、修复无 PDF 假页码与首篇 DOI 串篇、补齐契约根键并无损压控 `result.json <= 22,528 B`，同步产出 `/app/output/anomaly-report.json` 与 `/app/output/run-review.md`。只要终端返回 `"ready_to_deliver": true`，**立刻停止所有工具调用**并输出简洁中文交付总结。

## 异常边界与按需参考手册（Progressive Disclosure）

| 场景 / 手册 | 说明或按需路径 |
|---|---|
| 扫描件 / 缺失目录 / 预算趋紧 | 无文本层扫描件优先借助 `ocr-tool`/`pdf-render-tool` 并标推断，仍无文本写 `insufficient_evidence`；目录缺失写 `input_error`；预算趋紧则先落盘诚实结果标 `partial` |
| 证据定位与来源隔离纪律 | `references/provenance-discipline.md`（逐字短引、镜像去重、JATS 公式与覆盖度规范） |
| 跨篇对齐、冲突与增量更新 | `references/alignment-and-conflicts.md`（保守概念对齐、同名异物拆分与稳定编号） |
| 断言词表与认识论分层 | `references/assertion-epistemology.md`（实测 vs 转述 vs 共现禁令） |
| 动态契约、查询闭包与 22KB 压缩 | `references/contract-and-queries.md` 与 `references/failure-modes-and-recovery.md` |
| 可复用资产与三态安全入口 | `assets/kg-schema.json`、`assets/query-templates.json`、`assets/evidence-policy.json`、`scripts/run_skill.py`、`samples/biofilm_kg_demo/` |
