from __future__ import annotations

import pytest

import csv

from extraction.cell_audit import (
    DESIGN_LEVEL_COLUMNS,
    FACTS_COLUMNS,
    RELATIONSHIP_COLUMNS,
    ROW_EVALUATED_COLUMNS,
    CellIssue,
    CellVerdict,
)
from extraction.models import SAMPLE_INFO_COLUMNS
from extraction.models import SAMPLE_INFO_NARROW_COLUMNS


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


def test_write_narrow_quality_table_cuts_interleaved_table(tmp_path):
    from extraction.cell_audit import write_narrow_quality_table

    source = tmp_path / "table_with_quality.csv"
    output = tmp_path / "sample_info_narrow.csv"
    data = {column: f"{column}-value" for column in SAMPLE_INFO_COLUMNS}
    data["Sample ID"] = "GSM1"
    quality = {column: "" for column in SAMPLE_INFO_COLUMNS}
    quality["Sample ID"] = "QUALITY"
    quality["Sampling time"] = "❌ [unsupported] 原因含 | 符号（证据来源：gsm_facts）"
    with source.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAMPLE_INFO_COLUMNS)
        writer.writeheader()
        writer.writerow(data)
        writer.writerow(quality)

    write_narrow_quality_table(source, output)

    with output.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == SAMPLE_INFO_NARROW_COLUMNS
    assert len(rows) == 3
    assert rows[1][0] == "GSM1"
    assert rows[2][0] == "QUALITY"
    assert "❌ [unsupported]" in rows[2][9]
    assert "gsm_facts" in rows[2][9]
    assert not list(tmp_path.glob("*.md"))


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
        "evidence_source": "design_relationship", "reason": "r", "corrected_value": None,
        "deterministic": True,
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
    # 候选文本只进 candidate_values，不进设计上下文（避免 judge 循环证据偏向 pass）。
    assert "experiment_design" not in context["design_context"]
    assert "emt_relevance" not in context["design_context"]
    assert "gse_context" in context["design_context"]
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


from extraction.cell_audit import (
    ROW_EVALUATED_COLUMNS,
    RowAudit,
    RowAuditCells,
    run_row_audit,
)
# NOTE: brief 原含 `from extraction.models import CellVerdict as _CellVerdict`（noqa 占位），
# 但 extraction.models 未定义 CellVerdict，会永久 ImportError 拖垮整个模块；
# 实际使用 cell_audit.CellVerdict（见 _pass_verdict/_flag_verdict 内 import）。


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


class FakeFallbackLLM:
    """结构化调用（schema 非空）抛错、纯文本调用（schema=None）返回 JSON 文本的替身。"""

    model_name = "fake-model"

    def __init__(self, json_text, structured_error=None):
        self.json_text = json_text
        self.structured_error = structured_error or RuntimeError("json_schema unavailable")
        self.calls = []

    def generate(self, prompt, schema=None):
        self.calls.append((prompt, schema))
        if schema is not None:
            raise self.structured_error
        return self.json_text


def test_row_audit_falls_back_to_text_json_when_schema_unavailable():
    # 网关拒绝 json_schema：结构化调用抛错，回退为纯文本调用并解析 JSON。
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]
    text = json.dumps({"cells": [c.model_dump(mode="json") for c in cells]}, ensure_ascii=False)
    llm = FakeFallbackLLM(text)
    audit = run_row_audit(_row(), _inputs(), llm)
    assert audit.status == "pass"
    assert audit.missing_cells == []
    assert len(audit.cells) == 22
    assert len(llm.calls) == 2  # 结构化一次 + 文本回退一次
    assert llm.calls[0][1] is RowAuditCells
    assert llm.calls[1][1] is None


def test_row_audit_fallback_parses_fenced_json():
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]
    raw = json.dumps({"cells": [c.model_dump(mode="json") for c in cells]}, ensure_ascii=False)
    llm = FakeFallbackLLM(f"```json\n{raw}\n```")
    audit = run_row_audit(_row(), _inputs(), llm)
    assert audit.status == "pass"
    assert len(audit.cells) == 22


def test_row_audit_fallback_non_json_is_uncertain():
    llm = FakeFallbackLLM("抱歉，我无法返回 JSON")
    audit = run_row_audit(_row(), _inputs(), llm)
    assert audit.status == "uncertain"
    assert audit.error is not None


def test_extract_json_strips_fence_and_finds_object():
    from extraction.cell_audit import _extract_json
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('前缀 {"cells": []} 后缀') == {"cells": []}
    with pytest.raises(ValueError, match="JSON"):
        _extract_json("没有 JSON")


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


def test_row_audit_cache_miss_degrades_to_uncertain():
    # GSM99 不在 _inputs() 的 gsm_cache 里；证据切片构造失败应降级为 uncertain 而非抛异常。
    audit = run_row_audit(_row(**{"Sample ID": "GSM99"}), _inputs(), FakeAuditLLM())
    assert audit.status == "uncertain"
    assert audit.error is not None
    assert audit.cells == []
    assert audit.missing_cells == []


