from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from evaluate_sample_info import main
from extraction.deepeval_judge import MetricResult, build_deepeval_evaluator
from extraction.judge import JUDGE_TASKS, run_judge, write_judge_result


class FakeChatModel:
    def invoke(self, prompt):
        return AIMessage(content="model text")

    async def ainvoke(self, prompt):
        return AIMessage(content="model text")

    def with_structured_output(self, schema, include_raw=False):
        class Structured:
            def invoke(self, prompt):
                return schema(score=0.9, reason="structured result")

            async def ainvoke(self, prompt):
                return self.invoke(prompt)

        return Structured()


@pytest.fixture
def fake_evaluator(monkeypatch):
    evaluator = build_deepeval_evaluator(FakeChatModel(), "deepseek-v4-flash")
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(0.9, "semantic result"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "evidence result"),
    )
    return evaluator


def test_run_judge_uses_deepeval_and_keeps_artifact_path(tmp_path, fake_evaluator):
    result = run_judge(
        "extract_gsm_facts",
        "GSM1",
        {"title": "evidence"},
        {"Sampling time": "Baseline"},
        fake_evaluator,
        "deepseek-v4-flash",
    )
    path = write_judge_result(result, tmp_path / "out")
    assert result.task_name == "extract_gsm_facts"
    assert result.model == "deepseek-v4-flash"
    assert path.parts[-3:-1] == ("judge_results", "extract_gsm_facts")
    assert json.loads(path.read_text(encoding="utf-8"))["details"]["run_mode"] == "single"


@pytest.mark.parametrize("task_name", sorted(JUDGE_TASKS))
def test_run_judge_accepts_each_task_rubric(task_name, fake_evaluator):
    result = run_judge(
        task_name,
        "ENTITY1",
        {"title": "evidence"},
        {"status": "include"},
        fake_evaluator,
        "deepseek-v4-flash",
    )
    assert result.task_name == task_name


def test_run_judge_rejects_unknown_task(fake_evaluator):
    with pytest.raises(ValueError, match="unknown judge task"):
        run_judge(
            "unknown_task",
            "ENTITY1",
            {"title": "evidence"},
            {"status": "include"},
            fake_evaluator,
            "deepseek-v4-flash",
        )


def test_single_cli_does_not_reference_legacy_observability():
    legacy_package = "lang" + "fuse"
    assert legacy_package not in Path("evaluate_sample_info.py").read_text(encoding="utf-8").lower()


@pytest.mark.parametrize("missing", ("task_name", "entity_id", "evidence", "candidate_output"))
def test_single_cli_keeps_input_required_errors(tmp_path, missing):
    payload = {
        "task_name": "extract_gsm_facts",
        "entity_id": "GSM1",
        "evidence": {"title": "evidence"},
        "candidate_output": {"Sampling time": "Baseline"},
    }
    payload.pop(missing)
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=rf"input missing {missing}"):
        main(Namespace(input=str(input_path), output_dir=str(tmp_path / "out")))
