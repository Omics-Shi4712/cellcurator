# 移除 Cell 评测 Markdown 输出

## 背景

Cell 评测当前会同时输出 JSON、CSV 和 Markdown。Markdown 与供 Excel 使用的 CSV 内容重复，且 `summary.md` 的统计信息已经包含在 `report.json` 中，因此不再保留 Cell 评测的 Markdown 输出链路。

## 目标

- Cell 评测保留结构化 JSON 结果和 CSV 表格。
- 停止生成 `summary.md`、`table_with_quality.md` 和 `sample_info_narrow_with_quality.md`。
- 清理第二批 10 GSE 英文测试产物中已有的上述 Markdown 文件。
- 不改变逐格评测、总表与质量行交错、窄表裁切和失败原因输出逻辑。

## 输出契约

Cell 评测继续生成：

- `.sample_info_work/v2/cell_audit/report.json`
- `.sample_info_work/v2/cell_audit/rows/**/*.json`
- `.sample_info_work/v2/cell_audit/designs/**/*.json`
- `.sample_info_work/v2/cell_audit/table_with_quality.csv`
- `sample_info_narrow_with_quality.csv`

Cell 评测不再生成任何 Markdown 文件。

## 实现方案

1. 从 `write_cell_audit_outputs` 删除 `summary.md` 的渲染和写入，仅写入并返回 `report.json`。
2. 将 `write_quality_table` 收敛为只写 `table_with_quality.csv`，并返回该 CSV 路径。
3. 将 `write_narrow_quality_table` 收敛为只接收输入、输出 CSV 路径，不再接收或写入 Markdown 路径。
4. 更新编排调用和测试，删除 Markdown 内容与转义相关断言，新增“不产生 Markdown”的回归断言。
5. 删除当前第二批英文测试输出目录中已有的 Cell 评测 Markdown 产物。

## 兼容性

这是有意收窄生成产物的行为变更。评测判断、JSON 字段、CSV 表头、数据行与 `QUALITY` 行的排列方式均保持不变；仅依赖 Cell 评测 Markdown 文件的调用方需要改用对应 JSON 或 CSV。

## 验证

- 先运行 Cell 评测相关单元测试，验证 Markdown 不再生成且 CSV 内容不变。
- 再运行完整 pytest 测试套件，确认其他流水线未受影响。
- 检查第二批英文测试输出目录，确认目标 Markdown 文件已移除而 CSV 和 JSON 仍存在。
