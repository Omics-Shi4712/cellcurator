# Cell Audit（主表逐格人工复核评估）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增一套逐格（cell-level）人工复核评估：吃主表 CSV + GSE/GSM 缓存，对主表 22 个模型抽取列 + 2 个设计级列的每个单元格做 pass/flag 判定，产出 `cell_audit` 复核清单（report.json + summary.md + 每行/每设计 JSON），供人工挑出可疑格子。

**Architecture:** 新增 `extraction/cell_audit.py` 模块。每行一次结构化 LLM 调用返回 verdict 数组（覆盖全部行级评估列），每 include 设计一次小调用返回 2 格 verdict；确定性兜底（空串、`unknown` 无原因）先于 LLM 判定，命中的格子不进 LLM。证据按边界显式分片（facts 切片 / 关系切片 / 设计上下文），复用 `OpenAICompatibleDeepEvalLLM` 适配层与 `_unknown_without_reason`，但**不用** GEval/Faithfulness 综合分。CLI 在 `evaluate_sample_info.py` 新增 `--audit-table` 模式。

**Tech Stack:** Python 3.11-3.14, Pydantic v2, langchain, pytest, `.venv/bin/python -m pytest`。

## Global Constraints

- **Spec 修订 1（逐格数量 23 → 22）**：spec 全文写「23 格」，但关系块 14 列含 `Sample ID`，而 `Sample ID` 在 spec §2 明确不评（确定性列）。因此行级评估列 = 关系 13（`Patient ID` ~ `Response group category`，去 `Sample ID`）+ facts 9 = **22 格**；设计级 2 格。所有覆盖校验、prompt、报告都以显式列清单 `ROW_EVALUATED_COLUMNS`（22 列）为准，实现中不出现硬编码的「23」。
- **Spec 修订 2（设计上下文还原）**：spec §3 列出的结构化 `intervention_arm` / `time_relationship` 不在主表 CSV 中（主表只有 `Experiment design` 自由文本，按 discovery prompt 该文本已写明研究对象、干预臂、采样时序与配对）。因此设计上下文切片 = `gse_context(gse_id, gse_cache)`（title/summary/overall_design）+ 主表行 `Experiment design` 文本 + `status: "include"`（主表行全部来自 include 设计的主表不变量）。不为此改动生产抽取流程。
- 逐格 judge **只走结构化 verdict + 确定性兜底**，不调用 `DeepEvalEvaluator.evaluate()`，不产生 GEval/Faithfulness 分数；复用 `OpenAICompatibleDeepEvalLLM.generate(prompt, schema=...)` 与 `_unknown_without_reason`（import，不复制逻辑）。
- 每格只认三类问题：`unsupported` / `should_be_unknown` / `should_have_value`；每格最多一个主 issue，其余 pass。判定只依据切片证据，证据不足时单元格应当 `unknown: <具体原因>`。
- 确定性兜底（不走 LLM）：空串 → 直接 flag（`should_be_unknown`，reason 说明「应写 unknown: <具体原因>」）；`unknown`/`未知` 无非空原因 → 直接 flag（复用 `_unknown_without_reason`）。兜底命中的格子不进入 LLM。
- 行级 verdict 覆盖校验：合并确定性 + LLM 结果后必须覆盖全部 22 列；任一列缺失或 LLM 调用/解析失败 → 该行 `uncertain`（整行需人工看），绝不静默降级为 pass。LLM 返回的额外列忽略。
- 落盘布局（相对 `output_dir`）：`.sample_info_work/v2/cell_audit/rows/<gse>/<design_id>/<gsm>.json`、`designs/<gse>/<design_id>.json`、`report.json`、`summary.md`。`report.json` 即人工复核清单主体。
- 路径安全：`<gse>/<design_id>/<gsm>` 作为路径组件前必须经 `_safe_component()` 校验（拒绝空、`.`、`..`、`/`、`\`、`\x00`）。
- `--audit-table` 只读主表 CSV + 缓存，产出 `cell_audit` 清单；**不写正式 `sample_info.csv`、不改主表、不影响现有 4 任务评估与主表生成流程**。
- 复用现成证据构造器：facts 切片 = `card(gsm, gsm_cache[gsm], FACT_FIELDS)`；关系切片 GSM 卡片 = `card(gsm, gsm_cache[gsm])`（默认 `DESIGN_FIELDS`）；与 `regression.build_e2e_cases` 的证据口径一致。
- 论文简报可选（spec「若有」）：`paper_briefs` 为 `{gse_id: [{"paper_id":..., "brief":...}]}`，无则关系切片 `paper_briefs: []`。
- 语言：模块支持中英双语 prompt（默认 zh）；CLI 新增 `--language zh|en`，仅 `--audit-table` 模式可用。
- 每个任务先写失败测试 → 跑通 → 最小实现 → 全绿 → 原子提交。commit 用 Conventional Commits，type/scope 英文、description 中文，body 写「为什么」。现有 142 个测试必须保持全绿。
- 目标环境：macOS / zsh / `cellcurator-scct`。当前分支 `scct-sample-info-v2-clean`。

---

## File Structure

- **Create `extraction/cell_audit.py`**：逐格复核的全部逻辑。单一职责：主表逐格 verdict + 报告。内部包含：
  - 常量：`RELATIONSHIP_COLUMNS`(13)、`FACTS_COLUMNS`(9)、`DESIGN_LEVEL_COLUMNS`(2)、`ROW_EVALUATED_COLUMNS`(22)、`CELL_AUDIT_SUBDIR`。
  - Pydantic verdict schema：`CellIssue`、`CellVerdict`、`RowAuditCells`、`DesignAuditCells`；落盘记录 `AuditedCell`。
  - 结果容器：`RowAudit`、`DesignAudit`、`CellAuditLLM`（Protocol）。
  - 证据切片：`row_audit_context()`、`design_audit_context()`。
  - 确定性兜底：`deterministic_cell_verdict()`。
  - Prompt：`row_audit_prompt()`、`design_audit_prompt()`。
  - Judge 调用与校验：`run_row_audit()`、`run_design_audit()`。
  - 落盘与报告：`write_cell_audit_outputs()`。
  - 编排：`run_cell_audit()` + `read_table_rows()`。
- **Modify `evaluate_sample_info.py`**：`--audit-table` / `--paper-briefs` / `--language` 参数、parser 校验、`main()` 分发到 `_audit_table()`。
- **Create `tests/test_cell_audit.py`**：对应每任务的新测试。

---

### Task 1: cell_audit 常量与 verdict schema

**Files:**
- Create: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Produces（后续任务依赖的精确符号）：
  - `RELATIONSHIP_COLUMNS: tuple[str, ...]`（13 列，不含 `Sample ID`）
  - `FACTS_COLUMNS: tuple[str, ...]`（9 列）
  - `DESIGN_LEVEL_COLUMNS: tuple[str, ...]`（`("Experiment design", "EMT relevance")`）
  - `ROW_EVALUATED_COLUMNS: tuple[str, ...]`（22 列 = 关系 + facts）
  - `CELL_AUDIT_SUBDIR = ".sample_info_work/v2/cell_audit"`
  - `CellIssue(StrEnum)`：`UNSUPPORTED="unsupported"` / `SHOULD_BE_UNKNOWN="should_be_unknown"` / `SHOULD_HAVE_VALUE="should_have_value"`
  - `CellVerdict(BaseModel)`：字段 `cell: str`、`verdict: Literal["pass","flag"]`、`issue: CellIssue | None = None`、`evidence_source: Literal["gsm_facts","design_relationship","design_level"]`、`reason: str = ""`
  - `RowAuditCells(BaseModel)`：`cells: list[CellVerdict]`
  - `DesignAuditCells(BaseModel)`：`cells: list[CellVerdict]`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_cell_audit.py`：

```python
from __future__ import annotations

import pytest

from extraction.cell_audit import (
    DESIGN_LEVEL_COLUMNS,
    FACTS_COLUMNS,
    RELATIONSHIP_COLUMNS,
    ROW_EVALUATED_COLUMNS,
    CellIssue,
    CellVerdict,
)
from extraction.models import SAMPLE_INFO_COLUMNS


def test_row_evaluated_columns_count_is_22():
    # spec 写 23 格，实为 22：关系块 14 列含 Sample ID（确定性列不评），评估关系列是 13。
    assert len(RELATIONSHIP_COLUMNS) == 13
    assert len(FACTS_COLUMNS) == 9
    assert len(ROW_EVALUATED_COLUMNS) == 22


def test_row_evaluated_columns_keep_sample_info_order():
    idx = {c: i for i, c in enumerate(SAMPLE_INFO_COLUMNS)}
    positions = [idx[c] for c in ROW_EVALUATED_COLUMNS]
    assert positions == sorted(positions)


def test_row_evaluated_columns_exclude_deterministic_and_fixed_columns():
    excluded = {
        "Sample ID", "Source dataset", "Source", "Reference(Pubmed ID)", "Platform",
        "Species", "Experiment design ID", "scCT-DB dataset ID", "Therapeutic regimen ID",
        "DOID of cancer subtype", "Pediatric oncology",
    }
    assert not (set(ROW_EVALUATED_COLUMNS) & excluded)
    assert not (set(DESIGN_LEVEL_COLUMNS) & excluded)
    assert "Sample ID" not in RELATIONSHIP_COLUMNS


def test_cell_verdict_parses_spec_example():
    payload = {
        "cell": "Sampling time",
        "verdict": "flag",
        "issue": "unsupported",
        "evidence_source": "gsm_facts",
        "reason": "该 GSM 的 source 字段仅描述...未提及采样时间点，值 'Day 7' 无证据支撑",
    }
    verdict = CellVerdict.model_validate(payload)
    assert verdict.verdict == "flag"
    assert verdict.issue == CellIssue.UNSUPPORTED
    assert verdict.evidence_source == "gsm_facts"
    assert verdict.cell == "Sampling time"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'extraction.cell_audit'`。

