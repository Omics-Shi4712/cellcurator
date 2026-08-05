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
