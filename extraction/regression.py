"""Local batch regression runs and explicit baseline comparison."""

from __future__ import annotations

import hashlib
import json
import platform
import uuid
from importlib.metadata import PackageNotFoundError, version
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
    PASS_FAITHFULNESS_THRESHOLD,
    PARTIAL_SCORE_THRESHOLD,
    DISAGREEMENT_THRESHOLD,
    TASK_DEFINITIONS,
)
from typing import Protocol


class DeepEvalEvaluator(Protocol):
    model_name: str

    def evaluate(self, case: JudgeInput, *, run_mode: str = "input") -> JudgeResult: ...
from .models import JudgeInput, JudgeMetricResult, JudgeResult, JudgeVerdict
from .inputs import ExtractionInputs
# 证据边界助手（card/gse_context）与 FACT_FIELDS 是抽取与端到端 Judge 共用的
# 唯一事实来源，故意保持公开复用而不是复制逻辑。
from .pipeline import FACT_FIELDS, GSEResult, card, gse_context


def application_version() -> str:
    """Return the installed distribution version, or a stable local fallback."""
    try:
        return version("cellcurator-scct")
    except PackageNotFoundError:
        return "cellcurator-v2"


APPLICATION_VERSION = application_version()


_BASELINE_NAME_FORBIDDEN_CHARS = ("/", "\\", "\x00")