- [ ] **Step 3: 最小实现常量与 schema**

创建 `extraction/cell_audit.py`：

```python
"""主表逐格人工复核评估：对最终主表的每个可疑单元格做 pass/flag 判定。"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel

# 关系块共 14 列（含 Sample ID）；Sample ID 是确定性列，不参与逐格复核，
# 因此评估列是去掉 Sample ID 的 13 列。顺序与 SAMPLE_INFO_COLUMNS 一致。
RELATIONSHIP_COLUMNS = (
    "Patient ID",
    "Therapeutic regimen recorded in the data source",
    "Therapeutic regimen",
    "Additional information about the therapeutic regimen",
    "Drug type",
    "Administration dosage",
    "Cancer subtype recorded in the data source",
    "Cancer subtype",
    "Primary or Metastatic",
    "Additional information about the cancer",
    "Original response status",
    "Response group",
    "Response group category",
)
FACTS_COLUMNS = (
    "Sampling time", "Sampling location", "Sampling location category", "Sampling cell",
    "Cell sorting", "Number of cells in the sample", "Technology", "Age", "Sequencing method",
)
DESIGN_LEVEL_COLUMNS = ("Experiment design", "EMT relevance")
# 行级逐格复核列 = 关系 13 + facts 9 = 22（spec 写 23 为含 Sample ID 的笔误）。
ROW_EVALUATED_COLUMNS = RELATIONSHIP_COLUMNS + FACTS_COLUMNS
CELL_AUDIT_SUBDIR = ".sample_info_work/v2/cell_audit"


class CellIssue(StrEnum):
    UNSUPPORTED = "unsupported"
    SHOULD_BE_UNKNOWN = "should_be_unknown"
    SHOULD_HAVE_VALUE = "should_have_value"


class CellVerdict(BaseModel):
    cell: str
    verdict: Literal["pass", "flag"]
    issue: CellIssue | None = None
    evidence_source: Literal["gsm_facts", "design_relationship", "design_level"]
    reason: str = ""


class RowAuditCells(BaseModel):
    cells: list[CellVerdict]


class DesignAuditCells(BaseModel):
    cells: list[CellVerdict]
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增逐格复核列常量与 verdict schema"
```

---

### Task 2: 确定性兜底判据

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `ROW_EVALUATED_COLUMNS` 等常量（Task 1）、`_unknown_without_reason`（`extraction/deepeval_judge.py`，已有）、`CellVerdict`、`CellIssue`。
- Produces:
  - `AuditedCell`：`@dataclass(frozen=True)`，字段 `verdict: CellVerdict`、`deterministic: bool = False`，方法 `to_dict() -> dict[str, Any]`（`model_dump(mode="json")` + `{"deterministic": ...}`）。
  - `deterministic_cell_verdict(column: str, value: str) -> AuditedCell | None`：空串或裸 `unknown`（无非空原因）→ 返回 flag 的 `AuditedCell(deterministic=True)`；其余返回 `None`（交给 LLM）。facts 列 `evidence_source="gsm_facts"`，关系列 `"design_relationship"`，设计列 `"design_level"`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
from extraction.cell_audit import (
    AuditedCell,
    deterministic_cell_verdict,
)


def test_deterministic_empty_value_is_flagged_as_should_be_unknown():
    hit = deterministic_cell_verdict("Sampling time", "  ")
    assert hit is not None
    assert isinstance(hit, AuditedCell)
    assert hit.verdict.verdict == "flag"
    assert hit.verdict.issue == CellIssue.SHOULD_BE_UNKNOWN
    assert hit.deterministic is True


@pytest.mark.parametrize("bad", ["unknown", "未知", "unknown:", "未知：", "unknown -"])
def test_deterministic_bare_unknown_is_flagged(bad):
    hit = deterministic_cell_verdict("Cell sorting", bad)
    assert hit is not None
    assert hit.verdict.verdict == "flag"
    assert hit.verdict.issue == CellIssue.SHOULD_BE_UNKNOWN


@pytest.mark.parametrize(
    "ok",
    ["unknown: 当前GSM未说明分选", "No sorting; whole-cell suspension", "10x Genomics Chromium"],
)
def test_deterministic_ok_values_return_none(ok):
    assert deterministic_cell_verdict("Technology", ok) is None


def test_deterministic_facts_column_uses_gsm_facts_source():
    assert deterministic_cell_verdict("Sampling time", "unknown").verdict.evidence_source == "gsm_facts"


def test_deterministic_relationship_column_uses_design_relationship_source():
    assert deterministic_cell_verdict("Patient ID", "").verdict.evidence_source == "design_relationship"


def test_audited_cell_to_dict_adds_deterministic_flag():
    cell = AuditedCell(
        verdict=CellVerdict(cell="Patient ID", verdict="flag", issue=CellIssue.SHOULD_BE_UNKNOWN,
                            evidence_source="design_relationship", reason="r"),
        deterministic=True,
    )
    assert cell.to_dict() == {
        "cell": "Patient ID", "verdict": "flag", "issue": "should_be_unknown",
        "evidence_source": "design_relationship", "reason": "r", "deterministic": True,
    }
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'deterministic_cell_verdict'` / `AuditedCell`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加 import 与实现：

```python
from dataclasses import dataclass

from .deepeval_judge import _unknown_without_reason


@dataclass(frozen=True)
class AuditedCell:
    verdict: CellVerdict
    deterministic: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {**self.verdict.model_dump(mode="json"), "deterministic": self.deterministic}


def _evidence_source(column: str) -> Literal["gsm_facts", "design_relationship", "design_level"]:
    if column in FACTS_COLUMNS:
        return "gsm_facts"
    if column in RELATIONSHIP_COLUMNS:
        return "design_relationship"
    return "design_level"


def deterministic_cell_verdict(column: str, value: str) -> AuditedCell | None:
    """对单格应用确定性兜底：空串或裸 unknown（无非空原因）→ 直接 flag；否则 None 交给 LLM。"""
    if not value.strip():
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_BE_UNKNOWN,
            evidence_source=_evidence_source(column),
            reason="单元格值为空串，证据不足时应写 unknown: <具体原因>",
        ), deterministic=True)
    if _unknown_without_reason(value):
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_BE_UNKNOWN,
            evidence_source=_evidence_source(column),
            reason="unknown 缺少非空原因，应写 unknown: <具体原因>",
        ), deterministic=True)
    return None
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增确定性兜底判据"
```

---

### Task 3: 逐格证据切片构造器

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `card`、`gse_context`、`DESIGN_FIELDS`、`FACT_FIELDS`（`extraction/pipeline.py`）、`ExtractionInputs`（`extraction/inputs.py`）、`ROW_EVALUATED_COLUMNS`、`DESIGN_LEVEL_COLUMNS`。
- Produces:
  - `row_audit_context(row: dict[str, str], inputs: ExtractionInputs, *, paper_briefs: Sequence[dict[str, str]] | None = None) -> dict[str, Any]`，返回：
    ```python
    {
        "row_identity": {"Source dataset": gse, "Experiment design ID": ..., "Sample ID": gsm},
        "design_context": {"gse_context": {...}, "experiment_design": row["Experiment design"], "status": "include"},
        "facts_evidence": card(gsm, metadata, FACT_FIELDS),
        "relationship_evidence": {"gsm_card": card(gsm, metadata, DESIGN_FIELDS),
                                  "design_context": {"experiment_design": ..., "status": "include"},
                                  "paper_briefs": [...]},
        "candidate_values": {col: row.get(col, "") for col in ROW_EVALUATED_COLUMNS},
    }
    ```
  - `design_audit_context(gse: str, design_id: str, design_rows: Sequence[dict[str, str]], inputs: ExtractionInputs) -> dict[str, Any]`，返回 `design_identity`、`design_context`（含 `gse_context`、`experiment_design`、`emt_relevance`、`status`）、`member_gsms`（按 Sample ID 排序的 `card` 列表）、`candidate_values`（2 列）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
from extraction.cell_audit import design_audit_context, row_audit_context
from extraction.inputs import ExtractionInputs


def _inputs(gse_ids=("GSE1",), gsm_ids=("GSM1",)) -> ExtractionInputs:
    return ExtractionInputs(
        gse_ids=gse_ids,
        entry_gse_ids=gse_ids,
        gse_cache={gse: {"title": "t", "summary": "s", "overall_design": "od", "sample_ids": list(gsm_ids)} for gse in gse_ids},
        gsm_cache={gsm: {"title": "gsm", "characteristics": ["treated"], "extract_protocol": "standard", "organism": "Homo sapiens"} for gsm in gsm_ids},
        official_gsms={gse: gsm_ids for gse in gse_ids},
        entry_paths={gse: (gse,) for gse in gse_ids},
    )


def _row(**overrides: str) -> dict[str, str]:
    row = {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM1",
           "Experiment design": "Drug A 时序，干预前后配对", "EMT relevance": "No"}
    row.update({col: f"{col}-value" for col in ROW_EVALUATED_COLUMNS})
    row.update(overrides)
    return row


def test_row_audit_context_has_labeled_evidence_slices():
    context = row_audit_context(_row(), _inputs(), paper_briefs=[{"paper_id": "1", "brief": "队列简报"}])
    assert context["row_identity"] == {
        "Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM1",
    }
    assert context["facts_evidence"]["gsm_id"] == "GSM1"
    assert "extract_protocol" in context["facts_evidence"]
    assert "extract_protocol" in context["relationship_evidence"]["gsm_card"]
    assert context["relationship_evidence"]["design_context"]["status"] == "include"
    assert context["relationship_evidence"]["paper_briefs"] == [{"paper_id": "1", "brief": "队列简报"}]
    assert context["design_context"]["status"] == "include"
    assert set(context["candidate_values"]) == set(ROW_EVALUATED_COLUMNS)
    assert context["candidate_values"]["Sampling time"] == "Sampling time-value"


def test_row_audit_context_omits_paper_briefs_when_absent():
    context = row_audit_context(_row(), _inputs())
    assert context["relationship_evidence"]["paper_briefs"] == []


def test_design_audit_context_groups_member_gsms():
    inputs = _inputs(gsm_ids=("GSM2", "GSM1"))
    rows = [_row(Sample ID="GSM1"), _row(Sample ID="GSM2")]
    context = design_audit_context("GSE1", "GSE1_D1", rows, inputs)
    assert [c["gsm_id"] for c in context["member_gsms"]] == ["GSM1", "GSM2"]
    assert context["design_context"]["experiment_design"] == "Drug A 时序，干预前后配对"
    assert context["design_context"]["status"] == "include"
    assert set(context["candidate_values"]) == set(DESIGN_LEVEL_COLUMNS)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'row_audit_context'`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加 import 与两个构造器：

