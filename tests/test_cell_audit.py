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
    assert "extract_protocol" not in context["relationship_evidence"]["gsm_card"]
    assert "organism" in context["relationship_evidence"]["gsm_card"]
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
    rows = [_row(**{"Sample ID": "GSM1"}), _row(**{"Sample ID": "GSM2"})]
    context = design_audit_context("GSE1", "GSE1_D1", rows, inputs)
    assert [c["gsm_id"] for c in context["member_gsms"]] == ["GSM1", "GSM2"]
    assert context["design_context"]["experiment_design"] == "Drug A 时序，干预前后配对"
    assert context["design_context"]["status"] == "include"
    assert set(context["candidate_values"]) == set(DESIGN_LEVEL_COLUMNS)


from extraction.cell_audit import design_audit_prompt, row_audit_prompt


def test_row_audit_prompt_labels_evidence_and_cells_to_judge():
    context = row_audit_context(_row(**{"Sampling time": "Day 7"}), _inputs())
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
