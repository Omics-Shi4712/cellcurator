"""Independent sampling-location extraction pipeline."""
from __future__ import annotations

import csv
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evidence import DeterministicResult, deterministic_judge, evidence_lines, evidence_text
from models import LocationBatch, LocationRecord, OUTPUT_COLUMNS, VALID_CATEGORIES
from prompts import sampling_location_prompt

logger = logging.getLogger(__name__)


@dataclass
class SampleInput:
    source_dataset: str
    sample_id: str
    original_gse: str
    dataset_id: str
    gsm: dict[str, Any]
    gse: dict[str, Any]


def _unknown_record(sample: SampleInput, det: DeterministicResult) -> LocationRecord:
    return LocationRecord(
        sample_id=sample.sample_id,
        sampling_location=det.location,
        sampling_location_category=det.category,
        location_status=det.location_status,
        category_status=det.category_status,
        location_evidence_ids=det.location_ids,
        category_evidence_ids=det.category_ids,
        candidate_locations=det.candidates_location,
        candidate_categories=det.candidates_category,
        unknown_reason="; ".join(x for x in (det.reason, "" if det.location_status == "resolved" and det.category_status == "resolved" else "deterministic evidence incomplete") if x),
        conflict_reason=det.conflict,
        resolution_tier="deterministic" if det.location_status == "resolved" and det.category_status == "resolved" else "unresolved",
        confidence=det.confidence,
        tumor_material_status=det.tumor_material_status,
        execution_status="success",
    )


def _validate_llm(record: LocationRecord, expected: str) -> None:
    if record.sample_id != expected:
        raise ValueError(f"LLM sample_id mismatch: expected {expected}, got {record.sample_id}")
    if record.sampling_location_category and not record.sampling_location_category.startswith("unknown:") and record.sampling_location_category not in VALID_CATEGORIES:
        raise ValueError(f"unrecognised category: {record.sampling_location_category}")
    if record.location_status not in {"resolved", "unknown", "conflicting"}:
        raise ValueError(f"invalid location_status: {record.location_status}")
    if record.category_status not in {"resolved", "unknown", "conflicting"}:
        raise ValueError(f"invalid category_status: {record.category_status}")


def build_samples(mapping_path: Path, gsm_cache: dict, gse_cache: dict, selected_gses: set[str] | None = None) -> list[SampleInput]:
    samples: list[SampleInput] = []
    with mapping_path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            gse = str(row.get("gse_id") or "").strip()
            gsm = str(row.get("gsm_id") or "").strip()
            if not gse or not gsm or (selected_gses and gse not in selected_gses):
                continue
            if gsm not in gsm_cache:
                logger.warning("Skipping %s: GSM cache missing", gsm)
                continue
            samples.append(SampleInput(
                source_dataset=gse, sample_id=gsm,
                original_gse=str(row.get("original_gse_id") or gse).strip() or gse,
                dataset_id=str(row.get("dataset_id") or gse).strip() or gse,
                gsm=gsm_cache[gsm], gse=gse_cache.get(gse, {}),
            ))
    return samples


def _llm_record(runner, spec, sample: SampleInput) -> LocationRecord:
    gsm_evidence = evidence_text(sample.gsm)
    gse_evidence = evidence_text(sample.gse, ("title", "summary", "overall_design"), "gse")
    context = {"samples": [{"sample_id": sample.sample_id, "gsm_evidence": gsm_evidence, "gse_evidence": gse_evidence}]}
    result: LocationBatch = runner.run(
        spec, context, sample.sample_id,
        source_metadata={"gsm": sample.gsm, "gse": sample.gse},
        validator=lambda batch: _validate_batch(batch, sample.sample_id),
    )
    record = result.records[0]
    record.execution_status = "success"
    record.execution_error_type = ""
    record.attempt_count = sum(
        1 for attempt in getattr(runner, "attempts", [])
        if attempt.get("task_name") == spec.name and attempt.get("entity_id") == sample.sample_id
    )
    return record


def _error_type(exc: Exception) -> tuple[str, bool]:
    text = str(exc).lower()
    if "quota" in text or "403" in text or "401" in text or "429" in text:
        return "quota_or_auth", False
    if "timeout" in text or "timed out" in text:
        return "timeout", True
    if "validation" in text or "json" in text or "schema" in text:
        return "schema_validation", True
    return "model_call", True


def _validate_batch(batch: LocationBatch, expected: str) -> None:
    if len(batch.records) != 1:
        raise ValueError(f"expected one record for {expected}, got {len(batch.records)}")
    _validate_llm(batch.records[0], expected)