```python
from typing import Sequence

from .inputs import ExtractionInputs
from .pipeline import DESIGN_FIELDS, FACT_FIELDS, card, gse_context


def row_audit_context(row: dict[str, str], inputs: ExtractionInputs, *,
                      paper_briefs: Sequence[dict[str, str]] | None = None) -> dict[str, Any]:
    """构造行级逐格评审的完整证据切片与候选值（每格知道自己属于哪一片）。"""
    gse = row["Source dataset"]
    gsm = row["Sample ID"]
    metadata = inputs.gsm_cache[gsm]
    return {
        "row_identity": {
            "Source dataset": gse,
            "Experiment design ID": row["Experiment design ID"],
            "Sample ID": gsm,
        },
        "design_context": {
            "gse_context": gse_context(gse, inputs.gse_cache[gse]),
            "experiment_design": row.get("Experiment design", ""),
            "status": "include",
        },
        "facts_evidence": card(gsm, metadata, FACT_FIELDS),
        "relationship_evidence": {
            "gsm_card": card(gsm, metadata, DESIGN_FIELDS),
            "design_context": {"experiment_design": row.get("Experiment design", ""), "status": "include"},
            "paper_briefs": [dict(item) for item in (paper_briefs or [])],
        },
        "candidate_values": {column: row.get(column, "") for column in ROW_EVALUATED_COLUMNS},
    }


def design_audit_context(gse: str, design_id: str, design_rows: Sequence[dict[str, str]],
                         inputs: ExtractionInputs) -> dict[str, Any]:
    """构造设计级 2 格评审的证据切片：设计上下文 + 成员 GSM 卡片。"""
    first = design_rows[0]
    members = sorted({item["Sample ID"] for item in design_rows})
    return {
        "design_identity": {"Source dataset": gse, "Experiment design ID": design_id},
        "design_context": {
            "gse_context": gse_context(gse, inputs.gse_cache[gse]),
            "experiment_design": first.get("Experiment design", ""),
            "emt_relevance": first.get("EMT relevance", ""),
            "status": "include",
        },
        "member_gsms": [card(gsm, inputs.gsm_cache[gsm]) for gsm in members],
        "candidate_values": {column: first.get(column, "") for column in DESIGN_LEVEL_COLUMNS},
    }
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增逐格证据切片构造器"
```

---

### Task 4: 逐格复核 judge 提示词（中英双语）

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `row_audit_context` / `design_audit_context` 的返回结构。
- Produces:
  - `row_audit_prompt(context: dict[str, Any], *, language: str = "zh") -> str`：context 额外含 `cells_to_judge: Sequence[str]`。
  - `design_audit_prompt(context: dict[str, Any], *, language: str = "zh") -> str`：context 额外含 `cells_to_judge`。
  - 两个 prompt 都包含角色、三类问题定义（含 `unsupported` / `should_be_unknown` / `should_have_value` 关键词）、判定原则、证据切片（zh 标签：`行身份`、`设计上下文`、`facts 证据切片`、`关系证据切片`、`成员 GSM 证据`、`候选值（每格标列名）`、`待判定列`；en 标签：`Row identity`、`Design context`、`Facts evidence slice`、`Relationship evidence slice`、`Member GSM evidence`、`Candidate values`、`Cells to judge`）、输出 schema 说明（要求精确覆盖待判定列）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
from extraction.cell_audit import design_audit_prompt, row_audit_prompt


def test_row_audit_prompt_labels_evidence_and_cells_to_judge():
    context = row_audit_context(_row(Sampling time="Day 7"), _inputs())
    prompt = row_audit_prompt({**context, "cells_to_judge": ["Sampling time", "Patient ID"]}, language="zh")
    assert "unsupported" in prompt and "should_be_unknown" in prompt and "should_have_value" in prompt
    assert "facts 证据切片" in prompt and "关系证据切片" in prompt
    assert "Sampling time" in prompt and "Patient ID" in prompt
    assert "Day 7" in prompt  # 候选值带列名出现
    assert '"cells":' in prompt


def test_row_audit_prompt_en_uses_english_labels():
    context = row_audit_context(_row(), _inputs())
    prompt = row_audit_prompt({**context, "cells_to_judge": ["Sampling time"]}, language="en")
    assert "Facts evidence slice" in prompt and "Relationship evidence slice" in prompt
    assert "Cells to judge" in prompt


def test_design_audit_prompt_mentions_member_gsms_and_emt():
    inputs = _inputs(gsm_ids=("GSM1",))
    context = design_audit_context("GSE1", "GSE1_D1", [_row()], inputs)
    prompt = design_audit_prompt({**context, "cells_to_judge": ["Experiment design", "EMT relevance"]}, language="zh")
    assert "成员 GSM 证据" in prompt
    assert "EMT relevance" in prompt
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'row_audit_prompt'`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加：

```python
CELL_AUDIT_ROLE = "你是一个严格的 GEO 单细胞元数据逐格复核评审员。只依据提供的证据切片判断每个单元格，不使用外部知识。"
CELL_AUDIT_ROLE_EN = (
    "You are a strict cell-level reviewer for GEO single-cell metadata extraction. "
    "Judge every cell only from the supplied evidence slices and never use outside knowledge."
)

_CELL_ISSUES = """三种问题判定（每格最多标一个主问题）：
- unsupported（证据不支持/幻觉）：格子写了具体值，但对应证据切片里找不到支撑，或值与证据冲突。
- should_be_unknown（应填 unknown）：证据不足或该 GSM 未记录，却写了具体值（而不是 unknown: <具体原因>）。
- should_have_value（不应是 unknown）：证据明确支撑某个值，却写了 unknown: <具体原因>。"""

_CELL_ISSUES_EN = """Three issue types (one primary issue per cell at most):
- unsupported: the cell holds a concrete value with no support in its evidence slice, or the value conflicts with the evidence.
- should_be_unknown: the evidence is insufficient or the GSM does not record the fact, yet a concrete value was written instead of `unknown: <specific reason>`.
- should_have_value: the evidence clearly supports a value, yet the cell was written as `unknown: <specific reason>`."""

_ROW_RULES = """判定原则：
1. 只依据证据切片，不使用外部知识、不推测。证据不足时单元格应当 unknown: <具体原因>，不能靠猜填值。
2. 一个单元格最多标记一个主问题；既找不到证据又写了具体值时归为 unsupported。
3. 证据切片与列的对应关系：facts 证据切片只用于判断 facts 列（Sampling time ~ Sequencing method）；
   关系证据切片只用于判断关系列（Patient ID ~ Response group category）。
4. 只对待判定列给出判定；其余列已被确定性规则处理，不要返回。"""

_ROW_RULES_EN = """Rules:
1. Judge only from the evidence slices; never use outside knowledge or guess. When evidence is insufficient, the cell should be `unknown: <specific reason>`.
2. Mark at most one primary issue per cell; when a cell has both no supporting evidence and a concrete value, use unsupported.
3. Evidence-to-column mapping: the facts evidence slice is used only for facts columns (Sampling time ~ Sequencing method);
   the relationship evidence slice is used only for relationship columns (Patient ID ~ Response group category).
4. Return verdicts only for the cells to judge; other cells have already been handled by deterministic rules."""

_DESIGN_RULES_ZH = """判定原则：
1. 只依据提供的 gse_context、设计描述与成员 GSM 卡片，不使用外部知识、不推测。证据不足时单元格应当 unknown: <具体原因>。
2. 一个单元格最多标记一个主问题；既找不到证据又写了具体值时归为 unsupported。
3. Experiment design 应反映设计上下文中的时序、干预臂与配对方式；EMT relevance 只能由明确研究/诱导/抑制/追踪 EMT 的来源支撑，无法判断时应写 unknown。"""

_DESIGN_RULES_EN = """Rules:
1. Judge only from the supplied gse_context, design description, and member GSM cards; never use outside knowledge or guess. When evidence is insufficient, the cell should be `unknown: <specific reason>`.
2. Mark at most one primary issue per cell; when a cell has both no supporting evidence and a concrete value, use unsupported.
3. Experiment design must reflect the timeline, intervention arm, and pairing in the design context; EMT relevance requires an explicit source that studies/induces/inhibits/tracks EMT, and must be `unknown` when unsupported."""