def test_row_audit_ignores_extra_llm_cells():
    extra = _pass_verdict("Not a real column")
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS] + [extra]
    audit = run_row_audit(_row(), _inputs(), FakeAuditLLM(cells=[cells]))
    assert audit.status == "pass"
    assert "Not a real column" not in [c.verdict.cell for c in audit.cells]


def test_row_audit_extra_flagged_column_does_not_flip_status():
    # LLM 返回幻觉列名且 verdict=flag：该格被丢弃，不应把整行状态翻成 flag。
    cells = [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]
    cells.append(CellVerdict(cell="Not a real column", verdict="flag", issue=CellIssue.UNSUPPORTED,
                             evidence_source="design_relationship", reason="x"))
    audit = run_row_audit(_row(), _inputs(), FakeAuditLLM(cells=[cells]))
    assert audit.status == "pass"
    assert audit.missing_cells == []
    assert "Not a real column" not in [c.verdict.cell for c in audit.cells]


def test_row_audit_deterministic_hit_does_not_reach_llm():
    row = _row()
    row["Sampling time"] = "unknown"  # 确定性命中
    expected_llm = [c for c in ROW_EVALUATED_COLUMNS if c != "Sampling time"]
    llm = FakeAuditLLM(cells=[[_pass_verdict(c) for c in expected_llm]])
    audit = run_row_audit(row, _inputs(), llm)
    # brief 原文为 status=="pass"，但裸 unknown 被确定性规则 flag（SHOULD_BE_UNKNOWN），
    # 本行含 flag 格 → 状态应为 flag；确定性命中不进 LLM 才是本测试要验证的核心。
    assert audit.status == "flag"
    assert llm.calls[0][0].count('"Sampling time"') == 0  # 待判定列不含 Sampling time
    sampling = next(c for c in audit.cells if c.verdict.cell == "Sampling time")
    assert sampling.deterministic is True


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
    # 两列都是裸 unknown → 全部确定性 flag，不调用 LLM。
    rows = [_row(**{"Experiment design": "unknown", "EMT relevance": "unknown"})]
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


def test_design_audit_cache_miss_degrades_to_uncertain():
    # 成员 GSM99 不在 gsm_cache 里：设计证据切片构造失败应降级为 uncertain 而非抛异常。
    rows = [_row(**{"Sample ID": "GSM99"})]
    audit = run_design_audit("GSE1", "GSE1_D1", rows, _inputs(), FakeAuditLLM())
    assert audit.status == "uncertain"
    assert audit.error is not None
    assert audit.cells == []
    assert audit.missing_cells == []


import json

from extraction.cell_audit import (
    CELL_AUDIT_SUBDIR,
    CellVerdict as CAV,
    CellIssue,
    AuditedCell,
    RowAudit,
    DesignAudit,
    write_cell_audit_outputs,
    write_quality_table,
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

    assert not (base / "summary.md").exists()


def test_write_outputs_reports_design_flags_in_report(tmp_path):
    """设计级 flag 格写入 report.json。"""
    design_audits = [
        DesignAudit("GSE1", "GSE1_D1", "flag", [
            _pass_cell("Experiment design", "design_level"),
            _flag_cell("EMT relevance", "design_level"),
        ]),
    ]
    write_cell_audit_outputs([], design_audits, tmp_path, model_name="fake-model")

    base = tmp_path / CELL_AUDIT_SUBDIR
    payload = json.loads((base / "report.json").read_text(encoding="utf-8"))
    assert payload["summary"]["design_flag_cells"] == 1
    assert payload["summary"]["design_by_issue"] == {"should_be_unknown": 1}
    design_flag = payload["flagged_design_cells"][0]
    assert design_flag["cell"] == "EMT relevance"
    assert design_flag["issue"] == "should_be_unknown"
    assert design_flag["evidence_path"] == f"{CELL_AUDIT_SUBDIR}/designs/GSE1/GSE1_D1.json"
    assert "sample_id" not in design_flag
    # 设计级 flag 不进行级 flagged_cells / by_issue。
    assert payload["flagged_cells"] == []
    assert payload["summary"]["by_issue"] == {}
    assert payload["summary"]["flag_cells"] == 0

    assert not (base / "summary.md").exists()


def test_write_quality_table_interleaves_data_and_quality_rows(tmp_path):
    """每个数据行正下方紧跟质量行，并带有问题解释且不使用 emoji。"""
    rows = [_row(**{"Sample ID": "GSM1"}), _row(**{"Sample ID": "GSM2"})]
    row_audits = [
        RowAudit("GSE1", "GSE1_D1", "GSM1", "flag", [
            _pass_cell("Patient ID", "design_relationship"),
            _flag_cell("Sampling time", "gsm_facts"),
        ]),
        RowAudit("GSE1", "GSE1_D1", "GSM2", "uncertain", [], error="连接失败"),
    ]
    design_audits = [
        DesignAudit("GSE1", "GSE1_D1", "pass", [
            _pass_cell("Experiment design", "design_level"),
            _pass_cell("EMT relevance", "design_level"),
        ]),
    ]
    csv_path = write_quality_table(rows, row_audits, design_audits, tmp_path)
    assert csv_path == tmp_path / CELL_AUDIT_SUBDIR / "table_with_quality.csv"
    assert csv_path.is_file()
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        output_rows = list(csv.DictReader(handle))
    # 表头 + 2 数据行 + 2 质量行，交错排列；Sample ID 是第 3 列。
    assert len(output_rows) == 2 * len(rows)
    assert output_rows[0]["Sample ID"] == "GSM1"
    assert output_rows[1]["Sample ID"] == "QUALITY"
    assert output_rows[2]["Sample ID"] == "GSM2"
    assert "❌ [should_be_unknown] 未记录分选却写 No sorting（证据来源：gsm_facts）" == output_rows[1]["Sampling time"]
    assert output_rows[1]["Patient ID"] == "✅"
    assert output_rows[3]["Sampling time"] == "⚠️ 连接失败"
    assert not (tmp_path / CELL_AUDIT_SUBDIR / "table_with_quality.md").exists()


def test_write_quality_table_keeps_cell_verdict_when_audit_has_error(tmp_path):
    rows = [_row(**{"Sample ID": "GSM1"})]
    audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "uncertain", [
        _flag_cell("Sampling time", "gsm_facts"),
    ], error="整体请求失败")]
    csv_path = write_quality_table(rows, audits, [], tmp_path)
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        quality = list(csv.DictReader(handle))[1]
    assert quality["Sampling time"] == "❌ [should_be_unknown] 未记录分选却写 No sorting（证据来源：gsm_facts）"
    assert quality["Patient ID"] == "⚠️ 整体请求失败"


