"""DeepEval Judge compatibility facade and local result writer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .deepeval_judge import (
    DeepEvalEvaluator,
    JUDGE_TASKS,
    evaluate_judge_input,
)
from .models import JudgeInput, JudgeResult
from .prompts import judge_prompt


def run_judge(
    task_name: str,
    entity_id: str,
    evidence: Any,
    candidate_output: Any,
    evaluator: DeepEvalEvaluator,
    model_name: str,
    source_prompt_version: str = "unknown",
    run_mode: str = "single",
) -> JudgeResult:
    """Build one Judge input and evaluate it through the local DeepEval adapter."""
    if task_name not in evaluator.task_definitions:
        raise ValueError(f"unknown judge task: {task_name}")
    payload = JudgeInput(
        task_name=task_name,
        entity_id=entity_id,
        evidence=evidence,
        candidate_output=candidate_output,
        source_prompt_version=source_prompt_version,
    )
    result = evaluate_judge_input(payload, evaluator, run_mode=run_mode)
    return result.model_copy(update={"model": model_name})


def write_judge_result(result: JudgeResult, output_dir: Path) -> Path:
    """Write a local Judge artifact without touching production extraction output."""
    path = (
        output_dir
        / ".sample_info_work"
        / "v2"
        / "judge_results"
        / result.task_name
        / f"{result.entity_id}.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return path