_OUTPUT_SCHEMA_ZH = '输出：{{"cells":[{{"cell":"<列名>","verdict":"pass"|"flag","issue":"unsupported"|"should_be_unknown"|"should_have_value"|null,"evidence_source":"gsm_facts"|"design_relationship"|"design_level","reason":"<原因>"}}]}}。verdict=pass 时 issue 为 null。必须覆盖待判定列，不多不少。'
_OUTPUT_SCHEMA_EN = 'Output: {{"cells":[{{"cell":"<column>","verdict":"pass"|"flag","issue":"unsupported"|"should_be_unknown"|"should_have_value"|null,"evidence_source":"gsm_facts"|"design_relationship"|"design_level","reason":"<reason>"}}]}}. Set issue to null when verdict is pass. Cover exactly the cells to judge, no more and no fewer.'


def _json(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", by_alias=True)
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def row_audit_prompt(context: dict[str, Any], *, language: str = "zh") -> str:
    judge = [c for c in context["cells_to_judge"]]
    candidates = {c: context["candidate_values"][c] for c in judge}
    if language == "en":
        return f"""{CELL_AUDIT_ROLE_EN}
Task: below is one row of the main table's candidate cells. For each cell in "Cells to judge", decide pass/flag against its evidence slice.
{_CELL_ISSUES_EN}
{_ROW_RULES_EN}
Row identity: {_json(context['row_identity'])}
Design context: {_json(context['design_context'])}
Facts evidence slice: {_json(context['facts_evidence'])}
Relationship evidence slice: {_json(context['relationship_evidence'])}
Candidate values (each labeled with its column): {_json(candidates)}
Cells to judge: {_json(judge)}
{_OUTPUT_SCHEMA_EN}"""
    return f"""{CELL_AUDIT_ROLE}
任务：下面给出一行主表的候选单元格。请对待判定列中的每个列名，依据对应证据切片给出 pass/flag 判定。
{_CELL_ISSUES}
{_ROW_RULES}
行身份：{_json(context['row_identity'])}
设计上下文：{_json(context['design_context'])}
facts 证据切片：{_json(context['facts_evidence'])}
关系证据切片：{_json(context['relationship_evidence'])}
候选值（每格标列名）：{_json(candidates)}
待判定列：{_json(judge)}
{_OUTPUT_SCHEMA_ZH}"""


def design_audit_prompt(context: dict[str, Any], *, language: str = "zh") -> str:
    judge = [c for c in context["cells_to_judge"]]
    candidates = {c: context["candidate_values"][c] for c in judge}
    if language == "en":
        return f"""{CELL_AUDIT_ROLE_EN}
Task: below is one include design's design-level cells. For each cell in "Cells to judge", decide pass/flag against the design context and member GSM evidence.
{_CELL_ISSUES_EN}
{_DESIGN_RULES_EN}
Design identity: {_json(context['design_identity'])}
Design context: {_json(context['design_context'])}
Member GSM evidence: {_json(context['member_gsms'])}
Candidate values (each labeled with its column): {_json(candidates)}
Cells to judge: {_json(judge)}
{_OUTPUT_SCHEMA_EN}"""
    return f"""{CELL_AUDIT_ROLE}
任务：下面给出一个 include 设计的设计级单元格。请对待判定列中的每个列名，依据设计上下文与成员 GSM 证据给出 pass/flag 判定。
{_CELL_ISSUES}
{_DESIGN_RULES_ZH}
设计身份：{_json(context['design_identity'])}
设计上下文：{_json(context['design_context'])}
成员 GSM 证据：{_json(context['member_gsms'])}
候选值（每格标列名）：{_json(candidates)}
待判定列：{_json(judge)}
{_OUTPUT_SCHEMA_ZH}"""
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增逐格复核 judge 提示词"
```

---

### Task 5: 行级 judge 调用与 verdict 校验

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `row_audit_context`、`row_audit_prompt`、`deterministic_cell_verdict`、`ROW_EVALUATED_COLUMNS`、`RowAuditCells`、`AuditedCell`。
- Produces:
  - `CellAuditLLM` Protocol：`model_name: str` + `generate(prompt: str, schema: type[BaseModel] | None = None) -> Any`。
  - `RowAudit` dataclass：`source_dataset`、`experiment_design_id`、`sample_id`、`status: Literal["pass","flag","uncertain"]`、`cells: list[AuditedCell]`、`error: str | None = None`、`missing_cells: list[str] = field(default_factory=list)`。
  - `run_row_audit(row: dict[str, str], inputs: ExtractionInputs, llm: CellAuditLLM, *, language: str = "zh", paper_briefs: Sequence[dict[str, str]] | None = None) -> RowAudit`：
    1. 对 22 列逐一跑 `deterministic_cell_verdict`，命中的进确定性集合。
    2. 未命中的列拼 prompt 交 `llm.generate(prompt, schema=RowAuditCells)`；解析/调用异常 → `error`。
    3. 合并确定性 + LLM，按列序排序；缺失列写入 `missing_cells`。
    4. 状态：`error` 或 `missing` 非空 → `uncertain`；否则任一格 flag → `flag`；否则 `pass`。
    5. LLM 返回的额外列忽略。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
from extraction.cell_audit import (
    ROW_EVALUATED_COLUMNS,
    RowAudit,
    RowAuditCells,
    run_row_audit,
)
from extraction.models import CellVerdict as _CellVerdict  # noqa: F401  # 仅占位，用 cell_audit 的


def _evidence_of(column: str) -> str:
    if column in FACTS_COLUMNS:
        return "gsm_facts"
    return "design_relationship"


def _pass_verdict(column: str):
    from extraction.cell_audit import CellVerdict
    return CellVerdict(cell=column, verdict="pass", issue=None,
                       evidence_source=_evidence_of(column), reason="")


def _flag_verdict(column: str):
    from extraction.cell_audit import CellIssue, CellVerdict
    return CellVerdict(cell=column, verdict="flag", issue=CellIssue.SHOULD_BE_UNKNOWN,
                       evidence_source=_evidence_of(column), reason="测试 flag")


class FakeAuditLLM:
    """记录每次调用并按请求列返回 pass verdict 的测试替身。"""

    model_name = "fake-model"

    def __init__(self, cells=None, raise_error=None):
        self.queue = list(cells or [])
        self.raise_error = raise_error
        self.calls = []

    def generate(self, prompt, schema=None):
        self.calls.append((prompt, schema))
        if self.raise_error:
            raise self.raise_error
        cells = self.queue.pop(0) if self.queue else []
        return schema(cells=cells)


def test_row_audit_all_deterministic_skips_llm():
    # 22 列全为空串 → 全部确定性 flag，不调用 LLM。
    row = _row()
    row.update({col: "" for col in ROW_EVALUATED_COLUMNS})
    llm = FakeAuditLLM()
    audit = run_row_audit(row, _inputs(), llm)
    assert audit.status == "flag"
    assert audit.missing_cells == []
    assert llm.calls == []
    assert len(audit.cells) == 22
    assert all(cell.deterministic for cell in audit.cells)


def test_row_audit_llm_pass_yields_pass():
    llm = FakeAuditLLM(cells=[[_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]])
    audit = run_row_audit(_row(), _inputs(), llm)
    assert audit.status == "pass"
    assert audit.missing_cells == []
    assert len(llm.calls) == 1
    assert len(audit.cells) == 22


def test_row_audit_any_flag_marks_row_flag():
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]
    cells[5] = _flag_verdict(ROW_EVALUATED_COLUMNS[5])
    audit = run_row_audit(_row(), _inputs(), FakeAuditLLM(cells=[cells]))
    assert audit.status == "flag"


def test_row_audit_missing_cell_is_uncertain():
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS[:-1]]  # 少 1 列
    audit = run_row_audit(_row(), _inputs(), FakeAuditLLM(cells=[cells]))
    assert audit.status == "uncertain"
    assert audit.missing_cells == [ROW_EVALUATED_COLUMNS[-1]]


def test_row_audit_llm_error_is_uncertain():
    llm = FakeAuditLLM(raise_error=RuntimeError("offline"))
    audit = run_row_audit(_row(), _inputs(), llm)
    assert audit.status == "uncertain"
    assert audit.error is not None


def test_row_audit_ignores_extra_llm_cells():
    extra = _pass_verdict("Not a real column")
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS] + [extra]
    audit = run_row_audit(_row(), _inputs(), FakeAuditLLM(cells=[cells]))
    assert audit.status == "pass"
    assert "Not a real column" not in [c.verdict.cell for c in audit.cells]


def test_row_audit_deterministic_hit_does_not_reach_llm():
    row = _row()
    row["Sampling time"] = "unknown"  # 确定性命中
    expected_llm = [c for c in ROW_EVALUATED_COLUMNS if c != "Sampling time"]
    llm = FakeAuditLLM(cells=[[_pass_verdict(c) for c in expected_llm]])
    audit = run_row_audit(row, _inputs(), llm)
    assert audit.status == "pass"
    assert llm.calls[0][0].count('"Sampling time"') == 0  # 待判定列不含 Sampling time
    sampling = next(c for c in audit.cells if c.verdict.cell == "Sampling time")
    assert sampling.deterministic is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'run_row_audit'` / `RowAudit`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加：

```python
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel


class CellAuditLLM(Protocol):
    model_name: str

    def generate(self, prompt: str, schema: type[BaseModel] | None = None) -> Any: ...


@dataclass
class RowAudit:
    source_dataset: str
    experiment_design_id: str
    sample_id: str
    status: Literal["pass", "flag", "uncertain"]
    cells: list[AuditedCell]
    error: str | None = None
    missing_cells: list[str] = field(default_factory=list)


def run_row_audit(row: dict[str, str], inputs: ExtractionInputs, llm: CellAuditLLM, *,
                  language: str = "zh", paper_briefs: Sequence[dict[str, str]] | None = None) -> RowAudit:
    """对一行主表做逐格复核：确定性兜底优先，未命中的列交 LLM。"""
    context = row_audit_context(row, inputs, paper_briefs=paper_briefs)
    deterministic: dict[str, AuditedCell] = {}
    for column in ROW_EVALUATED_COLUMNS:
        hit = deterministic_cell_verdict(column, row.get(column, ""))
        if hit is not None:
            deterministic[column] = hit
    llm_columns = [c for c in ROW_EVALUATED_COLUMNS if c not in deterministic]
    llm_cells: list[CellVerdict] = []
    error: str | None = None
    if llm_columns:
        prompt = row_audit_prompt({**context, "cells_to_judge": llm_columns}, language=language)
        try:
            parsed = llm.generate(prompt, schema=RowAuditCells)
            if not isinstance(parsed, RowAuditCells):
                parsed = RowAuditCells.model_validate(parsed)
            llm_cells = list(parsed.cells)
        except Exception as exc:
            error = f"行级逐格评审失败：{exc}"
    merged = {**{cell.cell: AuditedCell(cell) for cell in llm_cells}, **deterministic}
    missing = [c for c in ROW_EVALUATED_COLUMNS if c not in merged]
    if error is not None or missing:
        status: Literal["pass", "flag", "uncertain"] = "uncertain"
    elif any(cell.verdict.verdict == "flag" for cell in merged.values()):
        status = "flag"
    else:
        status = "pass"
    ordered = [merged[c] for c in ROW_EVALUATED_COLUMNS if c in merged]
    return RowAudit(row["Source dataset"], row["Experiment design ID"], row["Sample ID"],
                    status, ordered, error, missing)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增行级逐格 judge 调用与校验"
```

---

### Task 6: 设计级 2 格 judge 调用

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `design_audit_context`、`design_audit_prompt`、`deterministic_cell_verdict`、`DESIGN_LEVEL_COLUMNS`、`DesignAuditCells`。
- Produces:
  - `DesignAudit` dataclass：`source_dataset`、`experiment_design_id`、`status: Literal["pass","flag","uncertain"]`、`cells: list[AuditedCell]`、`error: str | None = None`、`missing_cells: list[str] = field(default_factory=list)`。
  - `run_design_audit(gse: str, design_id: str, design_rows: Sequence[dict[str, str]], inputs: ExtractionInputs, llm: CellAuditLLM, *, language: str = "zh") -> DesignAudit`：与 `run_row_audit` 同构，覆盖 `DESIGN_LEVEL_COLUMNS` 2 列；候选值取 `design_rows[0]`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
from extraction.cell_audit import (
    DESIGN_LEVEL_COLUMNS,
    DesignAudit,
    DesignAuditCells,
    run_design_audit,
)


def _design_pass(cell: str):
    from extraction.cell_audit import CellVerdict
    return CellVerdict(cell=cell, verdict="pass", issue=None, evidence_source="design_level", reason="")


def test_design_audit_all_deterministic_skips_llm():
    rows = [_row(Experiment design="unknown", EMT relevance="unknown")]
    llm = FakeAuditLLM()
    audit = run_design_audit("GSE1", "GSE1_D1", rows, _inputs(), llm)
    assert audit.status == "flag"
    assert llm.calls == []
    assert len(audit.cells) == 2
    assert all(cell.deterministic for cell in audit.cells)


def test_design_audit_llm_pass_yields_pass():
    cells = [_design_pass(c) for c in DESIGN_LEVEL_COLUMNS]
    audit = run_design_audit("GSE1", "GSE1_D1", [_row()], _inputs(), FakeAuditLLM(cells=[cells]))
    assert audit.status == "pass"
    assert audit.missing_cells == []


def test_design_audit_missing_cell_is_uncertain():
    llm = FakeAuditLLM(cells=[[_design_pass("Experiment design")]])  # 缺 EMT relevance
    audit = run_design_audit("GSE1", "GSE1_D1", [_row()], _inputs(), llm)
    assert audit.status == "uncertain"
    assert audit.missing_cells == ["EMT relevance"]


def test_design_audit_llm_error_is_uncertain():
    llm = FakeAuditLLM(raise_error=RuntimeError("offline"))
    audit = run_design_audit("GSE1", "GSE1_D1", [_row()], _inputs(), llm)
    assert audit.status == "uncertain"
    assert audit.error is not None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'run_design_audit'`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加：

```python
@dataclass
class DesignAudit:
    source_dataset: str
    experiment_design_id: str
    status: Literal["pass", "flag", "uncertain"]
    cells: list[AuditedCell]
    error: str | None = None
    missing_cells: list[str] = field(default_factory=list)


def run_design_audit(gse: str, design_id: str, design_rows: Sequence[dict[str, str]],
                     inputs: ExtractionInputs, llm: CellAuditLLM, *, language: str = "zh") -> DesignAudit:
    """对每个 include 设计做设计级 2 格复核：确定性兜底优先，未命中列交 LLM。"""
    context = design_audit_context(gse, design_id, design_rows, inputs)
    first = design_rows[0]
    deterministic: dict[str, AuditedCell] = {}
    for column in DESIGN_LEVEL_COLUMNS:
        hit = deterministic_cell_verdict(column, first.get(column, ""))
        if hit is not None:
            deterministic[column] = hit
    llm_columns = [c for c in DESIGN_LEVEL_COLUMNS if c not in deterministic]
    llm_cells: list[CellVerdict] = []
    error: str | None = None
    if llm_columns:
        prompt = design_audit_prompt({**context, "cells_to_judge": llm_columns}, language=language)
        try:
            parsed = llm.generate(prompt, schema=DesignAuditCells)
            if not isinstance(parsed, DesignAuditCells):
                parsed = DesignAuditCells.model_validate(parsed)
            llm_cells = list(parsed.cells)
        except Exception as exc:
            error = f"设计级评审失败：{exc}"
    merged = {**{cell.cell: AuditedCell(cell) for cell in llm_cells}, **deterministic}
    missing = [c for c in DESIGN_LEVEL_COLUMNS if c not in merged]
    if error is not None or missing:
        status: Literal["pass", "flag", "uncertain"] = "uncertain"
    elif any(cell.verdict.verdict == "flag" for cell in merged.values()):
        status = "flag"
    else:
        status = "pass"
    ordered = [merged[c] for c in DESIGN_LEVEL_COLUMNS if c in merged]
    return DesignAudit(gse, design_id, status, ordered, error, missing)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增设计级 2 格 judge 调用"
```

---

### Task 7: cell_audit 报告落盘

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `RowAudit`、`DesignAudit`、`AuditedCell`、`CELL_AUDIT_SUBDIR`。
- Produces:
  - `_safe_component(value: str) -> str`：校验路径组件，拒绝空、`.`、`..`、`/`、`\`、`\x00`，否则抛 `ValueError`。
  - `write_cell_audit_outputs(row_audits: Sequence[RowAudit], design_audits: Sequence[DesignAudit], output_dir: Path, *, model_name: str = "unknown", language: str = "zh") -> Path`（返回 `report.json` 路径）。落盘：
    - `output_dir/.sample_info_work/v2/cell_audit/rows/<gse>/<design_id>/<gsm>.json`：`source_dataset` / `experiment_design_id` / `sample_id` / `status` / `error` / `missing_cells` / `cells`（每格 `AuditedCell.to_dict()`）。
    - `output_dir/.sample_info_work/v2/cell_audit/designs/<gse>/<design_id>.json`：同上结构。
    - `report.json`：`generated_at` / `model` / `language` / `summary`（`total_rows`、`flagged_rows`、`uncertain_rows`、`flag_cells`、`designs_flagged`、`designs_uncertain`、`by_issue`、`per_gse`）/ `flagged_cells`（每项含 `source_dataset` / `experiment_design_id` / `sample_id` / `cell` / `issue` / `evidence_source` / `reason` / `deterministic` / `evidence_path`，`evidence_path` 为相对 `output_dir` 的行 JSON 路径）/ `uncertain_rows`（每项含 `reason`）。
    - `summary.md`：GSE 维度统计（总行数、flag 行、uncertain 行、flag 格、issue 分布、按 GSE 行数与 flag 格数、确定性兜底命中的 flag 格清单）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
import json

from extraction.cell_audit import (
    CELL_AUDIT_SUBDIR,
    CellVerdict as CAV,
    CellIssue,
    AuditedCell,
    RowAudit,
    DesignAudit,
    write_cell_audit_outputs,
    _safe_component,
)


def _flag_cell(cell: str, source: str) -> AuditedCell:
    return AuditedCell(CellVerdict(cell=cell, verdict="flag", issue=CellIssue.SHOULD_BE_UNKNOWN,
                                   evidence_source=source, reason="未记录分选却写 No sorting"))


def _pass_cell(cell: str, source: str) -> AuditedCell:
    return AuditedCell(CellVerdict(cell=cell, verdict="pass", issue=None,
                                   evidence_source=source, reason=""))


def test_write_outputs_layout_and_report(tmp_path):
    row_audits = [
        RowAudit("GSE1", "GSE1_D1", "GSM1", "flag", [
            _flag_cell("Cell sorting", "gsm_facts"),
            _pass_cell("Sampling time", "gsm_facts"),
        ]),
        RowAudit("GSE1", "GSE1_D1", "GSM2", "uncertain", [_pass_cell("Patient ID", "design_relationship")],
                 error=None, missing_cells=["Age"]),
    ]
    design_audits = [
        DesignAudit("GSE1", "GSE1_D1", "pass", [
            _pass_cell("Experiment design", "design_level"),
            _pass_cell("EMT relevance", "design_level"),
        ]),
    ]
    report = write_cell_audit_outputs(row_audits, design_audits, tmp_path, model_name="fake-model")

    base = tmp_path / CELL_AUDIT_SUBDIR
    assert report == base / "report.json"
    assert (base / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json").is_file()
    assert (base / "rows" / "GSE1" / "GSE1_D1" / "GSM2.json").is_file()
    assert (base / "designs" / "GSE1" / "GSE1_D1.json").is_file()

    row_payload = json.loads((base / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json").read_text(encoding="utf-8"))
    assert row_payload["status"] == "flag"
    assert row_payload["cells"][0]["cell"] == "Cell sorting"
    assert row_payload["cells"][0]["deterministic"] is False

    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["summary"]["total_rows"] == 2
    assert payload["summary"]["flagged_rows"] == 1
    assert payload["summary"]["uncertain_rows"] == 1
    assert payload["summary"]["flag_cells"] == 1
    assert payload["summary"]["by_issue"] == {"should_be_unknown": 1}
    flagged = payload["flagged_cells"][0]
    assert flagged["cell"] == "Cell sorting"
    assert flagged["evidence_path"] == f"{CELL_AUDIT_SUBDIR}/rows/GSE1/GSE1_D1/GSM1.json"
    assert flagged["deterministic"] is False
    assert payload["uncertain_rows"][0]["reason"] == "缺少 verdict 的列：Age"

    md = (base / "summary.md").read_text(encoding="utf-8")
    assert "总行数：2" in md
    assert "flag 格：1" in md
    assert "GSE1" in md


def test_write_outputs_marks_deterministic_flag_cells(tmp_path):
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "flag",
                           [_flag_cell("Sampling time", "gsm_facts")])]
    row_audits[0].cells[0] = AuditedCell(CellVerdict(
        cell="Sampling time", verdict="flag", issue=CellIssue.SHOULD_BE_UNKNOWN,
        evidence_source="gsm_facts", reason="unknown 缺少非空原因"), deterministic=True)
    write_cell_audit_outputs(row_audits, [], tmp_path, model_name="fake-model")
    payload = json.loads((tmp_path / CELL_AUDIT_SUBDIR / "report.json").read_text(encoding="utf-8"))
    assert payload["flagged_cells"][0]["deterministic"] is True
    md = (tmp_path / CELL_AUDIT_SUBDIR / "summary.md").read_text(encoding="utf-8")
    assert "确定性兜底" in md


@pytest.mark.parametrize("bad", ["", " ", ".", "..", "a/b", "a\\b", "a\x00b"])
def test_safe_component_rejects_unsafe_names(bad):
    with pytest.raises(ValueError, match="unsafe"):
        _safe_component(bad)


def test_safe_component_accepts_normal_ids():
    assert _safe_component("GSE1") == "GSE1"
    assert _safe_component("GSE1_D_abcd1234") == "GSE1_D_abcd1234"
    assert _safe_component("GSM123") == "GSM123"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'write_cell_audit_outputs'`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加 import 与实现：

```python
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path


def _safe_component(value: str) -> str:
    """校验 cell_audit 路径组件，防止路径穿越。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("cell-audit path component must be a non-empty string")
    if value in {".", ".."} or "/" in value or "\\" in value or "\x00" in value:
        raise ValueError(f"unsafe cell-audit path component: {value!r}")
    return value


def write_cell_audit_outputs(row_audits: Sequence[RowAudit], design_audits: Sequence[DesignAudit],
                             output_dir: Path, *, model_name: str = "unknown",
                             language: str = "zh") -> Path:
    """落盘每行/每设计 verdict、report.json 与 summary.md；返回 report.json 路径。"""
    base = Path(output_dir) / CELL_AUDIT_SUBDIR
    flagged_cells: list[dict[str, Any]] = []
    uncertain_rows: list[dict[str, Any]] = []
    per_gse: dict[str, Counter[str]] = {}

    def ensure_gse(gse: str) -> Counter[str]:
        if gse not in per_gse:
            per_gse[gse] = Counter()
        return per_gse[gse]

    for audit in row_audits:
        ensure_gse(audit.source_dataset).update(rows=1)
        gse_dir = _safe_component(audit.source_dataset)
        design_dir = _safe_component(audit.experiment_design_id)
        sample_file = f"{_safe_component(audit.sample_id)}.json"
        row_dir = base / "rows" / gse_dir / design_dir
        row_dir.mkdir(parents=True, exist_ok=True)
        evidence_path = f"{CELL_AUDIT_SUBDIR}/rows/{gse_dir}/{design_dir}/{sample_file}"
        (row_dir / sample_file).write_text(json.dumps({
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "sample_id": audit.sample_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        if audit.status == "uncertain":
            uncertain_rows.append({
                "source_dataset": audit.source_dataset,
                "experiment_design_id": audit.experiment_design_id,
                "sample_id": audit.sample_id,
                "reason": audit.error or f"缺少 verdict 的列：{', '.join(audit.missing_cells)}",
            })
        for cell in audit.cells:
            if cell.verdict.verdict == "flag":
                ensure_gse(audit.source_dataset).update(flag_cells=1)
                flagged_cells.append({
                    "source_dataset": audit.source_dataset,
                    "experiment_design_id": audit.experiment_design_id,
                    "sample_id": audit.sample_id,
                    "cell": cell.verdict.cell,
                    "issue": cell.verdict.issue.value if cell.verdict.issue else None,
                    "evidence_source": cell.verdict.evidence_source,
                    "reason": cell.verdict.reason,
                    "deterministic": cell.deterministic,
                    "evidence_path": evidence_path,
                })
    for audit in design_audits:
        gse_dir = _safe_component(audit.source_dataset)
        design_dir = _safe_component(audit.experiment_design_id)
        design_root = base / "designs" / gse_dir
        design_root.mkdir(parents=True, exist_ok=True)
        (design_root / f"{design_dir}.json").write_text(json.dumps({
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    issue_counts = Counter(item["issue"] for item in flagged_cells)
    summary = {
        "total_rows": len(row_audits),
        "flagged_rows": sum(1 for a in row_audits if a.status == "flag"),
        "uncertain_rows": len(uncertain_rows),
        "flag_cells": len(flagged_cells),
        "designs_flagged": sum(1 for a in design_audits if a.status == "flag"),
        "designs_uncertain": sum(1 for a in design_audits if a.status == "uncertain"),
        "by_issue": dict(sorted(issue_counts.items())),
        "per_gse": {gse: dict(counts) for gse, counts in sorted(per_gse.items())},
    }
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "model": model_name,
        "language": language,
        "summary": summary,
        "flagged_cells": flagged_cells,
        "uncertain_rows": uncertain_rows,
    }
    report_path = base / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Cell audit summary", "",
        f"- 模型：{model_name}",
        f"- 总行数：{summary['total_rows']}",
        f"- flag 行：{summary['flagged_rows']}",
        f"- uncertain 行：{summary['uncertain_rows']}",
        f"- flag 格：{summary['flag_cells']}",
        f"- issue 分布：{', '.join(f'{k}: {v}' for k, v in sorted(issue_counts.items())) or '无'}",
        f"- 设计级 flag：{summary['designs_flagged']}", "",
        "## 按 GSE", "",
    ]
    for gse, counts in sorted(per_gse.items()):
        lines.append(f"- {gse}：{counts['rows']} 行，flag 格 {counts.get('flag_cells', 0)}")
    lines.extend(["", "## 确定性兜底命中的 flag 格", ""])
    deterministic_flags = [item for item in flagged_cells if item["deterministic"]]
    if deterministic_flags:
        for item in deterministic_flags:
            lines.append(
                f"- {item['source_dataset']}/{item['experiment_design_id']}/{item['sample_id']} "
                f"{item['cell']}：{item['reason']}"
            )
    else:
        lines.append("无")
    (base / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    return report_path
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增 cell_audit 报告落盘"
```

---

### Task 8: cell_audit 编排入口

**Files:**
- Modify: `extraction/cell_audit.py`
- Test: `tests/test_cell_audit.py`

**Interfaces:**
- Consumes: `run_row_audit`、`run_design_audit`、`write_cell_audit_outputs`、`CELL_AUDIT_SUBDIR`。
- Produces:
  - `read_table_rows(path: Path) -> list[dict[str, str]]`：读主表 CSV（`utf-8-sig`），每行字符串去空格；缺少 `Source dataset` 列抛 `ValueError`。
  - `run_cell_audit(rows: Sequence[dict[str, str]], inputs: ExtractionInputs, llm: CellAuditLLM, *, output_dir: Path, model_name: str | None = None, max_concurrency: int = 1, language: str = "zh", paper_briefs: dict[str, Sequence[dict[str, str]]] | None = None) -> Path`：
    1. 按 `(Source dataset, Experiment design ID)` 分组，先跑全部设计级 2 格 audit（顺序）。
    2. 行级 audit 用 `ThreadPoolExecutor(max_workers=max_concurrency)` 并发（`max_concurrency < 1` 抛 `ValueError`）。
    3. `paper_briefs` 按行的 `Source dataset` 取出传给行 audit。
    4. 返回 `write_cell_audit_outputs` 的 `report.json` 路径。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
import csv

from extraction.cell_audit import read_table_rows, run_cell_audit


def _csv_path(tmp_path, rows):
    path = tmp_path / "sample_info.csv"
    fieldnames = ["Source dataset", "Experiment design ID", "Sample ID", *ROW_EVALUATED_COLUMNS]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
    return path


def test_read_table_rows_strips_and_requires_source_dataset(tmp_path):
    path = _csv_path(tmp_path, [_row(Sample ID="GSM1")])
    rows = read_table_rows(path)
    assert rows[0]["Sample ID"] == "GSM1"
    assert rows[0]["Sampling time"] == "Sampling time-value"

    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Source dataset"):
        read_table_rows(bad)


def test_run_cell_audit_end_to_end(tmp_path):
    inputs = _inputs(gsm_ids=("GSM1",))
    rows = [_row()]
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]
    llm = FakeAuditLLM(cells=[cells, [_design_pass(c) for c in DESIGN_LEVEL_COLUMNS]])
    report = run_cell_audit(rows, inputs, llm, output_dir=tmp_path, model_name="fake-model",
                            max_concurrency=1)
    assert report.is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "report.json").is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "designs" / "GSE1" / "GSE1_D1.json").is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json").is_file()
    assert not (tmp_path / "sample_info.csv").exists()  # audit 不写正式 CSV
    assert len(llm.calls) == 2  # 1 行 + 1 设计