def extract(samples: list[SampleInput], runner=None, spec=None) -> list[tuple[SampleInput, LocationRecord]]:
    """Extract all samples, parallelising independent LLM requests.

    Deterministic work is done first.  Only records unresolved by that pass are
    submitted to a thread pool.  The returned list always follows the original
    input order, even though futures finish in arbitrary order.
    """
    output: list[tuple[SampleInput, LocationRecord] | None] = [None] * len(samples)
    pending: dict[Future[LocationRecord], tuple[int, SampleInput, LocationRecord]] = {}

    for index, sample in enumerate(samples):
        det = deterministic_judge(sample.gsm)
        record = _unknown_record(sample, det)
        output[index] = (sample, record)

    if runner is None or spec is None:
        return [item for item in output if item is not None]

    unresolved = [
        (index, sample, record)
        for index, item in enumerate(output)
        if item is not None
        for sample, record in (item,)
        if record.location_status != "resolved" or record.category_status != "resolved"
    ]
    if not unresolved:
        return [item for item in output if item is not None]

    configured_workers = getattr(getattr(runner, "execution", None), "max_concurrency", 1)
    max_workers = max(1, int(configured_workers))
    logger.info("Running %d unresolved samples with %d concurrent LLM workers", len(unresolved), max_workers)
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="sampling-location") as executor:
        for index, sample, record in unresolved:
            future = executor.submit(_llm_record, runner, spec, sample)
            pending[future] = (index, sample, record)

        for future in as_completed(pending):
            index, sample, fallback = pending[future]
            try:
                resolved = future.result()
            except Exception as exc:  # preserve complete output on an individual failure
                logger.warning("LLM failed for %s: %s", sample.sample_id, exc)
                error_type, retryable = _error_type(exc)
                fallback.resolution_tier = "unresolved"
                fallback.execution_status = "failed"
                fallback.execution_error_type = error_type
                fallback.attempt_count = sum(
                    1 for attempt in getattr(runner, "attempts", [])
                    if attempt.get("task_name") == spec.name and attempt.get("entity_id") == sample.sample_id
                )
                fallback.retryable = retryable
                fallback.unknown_reason = f"sampling_location_extraction_failed: {type(exc).__name__}: {exc}"
                resolved = fallback
            output[index] = (sample, resolved)

    return [item for item in output if item is not None]


def write_output(rows: list[tuple[SampleInput, LocationRecord]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for sample, record in rows:
            gsm_ids = "; ".join(x["id"] for x in evidence_lines(sample.gsm))
            gse_ids = "; ".join(x["id"] for x in evidence_lines(sample.gse, ("title", "summary", "overall_design"), "gse"))
            writer.writerow({
                "Source dataset": sample.source_dataset, "Sample ID": sample.sample_id,
                "Original GSE ID": sample.original_gse, "Dataset ID": sample.dataset_id,
                "Sampling location": record.sampling_location,
                "Sampling location category": record.sampling_location_category,
                "location_status": record.location_status, "category_status": record.category_status,
                "location_evidence": "; ".join(record.location_evidence_ids),
                "category_evidence": "; ".join(record.category_evidence_ids),
                "evidence_source": "; ".join(x for x in ("GSM" if gsm_ids else "", "GSE" if gse_ids else "") if x),
                "resolution_tier": record.resolution_tier, "confidence": record.confidence,
                "candidate_locations": "; ".join(record.candidate_locations),
                "candidate_categories": "; ".join(record.candidate_categories),
                "unknown_reason": record.unknown_reason, "conflict_reason": record.conflict_reason,
                "tumor_material_status": record.tumor_material_status,
                "execution_status": record.execution_status,
                "execution_error_type": record.execution_error_type,
                "attempt_count": record.attempt_count,
                "retryable": record.retryable if record.retryable is not None else "",
            })


def write_summary(rows: list[tuple[SampleInput, LocationRecord]], path: Path) -> None:
    from collections import Counter
    locations = Counter(r.sampling_location for _, r in rows)
    categories = Counter(r.sampling_location_category for _, r in rows)
    statuses = Counter((r.location_status, r.category_status) for _, r in rows)
    execution = Counter(r.execution_status for _, r in rows)
    lines = [f"Total rows: {len(rows)}", "", "Location:"]
    lines.extend(f"  {key}: {value}" for key, value in locations.most_common())
    lines.append("\nCategory:")
    lines.extend(f"  {key}: {value}" for key, value in categories.most_common())
    lines.append("\nStatus pairs:")
    lines.extend(f"  {key[0]} / {key[1]}: {value}" for key, value in statuses.most_common())
    lines.append("\nExecution status:")
    lines.extend(f"  {key}: {value}" for key, value in execution.most_common())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_failures(rows: list[tuple[SampleInput, LocationRecord]], path: Path) -> None:
    """Write execution failures separately from biological unknown results."""
    failures = [(sample, record) for sample, record in rows if record.execution_status == "failed"]
    if not failures:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["Source dataset", "Sample ID", "Original GSE ID", "Dataset ID",
              "execution_error_type", "attempt_count", "retryable", "unknown_reason"]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for sample, record in failures:
            writer.writerow({
                "Source dataset": sample.source_dataset, "Sample ID": sample.sample_id,
                "Original GSE ID": sample.original_gse, "Dataset ID": sample.dataset_id,
                "execution_error_type": record.execution_error_type,
                "attempt_count": record.attempt_count,
                "retryable": record.retryable if record.retryable is not None else "",
                "unknown_reason": record.unknown_reason,
            })
