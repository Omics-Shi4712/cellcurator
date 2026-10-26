from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from extraction.config import load_config
from extraction.inputs import load_extraction_inputs, resolve_gse_ids
from extraction.llm import create_chat_model
from extraction.pipeline import (
    FACT_FIELDS,
    card,
    build_graph,
    build_registry,
    build_rerun_manifest,
    run_gse,
    write_outputs,
    write_rerun_manifest,
)
from extraction.models import GSMFacts
from extraction.tasks import StructuredTaskRunner


def _load_gse_original_overrides(mapping_path: Path) -> dict[str, str]:
    """从mapping.csv读取 gse_id -> original_gse_id 映射，用于修正超系列GSE ID。
    当同一gse_id存在多条记录时，优先选取 is_superseries_corrected=Yes 的超系列ID。
    """
    result: dict[str, str] = {}
    superseries_confirmed: set[str] = set()
    if not mapping_path.exists():
        return result
    with mapping_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            gse_id = str(row.get("gse_id") or "").strip()
            original = str(row.get("original_gse_id") or "").strip()
            is_superseries = str(row.get("is_superseries_corrected") or "").strip() == "Yes"
            if not gse_id or not original:
                continue
            if is_superseries:
                # 超系列记录优先，直接覆盖
                result[gse_id] = original
                superseries_confirmed.add(gse_id)
            elif gse_id not in superseries_confirmed:
                # 非超系列记录只在没有更高优先级记录时写入
                result[gse_id] = original
    return result


