"""跨记录确定性校验：补充单条 Pydantic Schema 无法表达的覆盖和引用规则。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from .models import (
    AssignmentResult, DesignSummaryBatch, ExperimentDesignBase, RelationshipResult,
)


def validate_summary_coverage(result: DesignSummaryBatch, gsm_ids: Iterable[str]) -> None:
    """摘要响应必须完整覆盖当前分块，且每个 GSM 只能出现一次。"""
    expected = list(gsm_ids)
    actual = [item.gsm_id for item in result.summaries]
    if len(actual) != len(set(actual)):
        raise ValueError("summary response contains duplicate GSM IDs")
    if set(actual) != set(expected):
        raise ValueError("summary response must cover exactly the input GSM IDs")


def validate_assignment_coverage(result: AssignmentResult, gsm_ids: Iterable[str],
                                 design_keys: Iterable[str]) -> None:
    """校验设计引用合法、分配无重复，并完整覆盖当前输入分块。"""
    expected = set(gsm_ids)
    allowed_designs = set(design_keys)
    assigned: list[str] = []
    response_design_keys = [group.design_key for group in result.design_assignments]
    if len(response_design_keys) != len(set(response_design_keys)):
        raise ValueError("each design key may appear only once")
    for group in result.design_assignments:
        if group.design_key not in allowed_designs:
            raise ValueError(f"unknown design key: {group.design_key}")
        if not group.gsm_ids:
            raise ValueError("empty design assignment must be omitted")
        if len(group.gsm_ids) != len(set(group.gsm_ids)):
            raise ValueError("duplicate GSM within one design assignment")
        if not set(group.gsm_ids) <= expected:
            raise ValueError("assignment contains GSM outside the input batch")
        assigned.extend(group.gsm_ids)
    unassigned = [item.gsm_id for item in result.unassigned_gsms]
    if len(unassigned) != len(set(unassigned)) or not set(unassigned) <= expected:
        raise ValueError("duplicate or illegal unassigned GSM")
    if set(assigned) & set(unassigned):
        raise ValueError("GSM cannot be both assigned and unassigned")
    covered = set(assigned) | set(unassigned)
    if covered != expected:
        raise ValueError("assignment must cover exactly the input GSM batch")


def validate_relationships(result: RelationshipResult, gsm_ids: Iterable[str]) -> None:
    """关系响应必须与输入 GSM 一一对应，避免静默漏行或重复行。"""
    expected = list(gsm_ids)
    actual = [record.sample_id for record in result.records]
    if sorted(actual) != sorted(expected) or len(actual) != len(set(actual)):
        raise ValueError("relationship response must contain one record per input GSM")


def make_design_id(gse_id: str, design: ExperimentDesignBase, gsm_ids: Iterable[str]) -> str:
    """根据设计语义和完整成员集合生成可复现的稳定设计 ID。"""
    # status/status_reason 不参与 ID；成员或设计定义变化时 ID 才应变化。
    definition = {
        "gse_id": gse_id,
        "subject_model_scope": design.subject_model_scope,
        "intervention_arm": design.intervention_arm,
        "time_relationship": design.time_relationship,
        "pairing_description": design.pairing_description,
        "experiment_design": design.experiment_design,
        "assignment_criteria": design.assignment_criteria,
        "shared_baseline_criteria": design.shared_baseline_criteria,
        "members": sorted(set(gsm_ids)),
    }
    payload = json.dumps(definition, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode()
    return f"{gse_id}_D_{hashlib.sha256(payload).hexdigest()[:8]}"
