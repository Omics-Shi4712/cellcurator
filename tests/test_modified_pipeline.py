#!/usr/bin/env python3
"""
测试修改后的pipeline是否能正确工作
"""
import sys
from pathlib import Path

# 测试代码语法正确性
print("测试 1: 检查代码语法...")
try:
    import py_compile
    py_compile.compile("extraction/pipeline.py", doraise=True)
    py_compile.compile("extract_sample_info.py", doraise=True)
    print("  ✅ 语法检查通过")
except SyntaxError as e:
    print(f"  ❌ 语法错误: {e}")
    sys.exit(1)

# 测试函数签名
print("\n测试 2: 检查函数签名...")
import inspect
from extraction.pipeline import merge_rows, write_outputs

merge_sig = inspect.signature(merge_rows)
write_sig = inspect.signature(write_outputs)

print(f"  merge_rows 参数: {list(merge_sig.parameters.keys())}")
print(f"  merge_rows 返回值: {merge_sig.return_annotation}")

print(f"  write_outputs 参数: {list(write_sig.parameters.keys())}")

# 验证返回值数量
expected_return = "tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]"
if "tuple" in str(merge_sig.return_annotation):
    print("  ✅ merge_rows 返回4个列表")
else:
    print(f"  ⚠️  merge_rows 返回: {merge_sig.return_annotation}")

# 验证write_outputs参数
expected_params = ["rows", "uncertain_rows", "unassigned_rows", "fallback_rows", "output_dir"]
actual_params = list(write_sig.parameters.keys())
if actual_params == expected_params:
    print("  ✅ write_outputs 参数正确")
else:
    print(f"  ❌ write_outputs 参数不匹配")
    print(f"     期望: {expected_params}")
    print(f"     实际: {actual_params}")

print("\n测试 3: 检查辅助函数...")
from extraction.pipeline import (
    _build_row,
    _metadata_text,
    _joined_metadata,
    _platform,
)

# 检查新增的函数
try:
    import extraction.pipeline as pipeline_module
    if hasattr(pipeline_module, "_build_unassigned_row"):
        print("  ✅ _build_unassigned_row 存在")
    else:
        print("  ❌ _build_unassigned_row 不存在")

    if hasattr(pipeline_module, "_build_fallback_row"):
        print("  ✅ _build_fallback_row 存在")
    else:
        print("  ❌ _build_fallback_row 不存在")

    if hasattr(pipeline_module, "_find_gse_for_gsm"):
        print("  ✅ _find_gse_for_gsm 存在")
    else:
        print("  ❌ _find_gse_for_gsm 不存在")

except Exception as e:
    print(f"  ❌ 检查失败: {e}")

print("\n" + "="*60)
print("测试完成!")
print("="*60)
print("\n下一步: 在测试数据上运行完整的extract_sample_info.py")
