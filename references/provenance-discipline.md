# 证据定位、来源隔离与覆盖度纪律

## 1. 独立论文元数据严格隔离
- `corpus-manifest.json` 根层级可能给出 `doi`、`title`、`authors` 等字段；按任务修订规则，这些根级元数据**只属于第一篇论文**，严禁复制到第二篇或后续论文的 `papers`、`nodes`、`edges` 或 `evidence` 字段中。
- 每篇独立论文必须拥有各自独立的 `source_id`（例如从清单读取的论文标识）；所有实质节点、有向边及关键结论均应显式注明所属 `source_id`。
- 核验器 `verify --autofix` 会检查非首篇记录是否意外引用首篇 DOI，并在 `anomaly-report.json` 中记录拦截或修正轨迹。

## 2. 同篇多格式镜像剔除
- 同一篇论文若同时以 JSON 段落索引与 Markdown/纯文本导出的形式出现，属于同源多格式副本，**绝不构成跨篇独立佐证**。
- `survey` 会按段落归一化指纹计算文件间内容重合率：重合率 ≥ 0.68 时将次级格式归入 `mirror_files`，标注 `cross_paper_eligible = false`，避免误算独立文献数量。

## 3. 连续逐字短引规范
每条证据对象须同时具备三要素：`source_id`、`paragraph_id`、`quote`。
- `quote` 必须是对应段落中的**连续原文子串**，长度控制在 ≤ 300 字符；
- 严禁使用 `...` 跨句拼接，严禁润色、翻译、改写或静默修正原文拼写；
- 引用表格或统计数值时，必须带出其所在行或主词所在完整子句，不得把孤立数字或换算后单位冒充原文短引。

## 4. JATS 段落定位与禁止虚构 PDF 页码
- 当输入包内**不存在真实 PDF 文件**时，定位制式为 `jats_paragraph_id`（或 `text_paragraph_id`），所有位置引用必须严格使用组织方给出的真实段落编号（如 `bp1-sec2-p1`），绝不可将自建页码写作 `Page 1`、`p. 2` 或 `第1页`。
- 当输入包含真实 PDF 时，解析器在 `try/except ImportError` 保护下按 `fitz` → `pypdf` → `pdfplumber` → 纯标准库文本流顺序提取真实页码 `[Page N]`；对无文本层扫描页记入不可读列表并如实披露。
- 文本 JSON 中的行内公式、上下标常被线性化展平；若目录附带 JATS XML（如 `secondary-publisher.xml`），须以原始 `<inline-formula>`、`<sub>`、`<sup>`、`<tex-math>` 标记核对并在 `uncertainties` 中写明核对结论。

## 5. 覆盖度诚实原则
- `coverage.files_read` 仅登记实际打开并成功读取的文件；未读取、解析失败或受长度截断的文件须分别记入 `not_read` 或 `truncated_files`，严禁虚报全量阅读。
- 不在产物中写入“质量优异 / 覆盖完美”等自评语句，也不泄露宿主机绝对路径或账号凭据。
