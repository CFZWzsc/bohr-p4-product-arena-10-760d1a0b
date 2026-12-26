# 常见失败模式、边界退路与三态自检手册

## 1. 结构化四要素不确定性登记
诚实披露不确定性属于重要加分项。每条 `uncertainties` 条目应包含 4 个键：
- `kind`：机器可读类别（如 `homonym_unmerged`、`condition_mismatch`、`linearized_formula_xml_checked`、`missing_raw_data_or_pixels`、`duplicate_format_mirror_excluded`、`scanned_pdf_no_text`、`source_conflict`、`not_reported`、`input_missing`）；
- `item`：具体受影响的术语、公式、段落或文件名；
- `detail`：客观陈述观察到的现象与缺失边界；
- `resolution`：说明已采取的隔离/核对/降级动作或无法继续的客观原因（严禁只写“未知”）。

## 2. 典型异常处置对照表

| 异常情境 | 风险点 | 规范处理与状态 |
|---|---|---|
| 输入目录缺失或 `case.json` 损坏 | 脚本抛异常中断退出 | 捕获异常并写出合法 `result.json`，标 `status="input_error"`，退出码 0 |
| 空语料或纯扫描 PDF（无文本层） | 凭标题标签编造实体与数值 | 提示优先调用平台 `ocr-tool`/`pdf-render-tool` 并标注推断；仍无可读文本则写 `insufficient_evidence` |
| 仅有同篇 JSON 与 Markdown 副本 | 误把单篇双格式当跨篇两篇 | 指纹去重归入 `mirror_files`，明确声明无独立第二篇，不构造伪跨篇对齐 |
| 线性化行内公式或上下标歧义 | 误读分子分母或指数关系 | 查阅同目录 JATS XML（`secondary-publisher.xml`）原始标记并在 `uncertainties` 中留痕 |
| 查询涉及缺失像素、附件或未测指标 | 编造数值或将未报告写成“无效果” | 查询状态标 `undetermined_in_corpus`，主结果保留 `not_reported` 边界 |
| 两篇数值口径不同 | 强行平均或合并结论 | 分源保留局部断言与单位条件，在 `conflicts` 标注 `condition_mismatch` |
| 近似引文因空白/连字符存在微小偏差 | 严格逐字核验失配导致引文作废 | `verify --autofix` 在相似度 ≥ 0.85 时自动贴回精确原文子串并在 `anomaly-report.json` 登记 `realigned` |
| 预算或耗时接近平台上限 | 超时丢失全部输出 | 立即执行 `verify --autofix` 落盘已有可核验图谱与查询，如实写明已完成范围与 `partial` 原因 |

## 3. 离线三态与端到端自检命令
- **完整内建六维自检**：`python3 -B /skills/weekly-skill/scripts/weave_cli.py selftest`
- **三态容错验证（正常 / 缺失 / 空输入）**：`python3 -B /skills/weekly-skill/scripts/run_skill.py --selftest`
- **单案例独立安全执行**：`python3 -B /skills/weekly-skill/scripts/run_skill.py --input /input --output /app/output`

任何运行均不得在包目录内生成 `__pycache__`、`.pyc`、临时文件或绝对路径残留。
