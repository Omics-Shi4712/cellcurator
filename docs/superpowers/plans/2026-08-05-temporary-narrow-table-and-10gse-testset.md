# Temporary Narrow Table and 10-GSE Test Set Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改变现有 35 列主表和抽取流程的前提下，额外生成固定 28 列临时窄表，并加入第二批 10 个低 GSM 数量的 GSE 测试集。

**Architecture:** 将窄表列契约作为完整主表列契约旁的独立常量维护，由现有 `write_outputs` 从同一批结果行分别原子写出 `sample_info.csv` 和 `sample_info_narrow.csv`。第二批 GSE 以静态 JSON 夹具保存，测试只验证清单结构、GSM 数量范围以及与第一批互斥，不恢复历史大型缓存。

**Tech Stack:** Python 3.11–3.14、标准库 `csv/json/pathlib/tempfile/os`、pytest、uv

## Global Constraints

- 实施开始前必须使用 `superpowers:using-git-worktrees` 创建隔离 worktree，即使当前分支不是主分支。
- 不修改 LLM 抽取字段、Prompt、Pydantic 模型或 LangGraph 流程。
- 保留现有 35 列 `sample_info.csv` 及 CLI 返回行为。
- 新增文件固定命名为 `sample_info_narrow.csv`，不增加 CLI 参数。
- 窄表严格使用设计文档约定的 28 列及顺序。
- 第二批必须固定为 10 个唯一 GSE、每个含 2–4 个实际 GSM，并与第一批 5 个 GSE 无交集。
- 不恢复或提交 `data_projects/cancer/` 下的历史全量缓存。
- 所有提交遵循原子 Conventional Commits；type/scope 使用英文，description 与 body 使用中文。

---

## File Structure

- Modify: `extraction/models.py` — 定义完整主表和临时窄表的固定列契约。
- Modify: `extraction/pipeline.py` — 复用原子 CSV 写出逻辑并同时生成两份表。
- Modify: `tests/test_sample_info.py` — 验证窄表字段顺序、值投影、行数与完整表一致。
- Create: `data_projects/test/sample_info_10gse_testset.json` — 保存第二批固定 GSE 清单、GSM 数量及人工复核重点。
- Create: `tests/test_gse_testsets.py` — 确定性校验两批测试集的数量、唯一性、互斥和 GSM 数量范围。

### Task 0: Create Isolated Worktree

**Files:**
- Read: `docs/temporary-narrow-table-and-10gse-testset/2026-08-05-temporary-narrow-table-and-10gse-testset-design.md`
- Read: `docs/superpowers/plans/2026-08-05-temporary-narrow-table-and-10gse-testset.md`

**Interfaces:**
- Consumes: 当前分支和已提交的设计、实施计划。
- Produces: 基于当前分支的新 worktree 路径和功能分支。

- [ ] **Step 1: Invoke the required worktree skill**

读取并严格执行 `superpowers:using-git-worktrees`，让该 skill 选择安全目录、检查忽略规则并创建功能分支 `feat/temporary-narrow-table-10gse`。

- [ ] **Step 2: Verify the isolated baseline**

Run: `uv run pytest -q`

Expected: 当前基线测试全部通过；若存在与本需求无关的失败，记录原始输出并停止实施，避免把基线问题混入功能提交。

### Task 1: Generate the Temporary Narrow CSV

**Files:**
- Modify: `extraction/models.py:10-24`
- Modify: `extraction/pipeline.py:684-707`
- Modify: `tests/test_sample_info.py:16-34,135-155`

**Interfaces:**
- Consumes: `SAMPLE_INFO_COLUMNS: list[str]` 和 `rows: list[dict[str, str]]`。
- Produces: `SAMPLE_INFO_NARROW_COLUMNS: list[str]`；`write_outputs(rows: list[dict[str, str]], output_dir: Path) -> Path` 仍返回完整表路径，同时写出 `sample_info_narrow.csv`。

- [ ] **Step 1: Add the failing narrow-table contract test**

在 `tests/test_sample_info.py` 的 models import 中加入 `SAMPLE_INFO_NARROW_COLUMNS`，并在 `EXPECTED_SAMPLE_INFO_COLUMNS` 后定义：

```python
EXPECTED_SAMPLE_INFO_NARROW_COLUMNS = [
    "Sample ID", "Patient ID", "Source dataset", "Reference(Pubmed ID)",
    "Therapeutic regimen recorded in the data source",
    "Additional information about the therapeutic regimen",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time",
    "Sampling location", "Number of cells in the sample", "Source",
    "Technology", "Platform", "Therapeutic regimen",
    "Therapeutic regimen ID", "Drug type", "Administration dosage",
    "Cancer subtype", "DOID of cancer subtype", "Pediatric oncology",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Original response status", "Response group", "Response group category",
]
```

将 `test_graph_merges_35_columns_and_writes_csv` 改名为 `test_graph_writes_full_and_narrow_csv`，保留原断言并在 `write_outputs` 后增加：