def has_successful_task_cache(work_dir: Path, task_name: str, entity_id: str) -> bool:
    task_dir = work_dir / task_name / entity_id
    if not task_dir.exists():
        return False
    for path in sorted(task_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if payload.get("task_name") != task_name:
            continue
        if payload.get("schema_version") != StructuredTaskRunner.schema_version:
            continue
        if "raw_result" not in payload:
            continue
        return True
    return False


def filter_completed_stage2_gsms(gsm_ids: list[str], work_dir: Path) -> list[str]:
    return [
        gsm_id
        for gsm_id in gsm_ids
        if not has_successful_task_cache(work_dir, "extract_gsm_facts", gsm_id)
    ]

 
def load_successful_task_payload(work_dir: Path, task_name: str, entity_id: str) -> dict[str, object] | None:
    task_dir = work_dir / task_name / entity_id
    if not task_dir.exists():
        return None
    for path in sorted(task_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if payload.get("task_name") != task_name:
            continue
        if payload.get("schema_version") != StructuredTaskRunner.schema_version:
            continue
        if "raw_result" not in payload:
            continue
        return payload
    return None


def load_cached_stage2_facts(work_dir: Path, gsm_ids: list[str]) -> dict[str, GSMFacts]:
    facts: dict[str, GSMFacts] = {}
    for gsm_id in gsm_ids:
        payload = load_successful_task_payload(work_dir, "extract_gsm_facts", gsm_id)
        if not payload:
            continue
        raw_result = payload.get("raw_result")
        if not isinstance(raw_result, dict):
            continue
        try:
            facts[gsm_id] = GSMFacts.model_validate(raw_result)
        except Exception:
            continue
    return facts


def has_successful_task_cache_prefix(work_dir: Path, task_name: str, entity_prefix: str) -> bool:
    task_root = work_dir / task_name
    if not task_root.exists():
        return False
    for path in task_root.rglob("*.json"):
        if not path.is_file():
            continue
        entity_id = path.relative_to(task_root).parent.as_posix()
        if not entity_id.startswith(entity_prefix):
            continue
        if has_successful_task_cache(work_dir, task_name, entity_id):
            return True
    return False


def iter_successful_task_payloads(work_dir: Path, task_name: str):
    task_root = work_dir / task_name
    if not task_root.exists():
        return
    for path in sorted(task_root.rglob("*.json")):
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if payload.get("task_name") != task_name:
            continue
        if payload.get("schema_version") != StructuredTaskRunner.schema_version:
            continue
        if "raw_result" not in payload:
            continue
        entity_id = path.relative_to(task_root).parent.as_posix()
        yield entity_id, payload


def collect_cached_assignment_gsms(work_dir: Path) -> dict[str, set[str]]:
    covered: dict[str, set[str]] = {}
    for entity_id, payload in iter_successful_task_payloads(work_dir, "assign_gsms_to_designs") or []:
        gse_id = entity_id.split("/", 1)[0]
        raw_result = payload.get("raw_result") or {}
        gsm_ids: set[str] = set()
        for group in raw_result.get("design_assignments", []) or []:
            gsm_ids.update(gsm_id for gsm_id in group.get("gsm_ids", []) if gsm_id)
        for item in raw_result.get("unassigned_gsms", []) or []:
            gsm_id = item.get("gsm_id")
            if gsm_id:
                gsm_ids.add(gsm_id)
        if gsm_ids:
            covered.setdefault(gse_id, set()).update(gsm_ids)
    return covered


def collect_required_assignment_gsms(rerun_targets: dict[str, list[str]]) -> dict[str, set[str]]:
    gse_ids = rerun_targets.get("gse_ids", [])
    gsm_ids = [gsm_id for gsm_id in rerun_targets.get("gsm_ids", []) if gsm_id]
    if not gse_ids or not gsm_ids:
        return {}
    return {gse_id: set(gsm_ids) for gse_id in gse_ids}


def collect_cached_relationship_gsms(work_dir: Path) -> dict[str, dict[str, set[str]]]:
    covered: dict[str, dict[str, set[str]]] = {}
    for entity_id, payload in iter_successful_task_payloads(work_dir, "extract_design_relationships") or []:
        entity_head = entity_id.split("/", 1)[0]
        if "__" not in entity_head:
            continue
        gse_id, design_id = entity_head.split("__", 1)
        raw_result = payload.get("raw_result") or {}
        gsm_ids = {
            record.get("gsm_id") or record.get("sample_id")
            for record in raw_result.get("records", []) or []
            if record.get("gsm_id") or record.get("sample_id")
        }
        if gsm_ids:
            covered.setdefault(gse_id, {}).setdefault(design_id, set()).update(gsm_ids)
    return covered


def collect_required_relationship_gsms(rerun_targets: dict[str, list[str]]) -> dict[str, dict[str, set[str]]]:
    gse_ids = rerun_targets.get("gse_ids", [])
    design_ids = rerun_targets.get("design_ids", [])
    gsm_ids = [gsm_id for gsm_id in rerun_targets.get("gsm_ids", []) if gsm_id]
    if not gse_ids or not design_ids or not gsm_ids:
        return {}
    required: dict[str, dict[str, set[str]]] = {}
    for gse_id in gse_ids:
        matching_designs = [design_id for design_id in design_ids if design_id.startswith(f"{gse_id}_")]
        if not matching_designs:
            continue
        required[gse_id] = {design_id: set(gsm_ids) for design_id in matching_designs}
    return required


def find_completed_stage1_discovery_gses(rerun_targets: dict[str, list[str]], work_dir: Path) -> set[str]:
    return {
        gse_id
        for gse_id in rerun_targets.get("gse_ids", [])
        if has_successful_task_cache(work_dir, "discover_experiment_designs", gse_id)
    }


def find_completed_stage1_assignment_gses(rerun_targets: dict[str, list[str]], work_dir: Path) -> set[str]:
    required_assignment_gsms = collect_required_assignment_gsms(rerun_targets)
    cached_assignment_gsms = collect_cached_assignment_gsms(work_dir)
    if required_assignment_gsms:
        return {
            gse_id
            for gse_id, required_gsms in required_assignment_gsms.items()
            if required_gsms and required_gsms.issubset(cached_assignment_gsms.get(gse_id, set()))
        }
    return {
        gse_id
        for gse_id in rerun_targets.get("gse_ids", [])
        if has_successful_task_cache_prefix(work_dir, "assign_gsms_to_designs", f"{gse_id}/")
    }


def find_completed_stage1_relationship_gses(rerun_targets: dict[str, list[str]], work_dir: Path) -> set[str]:
    required_relationship_gsms = collect_required_relationship_gsms(rerun_targets)
    cached_relationship_gsms = collect_cached_relationship_gsms(work_dir)
    if required_relationship_gsms:
        return {
            gse_id
            for gse_id, design_map in required_relationship_gsms.items()
            if design_map
            and all(
                required_gsms
                and required_gsms.issubset(cached_relationship_gsms.get(gse_id, {}).get(design_id, set()))
                for design_id, required_gsms in design_map.items()
            )
        }
    return {
        gse_id
        for gse_id in rerun_targets.get("gse_ids", [])
        if has_successful_task_cache_prefix(work_dir, "extract_design_relationships", f"{gse_id}__")
    }


def apply_stage2_resume_filter(
    rerun_targets: dict[str, list[str]],
    work_dir: Path,
    official_gsms: dict[str, list[str] | tuple[str, ...]] | None = None,
) -> tuple[list[str], set[str]]:
    filtered_gsm_ids = filter_completed_stage2_gsms(rerun_targets.get("gsm_ids", []), work_dir)
    completed_gses: set[str] = set()
    official_gsms = official_gsms or {}
    for gse_id in rerun_targets.get("gse_ids", []):
        target_gsms = set(rerun_targets.get("gsm_ids", []))
        mapped_gsms = {
            gsm_id
            for gsm_id in official_gsms.get(gse_id, ())
            if gsm_id in target_gsms
        }
        gse_gsms = sorted(mapped_gsms) if mapped_gsms else [gsm_id for gsm_id in rerun_targets.get("gsm_ids", []) if gsm_id.startswith("GSM")]
        if not gse_gsms:
            continue
        remaining = [gsm_id for gsm_id in gse_gsms if gsm_id in filtered_gsm_ids]
        if not remaining:
            completed_gses.add(gse_id)
    return filtered_gsm_ids, completed_gses


def summarize_rerun_skip_details(skip_details: dict[str, list[str]]) -> str:
    return json.dumps(
        {
            key: sorted(value)
            for key, value in skip_details.items()
            if value
        },
        ensure_ascii=False,
    )


def collect_rerun_skip_details(
    rerun_targets: dict[str, list[str]],
    filtered_targets: dict[str, list[str]],
    work_dir: Path,
    official_gsms: dict[str, list[str] | tuple[str, ...]] | None = None,
) -> dict[str, list[str]]:
    stages = set(rerun_targets.get("stages", []))
    skip_details: dict[str, list[str]] = {}
    if not stages or "stage1_discovery" in stages:
        skip_details["stage1_discovery_gse_ids"] = sorted(find_completed_stage1_discovery_gses(rerun_targets, work_dir))
    if "stage1_assignment" in stages:
        skip_details["stage1_assignment_gse_ids"] = sorted(find_completed_stage1_assignment_gses(rerun_targets, work_dir))
    if "stage1_relationship" in stages:
        skip_details["stage1_relationship_gse_ids"] = sorted(find_completed_stage1_relationship_gses(rerun_targets, work_dir))
    if not stages or "stage2_facts" in stages:
        skipped_gsm_ids = sorted(set(rerun_targets.get("gsm_ids", [])) - set(filtered_targets.get("gsm_ids", [])))
        if skipped_gsm_ids:
            skip_details["stage2_facts_gsm_ids"] = skipped_gsm_ids
        _, skipped_gse_ids = apply_stage2_resume_filter(rerun_targets, work_dir, official_gsms)
        if skipped_gse_ids:
            skip_details["stage2_facts_gse_ids"] = sorted(skipped_gse_ids)
    return skip_details


def apply_rerun_resume_filter(
    rerun_targets: dict[str, list[str]],
    work_dir: Path,
    official_gsms: dict[str, list[str] | tuple[str, ...]] | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    filtered = {key: list(value) for key, value in rerun_targets.items()}
    stages = set(filtered.get("stages", []))
    completed_gses: set[str] = set()
    if not stages or "stage1_discovery" in stages:
        completed_gses.update(find_completed_stage1_discovery_gses(filtered, work_dir))
    if "stage1_assignment" in stages:
        completed_gses.update(find_completed_stage1_assignment_gses(filtered, work_dir))
    if "stage1_relationship" in stages:
        completed_gses.update(find_completed_stage1_relationship_gses(filtered, work_dir))
    if not stages or "stage2_facts" in stages:
        filtered["gsm_ids"], stage2_completed_gses = apply_stage2_resume_filter(
            rerun_targets,
            work_dir,
            official_gsms,
        )
        completed_gses.update(stage2_completed_gses)
    if completed_gses:
        filtered["gse_ids"] = [gse_id for gse_id in filtered.get("gse_ids", []) if gse_id not in completed_gses]
    return filtered, collect_rerun_skip_details(rerun_targets, filtered, work_dir, official_gsms)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract GEO intervention time-course sample information")
    parser.add_argument("--project", "-p", required=True)
    parser.add_argument("--gse-ids", nargs="+")
    parser.add_argument("--output-dir")
    parser.add_argument("--cache-dir")
    parser.add_argument("--baseline-output-dir")
    parser.add_argument("--rerun-manifest")
    parser.add_argument("--rerun-stage", choices=("stage1_discovery", "stage1_assignment", "stage1_relationship", "stage2_facts"))
    parser.add_argument("--rerun-gse-id")
    parser.add_argument("--rerun-gsm-id")
    parser.add_argument("--rerun-design-id")
    parser.add_argument("--language", "-l", choices=("zh", "en"), default="en",
                        help="output language for model-generated fields (default: en)")
    parser.add_argument("--no-progress", action="store_true")
    return parser.parse_args(argv)


def load_rerun_manifest(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_existing_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def filter_rerun_manifest(rows: list[dict[str, str]], args: argparse.Namespace) -> list[dict[str, str]]:
    filtered = rows
    if args.rerun_stage:
        filtered = [row for row in filtered if row.get("stage") == args.rerun_stage]
    if args.rerun_gse_id:
        filtered = [row for row in filtered if row.get("gse_id") == args.rerun_gse_id]
    if args.rerun_gsm_id:
        filtered = [row for row in filtered if row.get("gsm_id") == args.rerun_gsm_id]
    if args.rerun_design_id:
        filtered = [row for row in filtered if row.get("design_id") == args.rerun_design_id]
    return filtered


def resolve_rerun_targets(args: argparse.Namespace, manifest_rows: list[dict[str, str]] | None = None) -> dict[str, list[str]]:
    targets = {
        "gse_ids": [],
        "gsm_ids": [],
        "design_ids": [],
        "stages": [],
    }
    rows = manifest_rows or []
    if rows:
        targets["gse_ids"] = sorted({row.get("gse_id", "") for row in rows if row.get("gse_id")})
        targets["gsm_ids"] = sorted({row.get("gsm_id", "") for row in rows if row.get("gsm_id")})
        targets["design_ids"] = sorted({row.get("design_id", "") for row in rows if row.get("design_id")})
        targets["stages"] = sorted({row.get("stage", "") for row in rows if row.get("stage")})
        return targets
    if args.rerun_gse_id:
        targets["gse_ids"] = [args.rerun_gse_id]
    if args.rerun_gsm_id:
        targets["gsm_ids"] = [args.rerun_gsm_id]
    if args.rerun_design_id:
        targets["design_ids"] = [args.rerun_design_id]
    if args.rerun_stage:
        targets["stages"] = [args.rerun_stage]
    return targets


def build_rerun_execution_plan(targets: dict[str, list[str]]) -> list[dict[str, str]]:
    plan: list[dict[str, str]] = []
    stages = set(targets.get("stages", []))
    if not stages:
        stages = {"stage1_discovery", "stage2_facts"}
    if "stage1_discovery" in stages:
        for gse_id in targets.get("gse_ids", []):
            plan.append({"stage": "stage1_discovery", "scope": "gse", "target": gse_id})
    if "stage1_assignment" in stages:
        for gse_id in targets.get("gse_ids", []):
            plan.append({"stage": "stage1_assignment", "scope": "gse", "target": gse_id})
    if "stage2_facts" in stages:
        for gsm_id in targets.get("gsm_ids", []):
            plan.append({"stage": "stage2_facts", "scope": "gsm", "target": gsm_id})
    return plan


def execute_rerun_plan(plan: list[dict[str, str]]) -> list[str]:
    return [f"RERUN {item['stage']} {item['scope']} {item['target']}" for item in plan]


def run_stage2_facts_rerun(
    gsm_ids: list[str],
    *,
    inputs,
    runner: StructuredTaskRunner,
    registry,
) -> dict[str, object]:
    results: dict[str, object] = {}
    spec = registry.get("extract_gsm_facts")
    for gsm_id in gsm_ids:
        if gsm_id not in inputs.gsm_cache:
            results[gsm_id] = KeyError(f"GSM not found in cache: {gsm_id}")
            continue
        context = card(gsm_id, inputs.gsm_cache[gsm_id], FACT_FIELDS)
        try:
            results[gsm_id] = runner.run(spec, context, gsm_id, context)
        except Exception as exc:
            # 检查是否为 token quota 不足错误，如果是则立即抛出
            if runner._is_quota_exceeded_error(exc):
                raise
            results[gsm_id] = exc
    return results


def run_stage1_discovery_rerun(
    gse_ids: list[str],
    *,
    inputs,
    runner: StructuredTaskRunner,
    registry,
) -> dict[str, object]:
    results: dict[str, object] = {}
    for gse_id in gse_ids:
        if gse_id not in inputs.gse_cache:
            raise KeyError(f"GSE not found in cache: {gse_id}")
        results[gse_id] = run_gse(gse_id, inputs, runner, registry)
    return results


def run_stage1_assignment_rerun(
    gse_ids: list[str],
    gsm_ids: list[str],
    *,
    inputs,
    runner: StructuredTaskRunner,
    registry,
) -> dict[str, object]:
    rerun_gse_ids = list(gse_ids)
    if gsm_ids:
        inferred_gse_ids = {
            gse_id
            for gse_id, members in inputs.official_gsms.items()
            if any(gsm_id in members for gsm_id in gsm_ids)
        }
        rerun_gse_ids = sorted({*rerun_gse_ids, *inferred_gse_ids})
    return run_stage1_discovery_rerun(rerun_gse_ids, inputs=inputs, runner=runner, registry=registry)


def run_stage1_relationship_rerun(
    gse_ids: list[str],
    design_ids: list[str],
    *,
    inputs,
    runner: StructuredTaskRunner,
    registry,
) -> dict[str, object]:
    rerun_gse_ids = gse_ids
    if not rerun_gse_ids and design_ids:
        rerun_gse_ids = sorted({design_id.split("_D_", 1)[0] for design_id in design_ids if "_D_" in design_id})
    return run_stage1_discovery_rerun(rerun_gse_ids, inputs=inputs, runner=runner, registry=registry)


def apply_rerun_results(
    result: dict[str, object],
    rerun_targets: dict[str, list[str]],
    *,
    inputs,
    runner: StructuredTaskRunner,
    registry,
) -> dict[str, object]:
    stages = set(rerun_targets.get("stages", []))
    result = dict(result)
    if not stages or "stage1_discovery" in stages:
        gse_ids = rerun_targets.get("gse_ids", [])
        if gse_ids:
            rerun_gses = run_stage1_discovery_rerun(gse_ids, inputs=inputs, runner=runner, registry=registry)
            gse_results = dict(result["gse_results"])
            gse_results.update(rerun_gses)
            result["gse_results"] = gse_results
    if "stage1_assignment" in stages:
        rerun_gses = run_stage1_assignment_rerun(
            rerun_targets.get("gse_ids", []),
            rerun_targets.get("gsm_ids", []),
            inputs=inputs,
            runner=runner,
            registry=registry,
        )
        if rerun_gses:
            gse_results = dict(result["gse_results"])
            gse_results.update(rerun_gses)
            result["gse_results"] = gse_results
    if "stage1_relationship" in stages:
        rerun_gses = run_stage1_relationship_rerun(
            rerun_targets.get("gse_ids", []),
            rerun_targets.get("design_ids", []),
            inputs=inputs,
            runner=runner,
            registry=registry,
        )
        if rerun_gses:
            gse_results = dict(result["gse_results"])
            gse_results.update(rerun_gses)
            result["gse_results"] = gse_results
    if not stages or "stage2_facts" in stages:
        gsm_ids = rerun_targets.get("gsm_ids", [])
        if gsm_ids:
            rerun_facts = run_stage2_facts_rerun(gsm_ids, inputs=inputs, runner=runner, registry=registry)
            facts = dict(result["facts"])
            facts.update(rerun_facts)
            result["facts"] = facts
    if stages:
        rows, uncertain_rows = writeback_rows(inputs, result, registry.language)
        result["rows"] = rows
        result["uncertain_rows"] = uncertain_rows
    return result


def build_targeted_rerun_result(
    rerun_targets: dict[str, list[str]],
    *,
    inputs,
    runner: StructuredTaskRunner,
    registry,
) -> dict[str, object]:
    stages = set(rerun_targets.get("stages", []))
    if not stages:
        stages = {"stage1_discovery", "stage2_facts"}

    result: dict[str, object] = {
        "gse_results": {},
        "facts": {},
        "rows": [],
        "uncertain_rows": [],
    }

    if "stage1_discovery" in stages:
        gse_ids = rerun_targets.get("gse_ids", [])
        if gse_ids:
            result["gse_results"].update(
                run_stage1_discovery_rerun(gse_ids, inputs=inputs, runner=runner, registry=registry)
            )

    if "stage1_assignment" in stages:
        rerun_gses = run_stage1_assignment_rerun(
            rerun_targets.get("gse_ids", []),
            rerun_targets.get("gsm_ids", []),
            inputs=inputs,
            runner=runner,
            registry=registry,
        )
        result["gse_results"].update(rerun_gses)

    if "stage1_relationship" in stages:
        rerun_gses = run_stage1_relationship_rerun(
            rerun_targets.get("gse_ids", []),
            rerun_targets.get("design_ids", []),
            inputs=inputs,
            runner=runner,
            registry=registry,
        )
        result["gse_results"].update(rerun_gses)

    if "stage2_facts" in stages:
        gsm_ids = rerun_targets.get("gsm_ids", [])
        if gsm_ids:
            result["facts"].update(
                run_stage2_facts_rerun(gsm_ids, inputs=inputs, runner=runner, registry=registry)
            )
        cached_gsm_ids: set[str] = set(rerun_targets.get("gsm_ids", []))
        for item in result["gse_results"].values():
            for design in getattr(item, "designs", []):
                cached_gsm_ids.update(getattr(design, "members", []))
        cached_gsm_ids = sorted(set(inputs.gsm_cache).intersection(cached_gsm_ids) - set(result["facts"]))
        if cached_gsm_ids:
            result["facts"].update(load_cached_stage2_facts(runner.work_dir, cached_gsm_ids))

    if result["gse_results"]:
        result["rows"], result["uncertain_rows"] = writeback_rows(inputs, result, registry.language)
    return result


def writeback_rows(inputs, result: dict[str, object], language: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    from extraction.pipeline import merge_rows

    return merge_rows(inputs, result["gse_results"], result["facts"], language)


def merge_rows_into_baseline(
    baseline_rows: list[dict[str, str]],
    baseline_uncertain_rows: list[dict[str, str]],
    new_rows: list[dict[str, str]],
    new_uncertain_rows: list[dict[str, str]],
    rerun_targets: dict[str, list[str]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    def key(row: dict[str, str]) -> tuple[str, str, str]:
        return (row.get("Source dataset", ""), row.get("Experiment design ID", ""), row.get("Sample ID", ""))

    rerun_gse_ids = set(rerun_targets.get("gse_ids", []))
    rerun_gsm_ids = set(rerun_targets.get("gsm_ids", []))

    def should_replace(row: dict[str, str]) -> bool:
        return row.get("Source dataset", "") in rerun_gse_ids or row.get("Sample ID", "") in rerun_gsm_ids

    merged_main = {
        key(row): dict(row)
        for row in baseline_rows
        if not should_replace(row)
    }
    merged_uncertain = {
        key(row): dict(row)
        for row in baseline_uncertain_rows
        if not should_replace(row)
    }

    for row in new_rows:
        row_key = key(row)
        merged_main[row_key] = dict(row)
        merged_uncertain.pop(row_key, None)
    for row in new_uncertain_rows:
        row_key = key(row)
        merged_uncertain[row_key] = dict(row)
        merged_main.pop(row_key, None)

    sort_key = lambda r: (r["Source dataset"], r["Experiment design ID"], r["Sample ID"])
    return sorted(merged_main.values(), key=sort_key), sorted(merged_uncertain.values(), key=sort_key)


def summarize_rerun_targets(rerun_targets: dict[str, list[str]]) -> str:
    return json.dumps(
        {
            "gse_count": len(rerun_targets.get("gse_ids", [])),
            "gsm_count": len(rerun_targets.get("gsm_ids", [])),
            "design_count": len(rerun_targets.get("design_ids", [])),
            "stages": rerun_targets.get("stages", []),
        },
        ensure_ascii=False,
    )


def main(args: argparse.Namespace) -> None:
    # 主流程：读取项目输入和环境变量配置，构建 LangGraph，然后统一落盘结果与 GSE 报告。
    project = Path(args.project).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else project / "output"
    cache_dir = Path(args.cache_dir).expanduser().resolve() if args.cache_dir else project / "cache"
    baseline_output_dir = Path(args.baseline_output_dir).expanduser().resolve() if args.baseline_output_dir else project / "output"
    manifest_rows: list[dict[str, str]] = []
    if args.rerun_manifest:
        manifest_rows = filter_rerun_manifest(
            load_rerun_manifest(Path(args.rerun_manifest).expanduser().resolve()),
            args,
        )
        print(f"Loaded {len(manifest_rows)} rerun manifest rows")
    rerun_targets = resolve_rerun_targets(args, manifest_rows)
    if any(rerun_targets.values()):
        print(f"Resolved rerun targets: {json.dumps(rerun_targets, ensure_ascii=False)}")
        print(f"Rerun summary: {summarize_rerun_targets(rerun_targets)}")
        plan = build_rerun_execution_plan(rerun_targets)
        for line in execute_rerun_plan(plan):
            print(line)
    gse_ids = resolve_gse_ids(project / "output" / "mapping.csv", args.gse_ids)
    gse_original_overrides = _load_gse_original_overrides(project / "output" / "mapping.csv")
    inputs = load_extraction_inputs(cache_dir, gse_ids, gse_original_overrides)
    cfg = load_config()
    model = create_chat_model(cfg.llm)
    work_dir = output_dir / ".sample_info_work" / "v2" / "task_results"
    if any(rerun_targets.values()):
        rerun_targets, skip_details = apply_rerun_resume_filter(rerun_targets, work_dir, inputs.official_gsms)
        print(f"Resume-filtered rerun targets: {json.dumps(rerun_targets, ensure_ascii=False)}")
        print(f"Rerun skip details: {summarize_rerun_skip_details(skip_details)}")
    runner = StructuredTaskRunner(model, work_dir, cfg.execution,
                                  {"model": cfg.llm.model, "base_url": cfg.llm.base_url,
                                   "max_output_tokens": cfg.llm.max_output_tokens})
    # LangGraph 中 Stage 1（按 GSE 识别设计）和 Stage 2（按 GSM 抽取事实）会并行执行。
    registry = build_registry(args.language)
    graph = build_graph(inputs, runner, registry, max_concurrency=cfg.execution.max_concurrency)
    config = {"configurable": {"max_concurrency": cfg.execution.max_concurrency},
              "max_concurrency": cfg.execution.max_concurrency}
    baseline_rows = load_existing_rows(baseline_output_dir / "sample_info.csv")
    baseline_uncertain_rows = load_existing_rows(baseline_output_dir / "sample_info_uncertain.csv")
    # 当前使用非流式 invoke：节点完成后才返回，因此大请求期间不会持续输出 token。
    try:
        if any(rerun_targets.values()):
            result = build_targeted_rerun_result(
                rerun_targets,
                inputs=inputs,
                runner=runner,
                registry=registry,
            )
            merged_rows, merged_uncertain_rows = merge_rows_into_baseline(
                baseline_rows,
                baseline_uncertain_rows,
                result["rows"],
                result.get("uncertain_rows", []),
                rerun_targets,
            )
            result["rows"] = merged_rows
            result["uncertain_rows"] = merged_uncertain_rows
        else:
            result = graph.invoke({}, config)
    finally:
        output_dir.mkdir(parents=True, exist_ok=True)
        report = runner.execution_report()
        (output_dir / "execution_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    # 合并两个阶段的结果；已进入 include 设计的 GSM 即使部分字段未知也保留。
    csv_path = write_outputs(
        result["rows"],
        result.get("uncertain_rows", []),
        result.get("unassigned_rows", []),
        result.get("fallback_rows", []),
        output_dir
    )
    rerun_manifest_path = write_rerun_manifest(
        build_rerun_manifest(result["gse_results"], result["facts"]),
        output_dir,
    )
    reports_dir = output_dir / "gse_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    for gse_id, item in result["gse_results"].items():
        lines = [f"# {gse_id} 抽取简报", "", "## GSE 概况", "", f"- 状态：{'失败' if item.fatal else '完成'}", f"- 摘要：{item.gse_summary}", "", "## 识别出的实验设计", ""]
        if not item.designs:
            lines.append("无可用设计结果。")
        for design in item.designs:
            d = design.design
            output_count = sum(row["Experiment design ID"] == d["design_id"] for row in result["rows"])
            # status 决定是否进主表：include=时序、exclude=非时序 均进主表，uncertain 不进。
            if d["status"] == "include":
                label = "进入主表（时序）"
            elif d["status"] == "exclude":
                label = "进入主表（非时序）"
            else:
                label = "未进入主表（证据不足）"
            lines.extend([f"### {d['design_key']}：{label}", "", f"- Experiment design ID：{d['design_id']}", f"- 设计说明：{d['experiment_design']}", f"- 干预臂：{d['intervention_arm']}", f"- 时间关系：{d['time_relationship']}", f"- 配对情况：{d['pairing_description']}", f"- 相关 GSM：{', '.join(design.members) or '无'}", f"- 输出行数：{output_count}", f"- 原因：{design.error or d.get('status_reason') or '无'}", ""])
        unassigned_lines = [
            f"- {x['gsm_id']}：未能分配到任何已识别设计；该样本不会进入 sample_info.csv 或 sample_info_uncertain.csv。原因：{x['reason']}"
            for x in item.unassigned
        ] or ["无（所有 GSM 都已归入某个实验设计）"]
        # 只有 uncertain 设计的 GSM 真正未进入主表；exclude 设计作为非时序行进入主表。
        excluded_lines = [
            f"- {gsm}：已分配到 {design.design['design_key']}（uncertain），因此未进入 sample_info.csv；该样本应进入 sample_info_uncertain.csv。（{design.design.get('status_reason') or '证据不足'}）"
            for design in item.designs
            if design.design.get("status") == "uncertain"
            for gsm in design.members
        ] or ["无"]
        paper_warning_lines = [f"- {x}" for x in item.paper_warnings] or ["无"]
        error_lines = [f"- {x}" for x in item.errors] or ["无"]
        relevant_gsms = sorted({gsm for design in item.designs if design.design.get("status") == "include" for gsm in design.members})
        fact_warnings = []
        for gsm in relevant_gsms:
            fact = result["facts"].get(gsm)
            if isinstance(fact, Exception):
                fact_warnings.append(f"- {gsm}：GSM事实抽取失败，九个字段已回填 unknown：{fact}")
            elif fact is not None:
                if fact.sampling_time.startswith("unknown:"):
                    fact_warnings.append(f"- {gsm}：{fact.sampling_time}")
                if fact.sequencing_method.startswith("unknown:"):
                    fact_warnings.append(f"- {gsm}：{fact.sequencing_method}")
        lines.extend([
            "## 未分配到任何已识别设计的 GSM",
            "",
            "说明：这些 GSM 未能归入任何已识别设计，因此不会进入 sample_info.csv，也不会进入 sample_info_uncertain.csv。",
            "",
            *unassigned_lines,
            "",
            "## 已分配到 uncertain 设计、未进入主表的 GSM",
            "",
            "说明：这些 GSM 已归入 uncertain 设计，因此不会进入 sample_info.csv，但应进入 sample_info_uncertain.csv。exclude 设计的 GSM 仍会进入主表。",
            "",
            *excluded_lines,
            "",
            "## 论文摘要缺失",
            "",
            *paper_warning_lines,
            "",
            "## Stage 2 字段提示",
            "",
            *(fact_warnings or ["无"]),
            "",
            "## 执行错误",
            "",
            *error_lines,
            "",
        ])
        (reports_dir / f"{gse_id}.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Saved {len(result['rows'])} rows to {csv_path}")
    print(f"Saved {len(result.get('uncertain_rows', []))} uncertain rows to {output_dir / 'sample_info_uncertain.csv'}")
    print(f"Saved rerun manifest to {rerun_manifest_path}")


if __name__ == "__main__":
    main(parse_args())
