from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from extraction.inputs import ExtractionInputs
from extraction.models import (
    GSMFacts,
    JudgeInput,
    JudgeMetricResult,
    JudgeResult,
    JudgeVerdict,
)
from extraction.regression import (
    APPLICATION_VERSION,
    application_version,
    build_e2e_cases,
    compare_baseline,
    load_regression_cases,
    run_regression,
    save_baseline,
    stable_input_hash,
    validate_baseline_name,
)
from extraction.deepeval_judge import build_deepeval_evaluator
from extraction.pipeline import DesignResult, GSEResult


def valid_case_dict(entity_id: str, **overrides: Any) -> dict[str, Any]:
    case = {
        "task_name": "extract_gsm_facts",
        "entity_id": entity_id,
        "evidence": {"gsm_id": entity_id, "title": "evidence"},
        "candidate_output": {"Sampling time": "Baseline"},
        "source_prompt_version": "prompt-v1",
    }
    case.update(overrides)
    return case


def make_input(entity_id: str, **overrides: Any) -> JudgeInput:
    values = valid_case_dict(entity_id, **overrides)
    values.pop("source_prompt_version", None)
    return JudgeInput.model_validate(values)


def make_result(case: JudgeInput, score: float) -> JudgeResult:
    return JudgeResult(
        task_name=case.task_name,
        entity_id=case.entity_id,
        verdict=JudgeVerdict(
            verdict="pass",
            score=score,
            reasons=["deterministic test result"],
            needs_human_review=False,
        ),
        rubric_version=case.rubric_version,
        model="fake-model",
        judge_prompt_version="deepeval-v1",
        details=JudgeMetricResult(
            geval_score=score,
            geval_reason="fake geval",
            faithfulness_score=score,
            faithfulness_reason="fake faithfulness",
            combined_score=score,
            deepeval_version="test",
            run_mode="input",
            input_hash=stable_input_hash(case),
        ),
        input_snapshot=case,
    )


def test_findings_are_counted_by_tag_and_report_paths_are_files(tmp_path):
    case = make_input("GSE1")
    result = make_result(case, 0.8).model_copy(update={"details": make_result(case, 0.8).details.model_copy(update={
        "deterministic_findings": [{"tag": "same", "type": "different", "code": "also-different"}]
    })})

    class OneResultEvaluator:
        model_name = "fake-model"
        def evaluate(self, case, *, run_mode="input"):
            return result

    report = run_regression([case], OneResultEvaluator(), tmp_path, max_concurrency=1)
    payload = json.loads((report.artifact_dir / "report.json").read_text())
    assert report.summary.deterministic_finding_counts == {"same": 1}
    assert Path(payload["result_paths"][0]).is_file()


def test_baseline_compare_recomputes_hashes_and_uses_finding_tags(tmp_path):
    case = make_input("GSE1")
    baseline_run = run_regression([case], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)
    baseline = save_baseline(baseline_run, tmp_path, "initial")
    baseline_results = json.loads((baseline / "results.json").read_text())
    baseline_results[0]["details"]["input_hash"] = "stale"
    baseline_results[0]["details"]["deterministic_findings"] = [{"tag": "tag-a", "type": "same"}]
    (baseline / "results.json").write_text(json.dumps(baseline_results), encoding="utf-8")
    current = run_regression([make_input("GSE1", evidence={"changed": True})], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)

    comparison = compare_baseline(current, baseline)
    assert comparison.changed_input_cases == ["extract_gsm_facts/GSE1"]
    assert comparison.finding_delta == {"tag-a": -1}


class ScoreEvaluator:
    model_name = "fake-model"

    def __init__(self, score: float):
        self.score = score

    def evaluate(self, case: JudgeInput, *, run_mode: str = "input") -> JudgeResult:
        return make_result(case, self.score).model_copy(
            update={"details": make_result(case, self.score).details.model_copy(update={"run_mode": run_mode})}
        )


