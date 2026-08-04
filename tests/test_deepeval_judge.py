from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from extraction.deepeval_judge import (
    MetricResult,
    OpenAICompatibleDeepEvalLLM,
    build_deepeval_evaluator,
    deterministic_findings,
    evaluate_judge_input,
    run_faithfulness,
    run_geval,
    serialize_evaluation_value,
)
from extraction.models import JudgeInput


class ScoreReason(BaseModel):
    score: float
    reason: str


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
def fake_chat_model():
    return FakeChatModel()


@pytest.fixture
def fake_evaluator(fake_chat_model):
    return build_deepeval_evaluator(fake_chat_model)


def make_judge_input(**overrides: Any) -> JudgeInput:
    values = {
        "task_name": "extract_gsm_facts",
        "entity_id": "GSM1",
        "evidence": {
            "gsm_id": "GSM1",
            "Sampling time": "Baseline",
            "Technology": "10x Genomics",
        },
        "candidate_output": {
            "Sampling time": "Baseline",
            "Sampling location": "Cell culture",
            "Sampling location category": "cell culture",
            "Sampling cell": "A549",
            "Cell sorting": "unknown: GSM metadata does not say",
            "Number of cells in the sample": "unknown: current GSM does not provide it",
            "Technology": "10x Genomics",
            "Age": "unknown: cell line has no donor age",
            "Sequencing method": "scRNA-seq",
        },
        "rubric_version": "v1",
        "source_prompt_version": "prompt-v1",
    }
    values.update(overrides)
    return JudgeInput.model_validate(values)


def test_serialize_evaluation_value_is_stable():
    assert serialize_evaluation_value({"b": 1, "a": [2, 3]}) == '{"a":[2,3],"b":1}'


def test_custom_deepeval_model_supports_text_and_schema(fake_chat_model):
    model = OpenAICompatibleDeepEvalLLM(fake_chat_model, "deepseek-v4-flash")
    assert model.get_model_name() == "deepseek-v4-flash"
    assert model.generate("hello") == "model text"
    assert model.generate("judge", schema=ScoreReason).score == 0.9


@pytest.mark.asyncio
async def test_custom_deepeval_model_supports_async_text_and_schema(fake_chat_model):
    model = OpenAICompatibleDeepEvalLLM(fake_chat_model, "deepseek-v4-flash")
    assert await model.a_generate("hello") == "model text"
    assert (await model.a_generate("judge", schema=ScoreReason)).reason == "structured result"


def test_structured_output_requests_json_schema_and_parses_json_text():
    """适配器显式选择 json_schema，并把 AIMessage 的 JSON 文本解析进 schema。"""
    class RecordingModel:
        def __init__(self):
            self.calls = []

        def with_structured_output(self, schema, method=None):
            self.calls.append((schema, method))

            class Runnable:
                def invoke(inner, prompt):
                    return AIMessage(content='{"score": 0.7, "reason": "json text"}')

                async def ainvoke(inner, prompt):
                    return AIMessage(content='{"score": 0.6, "reason": "async json text"}')

            return Runnable()

    chat_model = RecordingModel()
    model = OpenAICompatibleDeepEvalLLM(chat_model, "deepseek-v4-flash")

    assert model.generate("judge", schema=ScoreReason) == ScoreReason(
        score=0.7, reason="json text"
    )
    assert chat_model.calls == [(ScoreReason, "json_schema")]


@pytest.mark.asyncio
async def test_structured_output_async_path_also_requests_json_schema():
    """a_generate 同样显式选择 json_schema 并解析 JSON 文本。"""
    class RecordingModel:
        def __init__(self):
            self.calls = []

        def with_structured_output(self, schema, method=None):
            self.calls.append((schema, method))

            class Runnable:
                async def ainvoke(inner, prompt):
                    return AIMessage(content='{"score": 0.6, "reason": "async json text"}')

            return Runnable()

    chat_model = RecordingModel()
    model = OpenAICompatibleDeepEvalLLM(chat_model, "deepseek-v4-flash")

    assert (await model.a_generate("judge", schema=ScoreReason)).reason == "async json text"
    assert chat_model.calls == [(ScoreReason, "json_schema")]