def test_run_cell_audit_requires_positive_concurrency(tmp_path):
    with pytest.raises(ValueError, match="max_concurrency"):
        run_cell_audit([], _inputs(), FakeAuditLLM(), output_dir=tmp_path, max_concurrency=0)
```

注意：`FakeAuditLLM` 的 `generate` 按调用顺序弹队列；`run_cell_audit` 先跑设计级（1 次调用），再跑行级（1 次调用），因此队列顺序是 `[design_pass×2, row_pass×22]`。请把测试中的队列顺序与之对齐（上文 `cells=[row_pass×22, design_pass×2]` 是行级先跑；如果实现先跑设计级，需调换为 `[design_pass×2, row_pass×22]`——以 Task 8 Step 3 的实现顺序为准，实现固定为「先设计级后行级」，故队列应为 `cells=[[_design_pass(c) for c in DESIGN_LEVEL_COLUMNS], [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]]`）。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: FAIL，`ImportError: cannot import name 'run_cell_audit'`。

- [ ] **Step 3: 最小实现**

在 `extraction/cell_audit.py` 追加（并把 `from concurrent.futures import ThreadPoolExecutor`、`import csv` 加到顶部 import）：

```python
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor


def read_table_rows(path: Path) -> list[dict[str, str]]:
    """读主表 CSV 为行字典；字符串统一去空格。"""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "Source dataset" not in reader.fieldnames:
            raise ValueError(f"主表缺少 Source dataset 列：{path}")
        return [{key: str(value).strip() for key, value in row.items()} for row in reader]


