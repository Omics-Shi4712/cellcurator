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
