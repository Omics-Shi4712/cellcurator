from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

import evaluate_sample_info
from extraction.models import JudgeInput


def test_cli_parser_rejects_batch_and_input_together():
    with pytest.raises(SystemExit):
        evaluate_sample_info.parse_args(
            ["--input", "one.json", "--batch", "many.json", "--output-dir", "out"]
        )


def test_cli_parser_accepts_e2e_with_project_and_gse_ids():
    args = evaluate_sample_info.parse_args(
        [
            "--project",
            "data_projects/test",
            "--gse-ids",
            "GSE1",
            "GSE2",
            "--e2e",
            "--output-dir",
            "out",
        ]
    )

    assert args.e2e is True
    assert args.gse_ids == ["GSE1", "GSE2"]


@pytest.mark.parametrize(
    "argv",
    [
        ["--output-dir", "out"],
        ["--e2e", "--output-dir", "out"],
        ["--project", "project", "--output-dir", "out"],
        ["--batch", "many.json", "--project", "project", "--output-dir", "out"],
        [
            "--batch",
            "many.json",
            "--e2e",
            "--project",
            "project",
            "--output-dir",
            "out",
        ],
        [
            "--input",
            "one.json",
            "--project",
            "project",
            "--output-dir",
            "out",
        ],
        [
            "--batch",
            "many.json",
            "--save-baseline",
            "initial",
            "--baseline",
            "old",
            "--output-dir",
            "out",
        ],
    ],
)
def test_cli_parser_rejects_invalid_mode_combinations(argv):
    with pytest.raises(SystemExit):
        evaluate_sample_info.parse_args(argv)


def _fake_config():
    return SimpleNamespace(
        llm=SimpleNamespace(
            model="fake-model",
            base_url="http://fake",
            max_output_tokens=100,
        ),
        execution=SimpleNamespace(max_concurrency=1),
    )


def _valid_case() -> JudgeInput:
    return JudgeInput(
        task_name="extract_gsm_facts",
        entity_id="GSM1",
        evidence={"gsm_id": "GSM1", "title": "evidence"},
        candidate_output={"Sampling time": "Baseline"},
    )


@pytest.mark.parametrize("control", ["save", "compare"])
def test_batch_cli_dispatches_baseline_controls_and_review_is_success(
    tmp_path, monkeypatch, capsys, control
):
    cases = [_valid_case()]
    sentinel_run = object()
    report_path = tmp_path / "comparison.json"
    calls = {}

    monkeypatch.setattr(evaluate_sample_info, "load_config", _fake_config)
    monkeypatch.setattr(evaluate_sample_info, "create_chat_model", lambda settings: object())
    monkeypatch.setattr(
        evaluate_sample_info,
        "build_deepeval_evaluator",
        lambda model, model_name: SimpleNamespace(model_name=model_name),
    )
    monkeypatch.setattr(evaluate_sample_info, "load_regression_cases", lambda path: cases)

    def fake_run(input_cases, evaluator, output_dir, *, max_concurrency, run_mode):
        calls["run"] = (input_cases, output_dir, max_concurrency, run_mode)
        return sentinel_run

    monkeypatch.setattr(evaluate_sample_info, "run_regression", fake_run)
    monkeypatch.setattr(
        evaluate_sample_info,
        "save_baseline",
        lambda run, output_dir, name: calls.update(
            save=(run, output_dir, name)
        )
        or tmp_path / "baseline",
    )
    monkeypatch.setattr(
        evaluate_sample_info,
        "compare_baseline",
        lambda run, baseline_dir: calls.update(
            compare=(run, baseline_dir)
        )
        or SimpleNamespace(status="review_required", report_path=report_path),
    )

    option = "--save-baseline" if control == "save" else "--baseline"
    args = evaluate_sample_info.parse_args(
        [
            "--batch",
            "many.json",
            option,
            "initial",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )

    assert evaluate_sample_info.main(args) == 0
    assert calls["run"] == (
        cases,
        (tmp_path / "out").resolve(),
        1,
        "input",
    )
    if control == "save":
        assert calls["save"] == (
            sentinel_run,
            (tmp_path / "out").resolve(),
            "initial",
        )
        assert "compare" not in calls
    else:
        assert calls["compare"] == (
            sentinel_run,
            (tmp_path / "out").resolve()
            / ".sample_info_work"
            / "v2"
            / "baselines"
            / "initial",
        )
        assert "review_required" in capsys.readouterr().out


def test_single_cli_namespace_remains_compatible(tmp_path, monkeypatch):
    input_path = tmp_path / "input.json"
    input_path.write_text(
        json.dumps(
            {
                "task_name": "extract_gsm_facts",
                "entity_id": "GSM1",
                "evidence": {"title": "evidence"},
                "candidate_output": {"Sampling time": "Baseline"},
            }
        ),
        encoding="utf-8",
    )
    result = SimpleNamespace(
        task_name="extract_gsm_facts",
        entity_id="GSM1",
        model="fake-model",
        verdict=SimpleNamespace(model_dump=lambda mode="json": {"verdict": "pass"}),
        details=SimpleNamespace(
            run_mode="single",
            model_dump=lambda mode="json": {"run_mode": "single"},
        ),
    )

    monkeypatch.setattr(evaluate_sample_info, "load_config", _fake_config)
    monkeypatch.setattr(evaluate_sample_info, "create_chat_model", lambda settings: object())
    monkeypatch.setattr(
        evaluate_sample_info,
        "build_deepeval_evaluator",
        lambda model, model_name: object(),
    )
    monkeypatch.setattr(evaluate_sample_info, "run_judge", lambda *args: result)
    monkeypatch.setattr(
        evaluate_sample_info,
        "write_judge_result",
        lambda result, output_dir: output_dir / "result.json",
    )

    assert evaluate_sample_info.main(
        Namespace(input=str(input_path), output_dir=str(tmp_path / "out"))
    ) == 0
    assert (tmp_path / "out" / "execution_report.json").exists()

