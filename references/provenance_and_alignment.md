# 多篇来源隔离、副本去重与术语对齐规范

## 1. 论文级来源隔离
- `corpus-manifest.json` 根层若出现 `doi`、`title`、`authors`，按约定仅归属第一篇论文，严禁复制到第二篇或后续论文的任何节点、边或证据对象中。
- 每篇独立论文持有唯一 `source_id`；`ContractAuditor` 会自动检测非首篇对象误用首篇 DOI 的串篇泄露并按清单予以修正。

## 2. 同篇多格式副本去重
- 语料中若同时出现同一论文的 JSON 段落文件与 Markdown/纯文本镜像，程序通过段落内容指纹（重合度 ≥ 0.70）自动识别并将其登记在 `duplicate_format_mirrors` 中（`counts_as_cross_paper_evidence: false`）。
- 只有源自不同独立 `source_id` 的证据才能支撑跨篇概念对齐或跨篇对比结论。

## 3. 定位体系纪律
- **无 PDF 语料**：`locator_scheme` 为 `jats_paragraph_id` 或 `text_paragraph_id`，所有证据必须填写原文提供的 JATS `paragraph_id`（如 `ca-sec2-p1`），绝不可编造 `Page 1`、`p. 2` 或 `第1页`。
- **含 PDF 语料**：优先使用 `fitz` 按双栏阅读顺序提取真实页码 `[Page N]`；若无文本层则记入 `unreadable_pdfs` 并诚实披露边界。
- **线性化公式核对**：正文 JSON 中的行内公式常被展平为线性文本，若同目录存在 JATS XML（如 `secondary-publisher.xml`），须在 `uncertainties` 中说明已对照原始 `<sub>`/`<sup>`/`<inline-formula>` 核验。

## 4. 保守别名对齐与同名异物处置
- **共享通用缩写（如 `DFT`）**：仅当全称语义一致时记入 `alias_alignments`，写明概念层合并依据，同时明确声明不合并两篇论文各自的物理样品、催化剂、计算泛函或实验条件。
- **同名异物（如 `SSA` 指代不同物理量）**：必须建立分属各篇的独立节点，并在 `conflicts` 中以 `kind: "homonym"`、`must_not_merge: true` 留痕，严禁强行归并。