def test_write_outputs_marks_deterministic_flag_cells(tmp_path):
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "flag",
                           [_flag_cell("Sampling time", "gsm_facts")])]
    row_audits[0].cells[0] = AuditedCell(CellVerdict(
        cell="Sampling time", verdict="flag", issue=CellIssue.SHOULD_BE_UNKNOWN,
        evidence_source="gsm_facts", reason="unknown 缺少非空原因"), deterministic=True)
    write_cell_audit_outputs(row_audits, [], tmp_path, model_name="fake-model")
    payload = json.loads((tmp_path / CELL_AUDIT_SUBDIR / "report.json").read_text(encoding="utf-8"))
    assert payload["flagged_cells"][0]["deterministic"] is True
    assert not (tmp_path / CELL_AUDIT_SUBDIR / "summary.md").exists()


def test_write_outputs_handles_flag_with_null_issue(tmp_path):
    # verdict=flag 且 issue=None 是 schema 合法响应；by_issue 中归为 flag_unclassified。
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "flag", [
        AuditedCell(CellVerdict(cell="Sampling time", verdict="flag", issue=None,
                                evidence_source="gsm_facts", reason="r")),
        _flag_cell("Cell sorting", "gsm_facts"),
    ])]
    report = write_cell_audit_outputs(row_audits, [], tmp_path, model_name="fake-model")
    base = tmp_path / CELL_AUDIT_SUBDIR
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert not (base / "summary.md").exists()
    assert payload["summary"]["by_issue"] == {"flag_unclassified": 1, "should_be_unknown": 1}
    assert any(item["issue"] is None for item in payload["flagged_cells"])


@pytest.mark.parametrize("bad", ["", " ", ".", "..", "a/b", "a\\b", "a\x00b"])
def test_safe_component_rejects_unsafe_names(bad):
    with pytest.raises(ValueError, match="unsafe"):
        _safe_component(bad)


def test_safe_component_accepts_normal_ids():
    assert _safe_component("GSE1") == "GSE1"
    assert _safe_component("GSE1_D_abcd1234") == "GSE1_D_abcd1234"
    assert _safe_component("GSM123") == "GSM123"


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
    path = _csv_path(tmp_path, [_row(**{"Sample ID": "GSM1"})])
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
    cells = [[_design_pass(c) for c in DESIGN_LEVEL_COLUMNS],
             [_flag_verdict("Sampling time")] + [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS if c != "Sampling time"]]
    llm = FakeAuditLLM(cells=cells)
    report = run_cell_audit(rows, inputs, llm, output_dir=tmp_path, model_name="fake-model",
                            max_concurrency=1)
    assert report.is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "report.json").is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "designs" / "GSE1" / "GSE1_D1.json").is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json").is_file()
    assert not (tmp_path / "sample_info.csv").exists()  # audit 不写正式 CSV
    narrow = tmp_path / "sample_info_narrow_with_quality.csv"
    assert narrow.is_file()
    with narrow.open(newline="", encoding="utf-8-sig") as handle:
        narrowed = list(csv.reader(handle))
    assert narrowed[0] == SAMPLE_INFO_NARROW_COLUMNS
    assert len(narrowed) == 3
    quality = narrowed[2]
    assert quality[0] == "QUALITY"
    sampling_time_index = SAMPLE_INFO_NARROW_COLUMNS.index("Sampling time")
    assert "❌ [should_be_unknown]" in quality[sampling_time_index]
    assert "gsm_facts" in quality[sampling_time_index]
    assert not (tmp_path / "sample_info_narrow_with_quality.md").exists()
    assert not (tmp_path / CELL_AUDIT_SUBDIR / "table_with_quality.md").exists()
    assert not (tmp_path / CELL_AUDIT_SUBDIR / "summary.md").exists()
    assert len(llm.calls) == 2  # 1 行 + 1 设计


