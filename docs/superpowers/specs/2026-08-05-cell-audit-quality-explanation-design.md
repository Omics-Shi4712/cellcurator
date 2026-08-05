# 总表评测解释与窄表裁切设计

## 目标

将最终交付流程固定为：35 列总表 → 35 列总表逐格评测 → 从已评测交错表裁切 28 列窄表。评测结果为非通过时，质量行必须携带具体原因和证据来源；所有 CSV、Markdown 和窄表输出均禁止使用表情符号。

## 输出契约

- 数据行仍使用现有 35 列 `SAMPLE_INFO_COLUMNS`。
- 质量行与数据行交错写入 `table_with_quality.csv` 和 `.md`。
- 质量单元格格式：
  - 通过：`PASS`
  - 问题：`FLAG[<issue>] <reason>（证据来源：<evidence_source>）`
  - 无法评测：`UNCERTAIN <reason>`
  - 质量对象缺失且无原因：`UNCERTAIN 评测结果缺失`
- `Sample ID` 质量单元格使用 `QUALITY`，不使用符号。
- 非评估列保持空白；设计级列沿用同样文本格式。

`reason` 必须直接来自 `CellVerdict.reason` 或审计错误信息，不得只输出 issue 名称。`evidence_source` 来自 verdict 的证据来源；缺失时使用 `unknown`。

## 窄表流程

窄表不再从原始 `sample_info.csv` 独立裁切。先生成完整 35 列交错评测表，再按 `SAMPLE_INFO_NARROW_COLUMNS` 对每一行裁切，输出 28 列交错窄表。这样每个窄表数据行都紧邻并保留其对应质量行。

## 兼容性

- 不修改 cell audit 的 issue 分类、证据边界、LLM 判定或 report.json 契约。
- 不引入 score 字段；该模块仍是逐格问题分类评测，不是 DeepEval 分数评测。
- 原始 35 列评测底稿继续保留，窄表是其派生产物。

## 测试验收

- 质量行不包含任何 emoji 字符。
- `PASS`、`FLAG[...] 原因（证据来源：...）`、`UNCERTAIN 原因` 均有覆盖测试。
- flag 原因文本出现在 CSV 和 Markdown 质量行中。
- 评测交错表裁切后仍严格为 28 列，数据行和质量行数量相等且顺序一致。
