# 提交说明：文献具象化知识图谱构建引擎（LitKG Reified Builder v2）

## 一、好任务：破解多篇科研语料建图的四项核心难题

将多篇独立学术论文转化为可检索、可溯源的科学知识图谱，是材料机理归纳、方法演进对比与跨文献证据核查的关键底座。然而，通用大模型直接从原始论文抽取三元组时极易陷入四类失真：

1. **首篇元数据跨篇串味与镜像伪印证**：当输入包同时附带清单文件、主次论文 JSON 以及同篇 Markdown 导出件时，未经隔离的流程常把第一篇的根 DOI 与作者套用到第二篇，或把同一论文的两种文件格式错计为跨篇独立印证。
2. **丢失实验边界与认知立场混叠**：把科学陈述压缩为无条件裸三元组会抹去温度、气氛、电解液浓度、样本量与循环次数等关键前提，甚至将前人综述转述或未经对照试验的共现语句错误拔高为作者实测因果。
3. **同名缩写错并而忽略物理量纲差异**：不同论文的同名缩写可能代表完全无关的物理量；即便是通用表征方法，也只允许在概念层做保守关联，绝不能把两篇论文各自的物理样品与数值结果混为一谈。
4. **定位失真与结构缺陷难以自检**：无分页 PDF 时捏造“第 1 页”页码、引文被改写或加省略号导致无法原文找回，以及图谱中潜藏悬空边端点、分类环路或超体积契约 JSON 截断。

本作品围绕上述真实痛点，构建了一套离线确定性、支持深度精读叠加且全程形式化自验的具象化文献知识图谱 Skill。

## 二、好作品：模块化可审计流水线与标准调用协议

本提交包坚持纯 Python 标准库优先架构（所有可选 PDF/XML 第三方解析库均以 `try/except ImportError` 防护并提供纯标准库退路），由五个职责清晰的模块与完备规格文档构成：

- `scripts/kg_models.py`：定义科研实体六大核心类别、本体域属性映射、具象化边限定符模型，以及支持字典、对象列表、字符串列表与 JSON Schema `properties` 的动态 `output_contract` 顺序优先语义路由器。
- `scripts/corpus_loader.py`：递归载入多格式科研语料（JSON、JSONL、JATS XML 段落与公式标记、Markdown、CSV/TSV、BibTeX/RIS 及 PDF），严格限定清单根级元信息仅归属首篇，结合清单映射与 4-gram 词片重叠剥离同篇镜像，同时精准摘取线性化行内公式与未提供原始附件边界。
- `scripts/reified_extractor.py`：按论文独立注册命名样品并执行缩写聚类消歧，自动区分概念层保守对齐与同名异物强制拆分；抽取携带条件、复合量纲数值、极性、确定性与认知立场的具象化有向边；按转折子句拆分源内条件反转冲突并拦截非因果共现；支持 `--prior-graph` 增量保留既有节点编号及 `--agent-json` 精读叠加（同时兼容常见字段别名）。
- `scripts/graph_verifier.py`：实施六项硬性形式化校验——零悬空边隔离、三色 DFS 分类树无环（DAG）检环与回边隔离、无向 BFS 连通度统计、原文逐字短引核验（零省略号拼接）、无 PDF 场景虚构页码纠偏与非首篇串篇 DOI 自动修复，并确定性执行自定义与 4 组内置结构化查询。
- `scripts/run_skill_safe.py`：统一双模安全入口（支持 `--input/--work/--out`、`--case/--output`、`--verify-out` 与 `--selftest`），实现契约根键 Byte-0 顶层置顶与五阶无损字节压实（`result.json <= 20,200 B`），同步落盘六件套可核验产物：`result.json`、`knowledge-graph.json`、`query-results.json`、`kg-audit.json`、`anomaly-report.json` 与 `run-review.md`。

### 典型执行方式

```bash
# 第 1 步：确定性构图、全量审计与紧凑简报生成（/app/work/corpus_brief.json）
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --input /input --work /app/work --out /app/output

# 第 2 步（可选精读叠加）：采纳 /app/work/agent_graph.json，复验引文与不变量后压实交付
python -B /skills/weekly-skill/scripts/run_skill_safe.py \
  --input /input --work /app/work --out /app/output \
  --agent-json /app/work/agent_graph.json
```

### 适用条件与边界约束

- 严格限定在输入包内真实文献范围作答，不联网检索、不依赖随机源或系统时间，重复运行结论完全一致。
- 面对无文本层扫描 PDF 时如实记录不可读边界并提示调用平台 OCR/渲染工具；缺失目录返回 `input_error`，空语料返回 `insufficient_evidence`，绝不编造任何实体、页码或实验数值。

## 三、好效果：离线验证对照与可复核改进点

正式评测中的基础 Agent 对照由平台统一运行生成，本说明不虚构任何评分数字。在原创的双篇钠离子正极与固态电解质离线合成样例（`examples/demo-case/`，仅用于接口与逻辑验证）及全量自检套件中，本方案相对朴素流程具备以下可逐条核验的改进：

| 核验维度 | 朴素单轮抽取常见失真 | LitKG Reified Builder v2 可复核机制 |
|---|---|---|
| 多篇来源与镜像去重 | 易将第一篇 DOI 套用到第二篇，常把同篇 Markdown 误作独立来源 | 根元数据严格隔离 + 首篇 DOI 串篇自动修复 + 剔除 `primary-export.md` 同篇副本 |
| 缩写歧义与冲突保留 | 常强行归并同名缩写 `SED`，导致能量密度与表面扩散概念混叠 | 自动识别量纲与展开分歧，拆分为两独立规范节点并写入 `alignments`/`conflicts`/`anomaly-report.json` |
| 关系精度与共现防错 | 裸三元组丢失条件与复合单位，误把环境湿度共现连成因果边 | 限定符完整保留实验条件与复合单位，拆分转折反转冲突，显式拦截非因果共现并隔离 `et al.` 外部转述 |
| 形式化图谱与契约兜底 | 易现悬空边、分类环、假页码、省略号截断引文或漏填契约根键 | 零悬空边、三色 DFS DAG 校验、假页码纠偏、逐字连续引文 100% 校验、Byte-0 契约置顶与 `<= 20.5 KB` 无损压实 |
| 三态稳健性与全产物闭环 | 缺失或空输入易异常退出，辅助审计文件缺失 | 正常/缺失/空输入三态退出码均为 `0`，稳定落盘全部六件套交付文件并通过 `--selftest` 全部检查项 |

### 离线复现检验记录

在本地独立隔离环境中运行 `--selftest`、三态冒烟脚本及跨样例端到端检验，全部覆盖以下客观结果：六件套产物齐全（`result.json`、`knowledge-graph.json`、`query-results.json`、`kg-audit.json`、`anomaly-report.json`、`run-review.md`）、`result.json` 在常规与超载压力输入下均稳定压实于 `20.5 KB` 以内、逐字引文零省略号且核验率 100%、悬空边为 0、分类树严格无环，包内全部为纯净 UTF-8 文本文件且无字节码缓存残留。