def test_run_cell_audit_requires_positive_concurrency(tmp_path):
    with pytest.raises(ValueError, match="max_concurrency"):
        run_cell_audit([], _inputs(), FakeAuditLLM(), output_dir=tmp_path, max_concurrency=0)


def test_deterministic_nontimecourse_marker_is_pass():
    from extraction.models import NONTIMECOURSE_MARKER
    hit = deterministic_cell_verdict("Sampling time", NONTIMECOURSE_MARKER)
    assert hit is not None
    assert hit.verdict.verdict == "pass"
    assert hit.deterministic


@pytest.mark.parametrize("value", [
    "unknown: relationship task request failed",
    "unknown: GSM fact extraction failed",
    "unknown: 关系字段任务请求失败",
    "unknown: GSM事实抽取失败",
])
def test_deterministic_extraction_failure_placeholder_is_flag(value):
    hit = deterministic_cell_verdict("Cancer subtype recorded in the data source", value)
    assert hit is not None
    assert hit.verdict.verdict == "flag"
    assert hit.verdict.issue == CellIssue.SHOULD_HAVE_VALUE
    assert hit.verdict.evidence_source == "design_relationship"
    assert hit.deterministic


def test_deterministic_extraction_failure_placeholder_on_facts_column():
    hit = deterministic_cell_verdict("Number of cells in the sample", "unknown: GSM fact extraction failed")
    assert hit is not None
    assert hit.verdict.verdict == "flag"
    assert hit.verdict.issue == CellIssue.SHOULD_HAVE_VALUE
    assert hit.verdict.evidence_source == "gsm_facts"
    assert hit.deterministic


def test_deterministic_legit_unknown_with_reason_still_goes_to_llm():
    # 合法的 unknown: <具体原因>（来源确实无值）不属于任务失败占位，仍交给 LLM。
    hit = deterministic_cell_verdict("Sampling time", "unknown: 来源未报告采样时间")
    assert hit is None


def test_row_audit_context_reflects_nontimecourse_status():
    context = row_audit_context(_row(**{"Experiment design type": "非时序"}), _inputs())
    assert context["design_context"]["status"] == "exclude"
    assert context["relationship_evidence"]["design_context"]["status"] == "exclude"


def test_row_audit_nontimecourse_marker_cells_pass_without_llm():
    from extraction.models import NONTIMECOURSE_MARKER
    row = _row(**{"Experiment design type": "非时序"})
    marker = NONTIMECOURSE_MARKER
    row["Sampling time"] = marker
    row["Original response status"] = marker
    row["Response group"] = marker
    row["Response group category"] = marker
    expected_llm = [c for c in ROW_EVALUATED_COLUMNS
                    if c not in ("Sampling time", "Original response status",
                                 "Response group", "Response group category")]
    llm = FakeAuditLLM(cells=[[_pass_verdict(c) for c in expected_llm]])
    audit = run_row_audit(row, _inputs(), llm)
    assert audit.status == "pass"
    assert audit.missing_cells == []
    marker_cells = [c for c in audit.cells if c.verdict.cell in (
        "Sampling time", "Original response status", "Response group",
        "Response group category")]
    assert marker_cells
    assert all(c.deterministic and c.verdict.verdict == "pass" for c in marker_cells)


def test_design_audit_nontimecourse_emt_marker_is_pass():
    from extraction.models import NONTIMECOURSE_MARKER
    rows = [_row(**{"Experiment design type": "非时序",
                    "EMT relevance": NONTIMECOURSE_MARKER})]
    llm = FakeAuditLLM(cells=[[_pass_verdict("Experiment design")]])
    audit = run_design_audit("GSE1", "GSE1_D1", rows, _inputs(), llm)
    assert audit.status == "pass"
    emt = next(c for c in audit.cells if c.verdict.cell == "EMT relevance")
    assert emt.deterministic and emt.verdict.verdict == "pass"


# ---- corrected_value：schema 向后兼容与确定性分支 -------------------------


def test_cell_verdict_defaults_corrected_value_none():
    # 旧 rows/*.json 无 corrected_value 字段 → 解析为 None（向后兼容）。
    verdict = CellVerdict.model_validate({
        "cell": "Sampling time", "verdict": "flag", "issue": "unsupported",
        "evidence_source": "gsm_facts", "reason": "r",
    })
    assert verdict.corrected_value is None


