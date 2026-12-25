---
name: litgraph-forge
description: 面向多篇独立科研论文的知识图谱构建与可回溯查询套件：自动隔离各篇 DOI 与实验条件、剔除同篇多格式副本、区分保守概念对齐与同名异物冲突、逐字锚定 JATS 段落或 PDF 页码并确定性执行多跳图谱查询。
---

# 科研文献图谱工坊（LitGraph Forge）

本工具链专为多篇独立科研论文构建可回溯的中文知识图谱而设计：实现论文级元信息与实验条件严格隔离、同篇多格式镜像去重、保守概念对齐与同名异物冲突留痕、原文逐字证据锚定，以及确定性结构化图谱查询。

## 适用范围与核心禁令

- **应启用**：输入目录包含两篇及以上独立论文语料（`corpus-manifest.json`、`primary-material.json`、`secondary-material.json`、`material.json`、JATS XML 或真实 PDF），需抽取带逐字证据的实体与有向关系、辨析别名与同名冲突并执行图谱查询。
- **事实边界禁令**：同篇不同格式副本（如 JSON 与 Markdown 镜像）绝不计为跨篇证据；不同论文的物理样品、催化剂、模型实例与实验条件绝不强行合并；无 PDF 时严禁捏造 `Page 1` 等虚假页码；绝不推断未提供的图像像素、附件或底层谱图数据。
- **零探索高效禁令**：收到任务后**首轮直接运行第 1 步命令**。标准执行中**严禁**列举 `/skills/weekly-skill/` 或 `/app/output/` 目录、**严禁**读取 `litgraph_forge/*.py`、`bin/*.py`、`references/*.md`、`samples/` 或 `SUBMISSION.md`，亦**严禁**调用 `ls` 或临时 `python3 -c` 脚本——全部必要规范已完整内嵌于本页与盘点卷宗。

## 四回合标准执行协议（严格按序推进，5 轮内收官）

### 第 1 步（Turn 1 立刻执行）— 语料盘点与来源隔离
```bash
python3 -B /skills/weekly-skill/bin/litgraph_cli.py inspect --input /input --work /app/work --out /app/output
```
命令自动解析 `/input/case.json` 运行时契约与 `corpus-manifest.json`，将清单根元数据严格限定于首篇、通过内容指纹剔除同篇镜像副本、预警跨篇共享缩写与同名异物冲突、提取 JATS 原始公式标记，并在 `/app/work/` 生成中文盘点卷宗 `corpus_dossier.md` 与结构化索引 `corpus_brief.json`。

### 第 2 步（Turn 2 单轮读取）— 审阅盘点卷宗
直接调用 `read_file` 阅读 `/app/work/corpus_dossier.md`（仅当卷宗明确提示正文超长截断时，再补充读取 `/app/work/corpus_brief.json`）。核对以下四项要点后立即进入第 3 步撰写，不再额外探索：
1. `case_id`、`output_contract` 全部顶层必填根键及 `status` 允许枚举值；
2. 每篇独立论文专属的 `source_id`、`doi`、`title`、作者及被剔除的同篇副本；
3. 当前定位规范 `locator_scheme`（无 PDF 时仅引用真实 JATS `paragraph_id`，含 PDF 时引用真实 `[Page N]`）；
4. 跨篇共享缩写候选（仅限概念层保守对齐）与同名异物冲突（必须拆分独立节点并留痕）。

### 第 3 步（Turn 3–4 并行或依次直写）— 撰写中文图谱与契约主结果
所有实体说明、关系适用条件、对齐依据、冲突理由、查询语句、结论摘要与边界披露均使用**自然中文**撰写，每条 `quote` 必须**逐字原样复制**自卷宗对应论文原文：

1. 调用 `write_file` 写入 `/app/output/knowledge-graph.json`，顶层包含六个必填键：
   - `papers`：`[{"source_id":"...","doi":"...","title":"...","canonical_files":["..."],"duplicate_format_mirrors":["..."]}]`
   - `nodes`：`[{"id":"E01","canonical_name":"...","aliases":["..."],"entity_type":"material|method|task|metric|finding|researcher","source_id":"...","evidence":[{"source_id":"...","paragraph_id":"...","quote":"原文逐字短引"}]}]`
   - `edges`：`[{"id":"R01","source":"E01","relation":"uses|compares|outperforms|supports|contradicts|measured_by","target":"E02","conditions":"中文限定条件","epistemic_status":"reported|inferred|cited_other_work","source_id":"...","evidence":[{"source_id":"...","paragraph_id":"...","quote":"原文逐字短引"}]}]`
   - `alias_alignments`：`[{"alignment_id":"A01","canonical_label":"...","decision":"conservative_concept_only","members":["E..","E.."],"merge_basis":"中文说明仅做概念对齐、不合并样品/条件","evidence":[...]}]`
   - `conflicts`：`[{"conflict_id":"C01","kind":"homonym|condition_mismatch|source_conflict","items":["...","..."],"reason":"中文说明严禁合并原因","must_not_merge":true,"evidence":[...]}]`
   - `queries`：至少 3 条真实结构化查询（覆盖实体关系子图、跨篇冲突/对齐查验与缺失数据边界），每条包含 `query_id`、`query`、`query_type`、`terms`、`answer_status`（`answered` / `answered_with_conflicts_preserved` / `undetermined_in_corpus`）、`result`、`evidence`。