```python
    assert SAMPLE_INFO_NARROW_COLUMNS == EXPECTED_SAMPLE_INFO_NARROW_COLUMNS
    narrow_path = tmp_path / "out" / "sample_info_narrow.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        full_rows = list(csv.DictReader(handle))
    with narrow_path.open(newline="", encoding="utf-8") as handle:
        narrow_reader = csv.DictReader(handle)
        narrow_rows = list(narrow_reader)
        assert narrow_reader.fieldnames == EXPECTED_SAMPLE_INFO_NARROW_COLUMNS
    assert len(narrow_rows) == len(full_rows) == 2
    assert narrow_rows == [
        {column: row[column] for column in EXPECTED_SAMPLE_INFO_NARROW_COLUMNS}
        for row in full_rows
    ]
```

同时在文件顶部加入 `import csv`。

- [ ] **Step 2: Run the focused test and verify failure**

Run: `uv run pytest -q tests/test_sample_info.py::test_graph_writes_full_and_narrow_csv`

Expected: collection 阶段因 `SAMPLE_INFO_NARROW_COLUMNS` 尚未定义而失败，或在定义常量后因 `sample_info_narrow.csv` 尚未生成而失败。

- [ ] **Step 3: Define the narrow-column contract**

在 `extraction/models.py` 的 `SAMPLE_INFO_COLUMNS` 后加入与测试完全相同顺序的常量：

```python
SAMPLE_INFO_NARROW_COLUMNS = [
    "Sample ID", "Patient ID", "Source dataset", "Reference(Pubmed ID)",
    "Therapeutic regimen recorded in the data source",
    "Additional information about the therapeutic regimen",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time",
    "Sampling location", "Number of cells in the sample", "Source",
    "Technology", "Platform", "Therapeutic regimen",
    "Therapeutic regimen ID", "Drug type", "Administration dosage",
    "Cancer subtype", "DOID of cancer subtype", "Pediatric oncology",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Original response status", "Response group", "Response group category",
]

if not set(SAMPLE_INFO_NARROW_COLUMNS) <= set(SAMPLE_INFO_COLUMNS):
    raise ValueError("临时窄表字段必须全部属于完整主表字段")
```

- [ ] **Step 4: Extract atomic CSV writing and emit both files**

在 `extraction/pipeline.py` 的 models import 中加入 `SAMPLE_INFO_NARROW_COLUMNS`。在 `write_outputs` 前新增私有助手：

```python
def _write_csv_atomic(
    rows: list[dict[str, str]],
    path: Path,
    fieldnames: list[str],
) -> None:
    fd, raw = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(raw, path)
    finally:
        Path(raw).unlink(missing_ok=True)
```

将 `write_outputs` 的写出主体替换为：

```python
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "sample_info.csv"
    _write_csv_atomic(rows, path, SAMPLE_INFO_COLUMNS)
    narrow_rows = [
        {column: row[column] for column in SAMPLE_INFO_NARROW_COLUMNS}
        for row in rows
    ]
    _write_csv_atomic(
        narrow_rows,
        output_dir / "sample_info_narrow.csv",
        SAMPLE_INFO_NARROW_COLUMNS,
    )
    return path
```

同步更新 docstring，明确函数写出两份表但仍返回 `sample_info.csv` 路径；字典索引保持严格失败语义，字段缺失时抛出 `KeyError`。

- [ ] **Step 5: Run focused and adjacent output tests**

Run: `uv run pytest -q tests/test_sample_info.py::test_graph_writes_full_and_narrow_csv tests/test_cell_audit.py`

Expected: PASS；完整表契约、窄表投影及依赖完整列的 cell audit 均不回归。

- [ ] **Step 6: Commit the narrow-table output**

```bash
git add extraction/models.py extraction/pipeline.py tests/test_sample_info.py
git commit -m "feat(output): 新增临时窄表输出"
```

### Task 2: Add the Second 10-GSE Test Set

**Files:**
- Create: `data_projects/test/sample_info_10gse_testset.json`
- Create: `tests/test_gse_testsets.py`

**Interfaces:**
- Consumes: 第一批 `data_projects/test/sample_info_5gse_testset.json` 的 `gse_ids`；设计文档中从历史缓存核对的第二批 GSE 与 GSM 数量。
- Produces: 第二批 JSON 的 `name/version/purpose/gse_ids/cases` 契约，以及自动检查两批清单约束的 pytest。

- [ ] **Step 1: Write the failing test-set validation test**

创建 `tests/test_gse_testsets.py`：

```python
from __future__ import annotations

import json
from pathlib import Path


TEST_DATA = Path(__file__).parents[1] / "data_projects" / "test"


def load_testset(name: str) -> dict:
    return json.loads((TEST_DATA / name).read_text(encoding="utf-8"))


def test_second_gse_testset_is_small_unique_and_disjoint() -> None:
    first = load_testset("sample_info_5gse_testset.json")
    second = load_testset("sample_info_10gse_testset.json")

    second_ids = second["gse_ids"]
    cases = second["cases"]
    assert len(second_ids) == len(set(second_ids)) == 10
    assert set(second_ids).isdisjoint(first["gse_ids"])
    assert [case["gse_id"] for case in cases] == second_ids
    assert all(2 <= case["gsm_count"] <= 4 for case in cases)
    assert all(case["scenario"] and case["review_focus"] for case in cases)
```

