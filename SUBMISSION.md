# 作品提交说明 — 科研文献图谱工坊（LitGraph Forge）

## 好任务

跨文献构建科研知识图谱在实际科研阅读中长期面临四类高频陷阱：其一，不同论文常共享同一英文缩写却指代截然不同的物理量或技术实体（同名异物），盲目合并会直接污染后续推理；其二，将多篇论文的根元信息（如第一篇的 DOI 与作者）错误套用到第二篇，或把同篇论文的 JSON 与 Markdown 双格式误判为跨篇佐证，会造成严重的溯源失真；其三，文本中两个概念并列出现或综述转述前人观点，并不等同于本文作者通过实验证实的优劣或因果关系；其四，缺乏真实 PDF 页码时若臆造“Page 1”等假定位，或在输出契约字段遗漏、体积超限时仓促交卷，会导致图谱无法被同行复核。

因此，一套能够在多篇异构科研语料上自动执行来源隔离、同篇副本去重、保守概念对齐、同名冲突保留、逐字证据锚定与确定性结构化查询的独立 Skill 工具链，对提升科研信息抽取的严谨度与可核验性具有重要实用价值。

## 好作品

**LitGraph Forge** 采用完全独立的模块化净室架构，核心包含命令行调度器 `bin/litgraph_cli.py`、三层核心引擎 `litgraph_forge/`（`corpus_scanner.py`、`graph_query_engine.py`、`contract_auditor.py`）、三态安全包装器 `scripts/run_skill_safe.py`、三份中文专题规范手册 `references/*.md` 以及全原创虚构合成合金催化双篇样例 `samples/alloy_kg_demo/`。

- **输入支持**：兼容 `/input/case.json`、`task.md`、`corpus-manifest.json`、`primary-material.json`、`secondary-material.json`、`material.json`、JATS XML（及纯文本 XML 标记）与可选 PDF（所有非标准库依赖 `fitz`、`pdfplumber`、`pypdf`、`lxml` 均置于 `try/except ImportError` 防护内，零外部强依赖即可运行）。
- **四步低轮次流程**：
  1. `litgraph_cli.py inspect`：解析运行时 `output_contract` 与 `status` 枚举，严格隔离各篇独立元信息（清单根字段仅绑定首篇），通过段落内容指纹自动识别并排除同篇多格式副本，扫描跨篇一致缩写候选、同名异物冲突、实验条件线索与 JATS 原始公式标记，汇总写入中文卷宗 `/app/work/corpus_dossier.md` 与 `/app/work/corpus_brief.json`。
  2. Agent 一次性通读 `/app/work/corpus_dossier.md`，厘清多篇边界、实体关系与查询目标。
  3. Agent 用自然中文直接撰写 `/app/output/knowledge-graph.json` 与 `/app/output/result.json`，为每个实体节点和有向边绑定独立论文 `source_id`、真实 JATS `paragraph_id`（或实测 PDF 页码）与原文逐字短引，显式区分 `reported` / `inferred` / `cited_other_work`。
  4. `litgraph_cli.py audit --autofix`：执行非阻断式 Stage-2 审计——确定性运行 ≥3 项图谱子图与冲突查询产出 `/app/output/query-results.json`；对相似度 ≥0.88 的微小格式偏差引文自动对齐至原文逐字片段；自动拦截并修复无 PDF 语料的虚假页码与首篇 DOI 串篇泄露；将嵌套契约键提升至根层、按契约枚举规范 `status`（杜绝停留在初始 `partial`）、无损压缩 `result.json <= 22,528 B`，并输出 `/app/output/kg-audit.json` 与中文人工复核报告 `/app/output/run-review.md`。

## 好效果

以下仅汇报本作品在离线合成样例与本地沙盒环境中的真实运行与验证记录（不编造任何官方隐藏集分数）：

1. **全功能离线自检套件（`litgraph_cli.py selftest`）**：在 100% 虚构的合金催化剂双篇样例 `samples/alloy_kg_demo/`（`CatAlpha` 与 `CatBeta`，含同篇副本 `primary-mirror.md`、跨篇共享术语 `DFT`、同名异物 `SSA` 及 JATS 原始公式片段）上全部通过：准确判定独立论文数 `= 2`、去重同篇镜像、识别 `DFT` 保守对齐与 `SSA` 同名冲突、验证运行期真实 `.xml` JATS 公式解析、自动修复虚假 `Page 1` 与首篇 DOI 串篇、将 `>= 0.88` 近似引文对齐回逐字原文、升级 Stage-A `partial` 为 `answered`、执行 ≥3 项图谱查询、将超限冗余 `result.json` 无损压回 `22,528 B` 以内，并在缺失目录场景稳定降级为 `input_error`。
2. **静态合规与三态容错验证**：包体仅含纯 UTF-8 文本文件（无二进制与缓存污染），`scripts/run_skill_safe.py` 在正常案例、输入路径缺失、空 JSON 契约三种状态下均以退出码 0 稳定返回结构合法的 `result.json`。
3. **本地沙盒端到端回放**：在 `deepseek-v4.1-flash-1214`（`max_tokens=16384`）本地沙盒中针对 `samples/alloy_kg_demo/` 完成全流程自主运行，仅数轮即一次性交付自然中文的 `knowledge-graph.json`、`query-results.json`（≥3 项确定性查询）、`kg-audit.json`、`run-review.md` 与体积合规、契约零缺失、`status="answered"` 的 `result.json`。

**适用边界与已知局限**：本工具链严格离线运行，不检索外部知识库补全文献外实体；面对纯图像扫描件、缺失补充附件或未公开原始谱图数据时，仅忠实登记不确定边界而不凭空推演数值。
