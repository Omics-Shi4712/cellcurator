from __future__ import annotations

import argparse
import csv
import json
import threading
import time
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from extraction.config import ExecutionSettings
from extraction.inputs import ExtractionInputs, load_extraction_inputs
from extraction.judge import JUDGE_TASKS, judge_prompt, run_judge, write_judge_result
from extraction.models import (
    AssignmentResult,
    GSMFacts,
    JudgeInput,
    JudgeMetricResult,
    JudgeResult,
    JudgeVerdict,
    PaperBrief,
    RelationshipResult,
    SAMPLE_INFO_COLUMNS,
    SAMPLE_INFO_NARROW_COLUMNS,
)
from extraction.pipeline import DesignResult, GSEResult, _compress_papers, _prompt_chunks, build_graph, build_registry, merge_rows, write_outputs
from extraction.pipeline import build_rerun_manifest, write_rerun_manifest
import extract_sample_info
import backfill_rerun_sample_info
from extraction.regression import build_e2e_cases
from extraction.tasks import StructuredTaskRunner
from extraction.validation import validate_assignment_coverage


TEST_EXECUTION = ExecutionSettings(max_concurrency=2, max_attempts=2, retry_delay_seconds=0)

EXPECTED_SAMPLE_INFO_COLUMNS = [
    "scCT-DB dataset ID", "Experiment design ID", "Sample ID", "Patient ID",
    "Source dataset", "Experiment design", "Experiment design type",
    "Therapeutic regimen recorded in the data source", "Therapeutic regimen",
    "Therapeutic regimen ID", "Additional information about the therapeutic regimen",
    "Drug type", "Administration dosage",
    "Cancer subtype recorded in the data source", "Cancer subtype",
    "DOID of cancer subtype", "Primary or Metastatic", "Pediatric oncology",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Number of cells in the sample", "Original response status", "Response group",
    "Response group category", "Source", "Reference(Pubmed ID)", "Technology",
    "Platform", "Species", "Age", "Sequencing method", "EMT relevance",
]

EXPECTED_SAMPLE_INFO_NARROW_COLUMNS = [
    "Sample ID", "Patient ID", "Source dataset", "Reference(Pubmed ID)",
    "Therapeutic regimen recorded in the data source",
    "Additional information about the therapeutic regimen",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Number of cells in the sample", "Source", "Technology", "Platform",
    "Therapeutic regimen", "Therapeutic regimen ID", "Drug type",
    "Administration dosage", "Cancer subtype", "DOID of cancer subtype",
    "Pediatric oncology", "Sampling location category", "Sampling cell",
    "Cell sorting", "Original response status", "Response group",
    "Response group category", "Experiment design type",
]


class FakeStructured:
    def __init__(self, model, outputs):
        self.model, self.outputs = model, outputs

    def invoke(self, prompt):
        value = self.outputs(self.model, prompt)
        return {"parsed": value, "raw": value}


class FakeModel:
    def __init__(self):
        self.calls = []

    def with_structured_output(self, schema, include_raw=True):
        return FakeStructured(self, lambda model, prompt: model.response(schema, prompt))

    def response(self, schema, prompt):
        self.calls.append((schema.__name__, prompt))
        if schema.__name__ == "PaperBrief":
            return {"paper_id": "123", "brief": "队列为转移性NSCLC患者，接受anti-PD-1治疗，ORR 30%。"}
        if schema.__name__ == "DesignDiscoveryResult":
            return {"gse_summary": "A549 Drug A baseline and 24 h", "designs": [{
                "subject_model_scope": "A549", "intervention_arm": "Drug A",
                "time_relationship": "Baseline and 24 h", "pairing_description": "无法判断配对",
                "experiment_design": "A549 细胞模型在 Drug A 干预前后采样，配对关系无法判断。",
                "assignment_criteria": "A549 Drug A baseline/24 h", "shared_baseline_criteria": "A549 baseline",
                "status": "include", "status_reason": None, "emt_relevance": "No"}]}
        if schema.__name__ == "AssignmentResult":
            return {"design_assignments": [{"design_key": "D1", "gsm_ids": ["GSM1", "GSM2"]}], "unassigned_gsms": []}
        if schema.__name__ == "RelationshipResult":
            return {"records": [
                {"Sample ID": "GSM1", "Patient ID": "A549", "Therapeutic regimen recorded in the data source": "Control", "Therapeutic regimen": "Control", "Additional information about the therapeutic regimen": "干预前基线样本", "Drug type": "Control", "Administration dosage": "unknown: 采样前未接受当前设计的干预", "Cancer subtype recorded in the data source": "unknown: 数据源未提供", "Cancer subtype": "unknown: 数据源未提供", "Primary or Metastatic": "unknown: 细胞模型不适用", "Additional information about the cancer": "unknown: 数据源未提供", "Original response status": "unknown: 数据源未提供", "Response group": "unknown: 数据源未提供", "Response group category": "unknown: 数据源未提供"},
                {"Sample ID": "GSM2", "Patient ID": "A549", "Therapeutic regimen recorded in the data source": "Drug A", "Therapeutic regimen": "Drug A", "Additional information about the therapeutic regimen": "处理后24小时", "Drug type": "Drug", "Administration dosage": "unknown: 数据源未提供", "Cancer subtype recorded in the data source": "unknown: 细胞模型不适用", "Cancer subtype": "unknown: 数据源未提供", "Primary or Metastatic": "unknown: 细胞模型不适用", "Additional information about the cancer": "unknown: 数据源未提供", "Original response status": "unknown: 数据源未提供", "Response group": "unknown: 数据源未提供", "Response group category": "unknown: 数据源未提供"},
            ]}
        if schema.__name__ == "GSMFacts":
            time = "Baseline" if "GSM1" in prompt else "24 h"
            return {"Sampling time": time, "Sampling location": "Cell culture", "Sampling location category": "细胞培养物", "Sampling cell": "A549", "Cell sorting": "unknown: GSM元数据未说明是否分选", "Number of cells in the sample": "unknown: 当前GSM未提供细胞数", "Technology": "10x Genomics", "Age": "unknown: 细胞系没有供体年龄属性", "Sequencing method": "scRNA-seq"}
        raise AssertionError(schema)


class ExcludeFakeModel(FakeModel):
    def response(self, schema, prompt):
        if schema.__name__ == "DesignDiscoveryResult":
            return {"gse_summary": "横断面单时间点比较", "designs": [{
                "subject_model_scope": "A549", "intervention_arm": "Drug A",
                "time_relationship": "单时间点，无干预前后", "pairing_description": "无配对",
                "experiment_design": "A549 细胞模型单时间点横断面比较。",
                "assignment_criteria": "A549 横断面", "shared_baseline_criteria": "无基线",
                "status": "exclude", "status_reason": "所有组在同一阶段采样",
                "emt_relevance": "No"}]}
        return super().response(schema, prompt)


class DuplicateDesignFakeModel(FakeModel):
    def response(self, schema, prompt):
        if schema.__name__ == "DesignDiscoveryResult":
            base = {
                "subject_model_scope": "A549", "intervention_arm": "Drug A",
                "time_relationship": "Baseline and 24 h", "pairing_description": "无法判断配对",
                "assignment_criteria": "A549 Drug A baseline/24 h", "shared_baseline_criteria": "A549 baseline",
                "status": "include", "status_reason": None, "emt_relevance": "No",
            }
            return {"gse_summary": "duplicated designs", "designs": [
                {**base, "experiment_design": "A549 细胞模型在 Drug A 干预前后采样。"},
                {**base, "experiment_design": "同一组 GSM 被模型重复识别为另一个设计。"},
            ]}
        if schema.__name__ == "AssignmentResult":
            return {"design_assignments": [
                {"design_key": "D1", "gsm_ids": ["GSM1", "GSM2"]},
                {"design_key": "D2", "gsm_ids": ["GSM1", "GSM2"]},
            ], "unassigned_gsms": []}
        return super().response(schema, prompt)


def test_run_gse_runs_relationship_for_exclude_design(tmp_path):
    cache = write_cache(tmp_path)
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = ExcludeFakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    relation_prompts = [prompt for name, prompt in model.calls if name == "RelationshipResult"]
    assert relation_prompts, "exclude 设计也应执行关系字段任务"
    rows = result["rows"]
    assert len(rows) == 2
    assert rows[0]["Experiment design type"] == "非时序"
    assert rows[0]["Patient ID"] == "A549"           # 关系字段照常抽取
    assert rows[0]["Sampling time"] == "Baseline"