def test_cell_verdict_parses_corrected_value():
    verdict = CellVerdict.model_validate({
        "cell": "Technology", "verdict": "flag", "issue": "unsupported",
        "evidence_source": "gsm_facts", "reason": "r", "corrected_value": "10x Genomics Chromium",
    })
    assert verdict.corrected_value == "10x Genomics Chromium"


def test_deterministic_empty_value_carries_corrected_value():
    hit = deterministic_cell_verdict("Sampling time", "  ")
    assert hit.verdict.corrected_value == "unknown: 该字段证据不足/未记录"


def test_deterministic_bare_unknown_carries_corrected_value():
    hit = deterministic_cell_verdict("Cell sorting", "unknown")
    assert hit.verdict.corrected_value == "unknown: 该字段证据不足/未记录"


def test_deterministic_extraction_failure_placeholder_has_no_corrected_value():
    hit = deterministic_cell_verdict("Drug type", "unknown: relationship task request failed")
    assert hit.verdict.corrected_value is None


def test_row_audit_prompt_mentions_corrected_value_rule():
    context = row_audit_context(_row(), _inputs())
    prompt = row_audit_prompt({**context, "cells_to_judge": ["Sampling time"]}, language="zh")
    assert "corrected_value" in prompt
    prompt_en = row_audit_prompt({**context, "cells_to_judge": ["Sampling time"]}, language="en")
    assert "corrected_value" in prompt_en


def test_design_audit_prompt_mentions_corrected_value_rule():
    context = design_audit_context("GSE1", "GSE1_D1", [_row()], _inputs())
    prompt = design_audit_prompt({**context, "cells_to_judge": ["Experiment design"]}, language="zh")
    assert "corrected_value" in prompt


# ---- write_merged_table：融合规则与 Action summary ------------------------


def _corrected_cell(cell: str, source: str, *, issue=CellIssue.UNSUPPORTED,
                    corrected: str | None = "修正值") -> AuditedCell:
    return AuditedCell(CellVerdict(cell=cell, verdict="flag", issue=issue,
                                   evidence_source=source, reason="测试修正", corrected_value=corrected))


def _read_merged(wide: Path) -> list[dict[str, str]]:
    with wide.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def test_write_merged_table_fusion_rules_and_action_summary(tmp_path):
    from extraction.cell_audit import write_merged_table
    rows = [_row(**{"Sample ID": "GSM1"})]
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "flag", [
        _pass_cell("Patient ID", "design_relationship"),  # pass → 融合显示 => ✅
        _corrected_cell("Technology", "gsm_facts", corrected="10x Genomics Chromium"),  # unsupported → 显示评审信息
        _corrected_cell("Age", "gsm_facts", issue=CellIssue.SHOULD_BE_UNKNOWN,
                        corrected="unknown: 来源未报告年龄"),  # should_be_unknown → 显示评审信息
        _corrected_cell("Drug type", "design_relationship", issue=CellIssue.SHOULD_HAVE_VALUE,
                        corrected="Nivolumab"),  # should_have_value → 显示评审信息
        AuditedCell(CellVerdict(cell="Cell sorting", verdict="flag", issue=None,
                                evidence_source="gsm_facts", reason="无法归类")),  # issue=None → 显示 flag + reason
    ])]
    wide, narrow, changes = write_merged_table(rows, row_audits, [], tmp_path)
    merged = _read_merged(wide)
    assert len(merged) == 1
    row = merged[0]
    assert row["Patient ID"] == "Patient ID-value => ✅"  # pass 也融合显示
    assert row["Technology"].startswith("Technology-value => ❌ [unsupported]")
    assert "证据来源：gsm_facts" in row["Technology"]
    assert row["Age"].startswith("Age-value => ❌ [should_be_unknown]")
    assert "证据来源：gsm_facts" in row["Age"]
    assert row["Drug type"].startswith("Drug type-value => ❌ [should_have_value]")
    assert "证据来源：design_relationship" in row["Drug type"]
    assert row["Cell sorting"] == "Cell sorting-value => ❌ [flag] 无法归类（证据来源：gsm_facts）"
    assert row["Action summary"] == "已修正 3 / 需复核 1"
    with changes.open(newline="", encoding="utf-8-sig") as handle:
        detail = list(csv.DictReader(handle))
    assert len(detail) == 4  # pass 不进明细；3 corrected + 1 needs_review
    assert {item["cell"] for item in detail} == {"Technology", "Age", "Drug type", "Cell sorting"}
    assert all(item["action"] == "corrected" for item in detail if item["cell"] != "Cell sorting")
    needs = next(item for item in detail if item["cell"] == "Cell sorting")
    assert needs["action"] == "needs_review"
    assert needs["corrected_value"] == ""
    assert needs["original_value"] == "Cell sorting-value"


