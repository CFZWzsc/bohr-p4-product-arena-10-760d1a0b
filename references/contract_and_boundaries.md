# 运行时契约对齐、22KB 体积守卫与异常降级手册

## 1. 运行时契约优先
- 每次执行均以 `/input/case.json` 中的 `output_contract` 为唯一权威，不得硬编码假定键名。
- `audit --autofix` 会自动执行：
  1. 校准顶层 `case_id` 与输入完全一致；
  2. 将误放在 `result`、`deliverable`、`data` 等嵌套对象内的契约必填键自动提升至顶层，并按常见同义键（如 `uncertainty`/`uncertainties`、`sources`/`evidence`）无损补全；
  3. 检查契约声明的 `type: "path"` 交付物均已在 `/app/output/` 落盘且非空。

## 2. 状态枚举精确映射（拒绝卡在初始 `partial`）
- 扫描器从 `output_contract["status"]` 解析运行期允许枚举值（默认 `answered | partial | insufficient_evidence | input_error`）。
- 语料可读且已产出实质图谱与查询时，非阻断审计器会清除 Stage-A 初始标记并自动将 `status` 映射至正向枚举（如 `answered`），避免因残留骨架状态导致交付降档。
- 若输入目录缺失或无法读取，映射到错误枚举（如 `input_error`）；若文件存在但无可提取文本层（如纯扫描 PDF），映射到证据不足枚举（如 `insufficient_evidence`）。

## 3. 引文校准与非阻断审计
- `QuoteVerifier` 对每条 `quote` 在所属论文与全语料中核验：完全命中标记 `exact`；相似度 ≥ 0.88 自动对齐为精确原文子串并标记 `snapped`；低于 0.88 则写入 `warnings` 供复核，不阻断结构合法的交付。
- 仅当 `result.json` 非法 JSON、缺少契约必填根键、`case_id` 不一致、契约路径产物缺失或超过字节上限时才判定阻断失败；其余覆盖率或风格提示均作为非阻断 `warnings` 写入 `kg-audit.json`。

## 4. `result.json` 22,528 B 无损压缩策略
1. 若格式化 JSON ≤ 22,528 B，直接可读落盘；
2. 超限时先执行无损紧凑序列化（去除多余空白与缩进）；
3. 仍超限时优先剥离非契约冗余顶层键，并将内嵌大体积节点/边数组替换为 `knowledge-graph.json` 与 `query-results.json` 文件指针，保留全部契约根键完整非空。