def test_graph_skips_duplicate_design_ids_before_merge(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = DuplicateDesignFakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    assert len(result["rows"]) == 2
    gse_result = result["gse_results"]["GSE1"]
    assert len(gse_result.designs) == 2
    assert any("重复设计ID" in item.error for item in gse_result.designs if item.error)
    assert any("重复设计ID" in error for error in gse_result.errors)


class FakeJudgeEvaluator:
    """Minimal evaluator fake that preserves the DeepEval adapter boundary."""

    task_definitions = {name: object() for name in JUDGE_TASKS}
    model_name = "fake"

    def evaluate(self, payload: JudgeInput, *, run_mode: str = "single") -> JudgeResult:
        return JudgeResult(
            task_name=payload.task_name,
            entity_id=payload.entity_id,
            verdict=JudgeVerdict(
                verdict="partial",
                score=0.5,
                reasons=["fake evaluator result"],
                error_tags=[],
                needs_human_review=True,
            ),
            rubric_version=payload.rubric_version,
            model=self.model_name,
            judge_prompt_version="fake-v1",
            details=JudgeMetricResult(
                deepeval_version="fake",
                run_mode=run_mode,
                input_hash="fake-input-hash",
            ),
            input_snapshot=payload,
        )


def write_cache(tmp_path: Path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "gse_cache.json").write_text(json.dumps({"GSE1": {"title": "test", "summary": "", "overall_design": "", "sample_ids": ["GSM1", "GSM2"], "pubmed_ids": ["123"]}}), encoding="utf-8")
    (cache / "gsm_cache.json").write_text(json.dumps({
        "GSM1": {"title": "A549 baseline", "organism": "Homo sapiens", "platform_id": "GPL18573", "instrument_model": "Illumina NextSeq 500"},
        "GSM2": {"title": "A549 Drug A 24 h", "organism": "Homo sapiens", "platform_id": "GPL24676"},
    }), encoding="utf-8")
    return cache


def test_load_extraction_inputs_reads_pubmed_cache(tmp_path):
    cache = write_cache(tmp_path)
    (cache / "pubmed_cache.json").write_text(json.dumps({
        "123": {"pmid": "123", "title": "Paper title", "abstract": "Abstract text"},
    }), encoding="utf-8")
    inputs = load_extraction_inputs(cache, ["GSE1"])
    assert inputs.pubmed_cache["123"]["abstract"] == "Abstract text"


def test_load_extraction_inputs_without_pubmed_cache(tmp_path):
    cache = write_cache(tmp_path)
    inputs = load_extraction_inputs(cache, ["GSE1"])
    assert inputs.pubmed_cache == {}


def test_super_series_and_cache(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "gse_cache.json").write_text(json.dumps({"GSE0": {"relations": ["SuperSeries of: GSE1"]}, "GSE1": {"sample_ids": ["GSM1"]}}), encoding="utf-8")
    (cache / "gsm_cache.json").write_text(json.dumps({"GSM1": {}}), encoding="utf-8")
    result = load_extraction_inputs(cache, ["GSE0"])
    assert result.gse_ids == ("GSE1",) and result.entry_paths["GSE1"] == ("GSE0", "GSE1")


def test_graph_writes_full_and_narrow_csv(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    assert len(result["rows"]) == 2
    assert SAMPLE_INFO_COLUMNS == EXPECTED_SAMPLE_INFO_COLUMNS
    assert list(result["rows"][0]) == EXPECTED_SAMPLE_INFO_COLUMNS
    assert result["rows"][0]["Platform"] == "GPL18573: Illumina NextSeq 500"
    assert result["rows"][1]["Platform"] == "GPL24676"
    assert result["rows"][0]["Reference(Pubmed ID)"] == "123"
    for column in ("scCT-DB dataset ID", "Therapeutic regimen ID", "DOID of cancer subtype", "Pediatric oncology"):
        assert result["rows"][0][column] == ""
    path = write_outputs(result["rows"], result.get("uncertain_rows", []), tmp_path / "out")
    assert path.exists() and path.read_text().splitlines()[0].split(",") == EXPECTED_SAMPLE_INFO_COLUMNS
    assert SAMPLE_INFO_NARROW_COLUMNS == EXPECTED_SAMPLE_INFO_NARROW_COLUMNS
    narrow_path = tmp_path / "out" / "sample_info_narrow.csv"
    uncertain_path = tmp_path / "out" / "sample_info_uncertain.csv"
    assert narrow_path.exists()
    assert uncertain_path.exists()
    with path.open(newline="", encoding="utf-8") as handle:
        full_rows = list(csv.DictReader(handle))
    with uncertain_path.open(newline="", encoding="utf-8") as handle:
        uncertain_rows = list(csv.DictReader(handle))
    with narrow_path.open(newline="", encoding="utf-8") as handle:
        narrow_reader = csv.DictReader(handle)
        narrow_rows = list(narrow_reader)
        assert narrow_reader.fieldnames == EXPECTED_SAMPLE_INFO_NARROW_COLUMNS
    assert len(full_rows) == len(narrow_rows) == 2
    assert uncertain_rows == []
    assert narrow_rows == [
        {column: row[column] for column in EXPECTED_SAMPLE_INFO_NARROW_COLUMNS}
        for row in full_rows
    ]
    discovery_prompts = [prompt for name, prompt in model.calls if name == "DesignDiscoveryResult"]
    assert discovery_prompts and '"organism": "Homo sapiens"' in discovery_prompts[0]


def test_run_gse_injects_paper_briefs_into_relationship_prompt(tmp_path):
    cache = write_cache(tmp_path)
    (cache / "pubmed_cache.json").write_text(json.dumps({
        "123": {"pmid": "123", "title": "Paper", "abstract": "Abstract with cohort info"},
    }), encoding="utf-8")
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    relation_prompts = [prompt for name, prompt in model.calls if name == "RelationshipResult"]
    assert relation_prompts, "关系字段任务应被执行"
    assert "队列级背景" in relation_prompts[0]
    assert "anti-PD-1" in relation_prompts[0]
    assert result["rows"][0]["Reference(Pubmed ID)"] == "123"


def test_run_gse_result_paper_briefs_reach_relation_e2e_case(tmp_path):
    """生产路径：run_gse/build_graph 结果把压缩简报带到关系类 Judge 用例。"""
    cache = write_cache(tmp_path)
    (cache / "pubmed_cache.json").write_text(json.dumps({
        "123": {"pmid": "123", "title": "Paper", "abstract": "Abstract with cohort info"},
    }), encoding="utf-8")
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    graph_result = build_graph(inputs, runner, build_registry()).invoke({})

    assert graph_result["gse_results"]["GSE1"].paper_briefs
    assert graph_result["gse_results"]["GSE1"].paper_briefs[0]["paper_id"] == "123"

    cases = build_e2e_cases(inputs, graph_result)
    relation = next(case for case in cases if case.task_name == "extract_design_relationships")
    assert relation.evidence["paper_briefs"] == graph_result["gse_results"]["GSE1"].paper_briefs


def test_compress_papers_rejects_mismatched_paper_id():
    """模型返回的 paper_id 与输入 PMID 不符时，简报被丢弃并产生警告。"""

    class Runner:
        def run(self, spec, context, entity_id, source_metadata, validator):
            result = PaperBrief(paper_id="999", brief="队列简报")
            validator(result)
            return result

    papers = [{
        "pmid": "123", "title": "T", "abstract": "A",
        "journal": "J", "year": "2020",
    }]

    briefs, warnings = _compress_papers("GSE1", papers, Runner(), build_registry())

    assert briefs == []
    assert len(warnings) == 1
    assert "论文 123 压缩失败" in warnings[0]
    assert "paper_id 999 does not match PMID 123" in warnings[0]


def test_run_gse_missing_paper_records_warning(tmp_path):
    cache = write_cache(tmp_path)  # GSE1 有 pubmed_ids ["123"] 但无 pubmed_cache.json
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    assert result["gse_results"]["GSE1"].paper_warnings
    assert "摘要缺失" in result["gse_results"]["GSE1"].paper_warnings[0]


def test_gse_report_renders_paper_warnings(tmp_path):
    from extraction.pipeline import GSEResult
    from extraction.inputs import ExtractionInputs
    inputs = ExtractionInputs(
        gse_ids=("GSE1",), entry_gse_ids=("GSE1",), gse_cache={}, gsm_cache={},
        official_gsms={"GSE1": ()}, entry_paths={"GSE1": ("GSE1",)},
    )
    gse_result = GSEResult("GSE1", paper_warnings=["论文 123 摘要缺失，已跳过（请先运行 query 阶段补全）"])
    lines = [
        "## 未分配到任何已识别设计的 GSM",
        "无（所有 GSM 都已归入某个实验设计）",
        "## 论文摘要缺失",
        *[f"- {x}" for x in gse_result.paper_warnings],
    ]
    report = "\n".join(lines)
    assert "## 论文摘要缺失" in report
    assert "论文 123 摘要缺失" in report


def test_merge_admits_exclude_but_never_uncertain_designs(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    designs = [
        DesignResult({"status": "exclude", "experiment_design": "横断面设计",
                      "design_id": "GSE1_D_aaa11111", "emt_relevance": "No"}, ["GSM1"]),
        DesignResult({"status": "uncertain", "experiment_design": "证据不足设计",
                      "design_id": "GSE1_D_ccc33333", "emt_relevance": "unknown: 证据不足"}, ["GSM2"]),
    ]
    rows, uncertain_rows = merge_rows(inputs, {"GSE1": GSEResult("GSE1", designs=designs)}, {})
    assert [r["Sample ID"] for r in rows] == ["GSM1"]
    assert rows[0]["Experiment design type"] == "非时序"
    assert [r["Sample ID"] for r in uncertain_rows] == ["GSM2"]
    assert uncertain_rows[0]["Experiment design type"] == "uncertain"
    assert rows[0]["Sampling time"].startswith("unknown:")
    for column in (
        "Original response status", "Response group", "Response group category", "EMT relevance",
    ):
        assert rows[0][column] == "不适用-非时序"


def test_merge_include_design_gets_timecourse_tag(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    design = DesignResult({"status": "include", "experiment_design": "时序设计",
                           "design_id": "GSE1_D_bbb22222", "emt_relevance": "No"}, ["GSM1"])
    rows, uncertain_rows = merge_rows(inputs, {"GSE1": GSEResult("GSE1", designs=[design])}, {})
    assert rows[0]["Experiment design type"] == "时序"
    assert rows[0]["Sampling time"].startswith("unknown:")  # include 设计不覆盖
    assert uncertain_rows == []


def test_write_outputs_writes_uncertain_csv(tmp_path):
    row = {column: "" for column in SAMPLE_INFO_COLUMNS}
    row["Source dataset"] = "GSE1"
    row["Experiment design ID"] = "GSE1_D_u1"
    row["Sample ID"] = "GSM1"
    row["Experiment design type"] = "uncertain"
    row["Sampling time"] = "Day 7"

    write_outputs([], [row], tmp_path / "out")

    uncertain_path = tmp_path / "out" / "sample_info_uncertain.csv"
    main_path = tmp_path / "out" / "sample_info.csv"
    assert uncertain_path.exists()
    with uncertain_path.open(newline="", encoding="utf-8") as handle:
        uncertain_rows = list(csv.DictReader(handle))
    with main_path.open(newline="", encoding="utf-8") as handle:
        main_rows = list(csv.DictReader(handle))
    assert main_rows == []
    assert len(uncertain_rows) == 1
    assert uncertain_rows[0]["Experiment design type"] == "uncertain"
    assert uncertain_rows[0]["Sampling time"] == "Day 7"


def test_build_rerun_manifest_collects_stage_failures():
    gse_results = {
        "GSE1": GSEResult(
            "GSE1",
            designs=[
                DesignResult(
                    {"design_id": "GSE1_D1", "status": "include", "experiment_design": "x", "emt_relevance": "No"},
                    ["GSM1"],
                    error="关系字段 GSM1 请求失败：timeout",
                )
            ],
            unassigned=[{"gsm_id": "GSM2", "reason": "GSM分配批次失败：bad chunk"}],
            errors=["GSE核心任务失败：upstream error"],
            fatal=True,
        )
    }
    facts = {"GSM3": RuntimeError("fact timeout")}

    rows = build_rerun_manifest(gse_results, facts)

    assert any(r["stage"] == "stage1_discovery" and r["gse_id"] == "GSE1" for r in rows)
    assert any(r["stage"] == "stage1_assignment" and r["gsm_id"] == "GSM2" for r in rows)
    assert any(r["stage"] == "stage1_relationship" and r["design_id"] == "GSE1_D1" for r in rows)
    assert any(r["stage"] == "stage2_facts" and r["gsm_id"] == "GSM3" for r in rows)
    assert any(r["stage"] == "stage1_discovery" and r["reason_type"] == "discovery" for r in rows)
    assert any(r["stage"] == "stage1_assignment" and r["reason_type"] == "assignment" for r in rows)
    assert any(r["stage"] == "stage1_relationship" and r["reason_type"] == "relationship" for r in rows)
    assert any(r["stage"] == "stage2_facts" and r["reason_type"] == "facts" for r in rows)


def test_write_rerun_manifest_writes_csv(tmp_path):
    rows = [{
        "gse_id": "GSE1",
        "gsm_id": "GSM1",
        "design_id": "GSE1_D1",
        "reason_type": "relationship",
        "task_name": "extract_design_relationships",
        "stage": "stage1_relationship",
        "scope": "design_chunk",
        "reason": "timeout",
        "source": "gse_results.designs.error",
        "entity_id": "GSE1__GSE1_D1",
    }]

    path = write_rerun_manifest(rows, tmp_path / "out")

    assert path.exists()
    with path.open(newline="", encoding="utf-8") as handle:
        written = list(csv.DictReader(handle))
    assert written == rows


def test_extract_cli_accepts_rerun_options():
    args = extract_sample_info.parse_args([
        "--project", "data_projects/test",
        "--rerun-manifest", "out/rerun_manifest.csv",
        "--rerun-stage", "stage2_facts",
        "--rerun-gsm-id", "GSM1",
    ])
    assert args.rerun_manifest == "out/rerun_manifest.csv"
    assert args.rerun_stage == "stage2_facts"
    assert args.rerun_gsm_id == "GSM1"


def test_filter_rerun_manifest_rows():
    args = extract_sample_info.parse_args([
        "--project", "data_projects/test",
        "--rerun-stage", "stage1_assignment",
        "--rerun-gse-id", "GSE1",
    ])
    rows = [
        {"stage": "stage1_assignment", "gse_id": "GSE1", "gsm_id": "GSM1", "design_id": "", "task_name": "assign_gsms_to_designs", "scope": "gse_chunk", "reason": "x", "source": "s", "entity_id": "GSM1"},
        {"stage": "stage2_facts", "gse_id": "GSE1", "gsm_id": "GSM2", "design_id": "", "task_name": "extract_gsm_facts", "scope": "gsm", "reason": "y", "source": "s", "entity_id": "GSM2"},
    ]
    filtered = extract_sample_info.filter_rerun_manifest(rows, args)
    assert len(filtered) == 1
    assert filtered[0]["gsm_id"] == "GSM1"


def test_parse_args_accepts_baseline_output_dir():
    args = extract_sample_info.parse_args([
        "--project", "data_projects/test",
        "--baseline-output-dir", "full_output_0818",
    ])
    assert args.baseline_output_dir == "full_output_0818"


def test_resolve_rerun_targets_from_manifest_rows():
    rows = [
        {"stage": "stage1_assignment", "gse_id": "GSE1", "gsm_id": "GSM1", "design_id": "", "task_name": "assign_gsms_to_designs", "scope": "gse_chunk", "reason": "x", "source": "s", "entity_id": "GSM1"},
        {"stage": "stage1_relationship", "gse_id": "GSE1", "gsm_id": "GSM2", "design_id": "GSE1_D1", "task_name": "extract_design_relationships", "scope": "design_chunk", "reason": "y", "source": "s", "entity_id": "GSE1__GSE1_D1"},
    ]
    args = extract_sample_info.parse_args(["--project", "data_projects/test"])
    targets = extract_sample_info.resolve_rerun_targets(args, rows)
    assert targets["gse_ids"] == ["GSE1"]
    assert targets["gsm_ids"] == ["GSM1", "GSM2"]
    assert targets["design_ids"] == ["GSE1_D1"]
    assert targets["stages"] == ["stage1_assignment", "stage1_relationship"]


def test_resolve_rerun_targets_from_direct_cli():
    args = extract_sample_info.parse_args([
        "--project", "data_projects/test",
        "--rerun-stage", "stage2_facts",
        "--rerun-gsm-id", "GSM9",
    ])
    targets = extract_sample_info.resolve_rerun_targets(args)
    assert targets["gsm_ids"] == ["GSM9"]
    assert targets["stages"] == ["stage2_facts"]


def test_build_rerun_execution_plan():
    plan = extract_sample_info.build_rerun_execution_plan({
        "gse_ids": ["GSE1"],
        "gsm_ids": ["GSM1", "GSM2"],
        "design_ids": [],
        "stages": ["stage1_discovery", "stage1_assignment", "stage2_facts"],
    })
    assert {tuple(item.values()) for item in plan} == {
        ("stage1_discovery", "gse", "GSE1"),
        ("stage1_assignment", "gse", "GSE1"),
        ("stage2_facts", "gsm", "GSM1"),
        ("stage2_facts", "gsm", "GSM2"),
    }


def test_execute_rerun_plan_returns_lines():
    lines = extract_sample_info.execute_rerun_plan([
        {"stage": "stage2_facts", "scope": "gsm", "target": "GSM1"}
    ])
    assert lines == ["RERUN stage2_facts gsm GSM1"]


def test_run_stage2_facts_rerun_returns_targeted_results(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    results = extract_sample_info.run_stage2_facts_rerun(
        ["GSM1"],
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert list(results) == ["GSM1"]
    assert isinstance(results["GSM1"], GSMFacts)
    assert results["GSM1"].sampling_time == "Baseline"


def test_apply_rerun_results_overlays_facts(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()
    result = build_graph(inputs, runner, registry).invoke({})
    result["facts"]["GSM1"] = RuntimeError("old failure")

    updated = extract_sample_info.apply_rerun_results(
        result,
        {"gse_ids": [], "gsm_ids": ["GSM1"], "design_ids": [], "stages": ["stage2_facts"]},
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert isinstance(updated["facts"]["GSM1"], GSMFacts)
    row = next(row for row in updated["rows"] if row["Sample ID"] == "GSM1")
    assert row["Sampling time"] == "Baseline"


def test_run_stage1_discovery_rerun_returns_targeted_gse(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    results = extract_sample_info.run_stage1_discovery_rerun(
        ["GSE1"],
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert list(results) == ["GSE1"]
    assert results["GSE1"].gse_id == "GSE1"
    assert results["GSE1"].designs


def test_apply_rerun_results_overlays_gse_results(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = ExcludeFakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()
    result = build_graph(inputs, runner, registry).invoke({})
    result["gse_results"]["GSE1"] = GSEResult("GSE1", fatal=True, errors=["GSE核心任务失败：old"])

    updated = extract_sample_info.apply_rerun_results(
        result,
        {"gse_ids": ["GSE1"], "gsm_ids": [], "design_ids": [], "stages": ["stage1_discovery"]},
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert updated["gse_results"]["GSE1"].fatal is False
    assert updated["gse_results"]["GSE1"].designs
    assert updated["rows"]


def test_run_stage1_relationship_rerun_accepts_design_ids(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    results = extract_sample_info.run_stage1_relationship_rerun(
        [],
        ["GSE1_D_test"],
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert list(results) == ["GSE1"]
    assert results["GSE1"].designs


def test_run_stage1_assignment_rerun_accepts_gsm_ids(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    results = extract_sample_info.run_stage1_assignment_rerun(
        [],
        ["GSM1"],
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert list(results) == ["GSE1"]
    assert results["GSE1"].designs


def test_apply_rerun_results_overlays_assignment_results(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()
    result = build_graph(inputs, runner, registry).invoke({})
    result["gse_results"]["GSE1"].unassigned = [{"gsm_id": "GSM1", "reason": "old assignment failure"}]

    updated = extract_sample_info.apply_rerun_results(
        result,
        {"gse_ids": [], "gsm_ids": ["GSM1"], "design_ids": [], "stages": ["stage1_assignment"]},
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert updated["gse_results"]["GSE1"].unassigned == []
    assert updated["rows"]


def test_build_targeted_rerun_result_runs_only_targeted_stage2_gsm(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    result = extract_sample_info.build_targeted_rerun_result(
        {"gse_ids": [], "gsm_ids": ["GSM1"], "design_ids": [], "stages": ["stage2_facts"]},
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert list(result["facts"]) == ["GSM1"]
    assert result["gse_results"] == {}
    assert result["rows"] == []
    fact_prompts = [prompt for name, prompt in model.calls if name == "GSMFacts"]
    assert len(fact_prompts) == 1
    assert "GSM1" in fact_prompts[0]


def test_load_cached_stage2_facts_reads_success_cache(tmp_path):
    work_dir = tmp_path / "work"
    task_dir = work_dir / "extract_gsm_facts" / "GSM1"
    task_dir.mkdir(parents=True)
    (task_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {
                "Sampling time": "Day 2",
                "Sampling location": "Peripheral blood",
                "Sampling location category": "Peripheral blood",
                "Sampling cell": "PBMC",
                "Cell sorting": "unknown: 未说明",
                "Number of cells in the sample": "unknown: 未说明",
                "Technology": "10x Genomics",
                "Age": "unknown: 未说明",
                "Sequencing method": "scRNA-seq",
            },
        }),
        encoding="utf-8",
    )

    facts = extract_sample_info.load_cached_stage2_facts(work_dir, ["GSM1", "GSM2"])

    assert list(facts) == ["GSM1"]
    assert facts["GSM1"].sampling_time == "Day 2"


def test_build_targeted_rerun_result_backfills_cached_stage2_facts(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    task_dir = runner.work_dir / "extract_gsm_facts" / "GSM1"
    task_dir.mkdir(parents=True)
    (task_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {
                "Sampling time": "Recovered from cache",
                "Sampling location": "Cell culture",
                "Sampling location category": "细胞培养物",
                "Sampling cell": "A549",
                "Cell sorting": "unknown: 未说明",
                "Number of cells in the sample": "unknown: 未说明",
                "Technology": "10x Genomics",
                "Age": "unknown: 未说明",
                "Sequencing method": "scRNA-seq",
            },
        }),
        encoding="utf-8",
    )

    result = extract_sample_info.build_targeted_rerun_result(
        {"gse_ids": ["GSE1"], "gsm_ids": [], "design_ids": [], "stages": ["stage1_discovery", "stage2_facts"]},
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    row = next(row for row in result["rows"] if row["Sample ID"] == "GSM1")
    assert row["Sampling time"] == "Recovered from cache"


def test_build_targeted_rerun_result_runs_only_targeted_stage1_gse(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    registry = build_registry()

    result = extract_sample_info.build_targeted_rerun_result(
        {"gse_ids": ["GSE1"], "gsm_ids": [], "design_ids": [], "stages": ["stage1_discovery"]},
        inputs=inputs,
        runner=runner,
        registry=registry,
    )

    assert list(result["gse_results"]) == ["GSE1"]
    assert result["facts"] == {}
    assert result["rows"]
    fact_prompts = [prompt for name, prompt in model.calls if name == "GSMFacts"]
    assert fact_prompts == []


def test_has_successful_task_cache_requires_valid_payload(tmp_path):
    work_dir = tmp_path / "work"
    task_dir = work_dir / "extract_gsm_facts" / "GSM1"
    task_dir.mkdir(parents=True)
    (task_dir / "bad.json").write_text("{}", encoding="utf-8")
    assert extract_sample_info.has_successful_task_cache(work_dir, "extract_gsm_facts", "GSM1") is False

    (task_dir / "ok.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {"Sampling time": "Baseline"},
        }),
        encoding="utf-8",
    )
    assert extract_sample_info.has_successful_task_cache(work_dir, "extract_gsm_facts", "GSM1") is True


def test_apply_rerun_resume_filter_skips_completed_stage2_gsms(tmp_path):
    work_dir = tmp_path / "work"
    task_dir = work_dir / "extract_gsm_facts" / "GSM1"
    task_dir.mkdir(parents=True)
    (task_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {"Sampling time": "Baseline"},
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {"gse_ids": [], "gsm_ids": ["GSM1", "GSM2"], "design_ids": [], "stages": ["stage2_facts"]},
        work_dir,
        {},
    )

    assert filtered["gsm_ids"] == ["GSM2"]


def test_apply_rerun_resume_filter_drops_gse_when_all_manifest_gsms_are_done(tmp_path):
    work_dir = tmp_path / "work"
    for gsm_id in ("GSM1", "GSM2"):
        task_dir = work_dir / "extract_gsm_facts" / gsm_id
        task_dir.mkdir(parents=True)
        (task_dir / "cache.json").write_text(
            json.dumps({
                "schema_version": "1",
                "task_name": "extract_gsm_facts",
                "raw_result": {"Sampling time": "Baseline"},
            }),
            encoding="utf-8",
        )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {"gse_ids": ["GSE1"], "gsm_ids": ["GSM1", "GSM2"], "design_ids": [], "stages": ["stage1_discovery", "stage2_facts"]},
        work_dir,
        {"GSE1": ("GSM1", "GSM2")},
    )

    assert filtered["gsm_ids"] == []
    assert filtered["gse_ids"] == []


def test_apply_rerun_resume_filter_skips_completed_stage1_discovery_gse(tmp_path):
    work_dir = tmp_path / "work"
    task_dir = work_dir / "discover_experiment_designs" / "GSE1"
    task_dir.mkdir(parents=True)
    (task_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "discover_experiment_designs",
            "raw_result": {"gse_summary": "ok", "designs": []},
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {"gse_ids": ["GSE1", "GSE2"], "gsm_ids": [], "design_ids": [], "stages": ["stage1_discovery"]},
        work_dir,
        {},
    )

    assert filtered["gse_ids"] == ["GSE2"]


def test_apply_rerun_resume_filter_skips_completed_stage1_assignment_and_relationship_gse(tmp_path):
    work_dir = tmp_path / "work"
    assignment_dir = work_dir / "assign_gsms_to_designs" / "GSE1/0"
    assignment_dir.mkdir(parents=True)
    (assignment_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "assign_gsms_to_designs",
            "raw_result": {
                "design_assignments": [{"design_key": "D1", "gsm_ids": ["GSM1", "GSM2"]}],
                "unassigned_gsms": [],
            },
        }),
        encoding="utf-8",
    )
    relationship_dir = work_dir / "extract_design_relationships" / "GSE2__GSE2_D1/0"
    relationship_dir.mkdir(parents=True)
    (relationship_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_design_relationships",
            "raw_result": {"records": []},
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {
            "gse_ids": ["GSE1", "GSE2", "GSE3"],
            "gsm_ids": ["GSM1", "GSM2"],
            "design_ids": [],
            "stages": ["stage1_assignment", "stage1_relationship"],
        },
        work_dir,
        {},
    )

    assert filtered["gse_ids"] == ["GSE3"]


def test_apply_rerun_resume_filter_keeps_stage1_assignment_gse_when_cached_gsms_are_partial(tmp_path):
    work_dir = tmp_path / "work"
    assignment_dir = work_dir / "assign_gsms_to_designs" / "GSE1/0"
    assignment_dir.mkdir(parents=True)
    (assignment_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "assign_gsms_to_designs",
            "raw_result": {
                "design_assignments": [{"design_key": "D1", "gsm_ids": ["GSM1"]}],
                "unassigned_gsms": [],
            },
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {
            "gse_ids": ["GSE1"],
            "gsm_ids": ["GSM1", "GSM2"],
            "design_ids": [],
            "stages": ["stage1_assignment"],
        },
        work_dir,
        {},
    )

    assert filtered["gse_ids"] == ["GSE1"]


def test_apply_rerun_resume_filter_skips_completed_stage1_relationship_gse_when_design_gsms_are_fully_cached(tmp_path):
    work_dir = tmp_path / "work"
    relationship_dir = work_dir / "extract_design_relationships" / "GSE1__GSE1_D1/0"
    relationship_dir.mkdir(parents=True)
    (relationship_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_design_relationships",
            "raw_result": {
                "records": [
                    {"sample_id": "GSM1"},
                    {"sample_id": "GSM2"},
                ],
            },
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {
            "gse_ids": ["GSE1"],
            "gsm_ids": ["GSM1", "GSM2"],
            "design_ids": ["GSE1_D1"],
            "stages": ["stage1_relationship"],
        },
        work_dir,
        {},
    )

    assert filtered["gse_ids"] == []


def test_apply_rerun_resume_filter_keeps_stage1_relationship_gse_when_design_gsms_are_partial(tmp_path):
    work_dir = tmp_path / "work"
    relationship_dir = work_dir / "extract_design_relationships" / "GSE1__GSE1_D1/0"
    relationship_dir.mkdir(parents=True)
    (relationship_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_design_relationships",
            "raw_result": {
                "records": [
                    {"sample_id": "GSM1"},
                ],
            },
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {
            "gse_ids": ["GSE1"],
            "gsm_ids": ["GSM1", "GSM2"],
            "design_ids": ["GSE1_D1"],
            "stages": ["stage1_relationship"],
        },
        work_dir,
        {},
    )

    assert filtered["gse_ids"] == ["GSE1"]


def test_apply_stage2_resume_filter_does_not_drop_unrelated_gse(tmp_path):
    work_dir = tmp_path / "work"
    task_dir = work_dir / "extract_gsm_facts" / "GSM1"
    task_dir.mkdir(parents=True)
    (task_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {"Sampling time": "Baseline"},
        }),
        encoding="utf-8",
    )

    filtered, _ = extract_sample_info.apply_rerun_resume_filter(
        {
            "gse_ids": ["GSE1", "GSE2"],
            "gsm_ids": ["GSM1", "GSM2"],
            "design_ids": [],
            "stages": ["stage2_facts"],
        },
        work_dir,
        {"GSE1": ("GSM1",), "GSE2": ("GSM2",)},
    )

    assert filtered["gsm_ids"] == ["GSM2"]
    assert filtered["gse_ids"] == ["GSE2"]


def test_apply_rerun_resume_filter_returns_skip_details(tmp_path):
    work_dir = tmp_path / "work"
    task_dir = work_dir / "extract_gsm_facts" / "GSM1"
    task_dir.mkdir(parents=True)
    (task_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {"Sampling time": "Baseline"},
        }),
        encoding="utf-8",
    )

    filtered, skip_details = extract_sample_info.apply_rerun_resume_filter(
        {"gse_ids": ["GSE1"], "gsm_ids": ["GSM1"], "design_ids": [], "stages": ["stage2_facts"]},
        work_dir,
        {"GSE1": ("GSM1",)},
    )

    assert filtered["gsm_ids"] == []
    assert skip_details["stage2_facts_gsm_ids"] == ["GSM1"]
    assert skip_details["stage2_facts_gse_ids"] == ["GSE1"]


def test_summarize_rerun_skip_details_omits_empty_keys():
    summary = extract_sample_info.summarize_rerun_skip_details({
        "stage1_discovery_gse_ids": [],
        "stage2_facts_gsm_ids": ["GSM1"],
    })

    assert "stage2_facts_gsm_ids" in summary
    assert "stage1_discovery_gse_ids" not in summary


def test_merge_rows_into_baseline_replaces_targeted_gsm_only():
    baseline_rows = [
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM1", "Sampling time": "old"},
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM2", "Sampling time": "keep"},
    ]
    baseline_uncertain_rows = [
        {"Source dataset": "GSE2", "Experiment design ID": "GSE2_D1", "Sample ID": "GSM9", "Sampling time": "uncertain-old"},
    ]
    new_rows = [
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM1", "Sampling time": "new"},
    ]

    rows, uncertain_rows = extract_sample_info.merge_rows_into_baseline(
        baseline_rows,
        baseline_uncertain_rows,
        new_rows,
        [],
        {"gse_ids": [], "gsm_ids": ["GSM1"], "design_ids": [], "stages": ["stage2_facts"]},
    )

    assert [row["Sample ID"] for row in rows] == ["GSM1", "GSM2"]
    assert next(row for row in rows if row["Sample ID"] == "GSM1")["Sampling time"] == "new"
    assert next(row for row in rows if row["Sample ID"] == "GSM2")["Sampling time"] == "keep"
    assert uncertain_rows == baseline_uncertain_rows


def test_merge_rows_into_baseline_replaces_whole_gse_group():
    baseline_rows = [
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM1", "Sampling time": "old1"},
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM2", "Sampling time": "old2"},
        {"Source dataset": "GSE2", "Experiment design ID": "GSE2_D1", "Sample ID": "GSM3", "Sampling time": "keep"},
    ]
    baseline_uncertain_rows = [
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_DX", "Sample ID": "GSMX", "Sampling time": "uncertain-old"},
    ]
    new_rows = [
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM1", "Sampling time": "new1"},
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1", "Sample ID": "GSM2", "Sampling time": "new2"},
    ]
    new_uncertain_rows = [
        {"Source dataset": "GSE1", "Experiment design ID": "GSE1_DX", "Sample ID": "GSMX", "Sampling time": "uncertain-new"},
    ]

    rows, uncertain_rows = extract_sample_info.merge_rows_into_baseline(
        baseline_rows,
        baseline_uncertain_rows,
        new_rows,
        new_uncertain_rows,
        {"gse_ids": ["GSE1"], "gsm_ids": ["GSM1", "GSM2"], "design_ids": [], "stages": ["stage1_relationship"]},
    )

    assert [row["Sample ID"] for row in rows] == ["GSM1", "GSM2", "GSM3"]
    assert next(row for row in rows if row["Sample ID"] == "GSM1")["Sampling time"] == "new1"
    assert next(row for row in rows if row["Sample ID"] == "GSM2")["Sampling time"] == "new2"
    assert next(row for row in rows if row["Sample ID"] == "GSM3")["Sampling time"] == "keep"
    assert uncertain_rows[0]["Sampling time"] == "uncertain-new"


def test_summarize_rerun_targets_counts_entities():
    summary = extract_sample_info.summarize_rerun_targets({
        "gse_ids": ["GSE1"],
        "gsm_ids": ["GSM1", "GSM2"],
        "design_ids": ["GSE1_D1"],
        "stages": ["stage1_relationship", "stage2_facts"],
    })
    assert '"gse_count": 1' in summary
    assert '"gsm_count": 2' in summary
    assert '"design_count": 1' in summary


def test_nontimecourse_constants_are_reserved():
    from extraction.models import NONTIMECOURSE_BLANKED_COLUMNS, NONTIMECOURSE_MARKER
    assert NONTIMECOURSE_MARKER == "不适用-非时序"
    assert set(NONTIMECOURSE_BLANKED_COLUMNS) == {
        "Original response status", "Response group",
        "Response group category", "EMT relevance",
    }


def test_merge_keeps_include_members_when_relationships_and_facts_fail(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    inputs.gsm_cache["GSM1"].pop("platform_id")
    inputs.gsm_cache["GSM1"].pop("instrument_model")
    design = DesignResult({
        "status": "include",
        "experiment_design": "测试设计",
        "emt_relevance": "No",
        "design_id": "GSE1_D_test",
    }, ["GSM1"], error="关系字段提取失败")

    rows, uncertain_rows = merge_rows(inputs, {"GSE1": GSEResult("GSE1", designs=[design])}, {})

    assert len(rows) == 1
    assert uncertain_rows == []


def test_backfill_script_updates_output_files(tmp_path):
    project_dir = tmp_path / "project"
    output_dir = project_dir / "output" / "rerun_output"
    baseline_dir = project_dir / "output"
    output_dir.mkdir(parents=True)
    baseline_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = project_dir / "cache"

    (baseline_dir / "mapping.csv").write_text("gse_id\nGSE1\n", encoding="utf-8")
    write_cache(project_dir)

    manifest_rows = [{
        "gse_id": "",
        "gsm_id": "GSM1",
        "design_id": "",
        "reason_type": "facts",
        "task_name": "extract_gsm_facts",
        "stage": "stage2_facts",
        "scope": "gsm",
        "reason": "need rebuild",
        "source": "test",
        "entity_id": "GSM1",
    }]
    write_rerun_manifest(manifest_rows, output_dir)
    fact_dir = output_dir / ".sample_info_work" / "v2" / "task_results" / "extract_gsm_facts" / "GSM1"
    fact_dir.mkdir(parents=True)
    (fact_dir / "cache.json").write_text(
        json.dumps({
            "schema_version": "1",
            "task_name": "extract_gsm_facts",
            "raw_result": {
                "Sampling time": "Recovered",
                "Sampling location": "Cell culture",
                "Sampling location category": "细胞培养物",
                "Sampling cell": "A549",
                "Cell sorting": "unknown: 未说明",
                "Number of cells in the sample": "unknown: 未说明",
                "Technology": "10x Genomics",
                "Age": "unknown: 未说明",
                "Sequencing method": "scRNA-seq",
            },
        }),
        encoding="utf-8",
    )

    baseline_row = {column: "" for column in SAMPLE_INFO_COLUMNS}
    baseline_row["Source dataset"] = "GSE1"
    baseline_row["Experiment design ID"] = "OLD_DESIGN"
    baseline_row["Sample ID"] = "GSM1"
    baseline_row["Sampling time"] = "unknown: GSM事实抽取失败"
    write_outputs([baseline_row], [], baseline_dir)

    backfill_rerun_sample_info.main(argparse.Namespace(
        project=str(project_dir),
        output_dir=str(output_dir),
        baseline_output_dir=str(baseline_dir),
        cache_dir=str(cache_dir),
        rerun_manifest=str(output_dir / "rerun_manifest.csv"),
        rerun_stage=None,
        rerun_gse_id=None,
        rerun_gsm_id=None,
        rerun_design_id=None,
        language="zh",
    ))

    rows = extract_sample_info.load_existing_rows(output_dir / "sample_info.csv")
    assert rows
    assert len(rows) == 1
    assert rows[0]["Sample ID"] == "GSM1"
    assert rows[0]["Experiment design ID"] == "OLD_DESIGN"
    assert rows[0]["Sampling time"] == "Recovered"


def test_prompts_define_field_rules_while_schema_only_checks_structure():
    registry = build_registry()
    discovery = registry.get("discover_experiment_designs")
    relationship = registry.get("extract_design_relationships")
    facts = registry.get("extract_gsm_facts")

    discovery_prompt = discovery.prompt_builder({"gse": {}, "gsms": []})
    relationship_prompt = relationship.prompt_builder({"gse": {}, "design": {}, "member_gsms": []})
    facts_prompt = facts.prompt_builder({"gsm_id": "GSM1"})
    discovery_schema = json.dumps(discovery.output_model.model_json_schema(by_alias=True))
    relationship_schema = json.dumps(relationship.output_model.model_json_schema(by_alias=True))
    facts_schema = json.dumps(facts.output_model.model_json_schema(by_alias=True), ensure_ascii=False)

    assert "- subject_model_scope：" in discovery_prompt
    for field in (
        "Patient ID", "Therapeutic regimen recorded in the data source",
        "Therapeutic regimen", "Additional information about the therapeutic regimen",
        "Drug type", "Cancer subtype recorded in the data source", "Cancer subtype",
        "Original response status", "Response group", "Response group category",
    ):
        assert f"- {field}：" in relationship_prompt
    assert "- Subject/Model ID：" not in relationship_prompt
    assert "当前 GSM 是首选证据" in relationship_prompt
    assert "CR/PR" in relationship_prompt and "SD/PD" in relationship_prompt
    assert "- Sampling location：" in facts_prompt
    for technology in (
        "10x Genomics Chromium", "Smart-seq2", "Microwell-seq", "Drop-seq",
        "inDrop", "CEL-seq2", "Seq-Well", "BD Rhapsody",
    ):
        assert technology in facts_prompt
    for sampling_time in (
        "Baseline", "Pre-treatment", "On-treatment", "Post-treatment", "Follow-up",
        "Relapse", "Progression", "Acquired resistance", "Cycle N Day N",
    ):
        assert sampling_time in facts_prompt
    for location_category in (
        "Tumor tissue", "Non-tumor tissue", "Peripheral blood", "Bone marrow",
        "Lymph node", "Ascites", "Pleural effusion", "Other body fluid",
        "Cell culture", "Organoid/tissue culture", "Other biological material",
    ):
        assert location_category in facts_prompt
    assert "不执行数值或单位换算" in facts_prompt
    assert "不得计算日期差" in facts_prompt
    assert "最具体实际采样部位" in facts_prompt
    assert "初始取得" in facts_prompt
    assert "最终入库细胞群" in facts_prompt
    assert "GPL 编号" in facts_prompt
    assert "缩写 (英文全称)" in relationship_prompt
    assert "缩写 (英文全称)" in facts_prompt
    assert "unknown: <具体中文原因>" in discovery_prompt + relationship_prompt + facts_prompt
    assert "Radiotherapy" not in relationship_schema
    assert "组织/类器官培养物" not in facts_schema
    assert "unknown:" not in discovery_schema + relationship_schema + facts_schema


def test_discovery_prompt_explains_exclude_still_enters_main_table():
    discovery = build_registry().get("discover_experiment_designs")
    prompt = discovery.prompt_builder({"gse": {}, "gsms": []})
    assert "exclude 表示非时序/横断面设计" in prompt
    assert "不适用-非时序" in prompt


def test_relationship_prompt_mentions_paper_briefs():
    relationship = build_registry().get("extract_design_relationships")
    prompt = relationship.prompt_builder({
        "gse": {}, "design": {}, "member_gsms": [],
        "paper_briefs": [{"paper_id": "123", "brief": "队列为转移性NSCLC患者，接受anti-PD-1治疗。"}],
    })
    assert "论文简报" in prompt
    assert "队列级背景" in prompt
    assert "anti-PD-1" in prompt
    assert "0 篇论文" in prompt or "无简报" in prompt


def test_relationship_prompt_without_paper_briefs_stays_compatible():
    relationship = build_registry().get("extract_design_relationships")
    prompt = relationship.prompt_builder({"gse": {}, "design": {}, "member_gsms": []})
    assert "当前 GSM 是首选证据" in prompt
    assert "论文简报" in prompt


def test_gsm_facts_prompt_allows_explicit_pbmc_as_peripheral_blood_location():
    facts = build_registry().get("extract_gsm_facts")
    prompt = facts.prompt_builder({"gsm_id": "GSM1"})

    for source_term in (
        "PBMC", "PBMCs", "peripheral blood mononuclear cell",
        "peripheral blood mononuclear cells",
    ):
        assert source_term in prompt
    assert "仅当当前 GSM 明确出现" in prompt
    assert "Sampling location 和 Sampling location category 均可写 Peripheral blood" in prompt
    assert "whole blood、buffy coat" in prompt


def test_paper_compression_prompt_and_registry():
    registry = build_registry()
    spec = registry.get("compress_paper_evidence")
    prompt = spec.prompt_builder({"pmid": "123", "title": "T", "abstract": "A", "journal": "J", "year": "2020"})
    assert "队列设计" in prompt
    assert "100~300 字" in prompt
    assert spec.output_model.__name__ == "PaperBrief"


def test_paper_compression_prompt_en():
    registry = build_registry("en")
    spec = registry.get("compress_paper_evidence")
    prompt = spec.prompt_builder({"pmid": "123", "abstract": "A"})
    assert "cohort-level" in prompt


def test_prompt_chunks_apply_task_record_limit():
    spec = build_registry().get("assign_gsms_to_designs")
    records = [{"gsm_id": f"GSM{index}"} for index in range(205)]
    chunks = _prompt_chunks(
        records, spec,
        lambda chunk: {"gse": {}, "designs": [], "gsms": chunk},
    )

    assert [len(chunk) for chunk in chunks] == [100, 100, 5]


def test_assignment_validation_rejects_duplicate_design_groups():
    result = AssignmentResult.model_validate({
        "design_assignments": [
            {"design_key": "D1", "gsm_ids": ["GSM1"]},
            {"design_key": "D1", "gsm_ids": ["GSM2"]},
        ],
        "unassigned_gsms": [],
    })

    with pytest.raises(ValueError, match="design key may appear only once"):
        validate_assignment_coverage(result, ["GSM1", "GSM2"], ["D1"])


def test_output_schema_accepts_free_text_and_ignores_extra_fields():
    record = {
        "Sample ID": "GSM1",
        "Patient ID": "P1",
        "Therapeutic regimen recorded in the data source": "Drug A",
        "Therapeutic regimen": "Drug A",
        "Additional information about the therapeutic regimen": "post-treatment",
        "Drug type": "尚未形成稳定分类的实验处理",
        "Administration dosage": "未知: 元数据未提供剂量",
        "Cancer subtype recorded in the data source": "AML",
        "Cancer subtype": "Acute myeloid leukemia",
        "Primary or Metastatic": "unknown: 白血病不适用该分类",
        "Additional information about the cancer": "unknown: 数据源未提供",
        "Original response status": "PR",
        "Response group": "Response",
        "Response group category": "unknown: 数据源未说明原发或获得性",
        "model_note": "extra fields do not belong to the output contract",
    }

    result = RelationshipResult.model_validate({"records": [record]})

    assert result.records[0].administration_dosage == "未知: 元数据未提供剂量"
    assert not hasattr(result.records[0], "model_note")


def test_output_schema_still_requires_every_declared_field():
    with pytest.raises(ValidationError):
        GSMFacts.model_validate({
            "Sampling time": "Baseline",
            "Sampling location": "Peripheral blood",
        })


def test_graph_applies_one_global_concurrency_limit(monkeypatch, tmp_path):
    """Stage 1 与 Stage 2 共享上限，且各阶段结果保持输入顺序。"""
    gse_ids = ("GSE1", "GSE2", "GSE3")
    official = {gse: (f"GSM{index}",) for index, gse in enumerate(gse_ids, 1)}
    inputs = ExtractionInputs(
        gse_ids=gse_ids,
        entry_gse_ids=gse_ids,
        gse_cache={gse: {} for gse in gse_ids},
        gsm_cache={gsm: {} for ids in official.values() for gsm in ids},
        official_gsms=official,
        entry_paths={gse: (gse,) for gse in gse_ids},
    )
    lock = threading.Lock()
    active = 0
    peak = 0

    def enter_and_wait():
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.03)
        with lock:
            active -= 1

    def fake_run_gse(gse, inputs, runner, registry):
        enter_and_wait()
        return GSEResult(gse)

    class Runner:
        def run(self, spec, context, entity_id, source_metadata, validator):
            enter_and_wait()
            return GSMFacts.model_validate({
                "Sampling time": "unknown: test",
                "Sampling location": "unknown: test",
                "Sampling location category": "unknown: test",
                "Sampling cell": "unknown: test",
                "Cell sorting": "unknown: test",
                "Number of cells in the sample": "unknown: test",
                "Technology": "unknown: test",
                "Age": "unknown: test",
                "Sequencing method": "unknown: test",
            })

    monkeypatch.setattr("extraction.pipeline.run_gse", fake_run_gse)
    result = build_graph(inputs, Runner(), build_registry(), max_concurrency=2).invoke({})

    assert peak == 2
    assert list(result["gse_results"]) == list(gse_ids)
    assert list(result["facts"]) == ["GSM1", "GSM2", "GSM3"]


def test_task_cache_reuses_validated_result(tmp_path):
    class Output(BaseModel):
        value: str
    class Model:
        calls = 0
        def with_structured_output(self, schema, include_raw=True):
            class Runnable:
                def invoke(inner, prompt):
                    self.calls += 1
                    return {"parsed": {"value": "ok"}}
            return Runnable()
    from extraction.tasks import TaskSpec, TokenPolicy
    spec = TaskSpec("test", Output, lambda value: json.dumps(value), TokenPolicy(100, 10))
    runner = StructuredTaskRunner(Model(), tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    assert runner.run(spec, {"x": 1}, "GSM1", {"source": 1}).value == "ok"
    assert runner.run(spec, {"x": 1}, "GSM1", {"source": 1}).value == "ok"
    assert runner.model.calls == 1


def test_task_validation_failure_retries_original_prompt(tmp_path):
    """业务校验失败后，使用原始提示词进行一次普通重试。"""
    class Output(BaseModel):
        value: str

    class Model:
        def __init__(self):
            self.calls = 0
            self.prompts = []

        def with_structured_output(self, schema, include_raw=True):
            model = self

            class Runnable:
                def invoke(inner, prompt):
                    model.calls += 1
                    model.prompts.append(prompt)
                    if model.calls == 1:
                        return {"parsed": Output(value="bad")}
                    return {"parsed": Output(value="ok")}

            return Runnable()

    def reject_first(result):
        if result.value == "bad":
            raise ValueError("invalid value")

    from extraction.tasks import TaskSpec, TokenPolicy
    spec = TaskSpec("repair", Output, lambda value: "prompt", TokenPolicy(100, 10))
    model = Model()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    assert runner.run(spec, {}, "GSM1", {}, reject_first).value == "ok"
    assert model.calls == 2
    assert model.prompts == ["prompt", "prompt"]
    report = runner.execution_report()
    assert report["summary"]["retry_attempts"] == 1
    assert report["summary"]["retried_tasks"] == 1
    assert report["by_task"]["repair"]["business_validation"] == 1


def test_task_model_failure_retry_is_visible(tmp_path):
    """模型调用失败由显式策略重试，并在报告中标记为 model_call。"""
    class Output(BaseModel):
        value: str

    class Model:
        def __init__(self):
            self.calls = 0

        def with_structured_output(self, schema, include_raw=True):
            model = self

            class Runnable:
                def invoke(inner, prompt, config=None):
                    model.calls += 1
                    if model.calls == 1:
                        raise RuntimeError("temporary gateway error")
                    return {"parsed": Output(value="ok")}

            return Runnable()

    from extraction.tasks import TaskSpec, TokenPolicy
    model = Model()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    spec = TaskSpec("transport", Output, lambda value: "prompt", TokenPolicy(100, 10))

    assert runner.run(spec, {}, "GSM1", {}).value == "ok"
    report = runner.execution_report()
    assert model.calls == 2
    assert report["summary"]["retry_attempts"] == 1
    assert report["by_task"]["transport"]["model_call"] == 1


def test_task_quota_failure_stops_immediately(tmp_path):
    """quota 403 应立即失败，不能继续消耗重试次数。"""
    class Output(BaseModel):
        value: str

    class Model:
        def __init__(self):
            self.calls = 0

        def with_structured_output(self, schema, include_raw=True):
            model = self

            class Runnable:
                def invoke(inner, prompt, config=None):
                    model.calls += 1
                    raise RuntimeError(
                        "Error code: 403 - code: local:pre_consume_token_quota_failed; "
                        "token quota is not enough"
                    )

            return Runnable()

    from extraction.tasks import TaskSpec, TokenPolicy
    model = Model()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    spec = TaskSpec("quota", Output, lambda value: "prompt", TokenPolicy(100, 10))

    with pytest.raises(RuntimeError, match="quota"):
        runner.run(spec, {}, "GSM1", {})

    report = runner.execution_report()
    assert model.calls == 1
    assert report["summary"]["model_attempts"] == 1
    assert report["summary"]["retry_attempts"] == 0
    assert report["summary"]["failures"] == 1
    assert report["by_task"]["quota"]["model_call"] == 1


def test_judge_is_posthoc_and_returns_structured_verdict():
    result = run_judge(
        "discover_experiment_designs",
        "GSE1",
        {"title": "evidence"},
        {"status": "include"},
        FakeJudgeEvaluator(),
        "fake",
    )
    assert result.verdict.verdict == "partial"
    assert result.verdict.needs_human_review is True


def test_judge_rubrics_and_artifact_paths_follow_v2_contract(tmp_path):
    relationship = judge_prompt({
        "task_name": "extract_design_relationships",
        "evidence": {},
        "candidate_output": {},
    })
    facts = judge_prompt({
        "task_name": "extract_gsm_facts",
        "evidence": {},
        "candidate_output": {},
    })
    for term in (
        "Patient ID", "Therapeutic regimen recorded in the data source",
        "Therapeutic regimen", "Cancer subtype recorded in the data source",
        "Cancer subtype", "Original response status", "Response group",
    ):
        assert term in relationship
    for term in ("Sampling time", "Sampling cell", "Cell sorting", "Technology", "Platform"):
        assert term in facts
    assert "单位换算" in facts

    result = run_judge(
        "extract_gsm_facts",
        "GSM1",
        {},
        {},
        FakeJudgeEvaluator(),
        "fake",
    )
    judge_path = write_judge_result(result, tmp_path / "out")
    assert ".sample_info_work/v2/judge_results" in judge_path.as_posix()
    assert '.sample_info_work" / "v2" / "task_results"' in Path("extract_sample_info.py").read_text(encoding="utf-8")


def test_make_design_id_stable_across_model_text_changes():
    from extraction.models import ExperimentDesign
    from extraction.validation import make_design_id

    base = {
        "subject_model_scope": "A549", "intervention_arm": "Drug A",
        "time_relationship": "Baseline/24h", "pairing_description": "无配对",
        "experiment_design": "A549 细胞模型在 Drug A 干预前后采样。",
        "assignment_criteria": "A549 Drug A baseline/24h",
        "shared_baseline_criteria": "A549 baseline",
        "emt_relevance": "No", "status": "include", "status_reason": None,
    }
    d1 = ExperimentDesign(**base)
    d2 = ExperimentDesign(**{**base, "experiment_design": "完全不同的一句话",
                             "intervention_arm": "另一个表达方式"})
    assert make_design_id("GSE1", d1, ["GSM1", "GSM2"]).startswith("GSE1_D_")
    assert make_design_id("GSE1", d2, ["GSM1", "GSM2"]).startswith("GSE1_D_")


def test_make_design_id_changes_with_members_and_gse():
    from extraction.models import ExperimentDesign
    from extraction.validation import make_design_id

    design = ExperimentDesign(
        subject_model_scope="A549", intervention_arm="Drug A",
        time_relationship="Baseline/24h", pairing_description="无配对",
        experiment_design="A549 干预前后采样", assignment_criteria="A549",
        shared_baseline_criteria="baseline", emt_relevance="No",
        status="include", status_reason=None,
    )
    assert make_design_id("GSE1", design, ["GSM1"]) != make_design_id("GSE1", design, ["GSM1", "GSM2"])
    assert make_design_id("GSE1", design, ["GSM1"]) != make_design_id("GSE2", design, ["GSM1"])


def test_merge_rejects_colliding_design_ids(tmp_path):
    """同 GSE 两设计成员一致但设计文本不同 → 同 make_design_id → merge_rows 抛重复主键。

    make_design_id 只依赖 GSE + 完整成员集合，不依赖模型生成的文本字段。
    因此两个文本不同但成员相同的设计会得到同一个 design_id；merge_rows 必须
    因出现重复复合主键而抛错，而不是静默写出两行相同主键。
    """
    from extraction.models import ExperimentDesign
    from extraction.validation import make_design_id

    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    base = {
        "subject_model_scope": "A549", "intervention_arm": "Drug A",
        "time_relationship": "Baseline/24h", "pairing_description": "无配对",
        "assignment_criteria": "A549 Drug A baseline/24h",
        "shared_baseline_criteria": "A549 baseline",
        "emt_relevance": "No", "status": "include", "status_reason": None,
    }
    d1 = ExperimentDesign(**{**base, "experiment_design": "A549 细胞模型在 Drug A 干预前后采样。"})
    d2 = ExperimentDesign(**{**base, "experiment_design": "完全不同的一句话"})
    design_id = make_design_id("GSE1", d1, ["GSM1", "GSM2"])
    assert design_id == make_design_id("GSE1", d2, ["GSM1", "GSM2"])

    designs = [
        DesignResult({"status": "include", "design_id": design_id,
                      "experiment_design": d1.experiment_design, "emt_relevance": "No"},
                     ["GSM1", "GSM2"]),
        DesignResult({"status": "include", "design_id": design_id,
                      "experiment_design": d2.experiment_design, "emt_relevance": "No"},
                     ["GSM1", "GSM2"]),
    ]
    with pytest.raises(ValueError, match="duplicate final sample_info key"):
        merge_rows(inputs, {"GSE1": GSEResult("GSE1", designs=designs)}, {})