class ErrorAndOrderEvaluator:
    model_name = "fake-model"

    def __init__(self):
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.started: list[str] = []

    def evaluate(self, case: JudgeInput, *, run_mode: str = "input") -> JudgeResult:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.started.append(case.entity_id)
        try:
            time.sleep(0.01)
            if case.entity_id == "GSE2":
                raise RuntimeError("simulated evaluator failure")
            return make_result(case, 0.8)
        finally:
            with self.lock:
                self.active -= 1


def test_load_regression_cases_accepts_cases_envelope(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"cases": [valid_case_dict("GSE1")]}), encoding="utf-8")

    assert load_regression_cases(path)[0].entity_id == "GSE1"


def test_load_regression_cases_accepts_list_and_preserves_tags(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(
        json.dumps([valid_case_dict("GSE1", tags=["smoke", "time-course"])]),
        encoding="utf-8",
    )

    cases = load_regression_cases(path)

    assert cases[0].tags == ["smoke", "time-course"]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"cases": [{"entity_id": "GSE1"}]}, "missing required keys"),
        ({"cases": ["not an object"]}, "must be an object"),
        ({"cases": [valid_case_dict("GSE1", task_name="not_a_task")]}, "unknown task_name"),
        ({"cases": "not a list"}, "must be a list"),
    ],
)
def test_load_regression_cases_rejects_malformed_input(tmp_path, payload, message):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_regression_cases(path)


def test_load_regression_cases_rejects_duplicate_case_ids(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(
        json.dumps({"cases": [valid_case_dict("GSE1"), valid_case_dict("GSE1")]}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate case ID"):
        load_regression_cases(path)


def test_stable_input_hash_uses_the_full_sorted_judge_input_payload():
    first = make_input("GSE1", evidence={"b": 2, "a": 1})
    second = make_input("GSE1", evidence={"a": 1, "b": 2})
    changed = make_input("GSE1", evidence={"a": 1, "b": 3})

    assert stable_input_hash(first) == stable_input_hash(second)
    assert stable_input_hash(first) != stable_input_hash(changed)


def test_run_regression_continues_after_one_uncertain_case(tmp_path):
    cases = [make_input("GSE1"), make_input("GSE2"), make_input("GSE3")]
    evaluator = ErrorAndOrderEvaluator()

    report = run_regression(cases, evaluator, tmp_path, max_concurrency=2)

    assert report.summary.total_cases == 3
    assert report.summary.uncertain_cases == 1
    assert report.results[0].entity_id == "GSE1"
    assert report.results[1].verdict.verdict == "uncertain"
    assert report.results[1].verdict.error_tags == ["model_error"]
    assert report.results[2].entity_id == "GSE3"
    assert evaluator.max_active <= 2
    assert (tmp_path / ".sample_info_work" / "v2" / "regression_runs" / report.run_id / "results.json").exists()


def test_run_regression_writes_ordered_artifacts_and_summary(tmp_path):
    cases = [make_input("GSE1"), make_input("GSE2")]
    report = run_regression(cases, ScoreEvaluator(0.82), tmp_path, max_concurrency=1)
    artifact_dir = report.artifact_dir

    assert artifact_dir == tmp_path / ".sample_info_work" / "v2" / "regression_runs" / report.run_id
    assert [item["entity_id"] for item in json.loads((artifact_dir / "cases.json").read_text())] == ["GSE1", "GSE2"]
    assert [item["entity_id"] for item in json.loads((artifact_dir / "results.json").read_text())] == ["GSE1", "GSE2"]

    run_report = json.loads((artifact_dir / "report.json").read_text(encoding="utf-8"))
    assert run_report["total_cases"] == 2
    assert run_report["average_score"] == pytest.approx(0.82)
    assert len(run_report["result_paths"]) == 2
    assert "average_score" in (artifact_dir / "summary.md").read_text(encoding="utf-8")


def test_run_regression_result_paths_are_safe_for_entity_ids_with_path_separators(tmp_path):
    case = make_input("GSE/../../outside")
    report = run_regression([case], ScoreEvaluator(0.82), tmp_path, max_concurrency=1)

    result_path = Path(json.loads((report.artifact_dir / "report.json").read_text())["result_paths"][0])
    assert result_path == report.artifact_dir / "result-0000.json"
    assert result_path.is_file()
    assert result_path.parent == report.artifact_dir


def test_save_baseline_writes_manifest_without_secrets_and_refuses_overwrite(tmp_path):
    run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)

    baseline_dir = save_baseline(run, tmp_path, "initial")
    manifest = json.loads((baseline_dir / "manifest.json").read_text(encoding="utf-8"))

    assert baseline_dir == tmp_path / ".sample_info_work" / "v2" / "baselines" / "initial"
    assert {
        "name",
        "run_id",
        "created_at",
        "python_version",
        "project_version",
        "deepeval_version",
        "model_name",
        "rubric_version",
        "evaluation_steps_version",
        "input_manifest_hash",
        "metric_weights",
        "score_thresholds",
        "comparison_threshold",
    } <= set(manifest)
    assert "api_key" not in json.dumps(manifest).lower()

    with pytest.raises(FileExistsError, match="baseline already exists"):
        save_baseline(run, tmp_path, "initial")


def test_baseline_compare_reports_score_drop_without_failing(tmp_path):
    baseline_run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)
    baseline = save_baseline(baseline_run, tmp_path, "initial")
    current = run_regression([make_input("GSE1")], ScoreEvaluator(0.75), tmp_path, max_concurrency=1)

    comparison = compare_baseline(current, baseline)

    assert comparison.status == "review_required"
    assert comparison.average_score_delta == pytest.approx(-0.15)
    assert comparison.dropped_cases == ["extract_gsm_facts/GSE1"]
    assert Path(comparison.report_path).exists()


def test_baseline_compare_reports_changed_input_hashes(tmp_path):
    baseline_run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)
    baseline = save_baseline(baseline_run, tmp_path, "initial")
    current = run_regression(
        [make_input("GSE1", evidence={"gsm_id": "GSE1", "title": "changed"})],
        ScoreEvaluator(0.9),
        tmp_path,
        max_concurrency=1,
    )

    comparison = compare_baseline(current, baseline)

    assert comparison.status == "review_required"
    assert comparison.changed_input_cases == ["extract_gsm_facts/GSE1"]


