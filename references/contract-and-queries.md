# 运行时契约映射、确定性查询与 22KB 体积控制

## 1. 运行时 `output_contract` 动态读取
平台评测时通过 `/input/case.json` 下发真实 `output_contract`，可能为以下两种结构之一：
- 字典形态：`{"result": "...", "evidence": "...", "status": "answered|partial|..."}`
- 列表形态：`[{"name": "result", "type": "object", "description": "..."}, ...]`

`scholar_weave` 在运行期自动解析上述两种形态，并将每个契约键路由至对应语义槽位（`case_id`、`status`、`result`/`deliverable`、`claims`、`evidence`、`uncertainties`、`coverage`、`change_log`、`queries`/`graph`、`answers` 等）。**严禁**硬编码公开样例字段名，也**严禁**让任何契约根键出现 `null`、空字符串或“未产出”占位。

## 2. 至少 3 项确定性图谱查询与证据闭包
为确保“查得到、回得去”，`knowledge-graph.json` 须声明 ≥ 3 项真实查询，并由 `verify --autofix` 在图谱索引上确定性重跑后写入 `/app/output/query-results.json`：
1. **子图与条件查询（`subgraph_retrieval`）**：检索特定方法/材料对应的有向断言、定量结果及实验条件，返回命中的 `matched_node_ids`、`matched_edge_ids` 与完整证据闭包。
2. **跨篇对齐与冲突查验（`cross_paper_alignment` / `conflict_audit`）**：查询共享缩写与同名异物，展示保守对齐依据及所有 `must_not_merge: true` 的冲突对象与双边引文。
3. **语料边界不可判定查询（`boundary_check`）**：针对语料明确未提供的原始图像像素、补充表格或底层实验数据执行查询，诚实返回 `answer_status: "undetermined_in_corpus"` 及边界证据，绝不将“未查到”误写成事实否定，也不凭空编造数值。

若草稿中查询少于 3 条，引擎会自动补充执行结构化内置查询以确保最低覆盖。

## 3. 诚实状态机与非阻断 `--autofix`
- 正常语料且已完成图谱与查询时，`status` 映射至运行期契约允许的正向枚举（默认 `answered`），**绝不**无故降级为 `partial`；
- 仅当输入目录或关键文件不存在时映射为 `input_error`；
- 仅当存在文件但完全无可提取文本（如空输入或纯无文本层扫描件）时映射为 `insufficient_evidence`；
- 仅当因预算上限或核心材料残缺导致关键任务未完成时才标注 `partial` 并在 `status_reason` 写明原因。

## 4. `result.json` ≤ 22,528 B 无损压控策略
`verify --autofix` 按四级阶梯保证 `/app/output/result.json` 严格不超过 `22,528` 字节：
1. 常规缩进 JSON ≤ 22,528 B 时保留易读格式；
2. 超限时切换紧凑无空白序列化；
3. 仍超限时将内嵌冗余大数组替换为指向 `knowledge-graph.json`、`query-results.json`、`graph-export.md` 的摘要与文件指针，同时保全所有契约根键完整非空；
4. 极端情形下按比例截断超长说明文本（保持逐字引文前缀与定位完整），确保 JSON 合法、零缺失、严格合规。