def _group_designs(rows: Sequence[dict[str, str]]) -> "OrderedDict[tuple[str, str], list[dict[str, str]]]":
    groups: OrderedDict[tuple[str, str], list[dict[str, str]]] = OrderedDict()
    for row in rows:
        groups.setdefault((row["Source dataset"], row["Experiment design ID"]), []).append(row)
    return groups


def run_cell_audit(rows: Sequence[dict[str, str]], inputs: ExtractionInputs, llm: CellAuditLLM, *,
                   output_dir: Path, model_name: str | None = None, max_concurrency: int = 1,
                   language: str = "zh",
                   paper_briefs: dict[str, Sequence[dict[str, str]]] | None = None) -> Path:
    """对主表全部行 + 全部 include 设计执行逐格复核并落盘，返回 report.json 路径。"""
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    design_audits = [
        run_design_audit(gse, design_id, group, inputs, llm, language=language)
        for (gse, design_id), group in _group_designs(rows).items()
    ]

    def execute(row: dict[str, str]) -> RowAudit:
        briefs = paper_briefs.get(row["Source dataset"]) if isinstance(paper_briefs, dict) else None
        return run_row_audit(row, inputs, llm, language=language, paper_briefs=briefs)

    if max_concurrency == 1 or len(rows) <= 1:
        row_audits = [execute(row) for row in rows]
    else:
        with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
            row_audits = list(pool.map(execute, rows))
    return write_cell_audit_outputs(
        row_audits, design_audits, output_dir,
        model_name=model_name or getattr(llm, "model_name", None) or "unknown",
        language=language,
    )