def test_write_merged_table_extraction_failure_placeholder_kept(tmp_path):
    from extraction.cell_audit import write_merged_table
    placeholder = "unknown: relationship task request failed"
    rows = [_row(**{"Sample ID": "GSM1", "Drug type": placeholder})]
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "flag", [
        AuditedCell(CellVerdict(cell="Drug type", verdict="flag",
                                issue=CellIssue.SHOULD_HAVE_VALUE,
                                evidence_source="design_relationship",
                                reason="该GSM抽取任务失败", corrected_value=None)),
    ])]
    wide, narrow, changes = write_merged_table(rows, row_audits, [], tmp_path)
    row = _read_merged(wide)[0]
    # 现在显示完整评审信息而非简化标签
    assert row["Drug type"].startswith(f"{placeholder} => ❌ [should_have_value]")
    assert "该GSM抽取任务失败" in row["Drug type"]
    assert "证据来源：design_relationship" in row["Drug type"]
    assert row["Action summary"] == "抽取失败 1"
    with changes.open(newline="", encoding="utf-8-sig") as handle:
        detail = list(csv.DictReader(handle))
    assert len(detail) == 1
    assert detail[0]["action"] == "extraction_failed"
    assert detail[0]["original_value"] == placeholder
    assert detail[0]["corrected_value"] == ""


def test_write_merged_table_flag_without_corrected_value_is_needs_review(tmp_path):
    # 旧 JSON 解析出的 flag 无 corrected_value → 不自动改，标 needs_review。
    from extraction.cell_audit import write_merged_table
    rows = [_row(**{"Sample ID": "GSM1", "Technology": "10x"})]
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "flag", [
        _corrected_cell("Technology", "gsm_facts", corrected=None),
    ])]
    wide, narrow, changes = write_merged_table(rows, row_audits, [], tmp_path)
    row = _read_merged(wide)[0]
    # 现在显示完整评审信息而非简化标签
    assert row["Technology"].startswith("10x => ❌ [unsupported]")
    assert "测试修正" in row["Technology"]
    assert "证据来源：gsm_facts" in row["Technology"]
    assert row["Action summary"] == "需复核 1"
    with changes.open(newline="", encoding="utf-8-sig") as handle:
        detail = list(csv.DictReader(handle))
    assert detail[0]["action"] == "needs_review"
    assert detail[0]["corrected_value"] == ""


def test_write_merged_table_keeps_nontimecourse_marker(tmp_path):
    from extraction.cell_audit import write_merged_table
    from extraction.models import NONTIMECOURSE_MARKER
    rows = [_row(**{"Sample ID": "GSM1", "Sampling time": NONTIMECOURSE_MARKER})]
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "pass", [
        AuditedCell(CellVerdict(cell="Sampling time", verdict="pass", issue=None,
                                evidence_source="gsm_facts", reason="非时序设计下标记为不适用"),
                    deterministic=True),
    ])]
    wide, narrow, changes = write_merged_table(rows, row_audits, [], tmp_path)
    row = _read_merged(wide)[0]
    assert row["Sampling time"] == f"{NONTIMECOURSE_MARKER} => ✅"  # pass 也融合显示
    assert row["Action summary"] == ""
    with changes.open(newline="", encoding="utf-8-sig") as handle:
        assert list(csv.DictReader(handle)) == []


def test_write_merged_table_design_flags_per_gsm_once_in_detail(tmp_path):
    from extraction.cell_audit import write_merged_table
    rows = [_row(**{"Sample ID": "GSM1"}), _row(**{"Sample ID": "GSM2"})]
    design_audits = [DesignAudit("GSE1", "GSE1_D1", "flag", [
        _corrected_cell("EMT relevance", "design_level",
                        corrected="unknown: 无EMT证据"),
    ])]
    wide, narrow, changes = write_merged_table(rows, [], design_audits, tmp_path)
    merged = _read_merged(wide)
    assert len(merged) == 2  # 每 GSM 一行，不翻倍
    for row in merged:
        # 现在显示完整评审信息而非修正值
        assert row["EMT relevance"].startswith("No => ❌ [unsupported]")
        assert "证据来源：design_level" in row["EMT relevance"]
        assert row["Action summary"] == "已修正 1"
    with changes.open(newline="", encoding="utf-8-sig") as handle:
        detail = list(csv.DictReader(handle))
    assert len(detail) == 1  # 设计级 flag 每设计一行，不按 GSM 重复
    assert detail[0]["sample_id"] == ""
    assert detail[0]["cell"] == "EMT relevance"
    assert detail[0]["action"] == "corrected"


def test_write_merged_table_narrow_cut(tmp_path):
    from extraction.cell_audit import write_merged_table
    rows = [_row(**{"Sample ID": "GSM1"}), _row(**{"Sample ID": "GSM2"})]
    row_audits = [
        RowAudit("GSE1", "GSE1_D1", "GSM1", "pass", [
            _pass_cell("Patient ID", "design_relationship"),
            _pass_cell("Technology", "gsm_facts"),  # 补充 Technology 的审计
        ]),
        RowAudit("GSE1", "GSE1_D1", "GSM2", "flag", [
            _corrected_cell("Technology", "gsm_facts", corrected="10x"),
        ]),
    ]
    wide, narrow, changes = write_merged_table(rows, row_audits, [], tmp_path)
    assert narrow == tmp_path / "sample_info_narrow_merged.csv"
    assert narrow.is_file()
    with narrow.open(newline="", encoding="utf-8-sig") as handle:
        narrowed = list(csv.reader(handle))
    assert narrowed[0] == SAMPLE_INFO_NARROW_COLUMNS
    assert len(narrowed) == 3  # 表头 + 2 GSM，无 QUALITY 行
    tech_idx = SAMPLE_INFO_NARROW_COLUMNS.index("Technology")
    # GSM1 的 Technology 列是 pass，显示 => ✅
    assert narrowed[1][tech_idx] == "Technology-value => ✅"
    # GSM2 的 Technology 列是 flag，显示完整评审信息
    assert narrowed[2][tech_idx].startswith("Technology-value => ❌ [unsupported]")


