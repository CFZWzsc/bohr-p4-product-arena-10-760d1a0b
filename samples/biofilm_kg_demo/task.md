# 合成演示任务卡：双篇抗生物膜文献知识图谱构建

> 注：本目录为离线接口与流程演示样例（完全虚构的合成文献），并非官方正式评测案例或答案。

## 输入文件说明
- `corpus-manifest.json`：语料清单（根层 `doi`/`title`/`authors` 仅归属第一篇 `biofilm_p1`，不得套用到第二篇 `biofilm_p2`）。
- `primary-material.json`：第一篇论文（Ti3C2Tx MXene 膜光热抑制海洋 *Vibrio natriegens* 生物膜）正文段落。
- `primary-export.md`：第一篇论文的 Markdown 镜像副本（仅作同篇多格式识别演示，严禁计为跨篇独立证据）。
- `secondary-material.json`：第二篇论文（DNase-I 负载水凝胶涂层抑制临床导管 *Staphylococcus epidermidis* 生物膜）正文段落。
- `secondary-publisher-jats.txt`：第二篇论文的 JATS 原始公式标记片段，用于核验正文线性化行内公式。

## 任务要求
1. 严格区分两篇独立论文的 `source_id`、DOI、作者与实验条件，识别并剔除 `primary-export.md` 同篇副本。
2. 抽取实体节点与有向断言边，每条均挂接独立论文 `source_id`、真实 JATS `paragraph_id` 与逐字短引；无 PDF 文件，严禁出现虚构页码。
3. 针对共享术语 `CLSM` 给出保守概念对齐依据并说明样品与染色条件不得合并；针对同名异物 `EPS`（第一篇为 Extracellular Polymeric Substances，第二篇为 Effective Pore Size）建立独立节点并写明严禁合并理由。
4. 区分作者直接实测结论（`reported`）与引言转述的前人银纳米粒子研究（`cited_other_work`）；人工海水盐度 `35 PSU` 仅作背景共现，不得连为因果或优劣边。
5. 对照 `secondary-publisher-jats.txt` 核验线性化公式 `J_rel` 与 `k_deg`，并在 `uncertainties` 中登记核验说明与未提供的原始 CLSM 像素栈 / 72 h 细胞毒性数据边界。
6. 实际执行至少 3 项结构化图谱查询（覆盖实测效能子图、CLSM 对齐与 EPS 同名冲突审计、未提供原始数据的边界查询），同时在 `incremental_update_log` 记录第二篇并入时首篇节点编号的完整保留。
