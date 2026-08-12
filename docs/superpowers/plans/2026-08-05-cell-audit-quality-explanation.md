# Cell Audit Quality Explanation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development.

**Goal:** 让总表评测质量行输出纯文本原因，并从完整交错评测表裁切 28 列窄表。

**Architecture:** 保留 cell audit 判定与 report.json 契约，仅修改质量单元格渲染；新增从 `table_with_quality.csv` 按 `SAMPLE_INFO_NARROW_COLUMNS` 裁切的派生输出函数/命令，确保数据行和质量行同步裁切。

## Tasks

### Task 1: 纯文本评测解释

- 修改 `extraction/cell_audit.py` 的 verdict 渲染：`PASS`、`FLAG[issue] reason（证据来源：source）`、`UNCERTAIN reason`、缺失为 `UNCERTAIN 评测结果缺失`，`Sample ID` 质量格为 `QUALITY`。
- 修改 `tests/test_cell_audit.py`，断言原因、证据来源和无 emoji。
- TDD 后提交：`feat(cell-audit): 输出逐格评测原因`。

### Task 2: 从完整评测表裁切窄表

- 新增 `extraction/cell_audit.py` 中 `write_narrow_quality_table(source_csv: Path, output_csv: Path, output_md: Path) -> None`，读取完整交错评测 CSV，按 `SAMPLE_INFO_NARROW_COLUMNS` 保持行序裁切；Markdown 同步裁切。
- 新增测试验证 28 列、数据/质量行数量和顺序、原因文本保留。
- 提交：`feat(cell-audit): 从总表评测裁切窄表`。

### Task 3: 验证与合并

- 使用 worktree 和子代理双重审查。
- 运行 `uv run pytest -q`、`git diff --check`。
- 合并回 `scct-sample-info-v2-clean`，清理 worktree。
