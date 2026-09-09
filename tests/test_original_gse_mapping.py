"""验证 original_gse_mapping 修复：超系列GSE ID应与mapping.csv一致。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from extraction.inputs import load_extraction_inputs

DATA_PROJECT = Path("/gpfs/hybrid/zzh/work/GEO/cellcurator/data_projects/v4_0904")
CACHE_DIR = DATA_PROJECT / "cache"
MAPPING_PATH = DATA_PROJECT / "output" / "mapping.csv"


def load_gse_original_overrides(mapping_path: Path) -> dict[str, str]:
    import csv
    result: dict[str, str] = {}
    with mapping_path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            gse = str(row.get("gse_id") or "").strip()
            orig = str(row.get("original_gse_id") or "").strip()
            if gse and orig:
                result[gse] = orig
    return result


def test_superseries_ids_match_mapping():
    overrides = load_gse_original_overrides(MAPPING_PATH)

    # 找几个真正的超系列对（gse_id != original_gse_id）
    superseries_pairs = {k: v for k, v in overrides.items() if k != v}
    print(f"mapping中真正的超系列样本数: {len(superseries_pairs)}")

    if not superseries_pairs:
        print("SKIP: 没有超系列样本")
        return

    # 只取前5个作为测试用例
    test_gse_ids = list(superseries_pairs.keys())[:5]
    inputs_with_fix = load_extraction_inputs(CACHE_DIR, test_gse_ids, overrides)
    inputs_without_fix = load_extraction_inputs(CACHE_DIR, test_gse_ids)

    print("\n--- 修复前后对比 (前5个超系列GSE) ---")
    all_correct = True
    for gse_id in test_gse_ids:
        expected = superseries_pairs[gse_id]
        got_with = inputs_with_fix.original_gse_mapping.get(gse_id, "N/A")
        got_without = inputs_without_fix.original_gse_mapping.get(gse_id, "N/A")
        correct = got_with == expected
        if not correct:
            all_correct = False
        status = "✅" if correct else "❌"
        print(f"  {status} {gse_id}:")
        print(f"    期望 (mapping): {expected}")
        print(f"    修复后:         {got_with}")
        print(f"    修复前:         {got_without}")

    print()
    if all_correct:
        print("✅ 修复验证通过：original_gse_mapping 与 mapping.csv 一致")
    else:
        print("❌ 修复仍有问题")
    return all_correct


if __name__ == "__main__":
    test_superseries_ids_match_mapping()