def validate_baseline_name(name: str) -> str:
    """Validate a user-supplied baseline name before it reaches the filesystem."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("baseline name must be a non-empty string")
    if name.strip() != name or name in {".", ".."} or any(ch in name for ch in _BASELINE_NAME_FORBIDDEN_CHARS):
        raise ValueError(f"invalid baseline name: {name!r}")
    return name


def build_e2e_cases(inputs: ExtractionInputs, graph_result: dict[str, Any]) -> list[JudgeInput]:
    """Turn one extraction graph snapshot into replayable, bounded Judge cases."""
    cases: list[JudgeInput] = []
    gse_results = graph_result.get("gse_results", {})
    facts = graph_result.get("facts", {})
    # 生产路径把压缩简报放在 GSEResult 上；兼容旧版顶层 graph 键，仅在结果缺失时回退。
    legacy_papers = graph_result.get("paper_briefs") or {}
    for gse in inputs.gse_ids:
        context = gse_context(gse, inputs.gse_cache[gse])
        gsm_ids = list(inputs.official_gsms.get(gse, ()))
        cards = [card(gsm, inputs.gsm_cache[gsm]) for gsm in gsm_ids]
        result: GSEResult = gse_results[gse]
        designs = [{k: v for k, v in d.design.items() if k != "members"} for d in result.designs]
        cases.append(JudgeInput(task_name="discover_experiment_designs", entity_id=gse,
            evidence={"gse": context, "gsms": cards},
            candidate_output={"gse_summary": result.gse_summary, "designs": designs},
            source_prompt_version=APPLICATION_VERSION))
        cases.append(JudgeInput(task_name="assign_gsms_to_designs", entity_id=gse,
            evidence={"gse": context, "designs": designs, "gsms": cards},
            candidate_output={"design_assignments": [{"design_key": d.design["design_key"], "gsm_ids": d.members} for d in result.designs],
                              "unassigned_gsms": result.unassigned}, source_prompt_version=APPLICATION_VERSION))
        for d in result.designs:
            members = list(d.members)
            evidence = {"gse": context, "design": {k: v for k, v in d.design.items() if k != "members"},
                        "member_gsms": [card(gsm, inputs.gsm_cache[gsm]) for gsm in members]}
            briefs = result.paper_briefs or legacy_papers.get(gse)
            if briefs: evidence["paper_briefs"] = briefs
            cases.append(JudgeInput(task_name="extract_design_relationships", entity_id=f"{gse}/{d.design['design_id']}",
                evidence=evidence, candidate_output={"records": list(d.relations.values())}, source_prompt_version=APPLICATION_VERSION))
    for gsm in (gsm for gse in inputs.gse_ids for gsm in inputs.official_gsms.get(gse, ())):
        fact = facts.get(gsm)
        if fact is None or isinstance(fact, Exception): continue
        cases.append(JudgeInput(task_name="extract_gsm_facts", entity_id=gsm,
            evidence=card(gsm, inputs.gsm_cache[gsm], FACT_FIELDS),
            candidate_output=_dump(fact), source_prompt_version=APPLICATION_VERSION))
    return cases


def _dump(value: Any) -> Any:
    return value.model_dump(mode="json", by_alias=True) if hasattr(value, "model_dump") else value


def _canonical_json(value: Any) -> str:
    return json.dumps(_dump(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def stable_input_hash(value: JudgeInput) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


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
    findings = Counter(f.get("tag", "unknown") for r in results for f in r.details.deterministic_findings)
    return RegressionSummary(len(results), _average([r.details.combined_score for r in results]),
        _average([r.details.geval_score for r in results]), _average([r.details.faithfulness_score for r in results]),
        dict(verdicts), verdicts.get("uncertain", 0), sum(r.verdict.needs_human_review for r in results),
        dict(findings), errors)


def run_regression(cases: Sequence[JudgeInput], evaluator: DeepEvalEvaluator, output_dir: Path, *, max_concurrency: int, run_mode: str = "input") -> RegressionRun:
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    cases = list(cases)
    def execute(index_case: tuple[int, JudgeInput]) -> tuple[int, JudgeResult, str | None]:
        index, case = index_case
        try:
            return index, evaluator.evaluate(case, run_mode=run_mode), None
        except Exception as exc:
            result = JudgeResult(task_name=case.task_name, entity_id=case.entity_id,
                verdict=JudgeVerdict(verdict="uncertain", score=None, reasons=["evaluator error"], error_tags=["model_error"], needs_human_review=True),
                rubric_version=case.rubric_version, model=getattr(evaluator, "model_name", "unknown"),
                judge_prompt_version="unknown", details=JudgeMetricResult(deepeval_version="unknown", run_mode=run_mode, input_hash=stable_input_hash(case)), input_snapshot=case)
            return index, result, f"{case.task_name}/{case.entity_id}: {exc}"
    with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
        outcomes = list(pool.map(execute, enumerate(cases)))
    outcomes.sort(key=lambda item: item[0])
    results = [item[1] for item in outcomes]
    errors = [item[2] for item in outcomes if item[2] is not None]
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
    artifact = Path(output_dir) / ".sample_info_work" / "v2" / "regression_runs" / run_id
    artifact.mkdir(parents=True, exist_ok=False)
    summary = _summary(results, errors)
    (artifact / "cases.json").write_text(json.dumps([_dump(c) for c in cases], ensure_ascii=False, indent=2), encoding="utf-8")
    (artifact / "results.json").write_text(json.dumps([_dump(r) for r in results], ensure_ascii=False, indent=2), encoding="utf-8")
    result_paths = []
    for index, result in enumerate(results):
        result_path = artifact / f"result-{index:04d}.json"
        result_path.write_text(json.dumps(_dump(result), ensure_ascii=False, indent=2), encoding="utf-8")
        result_paths.append(str(result_path))
    report = asdict(summary) | {"run_id": run_id, "total_cases": summary.total_cases, "result_paths": result_paths}
    (artifact / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (artifact / "summary.md").write_text("# Regression summary\n\n" + "\n".join(f"- {k}: {v}" for k, v in report.items()), encoding="utf-8")
    return RegressionRun(run_id, cases, results, summary, artifact)


def save_baseline(run: RegressionRun, output_dir: Path, name: str) -> Path:
    name = validate_baseline_name(name)
    directory = Path(output_dir) / ".sample_info_work" / "v2" / "baselines" / name
    if directory.exists():
        raise FileExistsError("baseline already exists")
    directory.mkdir(parents=True)
    project_version = application_version()
    try:
        deepeval_version = version("deepeval")
    except PackageNotFoundError:
        deepeval_version = next((r.details.deepeval_version for r in run.results if r.details.deepeval_version != "unknown"), "unknown")
    rubric_versions = sorted({r.rubric_version for r in run.results} | {c.rubric_version for c in run.cases})
    step_material = {task: list(definition.evaluation_steps) for task, definition in sorted(TASK_DEFINITIONS.items())}
    evaluation_steps_version = hashlib.sha256(_canonical_json(step_material).encode("utf-8")).hexdigest()[:12]
    manifest = {"name": name, "run_id": run.run_id, "created_at": datetime.now(UTC).isoformat(), "python_version": platform.python_version(), "project_version": project_version, "deepeval_version": deepeval_version, "model_name": run.results[0].model if run.results else "unknown", "rubric_version": rubric_versions, "evaluation_steps_version": evaluation_steps_version, "input_manifest_hash": hashlib.sha256(_canonical_json([stable_input_hash(c) for c in run.cases]).encode()).hexdigest(), "metric_weights": {"geval": GEVAL_WEIGHT, "faithfulness": FAITHFULNESS_WEIGHT}, "score_thresholds": {"pass_combined": PASS_SCORE_THRESHOLD, "pass_faithfulness": PASS_FAITHFULNESS_THRESHOLD, "partial": PARTIAL_SCORE_THRESHOLD, "disagreement": DISAGREEMENT_THRESHOLD}, "comparison_threshold": 0.10}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (directory / "results.json").write_text(json.dumps([_dump(r) for r in run.results], ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "summary.md").write_text((run.artifact_dir / "summary.md").read_text(encoding="utf-8"), encoding="utf-8")
    return directory


def compare_baseline(run: RegressionRun, baseline_dir: Path) -> RegressionComparison:
    base = Path(baseline_dir)
    if not base.is_dir():
        raise ValueError(f"baseline not found: {base} (save one with --save-baseline NAME first)")
    manifest_path = base / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"invalid baseline directory: {base} (missing manifest.json)")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    old = [JudgeResult.model_validate(x) for x in json.loads((base / "results.json").read_text(encoding="utf-8"))]
    key = lambda r: f"{r.task_name}/{r.entity_id}"
    old_map, new_map = {key(r): r for r in old}, {key(r): r for r in run.results}
    new_cases = sorted(set(new_map) - set(old_map)); missing = sorted(set(old_map) - set(new_map))
    old_hashes = {key(r): stable_input_hash(r.input_snapshot) for r in old}
    new_hashes = {key(c): stable_input_hash(c) for c in run.cases}
    changed = sorted(k for k in set(old_map) & set(new_map) if old_hashes.get(k) != new_hashes.get(k))
    threshold = float(manifest.get("comparison_threshold", .10))
    dropped = sorted(k for k in set(old_map) & set(new_map) if old_map[k].details.combined_score is not None and new_map[k].details.combined_score is not None and old_map[k].details.combined_score - new_map[k].details.combined_score > threshold)
    old_find = Counter(f.get("tag", "unknown") for r in old for f in r.details.deterministic_findings)
    new_find = Counter(f.get("tag", "unknown") for r in run.results for f in r.details.deterministic_findings)
    finding_delta = {k: new_find[k] - old_find[k] for k in sorted(set(old_find) | set(new_find)) if new_find[k] != old_find[k]}
    delta = (run.summary.average_score - _average([r.details.combined_score for r in old])) if run.summary.average_score is not None else None
    human_delta = run.summary.human_review_cases - sum(r.verdict.needs_human_review for r in old)
    status = "review_required" if any((delta is not None and delta < -threshold, dropped, new_cases, missing, changed, finding_delta, human_delta)) else "no_material_regression"
    report_path = run.artifact_dir / "baseline_comparison.json"
    comparison = RegressionComparison(status, manifest["name"], delta, dropped, new_cases, missing, changed, finding_delta, human_delta, report_path)
    report_path.write_text(json.dumps(asdict(comparison), default=str, indent=2), encoding="utf-8")
    return comparison