- [ ] **Step 2: Run the focused test and verify failure**

Run: `uv run pytest -q tests/test_gse_testsets.py`

Expected: FAIL with `FileNotFoundError` for `sample_info_10gse_testset.json`.

- [ ] **Step 3: Create the fixed 10-GSE fixture**

创建 `data_projects/test/sample_info_10gse_testset.json`，使用以下顶层结构和固定顺序：

```json
{
  "name": "sample_info_10gse_manual_review_batch_2",
  "version": 1,
  "purpose": "干预时序样本单表第二批低 GSM 数量真实 GSE 人工核验集",
  "gse_ids": [
    "GSE124898", "GSE139386", "GSE143317", "GSE146590", "GSE153697",
    "GSE195525", "GSE205765", "GSE228279", "GSE232525", "GSE118056"
  ],
  "cases": []
}
```

将 `cases` 填为与 `gse_ids` 同序的 10 个对象，每个对象严格包含 `gse_id`、`gsm_count`、`scenario`、`review_focus`：

| gse_id | gsm_count | scenario | review_focus |
| --- | ---: | --- | --- |
| GSE124898 | 2 | Sezary 综合征治疗后肿瘤与非肿瘤细胞分群 | 同一时间点的细胞群差异不能虚构为治疗前后设计。 |
| GSE139386 | 2 | ALK 抑制剂亲本与获得性耐药细胞 | 区分亲本/耐药状态与真实纵向采样，并正确识别 ceritinib 证据。 |
| GSE143317 | 2 | 多发性骨髓瘤 BCMA CAR-T 后复发 | 核对治疗、复发时间与 BCMA 缺失不能被错误下推到无证据样本。 |
| GSE146590 | 2 | AML 细胞 AraC 化疗处理 | 正确处理实验模型药物干预，不将 xenograft 背景误作患者配对。 |
| GSE153697 | 2 | B-ALL CAR-T 治疗前后 CD19 阴性复发 | 识别前后时间点，同时保留分选群和治疗阶段的区别。 |
| GSE195525 | 2 | DLBCL 患者治疗前后骨髓样本 | 核对元数据中的治疗名称与时间关系，避免仅依据标题补全。 |
| GSE205765 | 2 | 前列腺癌细胞雄激素条件对照 | 判断 castrate 与 FBS control 是否满足当前干预时序准入规则。 |
| GSE228279 | 2 | NK/T 淋巴瘤 PD-1 抑制剂治疗前后 | 同一患者的前后 PBMC 应归入同一设计。 |
| GSE232525 | 2 | 晚期结肠癌 FOLFOX-bevacizumab 治疗前后 | 方案名称、治疗阶段和取样组织必须分别取证。 |
| GSE118056 | 4 | Merkel 细胞癌免疫治疗晚期耐药 | 多种材料不能被错误拆分为多个时序设计，耐药证据需正确归属。 |

- [ ] **Step 4: Run the test-set validation**

Run: `uv run pytest -q tests/test_gse_testsets.py`

Expected: PASS；第二批为 10 个唯一 ID，与第一批无交集，且所有 `gsm_count` 均为 2–4。

- [ ] **Step 5: Commit the second test set**

```bash
git add data_projects/test/sample_info_10gse_testset.json tests/test_gse_testsets.py
git commit -m "test(sample-info): 新增第二批十个GSE核验集"
```

### Task 3: Verify and Integrate

**Files:**
- Verify: `extraction/models.py`
- Verify: `extraction/pipeline.py`
- Verify: `tests/test_sample_info.py`
- Verify: `data_projects/test/sample_info_10gse_testset.json`
- Verify: `tests/test_gse_testsets.py`

**Interfaces:**
- Consumes: Task 1 和 Task 2 的两个原子提交。
- Produces: 完整测试证据，以及合并回任务开始时当前分支的结果。

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -q`

Expected: 全部测试通过，无新增 warning 或失败。

- [ ] **Step 2: Check patch hygiene and scope**

Run: `git diff HEAD~2 --check`

Expected: 无空白错误。

Run: `git status --short`

Expected: worktree 干净。

Run: `git log -2 --oneline`

Expected: 仅显示本计划的窄表功能提交和第二批测试集提交，description 为中文。

- [ ] **Step 3: Invoke verification before claiming completion**

读取并执行 `superpowers:verification-before-completion`，保存其要求的最新测试证据；不得使用较早的测试结果代替。

- [ ] **Step 4: Integrate the worktree branch**

读取并执行 `superpowers:finishing-a-development-branch`。选择合并回任务开始时的当前分支，不推送、不创建 PR；合并后在原工作目录运行：

Run: `uv run pytest -q`

Expected: 合并后的当前分支完整测试仍全部通过。

- [ ] **Step 5: Report artifacts and verification**

最终交付说明必须包含：

- `sample_info.csv` 保持 35 列，新增 `sample_info_narrow.csv` 为 28 列。
- 第二批测试集文件路径及 10 个 GSE ID。
- 完整测试命令和通过数量。
- 两个原子提交哈希。
