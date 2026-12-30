---
name: litkg-reified-builder
description: 面向多篇独立科研论文及语料清单构建具象化文献知识图谱：实现首篇根元数据隔离、同篇多格式镜像剔除、别名概念层保守对齐与同名异物拆分、带条件与认知立场的有向关系抽取、零悬空边与分类无环校验及可执行子图查询。
---

# 文献具象化知识图谱构建引擎（LitKG Reified Builder）

## 一、任务定位与触发边界

将多篇独立论文转化为可逐字追溯、带条件限定与形式化审计记录的科研知识图谱，并在验证后的图谱上实际运行结构化检索。

- **应启用**：输入包含两篇及以上独立论文语料与清单（`corpus-manifest.json`、`primary-material.json`、`secondary-material.json`、`material.json`、JATS XML、Markdown/CSV/TSV/JSONL/BibTeX/RIS 或 PDF），需抽取实体与限定关系、辨析缩写并执行图谱查询。
- **仅诊断情形**：指令仅要求盘点候选实体、关系草图或证据缺口时，只交付候选清单与缺口说明，不宣称已完成全图或查询。
- **严禁误触发**：仅有单篇文献的多种导出格式（不计跨篇证据）、要求强行合并不同论文的实验数值或物理样品，或要求反推未附带的图像像素、底层谱图与临床数据。

## 二、动态契约规范与字段语义路由表

1. **以运行期输入为准**：先读 `/input/case.json` 的 `output_contract`，自动解析五种合法形态——扁平键值字典、带 `description`/`enum`/`type: "path"` 的规格字典、JSON Schema `properties`、`required_fields`/`fields` 封装，以及字符串或对象列表（取 `name`/`key`/`field`），禁止硬编码键名。
2. **Byte-0 置顶与 20.5 KB 压实**：`/app/output/result.json` 首字节起依次放置 `case_id`、`status` 及 `output_contract` 全部根键，均须非空（禁 `null` 或空容器）；五阶无损压实保证体积 `<= 20,200 B`，绝不删减契约根键，绝不篡改原文逐字短引。
3. **语言与四态映射**：任务卡或契约含中文时，摘要、断言、对齐依据与不确定性使用自然中文，原文短引保持原语言连续子串。`status` 按运行期枚举映射：可读语料核验通过直落正向态（如 `answered`/`complete`，绝不滞留 `partial`）；输入缺失落 `input_error`；无可读段落或纯扫描 PDF 落 `insufficient_evidence`；仅阻塞未完成或近预算上限时标 `partial`。
4. **顺序敏感的契约键路由**（具体复合键排在泛化词根之前，杜绝字段类型错配）：

