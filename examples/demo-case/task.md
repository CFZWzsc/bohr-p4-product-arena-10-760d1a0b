# 离线合成示例任务说明（Demo Only）

本目录仅用于离线验证 `LitKG Reified Builder` 的完整建图、核验与查询闭环，不代表任何正式测试案例。

任务目标：
1. 读取 `corpus-manifest.json`、`primary-material.json`、`secondary-material.json` 与 `material.json`，隔离两篇独立论文的 DOI 与作者信息，并识别剔除同篇格式副本 `primary-export.md`。
2. 抽取实体并处理缩写歧义：`XRD` 仅做概念层保守对齐（不同辐射源与测试温区不可混并）；`SED` 在两篇中分别指代 `Specific Energy Density (Wh kg-1)` 与 `Surface Exchange Diffusion (cm2 s-1)`，必须保留为两个独立节点。
3. 构建携带实验条件、数值参数、极性与认知立场的具象化关系，区分作者实测与 `Kovacs et al. (2023)` 综述转述，拒绝把未经对照的室内湿度共现建为因果边。
4. 对照 `secondary-publisher-jats.txt` 核对线性化 Arrhenius 公式，登记未提供的原始图像与阻抗谱，并在验证无悬空边与无分类环的图谱上执行 ≥3 组查询。