def test_baseline_compare_reports_no_material_regression_for_identical_scores(tmp_path):
    baseline_run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)
    baseline = save_baseline(baseline_run, tmp_path, "initial")
    current = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)

    comparison = compare_baseline(current, baseline)

    assert comparison.status == "no_material_regression"
    assert comparison.dropped_cases == []
    assert comparison.new_cases == []
    assert comparison.missing_cases == []
    assert comparison.changed_input_cases == []
    assert comparison.finding_delta == {}
    assert comparison.human_review_delta == 0


def _e2e_inputs() -> ExtractionInputs:
    return ExtractionInputs(
        gse_ids=("GSE1",),
        entry_gse_ids=("GSE1",),
        gse_cache={
            "GSE1": {
                "title": "dataset",
                "summary": "summary",
                "overall_design": "overall design",
                "sample_ids": ["GSM2", "GSM1"],
            }
        },
        gsm_cache={
            "GSM2": {"title": "second", "characteristics": ["treated"]},
            "GSM1": {"title": "first", "characteristics": ["baseline"]},
        },
        official_gsms={"GSE1": ("GSM2", "GSM1")},
        entry_paths={"GSE1": ("GSE1",)},
    )


def _e2e_gse_result() -> GSEResult:
    design = {
        "design_key": "D1",
        "design_id": "GSE1_D1",
        "subject_model_scope": "cell line",
        "intervention_arm": "Drug A",
        "time_relationship": "baseline and 24 h",
        "pairing_description": "paired",
        "experiment_design": "Drug A time course",
        "assignment_criteria": "matching titles",
        "shared_baseline_criteria": "same model",
        "emt_relevance": "No",
        "status": "include",
        "status_reason": None,
    }
    return GSEResult(
        "GSE1",
        gse_summary="dataset summary",
        designs=[
            DesignResult(
                design,
                ["GSM2", "GSM1"],
                relations={
                    "GSM2": {"Sample ID": "GSM2", "Patient ID": "model-2"},
                    "GSM1": {"Sample ID": "GSM1", "Patient ID": "model-1"},
                },
            )
        ],
        unassigned=[{"gsm_id": "GSMX", "reason": "not in a design"}],
        paper_briefs=[{"paper_id": "123", "brief": "paper brief"}],
    )


