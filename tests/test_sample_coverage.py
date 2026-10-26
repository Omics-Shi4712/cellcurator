#!/usr/bin/env python3
"""
测试：验证四类表对原始样本的覆盖率

原始样本: data_projects/v4_0811/2604-2606数据处理过程-0811-filter.xls
四类表:
  - rerun_output/sample_info.csv (主表)
  - sample_info_uncertain.csv (uncertain)
  - sample_info_unassigned.csv (unassigned)
  - sample_info_fallback.csv (fallback)

匹配键: (gse_id, gsm_id)
"""
import pandas as pd
from pathlib import Path

BASE_DIR = Path("data_projects/v4_0811")
ORIGINAL_FILE = BASE_DIR / "2604-2606数据处理过程-0811-filter.xls"
RERUN_DIR = BASE_DIR / "output/rerun_output"
CODE_TEST_DIR = Path("/gpfs/hybrid/zzh/work/GEO/code_test/result")

def main():
    # 1. 读取原始样本表
    print("=== 读取原始样本表 ===")
    original = pd.read_excel(ORIGINAL_FILE, dtype=str)
    print(f"原始样本行数: {len(original)}")
    print(f"原始样本唯一 gsm_id: {original['gsm_id'].nunique()}")
    print(f"原始样本唯一 (gse_id, gsm_id): {original.groupby(['gse_id','gsm_id']).ngroups}")

    # 创建原始样本的 (gse_id, gsm_id) 集合
    original_keys = set(zip(original['gse_id'].str.strip(), original['gsm_id'].str.strip()))

    # 2. 读取四类表
    print("\n=== 读取四类表 ===")
    tables = {
        "main": RERUN_DIR / "sample_info.csv",
        "uncertain": CODE_TEST_DIR / "sample_info_uncertain.csv",
        "unassigned": CODE_TEST_DIR / "sample_info_unassigned.csv",
        "fallback": CODE_TEST_DIR / "sample_info_fallback.csv",
    }

    all_table_keys = set()
    table_stats = {}

    for name, path in tables.items():
        df = pd.read_csv(path, dtype=str)
        keys = set(zip(df['Source dataset'].str.strip(), df['Sample ID'].str.strip()))
        all_table_keys.update(keys)
        table_stats[name] = {
            'rows': len(df),
            'unique_gsm': df['Sample ID'].nunique(),
            'unique_keys': len(keys)
        }
        print(f"{name:12s}: {len(df):4d} 行, {len(keys):4d} 个唯一 (gse, gsm)")

    # 3. 计算覆盖率
    print("\n=== 覆盖率分析 ===")
    covered = original_keys & all_table_keys
    uncovered = original_keys - all_table_keys

    print(f"原始样本 (gse, gsm) 键总数: {len(original_keys)}")
    print(f"四类表覆盖的键数: {len(covered)}")
    print(f"未覆盖的键数: {len(uncovered)}")
    print(f"覆盖率: {len(covered)/len(original_keys)*100:.2f}%")

    # 4. 分析未覆盖样本
    if len(uncovered) > 0:
        print("\n=== 未覆盖样本分析 ===")
        uncovered_df = original[
            original.apply(lambda r: (r['gse_id'].strip(), r['gsm_id'].strip()) in uncovered, axis=1)
        ]

        print(f"未覆盖样本详情 (前20):")
        print(uncovered_df[['gse_id', 'gsm_id', 'dataset_id', 'database']].head(20).to_string(index=False))

        # 检查这些 gsm_id 是否在四类表里（但 gse 不同）
        uncovered_gsms = set(uncovered_df['gsm_id'].str.strip())
        table_gsms = set()
        for name, path in tables.items():
            df = pd.read_csv(path, dtype=str)
            table_gsms.update(df['Sample ID'].str.strip())

        gsm_in_tables = uncovered_gsms & table_gsms
        print(f"\n未覆盖的 {len(uncovered_gsms)} 个 gsm_id 中:")
        print(f"  - 在四类表中存在（gse不同）: {len(gsm_in_tables)}")
        print(f"  - 完全不在四类表中: {len(uncovered_gsms - table_gsms)}")

        if len(gsm_in_tables) > 0:
            # 显示 GSE 不匹配的案例
            print("\n=== GSE 不匹配案例（前10个）===")
            gsm_to_table_gse = {}
            for name, path in tables.items():
                df = pd.read_csv(path, dtype=str)
                for _, row in df.iterrows():
                    gsm = row['Sample ID'].strip()
                    gse = row['Source dataset'].strip()
                    gsm_to_table_gse.setdefault(gsm, set()).add(gse)

            mismatch_examples = []
            for _, row in uncovered_df.head(10).iterrows():
                gsm = row['gsm_id'].strip()
                original_gse = row['gse_id'].strip()
                table_gses = gsm_to_table_gse.get(gsm, set())
                if table_gses:
                    mismatch_examples.append({
                        'gsm_id': gsm,
                        'original_gse': original_gse,
                        'table_gse': ', '.join(sorted(table_gses))
                    })

            if mismatch_examples:
                mismatch_df = pd.DataFrame(mismatch_examples)
                print(mismatch_df.to_string(index=False))

        # 保存未覆盖样本
        uncovered_df.to_csv("tests/uncovered_samples.csv", index=False)
        print(f"\n未覆盖样本已保存到: tests/uncovered_samples.csv")

    else:
        print("\n✅ 所有原始样本都已覆盖！")

    return len(uncovered) == 0

if __name__ == "__main__":
    success = main()
    exit(0 if success else 1)
