from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from extraction.models import (
    JudgeInput,
    JudgeMetricResult,
    JudgeResult,
    JudgeVerdict,
)
from extraction.regression import (
    load_regression_cases,
    run_regression,
    save_baseline,
    stable_input_hash,
    compare_baseline,
)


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