def test_run_cell_audit_produces_merged_outputs(tmp_path):
    from extraction.cell_audit import CELL_AUDIT_SUBDIR
    inputs = _inputs(gsm_ids=("GSM1",))
    rows = [_row()]
    sampling_cell = CellVerdict(
        cell="Sampling time", verdict="flag", issue=CellIssue.SHOULD_BE_UNKNOWN,
        evidence_source="gsm_facts", reason="证据不足却写具体值",
        corrected_value="unknown: 来源未报告采样时间")
    cells = [[_design_pass(c) for c in DESIGN_LEVEL_COLUMNS],
             [sampling_cell] + [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS if c != "Sampling time"]]
    run_cell_audit(rows, inputs, FakeAuditLLM(cells=cells), output_dir=tmp_path,
                   model_name="fake-model", max_concurrency=1)
    wide = tmp_path / CELL_AUDIT_SUBDIR / "table_with_quality_merged.csv"
    assert wide.is_file()
    assert (tmp_path / CELL_AUDIT_SUBDIR / "merged_changes.csv").is_file()
    assert (tmp_path / "sample_info_narrow_merged.csv").is_file()
    with wide.open(newline="", encoding="utf-8-sig") as handle:
        merged = list(csv.DictReader(handle))
    assert len(merged) == 1  # 融合宽表每 GSM 一行，无 QUALITY 行
    assert merged[0]["Sample ID"] == "GSM1"
    # 现在显示完整评审信息而非修正值
    assert merged[0]["Sampling time"].startswith("Sampling time-value => ❌ [should_be_unknown]")
    assert "证据不足却写具体值" in merged[0]["Sampling time"]
    assert merged[0]["Action summary"] == "已修正 1"


# ---- 断点续跑（resume）------------------------------------------------------


from extraction.cell_audit import (
    CELL_AUDIT_SUBDIR,
    run_design_audit_resumable,
    run_row_audit_resumable,
)


def _full_pass_cells():
    return [_pass_verdict(c) for c in ROW_EVALUATED_COLUMNS]


def _full_design_pass_cells():
    return [_design_pass(c) for c in DESIGN_LEVEL_COLUMNS]