2. 调用 `write_file` 写入 `/app/output/result.json`（严格控容 `<= 22,528` 字节 / 22 KB）：
   - 顶层原样包含 `case_id` 以及 `/input/case.json -> output_contract` 声明的**每一个根键**（严禁藏于嵌套子对象，且均不得为空）；
   - 输入语料可读且已完成图谱与查询时，`status` 直接填写契约正向枚举（通常为 `"answered"`），严禁停留在 `"partial"`；
   - `result` 摘要明确引用 `knowledge-graph.json`、`query-results.json`、`kg-audit.json`，精炼汇报两篇独立来源统计、保守对齐、未合并冲突及 ≥3 项查询结论；`claims` 与 `evidence` 携带独立论文逐字锚点；`uncertainties` 写清同名冲突、线性化公式 JATS 核对与缺失原始数据的边界。

### 第 4 步（终审收官）— 确定性查询、引文对齐与契约审计
```bash
python3 -B /skills/weekly-skill/bin/litgraph_cli.py audit --input /input --work /app/work --out /app/output --autofix
```
审计命令自动完成四项闭环动作：对 `knowledge-graph.json` 确定性执行 ≥3 项查询落盘 `/app/output/query-results.json`；逐字核验并自动对齐 `>= 0.88` 近似引文、修复无 PDF 假页码与首篇 DOI 串篇；自动提升嵌套契约键、按运行期枚举映射 `status` 并将 `result.json` 无损压回 `<= 22,528 B`；生成 `/app/output/kg-audit.json` 与中文复核报告 `/app/output/run-review.md`。只要终端输出 `"ok": true`，说明全部 5 个交付文件均已落盘且核验完毕——**立刻停止所有工具调用**，切勿再列出或复读 `/app/output/`，直接输出简洁中文交付总结。

## 交付物清单一览

| 输出路径 | 核心内容与核验重点 |
|---|---|
| `/app/output/knowledge-graph.json` | 论文隔离元信息、节点、有向边、保守别名对齐、未合并冲突与查询定义 |
| `/app/output/query-results.json` | 引擎确定性执行的 ≥3 项结构化图谱查询结果与完整证据闭合链 |
| `/app/output/kg-audit.json` | 机器审计报告：逐字引文命中率、防假页码/防串篇修复记录与体积预算 |
| `/app/output/result.json` | 契约根键齐全、体积 `<= 22,528 B`、状态精确映射的中文主交付结果 |
| `/app/output/run-review.md` | 面向人工复核的中文来源明细、查询摘要与非阻断提示清单 |

## 跨篇辨析、认识论分层与异常对照表

| 场景类别 | 判定与建模准则 | 产物落盘与状态要求 |
|---|---|---|
| 同篇多格式镜像 | 指纹重合 ≥ 0.70 视为同一论文副本 | 写入 `duplicate_format_mirrors`，绝不计跨篇证据 |
| 跨篇共享通用缩写 | 全称语义一致但样品/参数/条件不同 | 写入 `alias_alignments` 标保守概念对齐，条件分离 |
| 跨篇同名异物缩写 | 同一缩写对应不同物理量或科研对象 | 建独立节点并写入 `conflicts`（`must_not_merge: true`） |
| 作者实测 vs 转述 vs 共现 | 实测 `reported`，引述前人 `cited_other_work` | 单纯共现未对照实验者绝不建因果或优劣边 |
| 线性化公式与缺失谱图 | 对照 JATS XML 原始标记核验上下标 | 缺失图像/谱图查询标 `undetermined_in_corpus` |
| 缺失目录或无文本扫描件 | 严禁编造实体或猜测扫描图像文字 | 目录缺失标 `input_error`，无文本标 `insufficient_evidence` |

## 容错入口与按需参考手册

- 独立三态容错包装入口：`scripts/run_skill_safe.py`（正常 / 缺失 / 空输入均安全返回退出码 0）
- 仅在遇到罕见复杂边界时按需查阅：`references/provenance_and_alignment.md`、`references/schema_and_queries.md`、`references/contract_and_boundaries.md`
