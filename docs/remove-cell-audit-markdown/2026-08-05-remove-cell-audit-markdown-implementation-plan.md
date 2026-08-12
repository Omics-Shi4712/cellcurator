# Remove Cell Audit Markdown Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 删除 Cell 评测全部 Markdown 生成链路，只保留 JSON 与 CSV 产物。

**Architecture:** 保持评测和数据组装逻辑不变，仅收窄三个输出函数的职责。`write_cell_audit_outputs` 只负责 JSON，`write_quality_table` 和 `write_narrow_quality_table` 只负责 CSV；编排层继续按“完整质量表 CSV -> 窄表 CSV”传递数据。

**Tech Stack:** Python 3.11+、标准库 `csv/json/pathlib`、pytest、uv

---

### Task 1: 移除 Cell 评测 Markdown 写入

**Files:**
- Modify: `tests/test_cell_audit.py`
- Modify: `extraction/cell_audit.py`

- [ ] **Step 1: 写入失败测试，锁定无 Markdown 输出契约**

将 `test_write_narrow_quality_table_cuts_interleaved_table` 改为只传入两个 CSV 路径，并断言目录内不存在 Markdown：

```python
write_narrow_quality_table(source, output)

assert output.is_file()
assert list(tmp_path.glob("*.md")) == []
```

更新 `test_write_outputs_layout_and_report`，保留全部 JSON 断言并增加：

```python
assert not (base / "summary.md").exists()
```

将 `test_write_outputs_reports_design_flags_in_report_and_summary` 重命名为 `test_write_outputs_reports_design_flags_in_report`，删除 Markdown 内容断言，只验证 `report.json` 的 `flagged_design_cells`。将确定性 flag 和空 issue 测试中的 Markdown 断言替换为 JSON 断言以及 `summary.md` 不存在断言。

更新 `test_write_quality_table_interleaves_data_and_quality_rows`，期望返回 CSV 路径并直接从 CSV 验证质量标记：

```python
csv_path = write_quality_table(rows, row_audits, design_audits, tmp_path)
assert csv_path == tmp_path / CELL_AUDIT_SUBDIR / "table_with_quality.csv"
assert not (tmp_path / CELL_AUDIT_SUBDIR / "table_with_quality.md").exists()
```

删除 `test_write_quality_table_escapes_markdown_quality_reasons`，并把 `test_write_quality_table_keeps_cell_verdict_when_audit_has_error` 改为读取 CSV 后断言对应质量行同时包含具体 `FLAG` 与 `UNCERTAIN`。

在 `test_run_cell_audit_end_to_end` 增加最终契约断言：

```python
assert list(tmp_path.rglob("*.md")) == []
```

- [ ] **Step 2: 运行测试并确认因旧接口和旧产物失败**

Run: `uv run pytest tests/test_cell_audit.py -q`

Expected: FAIL；失败点包括 `write_narrow_quality_table` 仍要求 `output_md`、`write_quality_table` 仍返回 MD 路径，以及 `summary.md`/质量表 MD 仍然存在。

- [ ] **Step 3: 删除 Markdown 渲染与写入代码**

在 `write_cell_audit_outputs` 中保留 `report.json` 写入和返回，删除构造 `lines` 及写入 `summary.md` 的整段逻辑。

将 `write_quality_table` 文档改为只描述 CSV，并删除 `markdown_cell`、`md_lines`、`md_path` 及 Markdown 写入；CSV 生成完成后返回 CSV 路径：

```python
def write_quality_table(...) -> Path:
    """把主表数据行与逐格质量行交错写入 CSV，并返回 CSV 路径。"""
    ...
    csv_path = base / "table_with_quality.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        ...
    return csv_path
```

将窄表函数签名收窄为：

```python
def write_narrow_quality_table(source_csv: Path, output_csv: Path) -> None:
    """从完整交错质量表裁切临时窄表，仅输出 CSV。"""
```

删除该函数的 `output_md` 参数、Markdown 转义函数、表头构造和写入逻辑。更新 `run_cell_audit` 的调用，只传入源 CSV 和目标 CSV：

```python
write_narrow_quality_table(
    output_dir / CELL_AUDIT_SUBDIR / "table_with_quality.csv",
    output_dir / "sample_info_narrow_with_quality.csv",
)
```

- [ ] **Step 4: 运行聚焦测试并确认通过**

Run: `uv run pytest tests/test_cell_audit.py tests/test_evaluate_sample_info.py -q`

Expected: PASS，且测试临时目录中没有 Cell 评测 Markdown 文件。

- [ ] **Step 5: 提交代码与测试**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "refactor(cell-audit): 移除 Markdown 输出" -m "评测结果统一保留为 JSON 和 CSV，避免维护重复的 Markdown 产物。"
```

### Task 2: 清理现有产物并完成回归验证

**Files:**
- Delete generated artifact: `data_projects/second_batch_10gse_en/output/.sample_info_work/v2/cell_audit/summary.md`
- Delete generated artifact: `data_projects/second_batch_10gse_en/output/.sample_info_work/v2/cell_audit/table_with_quality.md`
- Delete generated artifact: `data_projects/second_batch_10gse_en/output/sample_info_narrow_with_quality.md`

- [ ] **Step 1: 删除当前第二批测试输出中的 Markdown 产物**

只删除上面列出的三个明确路径，不删除 `gse_reports/*.md`，因为后者属于抽取报告而不是 Cell 评测输出。

- [ ] **Step 2: 核验保留产物**

Run: `find data_projects/second_batch_10gse_en/output/.sample_info_work/v2/cell_audit -maxdepth 1 -type f -print`

Expected: 顶层仅包含 `report.json` 和 `table_with_quality.csv`；`data_projects/second_batch_10gse_en/output/sample_info_narrow_with_quality.csv` 仍存在。

- [ ] **Step 3: 运行完整测试套件**

Run: `uv run pytest -q`

Expected: 全部测试通过，0 failures。

- [ ] **Step 4: 检查最终差异**

Run: `git diff --check && git status --short`

Expected: 无空白错误；仅出现本需求的代码、测试和文档改动，`AGENTS.md` 保持未跟踪且不提交。生成产物受忽略规则管理，因此删除不会形成 Git 提交差异。