def test_write_outputs_includes_cache_key_field(tmp_path):
    row_audits = [RowAudit("GSE1", "GSE1_D1", "GSM1", "pass",
                           [_pass_cell("Patient ID", "design_relationship")], cache_key="abc123")]
    design_audits = [DesignAudit("GSE1", "GSE1_D1", "pass",
                                 [_pass_cell("Experiment design", "design_level")], cache_key="def456")]
    write_cell_audit_outputs(row_audits, design_audits, tmp_path, model_name="fake-model")
    base = tmp_path / CELL_AUDIT_SUBDIR
    row_payload = json.loads((base / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json").read_text(encoding="utf-8"))
    design_payload = json.loads((base / "designs" / "GSE1" / "GSE1_D1.json").read_text(encoding="utf-8"))
    assert row_payload["cache_key"] == "abc123"
    assert design_payload["cache_key"] == "def456"

    row_audits_unset = [RowAudit("GSE1", "GSE1_D2", "GSM2", "pass",
                                 [_pass_cell("Patient ID", "design_relationship")])]
    write_cell_audit_outputs(row_audits_unset, [], tmp_path, model_name="fake-model")
    row_payload2 = json.loads((base / "rows" / "GSE1" / "GSE1_D2" / "GSM2.json").read_text(encoding="utf-8"))
    assert row_payload2["cache_key"] is None


def test_resumable_row_audit_hits_cache_without_calling_llm(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    row = _row()
    llm1 = FakeAuditLLM(cells=[_full_pass_cells()])
    first = run_row_audit_resumable(row, inputs, llm1, base, model_name="fake-model")
    assert first.status == "pass"
    assert len(llm1.calls) == 1

    llm2 = FakeAuditLLM(raise_error=AssertionError("LLM should not be called on cache hit"))
    second = run_row_audit_resumable(row, inputs, llm2, base, model_name="fake-model")
    assert second.status == "pass"
    assert llm2.calls == []


def test_resumable_row_audit_retries_when_previous_status_uncertain(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    row = _row()
    llm1 = FakeAuditLLM(raise_error=RuntimeError("offline"))
    first = run_row_audit_resumable(row, inputs, llm1, base, model_name="fake-model")
    assert first.status == "uncertain"

    llm2 = FakeAuditLLM(cells=[_full_pass_cells()])
    second = run_row_audit_resumable(row, inputs, llm2, base, model_name="fake-model")
    assert len(llm2.calls) == 1
    assert second.status == "pass"


def test_resumable_row_audit_invalidated_by_candidate_value_change(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    row = _row()
    llm1 = FakeAuditLLM(cells=[_full_pass_cells()])
    run_row_audit_resumable(row, inputs, llm1, base, model_name="fake-model")

    changed_row = _row(**{"Technology": "changed-value"})
    llm2 = FakeAuditLLM(cells=[_full_pass_cells()])
    run_row_audit_resumable(changed_row, inputs, llm2, base, model_name="fake-model")
    assert len(llm2.calls) == 1


def test_resumable_row_audit_invalidated_by_gsm_cache_change(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    row = _row()
    llm1 = FakeAuditLLM(cells=[_full_pass_cells()])
    run_row_audit_resumable(row, inputs, llm1, base, model_name="fake-model")

    mutated_inputs = _inputs()
    mutated_inputs.gsm_cache["GSM1"]["title"] = "changed title"
    llm2 = FakeAuditLLM(cells=[_full_pass_cells()])
    run_row_audit_resumable(row, mutated_inputs, llm2, base, model_name="fake-model")
    assert len(llm2.calls) == 1


def test_resumable_row_audit_design_id_change_forces_fresh_path(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    row = _row()
    llm1 = FakeAuditLLM(cells=[_full_pass_cells()])
    run_row_audit_resumable(row, inputs, llm1, base, model_name="fake-model")
    old_path = base / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json"
    assert old_path.is_file()
    old_mtime = old_path.stat().st_mtime_ns

    new_row = _row(**{"Experiment design ID": "GSE1_D2"})
    llm2 = FakeAuditLLM(cells=[_full_pass_cells()])
    run_row_audit_resumable(new_row, inputs, llm2, base, model_name="fake-model")
    assert len(llm2.calls) == 1
    new_path = base / "rows" / "GSE1" / "GSE1_D2" / "GSM1.json"
    assert new_path.is_file()
    assert old_path.stat().st_mtime_ns == old_mtime  # 旧文件未被触碰


def test_resumable_design_audit_hits_cache_without_calling_llm(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    rows = [_row()]
    llm1 = FakeAuditLLM(cells=[_full_design_pass_cells()])
    first = run_design_audit_resumable("GSE1", "GSE1_D1", rows, inputs, llm1, base, model_name="fake-model")
    assert first.status == "pass"
    assert len(llm1.calls) == 1

    llm2 = FakeAuditLLM(raise_error=AssertionError("LLM should not be called on cache hit"))
    second = run_design_audit_resumable("GSE1", "GSE1_D1", rows, inputs, llm2, base, model_name="fake-model")
    assert second.status == "pass"
    assert llm2.calls == []


def test_run_cell_audit_resumes_across_two_calls_end_to_end(tmp_path):
    inputs = _inputs(gsm_ids=("GSM1",))
    rows = [_row()]
    cells = [_full_design_pass_cells(), _full_pass_cells()]
    llm1 = FakeAuditLLM(cells=cells)
    report1 = run_cell_audit(rows, inputs, llm1, output_dir=tmp_path,
                             model_name="fake-model", max_concurrency=1)
    assert report1.is_file()
    assert len(llm1.calls) == 2  # 1 行 + 1 设计

    llm2 = FakeAuditLLM(raise_error=AssertionError("LLM should not be called when fully cached"))
    report2 = run_cell_audit(rows, inputs, llm2, output_dir=tmp_path,
                             model_name="fake-model", max_concurrency=1)
    assert report2.is_file()
    assert llm2.calls == []
    payload = json.loads(report2.read_text(encoding="utf-8"))
    assert payload["summary"]["total_rows"] == 1
    assert payload["summary"]["flagged_rows"] == 0


def test_resumable_loader_ignores_legacy_json_without_cache_key(tmp_path):
    base = tmp_path / CELL_AUDIT_SUBDIR
    inputs = _inputs()
    row = _row()
    legacy_path = base / "rows" / "GSE1" / "GSE1_D1" / "GSM1.json"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(json.dumps({
        "source_dataset": "GSE1", "experiment_design_id": "GSE1_D1", "sample_id": "GSM1",
        "status": "pass", "error": None, "missing_cells": [],
        "cells": [cell.to_dict() for cell in
                 [AuditedCell(_pass_verdict(c)) for c in ROW_EVALUATED_COLUMNS]],
        # 无 cache_key 字段，模拟本功能上线前产生的旧文件。
    }), encoding="utf-8")

    llm = FakeAuditLLM(cells=[_full_pass_cells()])
    audit = run_row_audit_resumable(row, inputs, llm, base, model_name="fake-model")
    assert len(llm.calls) == 1
    assert audit.status == "pass"
