#!/usr/bin/env python3
"""快速测试 step2 rerun workflow

使用当前的 rerun_output 数据验证回填逻辑是否正确
"""
from __future__ import annotations

import csv
from pathlib import Path


def load_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def count_failures(rows: list[dict[str, str]]) -> dict[str, int]:
    fact_markers = ("unknown: GSM事实抽取失败", "unknown: GSM fact extraction failed")
    relationship_markers = ("unknown: 关系字段任务请求失败", "unknown: relationship task request failed")
    nontimecourse_marker = "不适用-非时序"

    fact_fields = (
        "Sampling time", "Sampling location", "Sampling location category",
        "Sampling cell", "Cell sorting", "Number of cells in the sample",
        "Technology", "Age", "Sequencing method",
    )
    relationship_fields = (
        "Patient ID", "Therapeutic regimen recorded in the data source",
        "Therapeutic regimen", "Additional information about the therapeutic regimen",
        "Drug type", "Administration dosage", "Cancer subtype recorded in the data source",
        "Cancer subtype", "Primary or Metastatic", "Additional information about the cancer",
        "Original response status", "Response group", "Response group category",
    )

    fact_failures = 0
    relationship_failures = 0
    nontimecourse_count = 0

    for row in rows:
        if any(row.get(field) in fact_markers for field in fact_fields):
            fact_failures += 1
        if any(row.get(field) in relationship_markers for field in relationship_fields):
            relationship_failures += 1
        if row.get("Sampling time") == nontimecourse_marker:
            nontimecourse_count += 1

    return {
        "total": len(rows),
        "fact_failures": fact_failures,
        "relationship_failures": relationship_failures,
        "nontimecourse": nontimecourse_count,
    }


def main():
    project = Path("data_projects/v4_0811")
    baseline_csv = project / "output" / "sample_info.csv"
    rerun_csv = project / "output" / "rerun_output" / "sample_info.csv"

    if not baseline_csv.exists():
        print(f"ERROR: {baseline_csv} not found")
        return 1

    if not rerun_csv.exists():
        print(f"ERROR: {rerun_csv} not found")
        return 1

    print("="*70)
    print("Step 2 Rerun Workflow - 回填结果验证")
    print("="*70)

    baseline_rows = load_csv(baseline_csv)
    rerun_rows = load_csv(rerun_csv)

    baseline_stats = count_failures(baseline_rows)
    rerun_stats = count_failures(rerun_rows)

    print("\n【Baseline（原始全量运行）】")
    print(f"  总行数: {baseline_stats['total']}")
    print(f"  GSM事实抽取失败: {baseline_stats['fact_failures']}")
    print(f"  关系字段任务请求失败: {baseline_stats['relationship_failures']}")
    print(f"  不适用-非时序: {baseline_stats['nontimecourse']}")

    print("\n【Rerun Output（重跑 + 回填后）】")
    print(f"  总行数: {rerun_stats['total']}")
    print(f"  GSM事实抽取失败: {rerun_stats['fact_failures']}")
    print(f"  关系字段任务请求失败: {rerun_stats['relationship_failures']}")
    print(f"  不适用-非时序: {rerun_stats['nontimecourse']}")

    print("\n【改进效果】")
    row_change = rerun_stats['total'] - baseline_stats['total']
    fact_fixed = baseline_stats['fact_failures'] - rerun_stats['fact_failures']
    relationship_fixed = baseline_stats['relationship_failures'] - rerun_stats['relationship_failures']
    nontimecourse_fixed = baseline_stats['nontimecourse'] - rerun_stats['nontimecourse']

    print(f"  行数变化: {row_change:+d} ({rerun_stats['total']/baseline_stats['total']*100:.1f}% of baseline)")
    print(f"  GSM事实失败修复: {fact_fixed} ({fact_fixed/max(baseline_stats['fact_failures'],1)*100:.1f}%)")
    print(f"  关系字段失败修复: {relationship_fixed} ({relationship_fixed/max(baseline_stats['relationship_failures'],1)*100:.1f}%)")
    print(f"  不适用-非时序修复: {nontimecourse_fixed} ({nontimecourse_fixed/max(baseline_stats['nontimecourse'],1)*100:.1f}%)")

    # 验证特定样本
    print("\n【样本验证】")
    test_samples = ["GSM3239869", "GSM6284912", "GSM4094251"]
    rerun_dict = {r["Sample ID"]: r for r in rerun_rows}

    for gsm in test_samples:
        row = rerun_dict.get(gsm)
        if row:
            sampling_time = row.get("Sampling time", "")[:40]
            patient_id = row.get("Patient ID", "")[:40]
            has_fact_failure = "GSM事实抽取失败" in sampling_time or "fact extraction failed" in sampling_time
            has_rel_failure = "关系字段任务请求失败" in patient_id or "relationship task request failed" in patient_id
            status = "✓" if not has_fact_failure and not has_rel_failure else "✗"
            print(f"  {status} {gsm}: Sampling time={sampling_time}...")
        else:
            print(f"  ✗ {gsm}: NOT FOUND")

    print("\n" + "="*70)

    # 结论
    if rerun_stats['fact_failures'] == 0 and rerun_stats['nontimecourse'] == 0 and rerun_stats['relationship_failures'] < baseline_stats['relationship_failures']:
        print("✓ 回填成功！所有 GSM 事实失败和非时序标记已修复，关系字段失败大幅减少。")
        return 0
    elif rerun_stats['fact_failures'] == 0 and rerun_stats['nontimecourse'] == 0:
        print("✓ 回填部分成功。所有 GSM 事实失败和非时序标记已修复，但仍有部分关系字段失败。")
        print(f"  剩余 {rerun_stats['relationship_failures']} 个关系字段失败需要重新运行 rerun。")
        return 0
    else:
        print("✗ 回填未完成。仍有失败样本需要处理。")
        if rerun_stats['nontimecourse'] > 0:
            print(f"  提示：仍有 {rerun_stats['nontimecourse']} 个 \"不适用-非时序\" 样本，使用 --include-nontimecourse-marker 参数回填")
        return 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