| 契约键匹配词（按从上至下优先级） | 路由类别 | 承载结构与内容 |
|---|---|---|
| `provenance_and_changes`, `render_and_version_log` | 变更溯源日志 | 构建模式、节点/边/查询计数与增量记录（优先于 `provenance`） |
| `knowledge_graph`, `knowledge` | 主图谱交付 | 汇总独立来源、对齐冲突、查询结论与六件套引用（优先于 `edge`） |
| `editable_source` | 可编辑源清单 | 实际读取的输入材料文件名列表（优先于 `source`） |
| `page_evidence_map`, `evidence_map`, `content_map` | 证据定位映射 | 断言到 `source_id`、`paragraph_id` 与逐字短引的逐条映射 |
| `compliance_check`, `export_check`, `graph_audit`, `verification`, `audit` | 形式化审计 | 悬空边（0）、分类 DAG 无环、引文核验率、假页码与串篇 DOI 修复数 |
| `status_reason` / `answer_status`, `status`, `state` | 理由 / 状态 | 客观状态说明 / 契约允许枚举值 |
| `unanswered_parts`, `unanswered`, `undetermined` | 无法判定缺口 | 共现拦截、缺失原始附件、不可读 PDF 等未解项 |
| `case_identifiers`, `case_id` | 案例标识 | 原样回填输入 `case_id` |
| `query_result`, `executed_quer`, `queries`, `query`, `answer`, `qa` | 实跑查询 | `>= 4` 组查询语句、命中子图节点/边、证据与不可判定边界 |
| `export`, `artifact`, `produced_file` | 产物清单 | `/app/output/` 下六件套交付文件路径与状态 |
| `citation`, `reference`, `bibliograph` | 参考文献 | 各篇独立论文 DOI、篇名与作者 |
| `evidence`, `sources`, `source_map`, `anchor`, `provenance`, `locator` | 逐字证据 | 含 `source_id`、`paragraph_id`、`locator_kind`、`pdf_page`、`verbatim_quote` |
| `source` / `coverage`, `scope` / `quality`, `metric`, `score` | 统计 / 覆盖 / 指标 | 已读与未读文件、段落与字符数、镜像剔除数、核验指标 |
| `claim`, `assertion`, `conclusion`, `finding` | 科研断言 | 标注 `reported`/`cited_other_work`/`inferred` 与独立论文锚点 |
| `uncertain`, `limit`, `open_question`, `human_review`, `conflict`, `exception`, `boundar` | 不确定与冲突 | 统一结构 `{kind, item, detail, resolution, source_ids, locators}` |
| `align`, `alias` / `entit`, `node` / `relation`, `edge`, `triple` | 对齐 / 实体 / 关系 | 概念对齐与同名异物、规范节点表、条件限定边表 |
| `main_result`, `deliverable`, `report`, `graph`, `result` / `summary` / `decision` | 主结果 / 摘要 / 变更 | 独立来源汇总与查询结论、摘要文本、构建与叠加决策日志 |
| `preserved` / `glossary`, `term` / `metadata` / 未命中键 | 保全 / 词表 / 通用 | 原样锚点、缩写词表、元信息；未命中键按形态产出非空结构 |

## 三、多篇科学图谱建模准则（M4 标准）

1. **双篇隔离与镜像去重**：`corpus-manifest.json` 根级 `doi`/`title`/`authors` 仅归属第一篇，绝不串至第二篇；校验器自动纠偏非首篇串篇 DOI。同篇多格式副本（清单同源或 4-gram 重叠 `>= 0.50`）标为 `same_paper_format_mirror` 并移出跨篇计数。
2. **实证实体与本体属性**：仅抽正文真实出现的 `Material`/`Method`/`Metric`/`Task`/`Researcher`/`Conclusion` 及条件节点；按论文优先注册命名样品；本体域写入节点属性，绝不臆造空壳伞形父节点；仅凭正文分类/组成句建立 `is_a`/`part_of` 边。
3. **保守对齐与同名异物保护**：跨篇共享通用方法且展开一致者标 `merged_concept_only`，并声明不合并物理样品、泛函参数与实验条件；同名缩写展开为不同物理量或量纲者强制拆为独立节点，写入 `alignments`（`separated_homonym`）、`conflicts`（`must_not_merge: true`）与 `uncertainties`。
4. **具象化有向边与立场三分**：每条边附 `condition`、`dose_or_parameter`（保全 `mmol g-1 h-1`、`Wh kg-1` 等复合单位）、`sample_scope`、`polarity`、`certainty`、`epistemic_stance` 与 `source_conflict`。`outperforms` 仅限材料/方法同类对比，材料至指标用 `measures`/`promotes`/`inhibits`；`reported`（作者实测）、`cited_other_work`（前人转述，保留 `et al.`）与 `inferred`（推测）严格区分；转折句拆分条件反转冲突；未做对照实验的共现句一律拦截至 `rejected_cooccurrences`。
5. **逐字引文与定位防伪**：`verbatim_quote` 为段落内未改写的连续子串，禁插 `"..."` 省略号。无 PDF 时仅用 JATS `paragraph_id`（`pdf_page=null`），校验器自动纠偏虚构 `Page 1`/`p. 2`/`第1页`；行内线性化公式对照 `secondary-publisher.xml` 核验；缺失谱图、像素与附件登记为 `unavailable_raw_artifact`，绝不反推。