```

（注：顶部 import 需新增 `import csv` 与 `from concurrent.futures import ThreadPoolExecutor`。）

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py -q`
Expected: 全部通过（含按实现顺序调整后的队列测试）。

- [ ] **Step 5: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 新增 cell_audit 编排入口"
```

---

### Task 9: evaluate_sample_info.py 增加 --audit-table 模式

**Files:**
- Modify: `evaluate_sample_info.py`
- Test: `tests/test_evaluate_sample_info.py`

**Interfaces:**
- Consumes: `read_table_rows`、`run_cell_audit`（`extraction/cell_audit.py`）、`OpenAICompatibleDeepEvalLLM`（`extraction/deepeval_judge.py`）、`load_extraction_inputs`（`extraction/inputs.py`）、`create_chat_model`、`load_config`。
- Produces:
  - parser 新参数：`--audit-table PATH`、`--paper-briefs PATH`、`--language zh|en`（默认 `zh`）。
  - parser 校验：`--input`/`--batch`/`--e2e`/`--audit-table` 四选一；`--audit-table` 必须配 `--project`；`--audit-table` 禁止 `--gse-ids`/`--save-baseline`/`--baseline`；`--language` 仅 `--audit-table` 模式可用。
  - `main()` 分发：`args.audit_table` → `_audit_table(args, cfg)`，返回 0。

- [ ] **Step 1: 写失败测试**

在 `tests/test_evaluate_sample_info.py` 追加：

```python
def test_cli_parser_accepts_audit_table_with_project_and_language():
    args = evaluate_sample_info.parse_args(
        ["--audit-table", "table.csv", "--project", "data_projects/test",
         "--language", "en", "--output-dir", "out"]
    )
    assert args.audit_table == "table.csv"
    assert args.language == "en"


