#!/usr/bin/env python3
"""
测试 original_gse_id 字段的修改

验证：
1. Step 1 的 mapping.csv 包含 original_gse_id 列
2. Step 2 的四类表包含 Original GSE ID 列
3. 超系列展开后，Original GSE ID 正确指向原始超系列
"""
import sys
from pathlib import Path

# 测试 1: 验证 extraction/inputs.py 的修改
print("=== 测试 1: ExtractionInputs 是否包含 original_gse_mapping ===")
try:
    from extraction.inputs import ExtractionInputs
    import inspect

    sig = inspect.signature(ExtractionInputs)
    params = list(sig.parameters.keys())

    if 'original_gse_mapping' in params:
        print("✓ ExtractionInputs 包含 original_gse_mapping 字段")
    else:
        print("✗ ExtractionInputs 缺少 original_gse_mapping 字段")
        sys.exit(1)
except Exception as e:
    print(f"✗ 导入失败: {e}")
    sys.exit(1)

# 测试 2: 验证 extraction/models.py 的修改
print("\n=== 测试 2: SAMPLE_INFO_COLUMNS 是否包含 Original GSE ID ===")
try:
    from extraction.models import SAMPLE_INFO_COLUMNS

    if "Original GSE ID" in SAMPLE_INFO_COLUMNS:
        idx = SAMPLE_INFO_COLUMNS.index("Original GSE ID")
        print(f"✓ SAMPLE_INFO_COLUMNS 包含 'Original GSE ID' (位置 {idx})")

        # 检查位置是否在 Source dataset 之后
        source_idx = SAMPLE_INFO_COLUMNS.index("Source dataset")
        if idx == source_idx + 1:
            print(f"✓ 'Original GSE ID' 紧跟在 'Source dataset' 之后")
        else:
            print(f"⚠ 'Original GSE ID' 位置为 {idx}, 'Source dataset' 位置为 {source_idx}")
    else:
        print("✗ SAMPLE_INFO_COLUMNS 缺少 'Original GSE ID'")
        sys.exit(1)
except Exception as e:
    print(f"✗ 导入失败: {e}")
    sys.exit(1)

# 测试 3: 验证 query/geo_query.py 的修改
print("\n=== 测试 3: get_mapping_df 是否生成 original_gse_id 列 ===")
try:
    from query.geo_query import GEO_Solver
    import pandas as pd

    # 创建一个模拟的 solver
    solver = GEO_Solver()
    solver.cache_gse = {
        "GSE123456": {
            "pubmed_ids": ["12345678"],
            "sample_ids": ["GSM1111111", "GSM1111112"]
        }
    }

    mapping_df = solver.get_mapping_df()

    if "original_gse_id" in mapping_df.columns:
        print("✓ mapping_df 包含 'original_gse_id' 列")
        print(f"  列顺序: {list(mapping_df.columns)}")

        # 验证值是否正确
        if all(mapping_df["gse_id"] == mapping_df["original_gse_id"]):
            print("✓ Step 1: original_gse_id 与 gse_id 一致（未展开超系列时）")
        else:
            print("✗ original_gse_id 与 gse_id 不一致")
            sys.exit(1)
    else:
        print("✗ mapping_df 缺少 'original_gse_id' 列")
        sys.exit(1)
except Exception as e:
    print(f"✗ 测试失败: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

# 测试 4: 验证 load_extraction_inputs 的超系列展开逻辑
print("\n=== 测试 4: load_extraction_inputs 的 original_gse_mapping ===")
try:
    from extraction.inputs import load_extraction_inputs
    import json
    import tempfile

    # 创建临时 cache
    with tempfile.TemporaryDirectory() as tmpdir:
        cache_dir = Path(tmpdir)

        # 模拟 gse_cache: GSE111111 是超系列，GSE111112 是子系列
        gse_cache = {
            "GSE111111": {
                "sample_ids": [],
                "relations": ["SuperSeries of: GSE111112"]
            },
            "GSE111112": {
                "sample_ids": ["GSM2222221", "GSM2222222"],
                "relations": []
            }
        }

        gsm_cache = {
            "GSM2222221": {"organism": "Homo sapiens"},
            "GSM2222222": {"organism": "Homo sapiens"}
        }

        (cache_dir / "gse_cache.json").write_text(json.dumps(gse_cache))
        (cache_dir / "gsm_cache.json").write_text(json.dumps(gsm_cache))

        # 加载，传入超系列 GSE111111
        inputs = load_extraction_inputs(cache_dir, ["GSE111111"])

        # 验证
        if "GSE111112" in inputs.gse_ids:
            print("✓ 超系列 GSE111111 被展开为子系列 GSE111112")
        else:
            print(f"✗ 展开失败，gse_ids = {inputs.gse_ids}")
            sys.exit(1)

        if "GSE111111" not in inputs.gse_ids:
            print("✓ 超系列 GSE111111 本身不在处理列表中")
        else:
            print("✗ 超系列不应该被处理")
            sys.exit(1)

        # 验证 original_gse_mapping
        if hasattr(inputs, 'original_gse_mapping'):
            original = inputs.original_gse_mapping.get("GSE111112")
            if original == "GSE111111":
                print(f"✓ GSE111112 的 original_gse_id 正确映射到 GSE111111")
            else:
                print(f"✗ 映射错误: GSE111112 -> {original} (期望 GSE111111)")
                sys.exit(1)
        else:
            print("✗ inputs 缺少 original_gse_mapping 属性")
            sys.exit(1)

except Exception as e:
    print(f"✗ 测试失败: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

print("\n=== 所有测试通过 ===")
print("\n修改总结:")
print("1. ExtractionInputs 添加了 original_gse_mapping 字段")
print("2. SAMPLE_INFO_COLUMNS 添加了 'Original GSE ID' 列")
print("3. get_mapping_df 生成包含 'original_gse_id' 列的 mapping")
print("4. load_extraction_inputs 正确构建超系列到子系列的映射")
print("5. 四类表构建函数 (_build_row, _build_unassigned_row, _build_fallback_row) 已修改")
print("\n下一步：运行完整的 Step 1 和 Step 2 测试")