def test_structured_output_falls_back_when_runnable_rejects_method_kwarg():
    """不接受 method 关键字的旧 runnable/测试替身回退到提供方默认行为。"""
    class LegacyModel:
        def __init__(self):
            self.calls = []

        def with_structured_output(self, schema):
            self.calls.append(schema)

            class Runnable:
                def invoke(inner, prompt):
                    return AIMessage(content='{"score": 0.5, "reason": "legacy fallback"}')

            return Runnable()

    chat_model = LegacyModel()
    model = OpenAICompatibleDeepEvalLLM(chat_model, "deepseek-v4-flash")

    assert model.generate("judge", schema=ScoreReason) == ScoreReason(
        score=0.5, reason="legacy fallback"
    )
    assert chat_model.calls == [ScoreReason]


def test_structured_output_without_schema_never_calls_with_structured_output():
    """纯文本路径不经过结构化输出，直接使用底层 runnable。"""
    class RecordingModel:
        def __init__(self):
            self.calls = []

        def invoke(self, prompt):
            return AIMessage(content="plain text")

        def with_structured_output(self, schema, method=None):
            self.calls.append(("structured", schema, method))

            class Runnable:
                def invoke(inner, prompt):
                    return AIMessage(content="plain text")

            return Runnable()

    chat_model = RecordingModel()
    model = OpenAICompatibleDeepEvalLLM(chat_model, "deepseek-v4-flash")

    assert model.generate("hello") == "plain text"
    assert chat_model.calls == []


def test_build_deepeval_evaluator_has_four_task_rubrics(fake_evaluator):
    assert set(fake_evaluator.task_definitions) == {
        "discover_experiment_designs",
        "assign_gsms_to_designs",
        "extract_design_relationships",
        "extract_gsm_facts",
    }


def test_evaluate_judge_input_combines_scores_and_preserves_reasons(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(0.9, "semantically sound"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"),
    )
    result = evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert result.verdict.score == pytest.approx(0.87)
    assert result.verdict.verdict == "pass"
    assert result.details.geval_reason == "semantically sound"
    assert result.details.faithfulness_reason == "supported by evidence"
    assert result.details.combined_score == pytest.approx(0.87)
    assert result.input_snapshot == make_judge_input()


def test_score_disagreement_is_uncertain(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(0.95, "strong semantics"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.50, "weak support"),
    )
    result = evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert result.verdict.verdict == "uncertain"
    assert "metric_disagreement" in result.verdict.error_tags
    assert result.verdict.needs_human_review is True


def test_metric_exception_is_uncertain_without_inventing_score(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("offline metric failure")),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"),
    )
    result = evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert result.verdict.verdict == "uncertain"
    assert result.verdict.score is None
    assert "model_error" in result.verdict.error_tags
    assert result.details.faithfulness_score == 0.8
    assert result.details.geval_score is None


def test_empty_evidence_is_uncertain(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(0.9, "semantically sound"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.9, "supported by evidence"),
    )
    result = evaluate_judge_input(make_judge_input(evidence={}), fake_evaluator)
    assert result.verdict.verdict == "uncertain"
    assert "insufficient_evidence" in result.verdict.error_tags


def test_severe_deterministic_violation_forces_fail(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(0.95, "semantically sound"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.95, "supported by evidence"),
    )
    result = evaluate_judge_input(
        make_judge_input(candidate_output={"Sampling time": "Baseline"}),
        fake_evaluator,
    )
    assert result.verdict.verdict == "fail"
    assert result.verdict.score == pytest.approx(0.95)
    assert any(item["severity"] == "severe" for item in result.details.deterministic_findings)


