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
    if control == "compare":
        # 生产路径要求基线目录已存在（缺失时给出友好错误，见
        # test_batch_cli_missing_baseline_raises_friendly_error）。
        baseline_dir = (
            (tmp_path / "out").resolve() / ".sample_info_work" / "v2" / "baselines" / "initial"
        )
        baseline_dir.mkdir(parents=True)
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


@pytest.mark.parametrize("flag", ["--save-baseline", "--baseline"])
def test_cli_parser_rejects_baseline_flags_in_single_mode(flag):
    """单模式只接受 --input，基线标志不再被静默忽略。"""
    with pytest.raises(SystemExit):
        evaluate_sample_info.parse_args(
            ["--input", "one.json", flag, "initial", "--output-dir", "out"]
        )


@pytest.mark.parametrize(
    "name",
    ["../evil", "a/b", "a\\b", "a\x00b", "..", ".", "initial ", " initial", ""],
)
def test_cli_parser_rejects_unsafe_baseline_names(name):
    """基线名先校验再落盘，路径穿越与非法路径组件在解析期即被拒绝。"""
    with pytest.raises(SystemExit):
        evaluate_sample_info.parse_args(
            ["--batch", "many.json", "--save-baseline", name, "--output-dir", "out"]
        )


def test_batch_cli_missing_baseline_raises_friendly_error(tmp_path, monkeypatch):
    """缺失基线给出可执行的友好错误，而不是裸 FileNotFoundError。"""
    cases = [_valid_case()]

    monkeypatch.setattr(evaluate_sample_info, "load_config", _fake_config)
    monkeypatch.setattr(evaluate_sample_info, "create_chat_model", lambda settings: object())
    monkeypatch.setattr(
        evaluate_sample_info,
        "build_deepeval_evaluator",
        lambda model, model_name: SimpleNamespace(model_name=model_name),
    )
    monkeypatch.setattr(evaluate_sample_info, "load_regression_cases", lambda path: cases)
    monkeypatch.setattr(evaluate_sample_info, "run_regression", lambda *args, **kwargs: object())

    args = evaluate_sample_info.parse_args(
        [
            "--batch",
            "many.json",
            "--baseline",
            "initial",
            "--output-dir",
            str(tmp_path / "out"),
        ]
    )

    with pytest.raises(ValueError, match="baseline not found") as exc_info:
        evaluate_sample_info.main(args)
    assert "run with --save-baseline initial first" in str(exc_info.value)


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


def test_cli_parser_accepts_audit_table_with_project_and_language():
    args = evaluate_sample_info.parse_args(
        ["--audit-table", "table.csv", "--project", "data_projects/test",
         "--language", "en", "--output-dir", "out"]
    )
    assert args.audit_table == "table.csv"
    assert args.language == "en"


@pytest.mark.parametrize(
    "argv",
    [
        ["--audit-table", "table.csv", "--output-dir", "out"],  # 缺 --project
        ["--audit-table", "t.csv", "--project", "p", "--gse-ids", "GSE1", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--save-baseline", "b", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--baseline", "b", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--batch", "many.json", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--e2e", "--output-dir", "out"],
        ["--audit-table", "t.csv", "--project", "p", "--input", "one.json", "--output-dir", "out"],
        ["--e2e", "--project", "p", "--language", "zh", "--output-dir", "out"],  # language 仅 audit
    ],
)
def test_cli_parser_rejects_invalid_audit_table_combinations(argv):
    with pytest.raises(SystemExit):
        evaluate_sample_info.parse_args(argv)


def test_audit_table_cli_dispatches_and_prints_report(tmp_path, monkeypatch, capsys):
    table = tmp_path / "sample_info.csv"
    table.write_text(
        "Source dataset,Experiment design ID,Sample ID,Sampling time\nGSE1,GSE1_D1,GSM1,Day 7\n",
        encoding="utf-8",
    )
    report_path = tmp_path / ".sample_info_work" / "v2" / "cell_audit" / "report.json"
    calls = {}

    monkeypatch.setattr(evaluate_sample_info, "load_config", _fake_config)
    monkeypatch.setattr(evaluate_sample_info, "create_chat_model", lambda settings: object())
    monkeypatch.setattr(
        evaluate_sample_info, "OpenAICompatibleDeepEvalLLM",
        lambda model, model_name: SimpleNamespace(model_name=model_name),
    )
    monkeypatch.setattr(evaluate_sample_info, "load_extraction_inputs", lambda cache, ids: ids)
    monkeypatch.setattr(
        evaluate_sample_info,
        "run_cell_audit",
        lambda rows, inputs, llm, *, output_dir, model_name, max_concurrency, language, paper_briefs: calls.update(
            rows=rows, inputs=inputs, llm=llm, output_dir=output_dir, model_name=model_name,
            max_concurrency=max_concurrency, language=language, paper_briefs=paper_briefs,
        ) or report_path,
    )

    args = evaluate_sample_info.parse_args(
        ["--audit-table", str(table), "--project", "data_projects/test", "--output-dir", str(tmp_path / "out")]
    )
    assert evaluate_sample_info.main(args) == 0
    assert calls["rows"] == [{"Source dataset": "GSE1", "Experiment design ID": "GSE1_D1",
                              "Sample ID": "GSM1", "Sampling time": "Day 7"}]
    assert calls["inputs"] == ["GSE1"]
    assert calls["model_name"] == "fake-model"
    assert calls["language"] == "en"
    assert calls["paper_briefs"] is None
    assert "report.json" in capsys.readouterr().out

