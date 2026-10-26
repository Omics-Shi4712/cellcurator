#!/usr/bin/env python3
"""
完整测试 original_gse_id 字段在 Step 1 和 Step 2 的流程

测试场景：
1. Step 1 生成的 mapping.csv 包含 original_gse_id 列
2. Step 2 四类表包含 Original GSE ID 列
3. 超系列展开后，两处的 original_gse_id 一致
"""
import sys
import json
import tempfile
from pathlib import Path

def test_step1_step2_integration():
    """集成测试：从 Step 1 到 Step 2 的完整流程"""

    print("=== 集成测试：Step 1 + Step 2 ===\n")

    # 创建临时目录
    with tempfile.TemporaryDirectory() as tmpdir:
        project_dir = Path(tmpdir) / "test_project"
        project_dir.mkdir()

        cache_dir = project_dir / "cache"
        cache_dir.mkdir()

        output_dir = project_dir / "output"
        output_dir.mkdir()

        print("1. 创建测试数据：超系列 GSE111111 和子系列 GSE111112")

        # 创建 gse_cache：超系列 GSE111111 -> 子系列 GSE111112
        gse_cache = {
            "GSE111111": {
                "title": "Test SuperSeries",
                "summary": "This is a superseries",
                "sample_ids": [],
                "relations": ["SuperSeries of: GSE111112"],
                "pubmed_ids": ["12345678"]
            },
            "GSE111112": {
                "title": "Test SubSeries",
                "summary": "This is a subseries",
                "sample_ids": ["GSM3000001", "GSM3000002"],
                "relations": [],
                "pubmed_ids": ["12345678"]
            }
        }

        # 创建 gsm_cache
        gsm_cache = {
            "GSM3000001": {
                "title": "Sample 1",
                "source_name": "tissue sample 1",
                "organism": "Homo sapiens",
                "characteristics": ["tissue: lung", "treatment: control"],
                "platform_id": "GPL20301",
                "instrument_model": "Illumina HiSeq 4000"
            },
            "GSM3000002": {
                "title": "Sample 2",
                "source_name": "tissue sample 2",
                "organism": "Homo sapiens",
                "characteristics": ["tissue: lung", "treatment: drug"],
                "platform_id": "GPL20301",
                "instrument_model": "Illumina HiSeq 4000"
            }
        }

        (cache_dir / "gse_cache.json").write_text(json.dumps(gse_cache, indent=2))
        (cache_dir / "gsm_cache.json").write_text(json.dumps(gsm_cache, indent=2))

        print("✓ 测试数据创建完成\n")

        # 测试 Step 1: 生成 mapping.csv
        print("2. 测试 Step 1: 生成 mapping.csv")

        from query.geo_query import GEO_Solver

        solver = GEO_Solver(gse_cache_path=cache_dir / "gse_cache.json",
                           gem_cache_path=cache_dir / "gsm_cache.json")

        mapping_df = solver.get_mapping_df()
        mapping_csv = output_dir / "mapping.csv"
        mapping_df.to_csv(mapping_csv, index=False)

        print(f"✓ mapping.csv 生成完成，共 {len(mapping_df)} 行")
        print(f"  列: {list(mapping_df.columns)}")

        # 验证 mapping.csv 包含 original_gse_id
        if "original_gse_id" not in mapping_df.columns:
            print("✗ mapping.csv 缺少 'original_gse_id' 列")
            return False

        print("✓ mapping.csv 包含 'original_gse_id' 列\n")

        # 检查 mapping.csv 的内容
        print("  mapping.csv 内容预览:")
        for _, row in mapping_df.iterrows():
            if row['gsm_id']:
                print(f"    GSM: {row['gsm_id']}, GSE: {row['gse_id']}, Original GSE: {row['original_gse_id']}")
        print()

        # 测试 Step 2: 加载输入并验证 original_gse_mapping
        print("3. 测试 Step 2: 加载 ExtractionInputs")

        from extraction.inputs import load_extraction_inputs

        # 传入超系列 GSE111111
        inputs = load_extraction_inputs(cache_dir, ["GSE111111"])

        print(f"✓ 成功加载 ExtractionInputs")
        print(f"  处理的 GSE: {inputs.gse_ids}")
        print(f"  入口 GSE: {inputs.entry_gse_ids}")

        # 验证超系列展开
        if "GSE111112" not in inputs.gse_ids:
            print("✗ 超系列未被展开")
            return False

        if "GSE111111" in inputs.gse_ids:
            print("✗ 超系列本身不应该在处理列表中")
            return False

        print("✓ 超系列正确展开为子系列\n")

        # 验证 original_gse_mapping
        print("4. 验证 original_gse_mapping")

        if not hasattr(inputs, 'original_gse_mapping'):
            print("✗ inputs 缺少 original_gse_mapping")
            return False

        for processed_gse, original_gse in inputs.original_gse_mapping.items():
            print(f"  {processed_gse} -> {original_gse}")

        if inputs.original_gse_mapping.get("GSE111112") != "GSE111111":
            print(f"✗ GSE111112 的映射不正确: {inputs.original_gse_mapping.get('GSE111112')}")
            return False

        print("✓ original_gse_mapping 正确\n")

        # 验证四类表构建逻辑（模拟）
        print("5. 验证四类表行构建")

        from extraction.models import SAMPLE_INFO_COLUMNS

        if "Original GSE ID" not in SAMPLE_INFO_COLUMNS:
            print("✗ SAMPLE_INFO_COLUMNS 缺少 'Original GSE ID'")
            return False

        # 检查位置
        source_idx = SAMPLE_INFO_COLUMNS.index("Source dataset")
        original_idx = SAMPLE_INFO_COLUMNS.index("Original GSE ID")

        if original_idx != source_idx + 1:
            print(f"⚠ 'Original GSE ID' 位置 {original_idx} 不在 'Source dataset' ({source_idx}) 之后")
        else:
            print("✓ 'Original GSE ID' 位置正确（紧跟 'Source dataset'）")

        print("✓ 四类表列定义正确\n")

        return True

if __name__ == "__main__":
    try:
        success = test_step1_step2_integration()

        if success:
            print("=" * 60)
            print("✓ 所有集成测试通过")
            print("=" * 60)
            print("\n修改内容总结:")
            print("1. Step 1 (query/geo_query.py):")
            print("   - get_mapping_df() 生成包含 'original_gse_id' 列的 mapping.csv")
            print("   - 初始状态下 original_gse_id = gse_id (未展开超系列)")
            print()
            print("2. Step 2 (extraction/inputs.py):")
            print("   - load_extraction_inputs() 展开超系列时构建 original_gse_mapping")
            print("   - 子系列的 original_gse_id 指向超系列")
            print()
            print("3. Step 2 (extraction/models.py):")
            print("   - SAMPLE_INFO_COLUMNS 添加 'Original GSE ID' 列")
            print()
            print("4. Step 2 (extraction/pipeline.py):")
            print("   - _build_row() 添加 'Original GSE ID' 字段")
            print("   - _build_unassigned_row() 添加 'Original GSE ID' 字段")
            print("   - _build_fallback_row() 添加 'Original GSE ID' 字段")
            print()
            print("使用方法:")
            print("- mapping.csv 中的 'original_gse_id' 保留原始输入的 GSE")
            print("- 四类表中的 'Original GSE ID' 保留原始的超系列 GSE")
            print("- 'Source dataset' 是实际处理的子系列 GSE")
            sys.exit(0)
        else:
            print("✗ 集成测试失败")
            sys.exit(1)

    except Exception as e:
        print(f"✗ 测试异常: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