def test_neither_metric_score_is_none(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(None, "metric unavailable"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(None, "metric unavailable"),
    )
    result = evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert result.verdict.verdict == "uncertain"
    assert result.verdict.score is None
    assert result.details.combined_score is None


def test_minor_deterministic_finding_prevents_pass(monkeypatch, fake_evaluator):
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_geval",
        lambda *args, **kwargs: MetricResult(0.95, "semantically sound"),
    )
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.95, "supported by evidence"),
    )
    result = evaluate_judge_input(
        make_judge_input(evidence={"gsm_id": "GSM1"}),
        fake_evaluator,
    )
    assert result.verdict.verdict == "partial"
    assert "insufficient_evidence" in result.verdict.error_tags


def test_deterministic_findings_validate_assignment_coverage_and_duplicates():
    findings = deterministic_findings(
        "assign_gsms_to_designs",
        {"gsm_ids": ["GSM1", "GSM2"]},
        {
            "design_assignments": [{"design_key": "D1", "gsm_ids": ["GSM1", "GSM1"]}],
            "unassigned_gsms": [],
        },
    )
    tags = {item["tag"] for item in findings}
    assert "duplicate_sample_id" in tags
    assert "omitted_sample_id" in tags


def test_deterministic_findings_require_reasons_for_unknown_values():
    findings = deterministic_findings(
        "extract_gsm_facts",
        {"gsm_id": "GSM1"},
        {
            "Sampling time": "unknown",
            "Sampling location": "Cell culture",
            "Sampling location category": "cell culture",
            "Sampling cell": "A549",
            "Cell sorting": "unknown: not stated",
            "Number of cells in the sample": "unknown: not stated",
            "Technology": "10x Genomics",
            "Age": "unknown: not applicable",
            "Sequencing method": "scRNA-seq",
        },
    )
    assert any(item["tag"] == "unknown_without_reason" for item in findings)
    assert all(item["severity"] in {"minor", "severe"} for item in findings)


@pytest.mark.parametrize(
    ("task_name", "candidate_output"),
    [
        (
            "discover_experiment_designs",
            {"gse_summary": "summary", "designs": []},
        ),
        (
            "assign_gsms_to_designs",
            {"design_assignments": [], "unassigned_gsms": []},
        ),
        ("extract_design_relationships", {"records": []}),
        (
            "extract_gsm_facts",
            {
                "Sampling time": "Baseline",
                "Sampling location": "Cell culture",
                "Sampling location category": "cell culture",
                "Sampling cell": "A549",
                "Cell sorting": "unknown: not stated",
                "Number of cells in the sample": "unknown: not stated",
                "Technology": "10x Genomics",
                "Age": "unknown: not applicable",
                "Sequencing method": "scRNA-seq",
            },
        ),
    ],
)
def test_deterministic_findings_accept_task_top_level_shapes(task_name, candidate_output):
    findings = deterministic_findings(task_name, {"gsm_id": "GSM1"}, candidate_output)
    assert not any(item["tag"] == "invalid_top_level_shape" for item in findings)
    assert not any(item["tag"] == "missing_required_field" for item in findings)


def test_metric_wrappers_use_local_only_measure_flag():
    class FakeMetric:
        score = 0.81
        reason = "fake reason"

        def __init__(self):
            self.calls = []

        def measure(self, test_case, **kwargs):
            self.calls.append((test_case, kwargs))
            return self.score

    metric = FakeMetric()
    test_case = object()
    assert run_geval(metric, test_case) == MetricResult(0.81, "fake reason")
    assert run_faithfulness(metric, test_case) == MetricResult(0.81, "fake reason")
    assert metric.calls == [
        (test_case, {"_log_metric_to_confident": False}),
        (test_case, {"_log_metric_to_confident": False}),
    ]


