"""Local batch regression runs and explicit baseline comparison."""

from __future__ import annotations

import hashlib
import json
import platform
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Sequence

from .deepeval_judge import (
    FAITHFULNESS_WEIGHT,
    GEVAL_WEIGHT,
    PASS_SCORE_THRESHOLD,
    TASK_DEFINITIONS,
)
from typing import Protocol


class DeepEvalEvaluator(Protocol):
    model_name: str

    def evaluate(self, case: JudgeInput, *, run_mode: str = "input") -> JudgeResult: ...
from .models import JudgeInput, JudgeMetricResult, JudgeResult, JudgeVerdict


def _dump(value: Any) -> Any:
    return value.model_dump(mode="json", by_alias=True) if hasattr(value, "model_dump") else value


def stable_input_hash(value: JudgeInput) -> str:
    raw = json.dumps(_dump(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_regression_cases(path: Path) -> list[JudgeInput]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    items = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError("cases must be a list")
    result: list[JudgeInput] = []
    seen: set[tuple[str, str]] = set()
    required = {"task_name", "entity_id", "evidence", "candidate_output"}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("each case must be an object")
        missing = required - item.keys()
        if missing:
            raise ValueError(f"missing required keys: {', '.join(sorted(missing))}")
        task = item["task_name"]
        if task not in TASK_DEFINITIONS:
            raise ValueError(f"unknown task_name: {task}")
        key = (task, item["entity_id"])
        if key in seen:
            raise ValueError(f"duplicate case ID: {task}/{item['entity_id']}")
        seen.add(key)
        result.append(JudgeInput.model_validate(item))
    return result


@dataclass
class RegressionSummary:
    total_cases: int
    average_score: float | None
    average_geval_score: float | None
    average_faithfulness_score: float | None
    verdict_counts: dict[str, int]
    uncertain_cases: int
    human_review_cases: int
    deterministic_finding_counts: dict[str, int]
    errors: list[str] = field(default_factory=list)


@dataclass
class RegressionRun:
    run_id: str
    cases: list[JudgeInput]
    results: list[JudgeResult]
    summary: RegressionSummary
    artifact_dir: Path


@dataclass
class RegressionComparison:
    status: str
    baseline_name: str
    average_score_delta: float | None
    dropped_cases: list[str]
    new_cases: list[str]
    missing_cases: list[str]
    changed_input_cases: list[str]
    finding_delta: dict[str, int]
    human_review_delta: int
    report_path: Path


def _average(values: list[float | None]) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _summary(results: list[JudgeResult], errors: list[str]) -> RegressionSummary:
    verdicts = Counter(r.verdict.verdict for r in results)
    findings = Counter(f.get("type", f.get("code", "unknown")) for r in results for f in r.details.deterministic_findings)
    return RegressionSummary(len(results), _average([r.details.combined_score for r in results]),
        _average([r.details.geval_score for r in results]), _average([r.details.faithfulness_score for r in results]),
        dict(verdicts), verdicts.get("uncertain", 0), sum(r.verdict.needs_human_review for r in results),
        dict(findings), errors)


def run_regression(cases: Sequence[JudgeInput], evaluator: DeepEvalEvaluator, output_dir: Path, *, max_concurrency: int, run_mode: str = "input") -> RegressionRun:
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    cases = list(cases)
    errors: list[str] = []
    def execute(case: JudgeInput) -> JudgeResult:
        try:
            return evaluator.evaluate(case, run_mode=run_mode)
        except Exception as exc:
            errors.append(f"{case.task_name}/{case.entity_id}: {exc}")
            return JudgeResult(task_name=case.task_name, entity_id=case.entity_id,
                verdict=JudgeVerdict(verdict="uncertain", score=None, reasons=["evaluator error"], error_tags=["model_error"], needs_human_review=True),
                rubric_version=case.rubric_version, model=getattr(evaluator, "model_name", "unknown"),
                judge_prompt_version="unknown", details=JudgeMetricResult(deepeval_version="unknown", run_mode=run_mode, input_hash=stable_input_hash(case)), input_snapshot=case)
    with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
        results = list(pool.map(execute, cases))
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
    artifact = Path(output_dir) / ".sample_info_work" / "v2" / "regression_runs" / run_id
    artifact.mkdir(parents=True, exist_ok=False)
    summary = _summary(results, errors)
    (artifact / "cases.json").write_text(json.dumps([_dump(c) for c in cases], ensure_ascii=False, indent=2), encoding="utf-8")
    (artifact / "results.json").write_text(json.dumps([_dump(r) for r in results], ensure_ascii=False, indent=2), encoding="utf-8")
    report = asdict(summary) | {"run_id": run_id, "total_cases": summary.total_cases, "result_paths": [f"results.json#{i}" for i in range(len(results))]}
    (artifact / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (artifact / "summary.md").write_text("# Regression summary\n\n" + "\n".join(f"- {k}: {v}" for k, v in report.items()), encoding="utf-8")
    return RegressionRun(run_id, cases, results, summary, artifact)


def save_baseline(run: RegressionRun, output_dir: Path, name: str) -> Path:
    directory = Path(output_dir) / ".sample_info_work" / "v2" / "baselines" / name
    if directory.exists():
        raise FileExistsError("baseline already exists")
    directory.mkdir(parents=True)
    manifest = {"name": name, "run_id": run.run_id, "created_at": datetime.now(UTC).isoformat(), "python_version": platform.python_version(), "project_version": "unknown", "deepeval_version": "unknown", "model_name": run.results[0].model if run.results else "unknown", "rubric_version": "v1", "evaluation_steps_version": "v1", "input_manifest_hash": hashlib.sha256(json.dumps([stable_input_hash(c) for c in run.cases]).encode()).hexdigest(), "metric_weights": {"geval": GEVAL_WEIGHT, "faithfulness": FAITHFULNESS_WEIGHT}, "score_thresholds": {"pass": PASS_SCORE_THRESHOLD}, "comparison_threshold": 0.10}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (directory / "results.json").write_text(json.dumps([_dump(r) for r in run.results], ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "summary.md").write_text((run.artifact_dir / "summary.md").read_text(encoding="utf-8"), encoding="utf-8")
    return directory


def compare_baseline(run: RegressionRun, baseline_dir: Path) -> RegressionComparison:
    base = Path(baseline_dir)
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    old = [JudgeResult.model_validate(x) for x in json.loads((base / "results.json").read_text(encoding="utf-8"))]
    key = lambda r: f"{r.task_name}/{r.entity_id}"
    old_map, new_map = {key(r): r for r in old}, {key(r): r for r in run.results}
    new_cases = sorted(set(new_map) - set(old_map)); missing = sorted(set(old_map) - set(new_map))
    changed = sorted(k for k in set(old_map) & set(new_map) if old_map[k].details.input_hash != new_map[k].details.input_hash)
    threshold = float(manifest.get("comparison_threshold", .10))
    dropped = sorted(k for k in set(old_map) & set(new_map) if old_map[k].details.combined_score is not None and new_map[k].details.combined_score is not None and old_map[k].details.combined_score - new_map[k].details.combined_score > threshold)
    old_find = Counter(f.get("type", f.get("code", "unknown")) for r in old for f in r.details.deterministic_findings)
    new_find = Counter(f.get("type", f.get("code", "unknown")) for r in run.results for f in r.details.deterministic_findings)
    finding_delta = {k: new_find[k] - old_find[k] for k in sorted(set(old_find) | set(new_find)) if new_find[k] != old_find[k]}
    delta = (run.summary.average_score - _average([r.details.combined_score for r in old])) if run.summary.average_score is not None else None
    human_delta = run.summary.human_review_cases - sum(r.verdict.needs_human_review for r in old)
    status = "review_required" if any((delta is not None and delta < -threshold, dropped, new_cases, missing, changed, finding_delta, human_delta)) else "no_material_regression"
    report_path = run.artifact_dir / "baseline_comparison.json"
    comparison = RegressionComparison(status, manifest["name"], delta, dropped, new_cases, missing, changed, finding_delta, human_delta, report_path)
    report_path.write_text(json.dumps(asdict(comparison), default=str, indent=2), encoding="utf-8")
    return comparison