## 四、快速收敛操作流程与回合纪律（6 轮内收官）

- **零探测纪律**：首轮直跑第 1 步。常规执行**无需**列举 `/skills/weekly-skill/`、**无需**阅读 `scripts/*.py`/`references/*.md`/`examples/`，亦不写临时探测脚本；全部接口与 Schema 均在本页及 `/app/work/corpus_brief.json` 完备给出。
- **预算守卫**：上限 64 轮请求、900 秒、单响应 16384 tokens；第 1 步即落盘契约齐全的六件套，再按需做精读叠加。

```bash
# 第 1 步（首轮即跑）：确定性多源解耦、具象化建图、审计与 4 组实跑查询
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --input /input --work /app/work --out /app/output

# 第 2 步：读 /app/work/corpus_brief.json 与原文，按需写 /app/work/agent_graph.json
# （兼容 agent_judgement.json 别名结构；亦支持直接修订 /app/output/knowledge-graph.json）

# 第 3 步（融合精读叠加、逐字引文复验、假页码与串篇 DOI 纠偏、压实 <= 20.5KB）
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --input /input --work /app/work --out /app/output --agent-json /app/work/agent_graph.json

# 第 4 步（终盘契约与体积复核，退出码 0 立即停调工具并交付中文总结）
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --verify-out --input /input --out /app/output
```

`/app/work/agent_graph.json` 叠加结构（第 1 步已预置 `/app/work/agent_graph_template.json`；兼容 `id`/`name`/`type`/`source`/`relation`/`target`/`alias_alignments`/`conflicts`/`quote`/`answers`）：

```json
{
  "case_id": "<原样case_id>",
  "nodes": [{"node_id": "ent_01", "canonical_name": "名称", "entity_type": "Material", "source_ids": ["p1"], "provenance": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "原文连续逐字片段"}]}],
  "edges": [{"subject_id": "ent_01", "predicate": "outperforms", "object_id": "ent_02", "qualifiers": {"condition": "条件", "dose_or_parameter": "带单位量值", "sample_scope": "p1", "polarity": "promotes", "certainty": "high", "epistemic_stance": "reported"}, "evidence": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "原文连续逐字片段"}]}],
  "alignments": [{"surface_term": "缩写", "decision": "separated_homonym", "node_ids": ["e1", "e2"], "rationale": "依据", "non_merge_boundary": "边界", "evidence": []}],
  "conflicts": [{"conflict_id": "cnf_01", "kind": "homonym", "items": ["对象A", "对象B"], "reason": "禁止合并原因", "must_not_merge": true, "evidence": []}],
  "queries": [{"query_id": "Q_domain", "title": "查询主题", "query_spec": "语句", "terms": ["关键词"], "status": "answered", "summary": "结论", "evidence": [], "undetermined_notes": []}],
  "claims": [{"text": "中文断言", "kind": "reported", "evidence": [{"source_id": "p1", "paragraph_id": "p1-1", "verbatim_quote": "原文连续逐字片段"}]}],
  "uncertainties": [{"kind": "homonym_conflict", "item": "对象", "detail": "客观描述", "resolution": "处置"}],
  "deliverable": "中文综合精读结论（完整保留，不被脚本覆盖）",
  "contract_fields": {}
}
```

- 附加模式：单案 `--case /input/case.json --output /app/output/result.json`；增量更新 `--prior-graph <旧图谱>`（保留既有节点编号）；离线自检 `--selftest`。终端仅印 `<= 1 KB` 紧凑 JSON。

## 五、六件套交付产物与形式化审计闸门

