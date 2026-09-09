#!/usr/bin/env python3
"""测试 _strip_json_fence 修复是否能正确处理markdown包裹的JSON。"""

import json
from extraction.tasks import _strip_json_fence

# 测试用例1: markdown包裹的JSON（这是导致2416个失败的原因）
test_input_1 = '''```json
{
  "Sampling time": "unknown",
  "Sampling location": "Blood",
  "Technology": "RNA-seq",
  "Sequencing method": "GRO-seq"
}
```'''

# 测试用例2: 正常的JSON字符串
test_input_2 = '{"key": "value"}'

# 测试用例3: 带有json标记的markdown
test_input_3 = '''```json
{"nested": {"field": "value"}}
```'''

# 测试用例4: 多行JSON
test_input_4 = '''```json
{
  "field1": "value1",
  "field2": {
    "nested": "value2"
  }
}
```'''

print("=" * 60)
print("测试 _strip_json_fence 函数")
print("=" * 60)

for i, test_input in enumerate([test_input_1, test_input_2, test_input_3, test_input_4], 1):
    print(f"\n测试用例 {i}:")
    print(f"输入: {test_input[:50]}...")

    try:
        cleaned = _strip_json_fence(test_input)
        print(f"清理后: {cleaned[:50]}...")

        parsed = json.loads(cleaned)
        print(f"✅ 解析成功: {json.dumps(parsed, ensure_ascii=False)[:80]}")
    except Exception as e:
        print(f"❌ 解析失败: {e}")

print("\n" + "=" * 60)
print("测试完成")
print("=" * 60)