def test_build_e2e_cases_preserves_official_order_and_serializes_results():
    inputs = _e2e_inputs()
    gse_result = _e2e_gse_result()
    fact = GSMFacts(
        **{
            "Sampling time": "Baseline",
            "Sampling location": "Cell culture",
            "Sampling location category": "Cell culture",
            "Sampling cell": "cell line",
            "Cell sorting": "not reported",
            "Number of cells in the sample": "unknown: not reported",
            "Technology": "10x Genomics",
            "Age": "unknown: cell line",
            "Sequencing method": "scRNA-seq",
        }
    )
    # 生产形状：压缩简报随 GSEResult 走，而不是顶层 graph 键。
    graph_result = {
        "gse_results": {"GSE1": gse_result},
        "facts": {"GSM2": fact, "GSM1": fact},
    }

    cases = build_e2e_cases(inputs, graph_result)

    assert [(case.task_name, case.entity_id) for case in cases] == [
        ("discover_experiment_designs", "GSE1"),
        ("assign_gsms_to_designs", "GSE1"),
        ("extract_design_relationships", "GSE1/GSE1_D1"),
        ("extract_gsm_facts", "GSM2"),
        ("extract_gsm_facts", "GSM1"),
    ]
    assert all(case.source_prompt_version == APPLICATION_VERSION for case in cases)
    payloads = [json.loads(json.dumps(case.model_dump(mode="json"))) for case in cases]
    assert [payload["entity_id"] for payload in payloads] == [
        "GSE1",
        "GSE1",
        "GSE1/GSE1_D1",
        "GSM2",
        "GSM1",
    ]
    assert payloads[2]["evidence"]["paper_briefs"] == [{"paper_id": "123", "brief": "paper brief"}]

    discovery = cases[0]
    assert [card["gsm_id"] for card in discovery.evidence["gsms"]] == ["GSM2", "GSM1"]
    assert "members" not in discovery.candidate_output["designs"][0]
    assert discovery.candidate_output["designs"][0]["design_key"] == "D1"

    assignment = cases[1]
    assert [card["gsm_id"] for card in assignment.evidence["gsms"]] == ["GSM2", "GSM1"]
    assert assignment.candidate_output["design_assignments"] == [
        {"design_key": "D1", "gsm_ids": ["GSM2", "GSM1"]}
    ]
    assert assignment.candidate_output["unassigned_gsms"] == [
        {"gsm_id": "GSMX", "reason": "not in a design"}
    ]

    relation = cases[2]
    assert relation.evidence["paper_briefs"] == [{"paper_id": "123", "brief": "paper brief"}]
    assert [card["gsm_id"] for card in relation.evidence["member_gsms"]] == ["GSM2", "GSM1"]

    fact_cases = cases[3:]
    assert [case.entity_id for case in fact_cases] == ["GSM2", "GSM1"]
    assert all("member_gsms" not in case.evidence for case in fact_cases)
    assert all(set(case.evidence) == {"gsm_id", "title", "characteristics", "source_name", "description", "treatment_protocol", "growth_protocol", "organism", "extract_protocol", "data_processing", "molecule", "library_source", "library_selection", "library_strategy"} for case in fact_cases)