| 落盘路径 | 职责与验收要点 |
|---|---|
| `/app/output/result.json` | Byte-0 置顶全部契约根键与 `case_id`/`status`，`<= 20,200 B`，引文零省略号 |
| `/app/output/knowledge-graph.json` | 全量论文元数据、剔除镜像、规范节点、具象化边、对齐冲突、共现拦截与增量日志 |
| `/app/output/query-results.json` | 确定性实跑的 `>= 4` 组查询（含自定义查询与内置跨篇对齐/条件关系/边界/覆盖查询） |
| `/app/output/kg-audit.json` | 形式化审计：悬空边（`0`）、三色 DFS 分类 DAG、连通分量、引文核验率、假页码与串篇 DOI 修复数 |
| `/app/output/anomaly-report.json` | 异常自报：同名冲突、镜像、共现拦截、线性化公式、缺失附件、未读文件、隔离边与退回字段 |
| `/app/output/run-review.md` | 人工可复核的中文/双语综述报告：来源明细、对齐冲突、实跑查询与不确定性清单 |

交付前六项自检：1) `result.json` 覆盖全契约键且无 `null`/空容器；2) 双篇来源与 DOI 隔离、同篇镜像已剔除；3) 节点与边均带独立 `source_id`、`paragraph_id` 与逐字连续短引；4) 同名异物拆分、条件反转与转述分离、非因果共现已拦截；5) 实跑 `>= 4` 组查询并披露不可判定边界；6) `dangling_endpoint_count == 0`、`is_taxonomic_dag == true` 且 `status` 诚实一致。

## 六、异常退化与边界处置矩阵

| 场景 | 处置规范 | 状态与留痕 |
|---|---|---|
| 扫描 PDF 无文本层 | 提示调用 `ocr-tool`/`pdf-render-tool`（OCR 标推断）；仍无文本绝不猜测 | `insufficient_evidence`；记入 `uncertainties` 与 `anomaly-report.json` |
| 目录或 `case.json` 缺失 | 绝不崩溃，退出码 `0` 写出契约合法降级 JSON | `input_error`；标明缺失项与恢复指引 |
| 空输入 `{}` 或零段落 | 绝不编造实体、数值或引文，诚实声明无可读语料 | `insufficient_evidence`；记 `missing_or_empty_input` |
| 同篇多格式镜像 | 清单同源或 4-gram 重叠 `>= 0.50` 自动剥离 | 记入 `deduped_mirrors` 与 `anomaly-report.json` |
| 同名异物或条件相悖 | 拆为独立规范节点，标 `must_not_merge: true`，严禁混并数值 | 写入 `alignments`、`conflicts` 与 `uncertainties` |
| 线性化公式或缺失数据 | 对照 `secondary-publisher.xml` 核验；缺谱图/像素/附件绝不反推 | 写入 `formula_checks`、`unavailable_raw_artifact` 与 `Q3` |
| 未知契约键或空叠加值 | 未知键按形态产出非空实证结构；空 `contract_fields` 显式退回 | 记 `judgement_field_empty` 至 `anomaly-report.json` |
| 语料超长或近预算上限 | 在 `coverage` 登记已读/未读范围，收口保存现成果 | 诚实标 `partial`，严禁自评得分 |

## 七、离线自检、已知限制与随包资源

- **离线自检**：`python -B /skills/weekly-skill/scripts/run_skill_safe.py --selftest`（覆盖三态、多形态契约、Byte-0 置顶、六件套、压力压实、三色 DFS 检环、假页码与串篇 DOI 修复）。
- **限制声明**：离线确定性运行（纯标准库优先，可选 PDF/XML 库均经 `ImportError` 防护），不联网、不使用随机源或时间戳影响结果，绝不编造材料外数值或自评陈述。
- **随包清单**：`scripts/run_skill_safe.py`、`scripts/kg_models.py`、`scripts/corpus_loader.py`、`scripts/reified_extractor.py`、`scripts/graph_verifier.py`；`assets/kg_contract_schema.json`；`references/m4-reified-kg-spec.md`、`references/corpus-and-boundaries.md`、`references/contract-schema-aliases.md`；`examples/demo-case/`。