def test_evaluator_metric_calls_are_local_only(monkeypatch):
    """Full evaluator path never logs metric results to Confident AI."""
    recorded: list[tuple[str, dict]] = []

    class FakeGEval:
        score = 0.9
        reason = "semantic result"

        def __init__(self, *args, **kwargs):
            pass

        def measure(self, test_case, **kwargs):
            recorded.append(("GEval", kwargs))
            return self.score

    class FakeFaithfulnessMetric:
        score = 0.8
        reason = "evidence result"

        def __init__(self, *args, **kwargs):
            pass

        def measure(self, test_case, **kwargs):
            recorded.append(("FaithfulnessMetric", kwargs))
            return self.score

    monkeypatch.setattr("extraction.deepeval_judge.GEval", FakeGEval)
    monkeypatch.setattr("extraction.deepeval_judge.FaithfulnessMetric", FakeFaithfulnessMetric)
    evaluator = build_deepeval_evaluator(FakeChatModel(), "deepseek-v4-flash")
    result = evaluate_judge_input(make_judge_input(), evaluator)
    assert result.verdict.verdict == "pass"
    assert recorded == [
        ("GEval", {"_log_metric_to_confident": False}),
        ("FaithfulnessMetric", {"_log_metric_to_confident": False}),
    ]


def test_evaluator_instantiates_fresh_metrics_per_evaluate_call(monkeypatch):
    """每次 evaluate 调用都新建 GEval/FaithfulnessMetric 实例，杜绝并发串扰。"""
    created = {"GEval": 0, "FaithfulnessMetric": 0}

    class FakeGEval:
        score = 0.9
        reason = "semantic result"

        def __init__(self, *args, **kwargs):
            created["GEval"] += 1

        def measure(self, test_case, **kwargs):
            return self.score

    class FakeFaithfulnessMetric:
        score = 0.8
        reason = "evidence result"

        def __init__(self, *args, **kwargs):
            created["FaithfulnessMetric"] += 1

        def measure(self, test_case, **kwargs):
            return self.score

    monkeypatch.setattr("extraction.deepeval_judge.GEval", FakeGEval)
    monkeypatch.setattr("extraction.deepeval_judge.FaithfulnessMetric", FakeFaithfulnessMetric)
    evaluator = build_deepeval_evaluator(FakeChatModel(), "deepseek-v4-flash")
    evaluate_judge_input(make_judge_input(entity_id="GSE1"), evaluator)
    evaluate_judge_input(make_judge_input(entity_id="GSE2"), evaluator)
    assert created == {"GEval": 2, "FaithfulnessMetric": 2}


def test_importing_evaluator_after_fixture_keeps_privacy_env(monkeypatch):
    """The privacy env values set by the fixture survive importing the evaluator."""
    import importlib
    import os

    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "true")
    monkeypatch.setenv("ERROR_REPORTING", "false")
    importlib.reload(importlib.import_module("extraction.deepeval_judge"))
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "true"
    assert os.environ["ERROR_REPORTING"] == "false"


def test_importing_evaluator_overrides_conflicting_privacy_env(monkeypatch):
    """A hostile inherited environment is corrected when the evaluator is imported."""
    import importlib
    import os

    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "false")
    monkeypatch.setenv("ERROR_REPORTING", "true")
    importlib.reload(importlib.import_module("extraction.deepeval_judge"))
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "true"
    assert os.environ["ERROR_REPORTING"] == "false"


def test_evaluate_default_language_uses_chinese_input(monkeypatch, fake_evaluator):
    captured = {}

    def fake_geval(metric, test_case):
        captured["input"] = test_case.input
        return MetricResult(0.9, "semantically sound")

    monkeypatch.setattr("extraction.deepeval_judge.run_geval", fake_geval)
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"),
    )
    evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert "评测任务" in captured["input"]
    assert "评测标准" in captured["input"]


def test_evaluate_language_en_uses_english_input_and_rubric(monkeypatch, fake_chat_model):
    captured = {}

    def fake_geval(metric, test_case):
        captured["input"] = test_case.input
        return MetricResult(0.9, "semantically sound")

    monkeypatch.setattr("extraction.deepeval_judge.run_geval", fake_geval)
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"),
    )
    evaluator = build_deepeval_evaluator(fake_chat_model, language="en")
    result = evaluate_judge_input(make_judge_input(), evaluator)
    assert "Evaluation task" in captured["input"]
    assert "Evaluation criteria" in captured["input"]
    assert "unit conversion" in evaluator.task_definitions["extract_gsm_facts"].criteria
    assert result.verdict.verdict == "pass"
