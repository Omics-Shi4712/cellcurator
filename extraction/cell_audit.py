"""主表逐格人工复核评估：对最终主表的每个可疑单元格做 pass/flag 判定。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel

from extraction.models import SAMPLE_INFO_COLUMNS

from .deepeval_judge import _unknown_without_reason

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
# 顺序必须与 SAMPLE_INFO_COLUMNS 一致：facts 块（Sampling time 等）在规范顺序中位于
# Original response status / Response group 等关系列之前，故不能简单 关系+facts 拼接，
# 而需按 SAMPLE_INFO_COLUMNS 过滤（见 test_row_evaluated_columns_keep_sample_info_order）。
ROW_EVALUATED_COLUMNS = tuple(
    c for c in SAMPLE_INFO_COLUMNS if c in RELATIONSHIP_COLUMNS + FACTS_COLUMNS
)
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
