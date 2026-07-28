import csv
from threading import Lock

import pytest

from extraction.inputs import ExtractionInputs
from extraction.models import SAMPLE_INFO_COLUMNS
from extraction.pipeline import run_pipeline, write_outputs
from extraction.task_models import GSMFactsInput


def inputs():
    return ExtractionInputs(
        gse_ids=("GSE1",),
        entry_gse_ids=("GSE1",),
        gse_cache={"GSE1": {
            "title": "Drug time course", "summary": "A549 before and after Drug A.",
            "overall_design": "A549 baseline and 24 h.", "sample_ids": ["GSM1", "GSM2"],
            "pubmed_ids": ["123"],
        }},
        gsm_cache={
            "GSM1": {"title": "A549 baseline", "organism": "Homo sapiens", "library_strategy": "RNA-Seq"},
            "GSM2": {"title": "A549 Drug A 24 h", "organism": "Homo sapiens", "library_strategy": "RNA-Seq"},
        },
        official_gsms={"GSE1": ("GSM1", "GSM2")},
        entry_paths={"GSE1": ("GSE1",)},
    )


def design_response():
    return {"gse_summary": "A549 药物时序研究。", "designs": [{
        "subject_model_scope": "A549", "intervention_arm": "Drug A",
        "time_relationship": "Baseline 与 24 h", "pairing_description": "同一模型，严格培养物配对未知",
        "experiment_design": "A549 细胞在 Drug A 处理前及处理后 24 h 采样，模型相同但培养物配对未知。",
        "assignment_criteria": "A549 baseline 或 Drug A 24 h", "shared_baseline_criteria": "A549 baseline",
        "status": "include", "status_reason": None, "emt_relevance": "No",
    }]}


def assignment_response():
    return {"design_assignments": [{"design_key": "D1", "gsm_ids": ["GSM1", "GSM2"]}], "unassigned_gsms": []}


def relation_response():
    return {"records": [
        {"Sample ID": "GSM1", "Subject/Model ID": "A549", "Intervention": "Control",
         "Additional intervention information": "干预前基线样本", "Intervention type": "Control",
         "Administration dosage": "unknown: 采样前未接受当前设计的干预",
         "Cancer subtype recorded in the data source": "unknown: 数据源未提供癌症背景",
         "Primary or Metastatic": "unknown: 数据源未提供原发或转移状态",
         "Additional information about the cancer": "unknown: 数据源未提供癌症补充信息"},
        {"Sample ID": "GSM2", "Subject/Model ID": "A549", "Intervention": "Drug A",
         "Additional intervention information": "处理后24小时", "Intervention type": "Drug",
         "Administration dosage": "unknown: 当前GSM未提供剂量",
         "Cancer subtype recorded in the data source": "unknown: 数据源未提供癌症背景",
         "Primary or Metastatic": "unknown: 数据源未提供原发或转移状态",
         "Additional information about the cancer": "unknown: 数据源未提供癌症补充信息"},
    ]}


def facts(time):
    return {"Sampling time": time, "Sampling location": "Cell culture",
            "Sampling location category": "细胞培养物", "Sampling cell": "A549 cells",
            "Cell sorting": "unknown: GSM元数据未说明是否分选",
            "Number of cells in the sample": "unknown: 当前GSM未提供细胞数",
            "Technology": "10x Genomics Chromium", "Age": "unknown: 细胞系没有供体年龄属性",
            "Sequencing method": "scRNA-seq"}


class RoutingCaller:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.prompts = []
        self.lock = Lock()

    def call(self, prompt):
        with self.lock:
            self.prompts.append(prompt)
        for needle, response in self.overrides.items():
            gsm_override = needle.startswith('"gsm_id"')
            if needle in prompt and (not gsm_override or "仅从当前一个 GSM" in prompt):
                return response() if callable(response) else response
        if "发现 GSE 中所有独立设计" in prompt:
            return design_response()
        if "把当前批次每个 GSM 分配" in prompt:
            return assignment_response()
        if "抽取关系字段" in prompt:
            return relation_response()
        if '"gsm_id": "GSM1"' in prompt:
            return facts("Baseline")
        if '"gsm_id": "GSM2"' in prompt:
            return facts("24 h")
        raise AssertionError(prompt[:120])


def test_pipeline_merges_fixed_25_columns_and_writes_reports(tmp_path):
    result = run_pipeline(inputs(), RoutingCaller(), tmp_path, 1, 1, False, "fake", "fake")
    assert len(result.rows) == 2
    assert all(tuple(row) == SAMPLE_INFO_COLUMNS for row in result.rows)
    assert len({(r["Source dataset"], r["Experiment design ID"], r["Sample ID"]) for r in result.rows}) == 2
    assert len({r["Experiment design ID"] for r in result.rows}) == 1
    csv_path, report_dir = write_outputs(result, tmp_path)
    with csv_path.open(newline="", encoding="utf-8") as handle:
        assert tuple(next(csv.reader(handle))) == SAMPLE_INFO_COLUMNS
    report = (report_dir / "GSE1.md").read_text()
    assert "Stage 1 成员：2" in report and "最终输出行数：2" in report


def test_invalid_structure_repairs_once_then_excludes_failed_gse(tmp_path):
    caller = RoutingCaller({"发现 GSE 中所有独立设计": {}})
    result = run_pipeline(inputs(), caller, tmp_path, 1, 1, False, "fake", "fake")
    assert result.rows == []
    assert result.stage1["GSE1"].fatal
    assert sum("发现 GSE 中所有独立设计" in prompt for prompt in caller.prompts) == 2
    assert "GSE核心任务失败" in result.reports["GSE1"]


def test_gsm_failure_keeps_assigned_candidate_with_unknown_facts_and_design_id(tmp_path):
    caller = RoutingCaller({'"gsm_id": "GSM2"': {}})
    result = run_pipeline(inputs(), caller, tmp_path, 1, 1, False, "fake", "fake")
    assert [row["Sample ID"] for row in result.rows] == ["GSM1", "GSM2"]
    design = result.stage1["GSE1"].designs[0]
    assert design["members"] == ["GSM1", "GSM2"]
    assert result.rows[0]["Experiment design ID"] == design["design_id"]
    failed = next(row for row in result.rows if row["Sample ID"] == "GSM2")
    assert failed["Sampling time"].startswith("unknown: GSM事实抽取失败")
    assert "GSM2：GSM事实抽取失败" in result.reports["GSE1"]


def test_relation_failure_removes_whole_design_not_partial_rows(tmp_path):
    caller = RoutingCaller({"抽取关系字段": {}})
    result = run_pipeline(inputs(), caller, tmp_path, 1, 1, False, "fake", "fake")
    assert result.rows == []
    assert result.stage1["GSE1"].designs[0]["error"].startswith("关系字段提取失败")


def test_gsm_only_input_rejects_gse_or_non_whitelisted_metadata():
    payload = {"gsm_id": "GSM1", **{key: "" for key in (
        "title", "source_name", "characteristics", "description", "treatment_protocol",
        "growth_protocol", "extract_protocol", "data_processing", "molecule", "library_source",
        "library_selection", "library_strategy",
    )}}
    GSMFactsInput.model_validate(payload)
    payload["gse"] = {"title": "must not be visible"}
    with pytest.raises(Exception, match="Extra inputs"):
        GSMFactsInput.model_validate(payload)
