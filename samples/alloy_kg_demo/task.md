# 合成演示样例：虚构合金催化剂双篇文献知识图谱构建

本样例全部为 100% 虚构的微型测试文本（非真实已发表论文，非平台正式测试集），用于验证多篇来源隔离、同篇副本去重、保守别名对齐、同名异物冲突保留与图谱查询闭环：

1. `corpus-manifest.json`：登记两篇独立合成论文（`paper_cat_alpha` 与 `paper_cat_beta`）的 DOI、作者、哈希与许可；根层元信息仅属第一篇，严禁套用到第二篇。
2. `primary-material.json` 与 `primary-mirror.md`：均为 `paper_cat_alpha`（虚构催化剂 `CatAlpha`）的同篇不同格式副本；副本不得计为跨篇证据。
3. `secondary-material.json` 与 `secondary-publisher-jats.txt`：`paper_cat_beta`（虚构催化剂 `CatBeta`）的 JATS 段落文本及原始公式标记核对片段。

要求：
- 抽取两篇独立论文中的实体（材料/催化剂、方法、指标、任务、结论）与有原文依据的有向关系，保留适用条件；
- 每个实质节点与边绑定独立 `source_id`、JATS `paragraph_id` 与逐字原文短引（无 PDF 文件，严禁编造 PDF 页码）；
- 区分作者直接实验结论（`reported`）与引述他人研究（`cited_other_work`），共现语句不得连成因果或优劣边；
- 记录跨篇共有方法缩写 `DFT` 的保守概念对齐依据与模型参数边界，并将同名异物 `SSA` 作为未合并冲突显式保留；
- 执行至少 3 个结构化图谱查询，交付 `/app/output/knowledge-graph.json`、`/app/output/query-results.json`、`/app/output/kg-audit.json` 与 `/app/output/result.json`。