def test_run_regression_metrics_are_fresh_per_case_under_concurrency(monkeypatch, tmp_path):
    """并发回归下每次评估都新建指标实例；共享实例会让分数/reason 串扰。"""
    barrier = threading.Barrier(2)
    expected_by_entity = {"GSE1": 0.9, "GSE2": 0.1}

    class StatefulGEval:
        instances = 0

        def __init__(self, *args, **kwargs):
            StatefulGEval.instances += 1

        def measure(self, test_case, **kwargs):
            entity = test_case.metadata["entity_id"]
            self.score = expected_by_entity[entity]
            self.reason = f"geval-{entity}"
            # 两个线程都写完实例状态后再返回：共享实例下先返回的线程会读到
            # 后返回线程写入的 score/reason（确定性串扰）；每次新建实例则互不影响。
            barrier.wait(timeout=5)
            return self.score

    class StatefulFaithfulness:
        instances = 0

        def __init__(self, *args, **kwargs):
            StatefulFaithfulness.instances += 1

        def measure(self, test_case, **kwargs):
            entity = test_case.metadata["entity_id"]
            self.score = expected_by_entity[entity]
            self.reason = f"faith-{entity}"
            barrier.wait(timeout=5)
            return self.score

    monkeypatch.setattr("extraction.deepeval_judge.GEval", StatefulGEval)
    monkeypatch.setattr("extraction.deepeval_judge.FaithfulnessMetric", StatefulFaithfulness)
    evaluator = build_deepeval_evaluator(object(), "fake-model")
    cases = [make_input("GSE1"), make_input("GSE2")]

    report = run_regression(cases, evaluator, tmp_path, max_concurrency=2, run_mode="input")

    assert [r.details.geval_score for r in report.results] == [0.9, 0.1]
    assert [r.details.faithfulness_score for r in report.results] == [0.9, 0.1]
    assert [r.details.geval_reason for r in report.results] == ["geval-GSE1", "geval-GSE2"]
    assert [r.details.faithfulness_reason for r in report.results] == [
        "faith-GSE1",
        "faith-GSE2",
    ]
    assert StatefulGEval.instances == 2
    assert StatefulFaithfulness.instances == 2


@pytest.mark.parametrize("name", ["initial", "v1.2", "baseline-2026-08-02", "with.dot"])
def test_validate_baseline_name_accepts_safe_names(name):
    assert validate_baseline_name(name) == name


@pytest.mark.parametrize(
    "name",
    ["", "   ", ".", "..", "a/b", "a\\b", "a\x00b", " leading", "trailing ", None, 123],
)
def test_validate_baseline_name_rejects_unsafe_names(name):
    with pytest.raises(ValueError, match="baseline name"):
        validate_baseline_name(name)


def test_save_baseline_rejects_unsafe_names_before_touching_filesystem(tmp_path):
    run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)

    with pytest.raises(ValueError, match="baseline name"):
        save_baseline(run, tmp_path, "../evil")
    assert not (tmp_path / ".sample_info_work" / "v2" / "baselines").exists()


def test_compare_baseline_missing_directory_raises_friendly_error(tmp_path):
    run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)
    missing = tmp_path / ".sample_info_work" / "v2" / "baselines" / "missing"

    with pytest.raises(ValueError, match="baseline not found") as exc_info:
        compare_baseline(run, missing)
    assert "save one with --save-baseline NAME first" in str(exc_info.value)


def test_compare_baseline_invalid_directory_raises_friendly_error(tmp_path):
    run = run_regression([make_input("GSE1")], ScoreEvaluator(0.9), tmp_path, max_concurrency=1)
    empty = tmp_path / "empty-dir"
    empty.mkdir()

    with pytest.raises(ValueError, match="missing manifest.json"):
        compare_baseline(run, empty)


def test_application_version_uses_installed_metadata_with_local_fallback(monkeypatch):
    from importlib.metadata import PackageNotFoundError

    from extraction import regression

    assert regression.APPLICATION_VERSION == application_version()

    def no_distribution(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(regression, "version", no_distribution)
    assert application_version() == "cellcurator-v2"


def test_build_e2e_cases_falls_back_to_legacy_top_level_paper_briefs():
    inputs = _e2e_inputs()
    gse_result = _e2e_gse_result()
    gse_result.paper_briefs = []  # 旧图快照：GSEResult 不带简报，只存在顶层键
    graph_result = {
        "gse_results": {"GSE1": gse_result},
        "facts": {},
        "paper_briefs": {"GSE1": [{"paper_id": "123", "brief": "paper brief"}]},
    }

    cases = build_e2e_cases(inputs, graph_result)

    relation = cases[2]
    assert relation.task_name == "extract_design_relationships"
    assert relation.evidence["paper_briefs"] == [{"paper_id": "123", "brief": "paper brief"}]