@pytest.mark.parametrize(
    "argv",
    [
        ["--audit-table", "table.csv", "--output-dir", "out"],  # 缺 --project
        ["--audit-table", "t.csv", "--project", "p", "--gse-ids", "GSE1", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--save-baseline", "b", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--baseline", "b", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--batch", "many.json", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--e2e", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--input", "one.json", "--output-dir", "out"],
        ["--e2e", "--project", "p", "--language", "en", "--output-dir", "out"],  # language 仅 audit
    ],
)
def test_cli_parser_rejects_invalid_audit_table_combinations(argv):
    with pytest.raises(SystemExit):
        evaluate_sample_info.parse_args(argv)


def test_audit_table_cli_dispatches_and_prints_report(tmp_path, monkeypatch, capsys):
    table = tmp_path / "sample_info.csv"
    table.write_text(
        "Source dataset,Experiment design ID,Sample ID,Sampling time\nGSE1,GSE1_D1,GSM1,Day 7\n",
        encoding="utf-8",
    )
    report_path = tmp_path / ".sample_info_work" / "v2" / "cell_audit" / "report.json"
    calls = {}

    monkeypatch.setattr(evaluate_sample_info, "load_config", _fake_config)
    monkeypatch.setattr(evaluate_sample_info, "create_chat_model", lambda settings: object())
    monkeypatch.setattr(
        evaluate_sample_info, "OpenAICompatibleDeepEvalLLM",
        lambda model, model_name: SimpleNamespace(model_name=model_name),
    )
    monkeypatch.setattr(evaluate_sample_info, "load_extraction_inputs", lambda cache, ids: ids)
    monkeypatch.setattr(
        evaluate_sample_info,
        "run_cell_audit",
        lambda rows, inputs, llm, *, output_dir, model_name, max_concurrency, language, paper_briefs: calls.update(
            rows=rows, inputs=inputs, llm=llm, output_dir=output_dir, model_name=model_name,
            max_concurrency=max_concurrency, language=language, paper_briefs=paper_briefs,
        ) or report_path,
    )

    args = evaluate_sample_info.parse_args(
        ["--audit-table", str(table), "--project", "data_projects/test", "--output-dir", str(tmp_path / "out")]
    )
    assert evaluate_sample_info.main(args) == 0
    assert calls["rows"] == [{"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1",
                              "Sample ID": "GSM1", "Sampling time": "Day 7"}]
    assert calls["inputs"] == ["GSE1"]
    assert calls["model_name"] == "fake-model"
    assert calls["language"] == "zh"
    assert calls["paper_briefs"] is None
    assert "report.json" in capsys.readouterr().out
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_evaluate_sample_info.py -q`
Expected: FAIL（`--audit-table` 是未知参数 → `SystemExit`）。

- [ ] **Step 3: 修改 parser 与 main**

在 `evaluate_sample_info.py` 顶部 import 追加：

```python
from extraction.cell_audit import read_table_rows, run_cell_audit
from extraction.deepeval_judge import OpenAICompatibleDeepEvalLLM
```

在 `parse_args` 追加三个参数：

```python
    parser.add_argument("--audit-table")
    parser.add_argument("--paper-briefs")
    parser.add_argument("--language", choices=("zh", "en"), default="zh")
```

把 `parse_args` 的校验块整体替换为：

```python
    selected = sum(bool(x) for x in (args.input, args.batch, args.e2e, args.audit_table))
    invalid = bool(selected != 1)
    invalid |= bool(args.input and (args.batch or args.project or args.e2e or args.audit_table))
    invalid |= bool(args.batch and (args.project or args.e2e or args.audit_table))
    invalid |= bool(args.audit_table and not args.project)
    invalid |= bool(args.audit_table and (args.gse_ids or args.save_baseline or args.baseline))
    invalid |= bool(args.language and not args.audit_table)
    invalid |= bool(args.save_baseline and args.baseline)
    invalid |= bool(args.project and not (args.e2e or args.audit_table))
    invalid |= bool(args.gse_ids and not args.e2e)
    invalid |= bool((args.input or args.audit_table) and (args.save_baseline or args.baseline))
```

在 `main` 里 `cfg = load_config()` 之后、`if args.batch` 之前插入分发与实现：

```python
    if args.audit_table:
        return _audit_table(args, cfg)
```

在模块内新增：

```python
def _audit_table(args, cfg) -> int:
    table_path = Path(args.audit_table).expanduser().resolve()
    rows = read_table_rows(table_path)
    gse_ids = sorted({row["Source dataset"] for row in rows})
    if not gse_ids:
        raise ValueError(f"主表没有可审计的行：{table_path}")
    project = Path(args.project).expanduser().resolve()
    inputs = load_extraction_inputs(project / "cache", gse_ids)
    model = create_chat_model(cfg.llm)
    llm = OpenAICompatibleDeepEvalLLM(model, cfg.llm.model)
    paper_briefs = None
    if args.paper_briefs:
        payload = json.loads(Path(args.paper_briefs).read_text(encoding="utf-8"))
        paper_briefs = payload if isinstance(payload, dict) else None
    output_dir = Path(args.output_dir).expanduser().resolve()
    report_path = run_cell_audit(
        rows, inputs, llm, output_dir=output_dir, model_name=cfg.llm.model,
        max_concurrency=cfg.execution.max_concurrency, language=args.language,
        paper_briefs=paper_briefs,
    )
    print(f"Saved cell audit checklist to {report_path}")
    return 0
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_cell_audit.py tests/test_evaluate_sample_info.py -q`
Expected: 全部通过。

- [ ] **Step 5: 全量回归 + 提交**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: 全绿（现有 142 + 新增全部通过）。

```bash
git add evaluate_sample_info.py tests/test_evaluate_sample_info.py
git commit -m "feat(evaluate-sample-info): 增加 --audit-table 逐格复核模式"
```

---

### Task 10: 验收（真实数据 smoke run）

**Files:**
- 无代码改动；只读运行验证。

**Interfaces:**
- Consumes: `evaluate_sample_info.py --audit-table`、真实项目 `data_projects/paper_brief_accept`（CSV 14 行 / 4 GSE，缓存齐全）、已配置的 LLM 网关（`.env` 的 `YUNWU_BASE_URL` / `YUNWU_API_KEY`，模型 `deepseek-v4-flash`）。

- [ ] **Step 1: 全量测试回归**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: 全部通过。

- [ ] **Step 2: 真实数据 smoke run（需 LLM 网关）**

```bash
.venv/bin/python evaluate_sample_info.py \
  --audit-table data_projects/paper_brief_accept/output/sample_info.csv \
  --project data_projects/paper_brief_accept \
  --output-dir /tmp/cell-audit-smoke
```

Expected:
- 打印 `Saved cell audit checklist to /tmp/cell-audit-smoke/.sample_info_work/v2/cell_audit/report.json`。
- `cell_audit/rows/` 下 14 个 `GSM*.json`（每行一个），`designs/` 下每 include 设计一个 JSON，`report.json` + `summary.md` 存在。
- 每行 JSON 的 `cells` 覆盖 22 列（全部 22 列有 verdict；确定性命中的 `deterministic: true`），无 `uncertain` 行因缺失列而产生（如出现缺失列需排查）。
- `report.json` 中 `flagged_cells` 只含 3 类 issue；抽查已知错误格（例如 `Cell sorting` 写了 `No sorting` 而 GSM 未记录分选）应被标 `should_be_unknown`。
- 确认 `data_projects/paper_brief_accept/output/sample_info.csv` 未被修改、无新 `sample_info.csv` 生成。

- [ ] **Step 3: 向用户汇报验收结果**

汇报内容：逐格全覆盖（22 + 2）、确定性兜底命中格、`uncertain` 行数、flag 格按 issue 分布、抽查已知错误格的判定是否符合预期；如与预期不符，说明原因并决定是否调整 prompt 或兜底逻辑（另行迭代，不在本计划内）。

---

## Self-Review

**1. Spec coverage（对照 `docs/superpowers/specs/2026-08-05-cell-audit-design.md` 逐节）**

| spec 节 | 对应任务 |
|---|---|
| §2 评估范围（23+2 → 22+2，见 Global Constraints 修订 1） | Task 1 常量 |
| §2 粒度：行级 22 格、设计级 2 格、调用数≈行数+设计数 | Task 5/6/8 |
| §3 证据切片（facts/关系/设计上下文、每格知道自己哪一片） | Task 3 构造器 + Task 4 prompt 的映射规则 |
| §4 三类 issue 与 verdict schema | Task 1 schema + Task 4 prompt |
| §5 确定性兜底（空串、unknown 无原因）+ 行级调用 + 校验覆盖 | Task 2 + Task 5（缺失→uncertain） |
| §6 落盘布局 rows/designs/report.json/summary.md | Task 7 |
| §7 复用适配层（不用 GEval/Faithfulness）+ 新增 cell_audit.py + CLI --audit-table | Task 5/8/9 |
| §8 验收：全覆盖、确定性兜底、缺失→uncertain、抽查已知错误格、现有测试全绿、不写正式 CSV | Task 10 + 各任务测试 |
| §9 不在范围（跨 GSM 一致性、规范换写、门禁、标注集、改现有 4 任务） | 计划不包含任何此类实现 |

**2. Placeholder scan**：所有任务的测试与实现代码均已给出具体内容，无 TBD/TODO/「类似 Task N」占位。prompt 中的 `<列名>` 等尖括号是输出 schema 的占位说明（属于 prompt 文案本身，非计划占位）。

**3. Type consistency**：
- `ROW_EVALUATED_COLUMNS`（22 列）在 Task 1 定义，Task 2/3/5/7/8/9 全部引用同一常量；`evidence_source` 三种取值 `gsm_facts`/`design_relationship`/`design_level` 在 schema、`_evidence_source`、prompt、report 中一致。
- `deterministic_cell_verdict(column, value) -> AuditedCell | None` 在 Task 2 定义，Task 5/6 调用，签名一致。
- `row_audit_context` / `design_audit_context` 返回结构在 Task 3 定义，Task 4 prompt 与 Task 5/6 调用一致（`cells_to_judge` 由 run 函数注入）。
- `FakeAuditLLM` 队列顺序依赖「先设计级后行级」——Task 8 测试注释已明确，实现固定该顺序。
- `OpenAICompatibleDeepEvalLLM` 满足 `CellAuditLLM` Protocol（`model_name` + `generate(prompt, schema)`）；Task 9 的 monkeypatch 以 `SimpleNamespace(model_name=...)` 替换。

**4. 已就地修复的两处 spec 偏差**：逐格数量 23→22（Global Constraints 修订 1）、设计上下文还原方式（修订 2）。二者都已显式写进计划头部，供用户复核。

---

## 实现修订附录（2026-08-05，SDD 执行期间）

实现过程中发现并修正的计划缺陷，逐条记录如下（原计划文本保持不动，以本附录为准）：

1. **Task 1 — `ROW_EVALUATED_COLUMNS` 定义**：计划写 `RELATIONSHIP_COLUMNS + FACTS_COLUMNS`，但主表中关系列与 facts 列交错（`Original response status`/`Response group`/`Response group category` 位于 facts 块之后），concat 不满足计划自身的顺序测试 `positions == sorted`。实现改为按 `SAMPLE_INFO_COLUMNS` 过滤得到规范序 22 列（集合不变）。
2. **Task 3 — 测试语法与断言**：`_row(Sample ID=...)` 含空格关键字参数是 Python 语法错误 → `_row(**{...})`；关系卡片用 `DESIGN_FIELDS`（无 `extract_protocol`），断言改为 `extract_protocol not in` + `organism in`。
3. **Task 4 — 测试语法**：`_row(Sampling time=...)` 同上语法错误 → `_row(**{...})`。
4. **Task 5 — 测试死导入与断言**：`from extraction.models import CellVerdict` 是永久 ImportError（models 无此符号）→ 删除；`test_row_audit_deterministic_hit_does_not_reach_llm` 中 `unknown` 被确定性兜底标 flag，状态断言 `pass`→`flag`。
5. **Task 7 — `_safe_component` 消息**：空串/空白分支的 ValueError 消息缺 `"unsafe"`，与计划自身测试 `match="unsafe"` 矛盾 → 消息改为含 `"unsafe"`。
6. **Task 8 — `FakeAuditLLM` 队列顺序**：计划测试代码队列为行级在前，但 `run_cell_audit` 先跑设计级，队列应为 `[design_pass×2, row_pass×22]`（design-first）。
7. **Task 9 — parser 校验块**：`args.language and not args.audit_table` 因 `default="zh"` 恒真、使所有非 audit 调用非法 → 改 `args.language != "zh"`；计划替换块漏掉既有规则 `--e2e` 必须带 `--project` → 恢复。
8. **Final review 修复（commit 27c00c3）**：`run_row_audit`/`run_design_audit` 的上下文构造移入 try/except（cache 缺失 KeyError → 该行/设计 `uncertain`，不再杀死整个 run）；`merged` 过滤到评估列后再算状态（LLM 幻觉额外列不再翻转行状态）；`by_issue`/summary 排序过滤 `None` issue 键（`flag`+`issue=None` 不再崩溃报告写出）。
9. **验收结果**：全量测试 202 passed；真实数据 smoke run（paper_brief_accept，14 行/4 GSE，deepseek-v4-flash）产出 9 行逐格全覆盖 22 格 + 4 设计审计、27 个 flag 格（unsupported 24 / should_be_unknown 2 / should_have_value 1）、5 行因网关连接错误正确降级 `uncertain`；未写正式 CSV、源 CSV 未被修改。
