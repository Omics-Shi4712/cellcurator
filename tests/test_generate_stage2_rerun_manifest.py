from __future__ import annotations

from generate_stage2_rerun_manifest import (
    FAILURE_KEYWORDS,
    build_failure_only_manifest_rows,
    build_sampling_time_manifest_rows,
    merge_manifest_rows,
)


def test_failure_keywords_cover_bilingual_fail_terms():
    assert FAILURE_KEYWORDS == [
        "失败",
        "请求失败",
        "抽取失败",
        "GSM事实抽取失败",
        "fail",
        "failed",
        "failure",
        "request failed",
        "extraction failed",
        "fact extraction failed",
        "fact timeout",
        "timeout",
    ]


def test_build_failure_only_manifest_rows_escalates_group_on_stage1_failure():
    rows = [
        {
            "Source dataset": "GSE1",
            "Sample ID": "GSM1",
            "Experiment design ID": "GSE1_D1",
            "Patient ID": "unknown: 关系字段任务请求失败",
            "Sampling time": "24 h",
        },
        {
            "Source dataset": "GSE1",
            "Sample ID": "GSM2",
            "Experiment design ID": "GSE1_D1",
            "Patient ID": "P2",
            "Sampling time": "unknown: GSM事实抽取失败",
        },
    ]

    manifest = build_failure_only_manifest_rows(
        rows,
        source_label="sample_info.csv",
        reason_prefix="auto rerun",
    )

    assert len(manifest) == 2
    assert {row["gsm_id"] for row in manifest} == {"GSM1", "GSM2"}
    assert all(row["scope"] == "gse" for row in manifest)
    assert all(row["stage"] == "stage1_relationship" for row in manifest)
    assert all(row["task_name"] == "rerun_full_pipeline" for row in manifest)
    assert all(row["entity_id"] == "GSE1" for row in manifest)
    assert all("relationship" in row["reason_type"] for row in manifest)


def test_build_failure_only_manifest_rows_keeps_stage2_only_gsms_local():
    rows = [
        {
            "Source dataset": "GSE2",
            "Sample ID": "GSM3",
            "Experiment design ID": "GSE2_D1",
            "Sampling time": "unknown: GSM事实抽取失败",
            "Sampling location": "brain",
        },
        {
            "Source dataset": "GSE2",
            "Sample ID": "GSM4",
            "Experiment design ID": "GSE2_D1",
            "Sampling time": "36 h",
            "Sampling location": "unknown: fact timeout",
        },
    ]

    manifest = build_failure_only_manifest_rows(
        rows,
        source_label="sample_info.csv",
        reason_prefix="auto rerun",
    )

    assert len(manifest) == 2
    assert {row["gsm_id"] for row in manifest} == {"GSM3", "GSM4"}
    assert all(row["scope"] == "gsm" for row in manifest)
    assert all(row["stage"] == "stage2_facts" for row in manifest)
    assert all(row["task_name"] == "extract_gsm_facts" for row in manifest)
    assert all(row["reason_type"] == "facts" for row in manifest)


def test_merge_manifest_rows_preserves_group_and_sampling_time_entries():
    failure_rows = [
        {
            "gse_id": "GSE1",
            "gsm_id": "GSM1",
            "design_id": "GSE1_D1",
            "reason_type": "relationship",
            "task_name": "rerun_full_pipeline",
            "stage": "stage1_relationship",
            "scope": "gse",
            "reason": "auto rerun: stage1 failure in group",
            "source": "sample_info.csv",
            "entity_id": "GSE1",
        }
    ]
    sampling_rows = [
        {
            "gse_id": "GSE1",
            "gsm_id": "GSM1",
            "design_id": "GSE1_D1",
            "reason_type": "sampling_time",
            "task_name": "extract_gsm_facts",
            "stage": "stage2_facts",
            "scope": "gsm",
            "reason": "auto rerun: Sampling time=不适用-非时序",
            "source": "sample_info.csv",
            "entity_id": "GSM1",
        }
    ]

    merged = merge_manifest_rows(failure_rows, sampling_rows)

    assert len(merged) == 2
    assert {row["stage"] for row in merged} == {"stage1_relationship", "stage2_facts"}


def test_build_sampling_time_manifest_rows_marks_sampling_time_rows():
    rows = [
        {
            "Source dataset": "GSE3",
            "Sample ID": "GSM5",
            "Experiment design ID": "GSE3_D1",
            "Sampling time": "不适用-非时序",
        }
    ]

    manifest = build_sampling_time_manifest_rows(
        rows,
        source_label="sample_info.csv",
        include_nontimecourse_marker=True,
        reason_prefix="auto rerun",
    )

    assert len(manifest) == 1
    assert manifest[0]["stage"] == "stage2_facts"
    assert manifest[0]["scope"] == "gsm"
    assert manifest[0]["reason_type"] == "sampling_time"
