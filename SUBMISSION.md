# 作品提交说明 — 文献织图（ScholarWeave KG）

## 好任务

科研人员在跨论文梳理方法演进、材料性能与实验结论时，往往需要将多篇异构文献转化为可追责的知识图谱，但通用阅读或开放抽取常在四个环节失守：
1. **来源串位与伪跨篇**：直接读取清单根字段时容易把第一篇论文的 DOI、标题和作者误套到第二篇，或者把同一篇论文导出的 JSON 与 Markdown 双格式当成两篇独立证据。
2. **概念错并（同名异物与条件混淆）**：两篇论文可能共用同一缩写却指向完全不同的科研对象；即便使用同一种通用表征或计算方法，各自的物理样品、菌株/细胞系、测试介质与实验参数也不可合并为单一结论。
3. **关系失真与共现误连**：将引言中转述的前人结论误记为本文作者实测，或把同段出现的环境参数当作因果/优劣证据，会直接损害图谱的科学可信度。
4. **定位虚构与不可复查**：在仅有 JATS 段落文本、无原始 PDF 页码的语料中编造页码，或交付缺少原文逐字短引、查询无法实际重跑的自由摘要，导致同行和评审无法核验。

因此，打造一个能够在离线预算内稳定运行、将文献解析、来源隔离、保守对齐、认识论分层断言、增量编号保持与确定性查询合为一体的独立 Skill，能显著提升科研文献知识结构化的精度与可复核性。

## 好作品

**文献织图（ScholarWeave KG）** 采用纯标准库优先的净室模块化架构，目录清晰、文档与可复用资产齐备：

- **核心引擎 `scholar_weave/`**：基于不可变数据类（`@dataclass(frozen=True, slots=True)`）、领域枚举与结构模式匹配构建 6 个正交模块——`ontology.py`（类型与受控词表）、`ingestion.py`（多格式语料解析、清单根元数据首篇绑定、同篇镜像指纹去重、跨篇缩写一致性/同名异物探测、JATS XML 公式抽取及 `try/except ImportError` 保护的可选 PDF 读取）、`dossier_writer.py`（生成高信噪比中文勘测卷宗 `/app/work/dossier.md` 与 `/app/work/corpus_map.json`，首轮不预写空或 `partial` 状态的 `result.json`）、`graph_engine.py`（图谱校验、首篇编号保持的增量更新账本、确定性多类型查询执行器及 Markdown 图谱导出）、`veracity_guard.py`（原文逐字短引核验与高精度自动贴合、无 PDF 虚假页码与首篇 DOI 串篇自动修复、运行时契约根键对齐、诚实状态机、22,528 B 无损压缩与含文件 SHA-256 的异常/复核报告生成）及 `pipeline.py`。
- **双入口脚本**：`scripts/weave_cli.py` 提供 `survey` / `verify --autofix` / `selftest` 三项子命令；`scripts/run_skill.py` 提供独立的三态容错入口（正常样例、输入路径缺失、空契约均稳定返回退出码 0）。
- **可复用知识资产与中文手册**：提供 JSON Schema（`assets/kg-schema.json`）、6 类查询模板库（`assets/query-templates.json`）、取证边界策略（`assets/evidence-policy.json`）、`environment/resources.yaml` 资源清单以及 5 份按需查阅的中文专题手册（`references/*.md`），覆盖证据纪律、保守对齐与增量更新、断言认识论、运行时契约查询与异常兜底。
- **独立合成演示样例**：`samples/biofilm_kg_demo/` 构建了一组完全原创的双篇抗生物膜文献语料（MXene 光热抗海洋生物膜 vs DNase-I 水凝胶抗临床导管生物膜），完整涵盖同篇 Markdown 镜像剔除、跨篇共享方法缩写 `CLSM` 保守概念对齐、同名异物 `EPS`（胞外聚合物 vs 有效孔径）防错并、JATS 行内公式核对与未提供原始像素/毒性数据边界查询。

**调用方式**：执行阶段依次运行 `weave_cli.py survey` → 阅读 `/app/work/dossier.md` → 撰写 `/app/output/knowledge-graph.json` 与 `/app/output/result.json` → 运行 `weave_cli.py verify --autofix`，即可一次性落盘 6 份结构化可复核产物。

## 好效果

以下全部为本作品在离线合成样例与本地沙盒环境中可复现的客观运行观测（不含任何编造的官方评测分数）：

1. **内建六维离线自检（`weave_cli.py selftest`）**：在 `samples/biofilm_kg_demo/` 与合成异常夹具上验证 6 项核心能力全部通过——准确识别 2 篇独立论文并剔除 `primary-export.md` 同篇镜像；分离 `CLSM` 保守概念对齐与 `EPS` 同名异物冲突；在真实 `.xml` 临时文件下解析 `<inline-formula>`/`<sub>`/`<sup>` 公式标记；自动修复无 PDF 场景下的虚假 `Page 1` 与首篇 DOI 串篇泄露、贴合微小偏差引文并保持 `incremental_update_log` 编号连续；将超限冗余 `result.json` 无损压至 `<= 22,528 B`；在缺失目录与空契约输入下分别诚实输出 `input_error` 与 `insufficient_evidence`。
2. **静态合规与三态稳定性**：提交包全部为 UTF-8 纯文本且零缓存、零外部强依赖；`scripts/run_skill.py` 在正常、缺失、空输入三态测试中均以退出码 0 落盘合法 JSON。
3. **本地沙盒端到端回放验证**：在本地 DeepSeek Harness（`deepseek-v4.1-flash-1214`，`max_tokens=16384`）针对 `samples/biofilm_kg_demo/` 自主跑通全流程，低轮次内完整输出 `knowledge-graph.json`、`query-results.json`（实际执行 ≥3 项含子图、冲突与未提供数据边界的查询）、`graph-export.md`、`anomaly-report.json`、`run-review.md` 与契约根键零缺失、体积 `<= 22,528 B`、`status="answered"` 的 `result.json`。

**适用范围与已知局限**：本套件严格离线执行，仅依据输入语料中的真实段落建模，不检索外部知识库补全实体；对纯位图扫描件、未附带的补充材料或未公开原始数据仅如实记录不确定性边界，不推演缺失数值。
