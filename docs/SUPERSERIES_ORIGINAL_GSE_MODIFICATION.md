# 超系列原始 GSE ID 补充方案

## 问题背景

cellcurator 在处理 GEO 数据时，会自动展开超系列（SuperSeries）到子系列（SubSeries）：

- **Step 1** 生成的 `mapping.csv` 记录 GSM 所属的 GSE（可能是超系列）
- **Step 2** 检测到超系列后，只处理子系列，不处理超系列本身
- **四类表** 中的 `Source dataset` 列记录实际处理的子系列 GSE

导致结果：
- 原始表格中的超系列 GSE 信息丢失
- 按原始 GSE 匹配时会失败
- 溯源困难

## 解决方案

在 **Step 1** 和 **Step 2** 中都添加 `original_gse_id` / `Original GSE ID` 字段：

### Step 1: mapping.csv
- 添加 `original_gse_id` 列
- 在 Step 1 阶段，`original_gse_id` = `gse_id`（未展开超系列）
- 列顺序：`pubmed_id, gse_id, gsm_id, original_gse_id`

### Step 2: 四类表
- 添加 `Original GSE ID` 列
- 如果 GSE 是从超系列展开的，`Original GSE ID` = 超系列 GSE
- 如果 GSE 本身就是叶子，`Original GSE ID` = `Source dataset`
- 列顺序：`Source dataset` 后紧跟 `Original GSE ID`

## 修改内容

### 1. query/geo_query.py

修改 `GEO_Solver.get_mapping_df()` 方法：

```python
# 第 520-528 行
if sample_ids:
    for gsm in sample_ids:
        rows.append({
            "pubmed_id": pubmed_ids_str,
            "gse_id": gse_id,
            "gsm_id": gsm,
            "original_gse_id": gse_id  # 新增：Step 1 时 original = current
        })
```

### 2. extraction/inputs.py

#### 2.1 修改 `ExtractionInputs` dataclass

```python
# 第 13-24 行
@dataclass(frozen=True)
class ExtractionInputs:
    gse_ids: tuple[str, ...]
    entry_gse_ids: tuple[str, ...]
    gse_cache: dict[str, dict[str, Any]]
    gsm_cache: dict[str, dict[str, Any]]
    official_gsms: dict[str, tuple[str, ...]]
    entry_paths: dict[str, tuple[str, ...]]
    pubmed_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    original_gse_mapping: dict[str, str] = field(default_factory=dict)  # 新增
```

#### 2.2 修改 `load_extraction_inputs()` 函数

```python
# 第 90 行之后添加
# 构建 original_gse_mapping: 处理的叶子 GSE -> 原始入口 GSE
# paths[leaf_gse] = (entry_gse, ..., parent_gse, leaf_gse)
original_gse_mapping = {}
for leaf_gse, path in paths.items():
    if len(path) > 1:
        # 超系列展开：路径第一个是入口超系列
        original_gse_mapping[leaf_gse] = path[0]
    else:
        # 本身就是叶子：original = processed
        original_gse_mapping[leaf_gse] = leaf_gse

return ExtractionInputs(..., original_gse_mapping)
```

### 3. extraction/models.py

修改 `SAMPLE_INFO_COLUMNS`：

```python
# 第 11-24 行
SAMPLE_INFO_COLUMNS = [
    "scCT-DB dataset ID", "Experiment design ID", "Sample ID", "Patient ID",
    "Source dataset", "Original GSE ID",  # 新增，紧跟 Source dataset
    "Experiment design", "Experiment design type",
    ...
]
```

### 4. extraction/pipeline.py

修改三个行构建函数，添加 `Original GSE ID` 字段：

#### 4.1 `_build_row()` - 主表和 uncertain 表

```python
# 第 545-552 行
design_type = "时序" if status == "include" else "非时序" if status == "exclude" else "uncertain"
original_gse = inputs.original_gse_mapping.get(gse_id, gse_id)  # 新增
row = {
    "scCT-DB dataset ID": "",
    "Experiment design ID": item.design["design_id"],
    **relation,
    "Source dataset": gse_id,
    "Original GSE ID": original_gse,  # 新增
    ...
}
```

#### 4.2 `_build_unassigned_row()` - unassigned 表

```python
# 第 586-593 行
original_gse = inputs.original_gse_mapping.get(gse_id, gse_id)  # 新增
row = {
    "scCT-DB dataset ID": "",
    "Experiment design ID": f"{gse_id}_UNASSIGNED",
    "Sample ID": gsm_id,
    "Patient ID": gsm_id,
    "Source dataset": gse_id,
    "Original GSE ID": original_gse,  # 新增
    ...
}
```

#### 4.3 `_build_fallback_row()` - fallback 表

```python
# 第 633-640 行
original_gse = inputs.original_gse_mapping.get(gse_id, gse_id)  # 新增
row = {
    "scCT-DB dataset ID": "",
    "Experiment design ID": f"{gse_id}_FALLBACK",
    "Sample ID": gsm_id,
    "Patient ID": gsm_id,
    "Source dataset": gse_id,
    "Original GSE ID": original_gse,  # 新增
    ...
}
```

## 测试

### 单元测试

```bash
.venv/bin/python3 tests/test_original_gse_modification.py
```

验证：
- ✓ ExtractionInputs 包含 original_gse_mapping 字段
- ✓ SAMPLE_INFO_COLUMNS 包含 'Original GSE ID' 列
- ✓ get_mapping_df 生成包含 'original_gse_id' 列的 mapping
- ✓ load_extraction_inputs 正确构建超系列到子系列的映射

### 集成测试

```bash
.venv/bin/python3 tests/test_full_original_gse_flow.py
```

验证：
- ✓ Step 1 生成的 mapping.csv 包含 original_gse_id 列
- ✓ Step 2 展开超系列时正确构建 original_gse_mapping
- ✓ 四类表行包含 Original GSE ID 字段

## 使用方法

### 1. 重新运行 Step 1

```bash
.venv/bin/python3 query.py --project data_projects/v4_0811 --input ids.tsv
```

生成的 `mapping.csv` 将包含 `original_gse_id` 列。

### 2. 重新运行 Step 2

```bash
.venv/bin/python3 extract_sample_info.py --project data_projects/v4_0811 --gse-ids GSE152277
```

生成的四类表将包含 `Original GSE ID` 列。

### 3. 数据含义

| 字段 | 含义 | 示例 |
|------|------|------|
| `gse_id` (mapping.csv) | Step 1 记录的 GSE | GSE152277 (超系列) |
| `original_gse_id` (mapping.csv) | 初始状态同 gse_id | GSE152277 |
| `Source dataset` (四类表) | 实际处理的子系列 GSE | GSE152273 |
| `Original GSE ID` (四类表) | 原始的超系列 GSE | GSE152277 |

### 4. 溯源和匹配

#### 按原始 GSE 溯源

```python
import pandas as pd

# 读取四类表
main = pd.read_csv("output/sample_info.csv")

# 查找原本属于超系列 GSE152277 的所有样本
samples = main[main['Original GSE ID'] == 'GSE152277']
print(f"GSE152277 (超系列) 的样本数: {len(samples)}")
print(f"实际处理的子系列: {samples['Source dataset'].unique()}")
```

#### 匹配 mapping.csv 和四类表

```python
# 按 gsm_id 匹配（推荐）
merged = mapping.merge(main, left_on='gsm_id', right_on='Sample ID', how='inner')

# 验证 GSE 归属
print(f"匹配成功: {len(merged)} 行")
print(f"GSE 一致: {(merged['gse_id'] == merged['Source dataset']).sum()}")
print(f"GSE 不一致但 Original 一致: {((merged['gse_id'] != merged['Source dataset']) & (merged['gse_id'] == merged['Original GSE ID'])).sum()}")
```

## 影响范围

### 需要重新生成的文件

1. **Step 1 输出**：
   - `output/mapping.csv`

2. **Step 2 输出**：
   - `output/sample_info.csv` (main 表)
   - `output/sample_info_uncertain.csv`
   - `output/sample_info_unassigned.csv`
   - `output/sample_info_fallback.csv`

### 向后兼容性

- **不兼容**：旧版本生成的 mapping.csv 和四类表缺少新字段
- **建议**：使用新版本重新运行完整的 Step 1 + Step 2

### 下游分析

- 如果下游代码硬编码了列顺序，需要更新（添加了 `Original GSE ID` 列）
- 如果只按列名访问，无影响

## 验证现有数据

### 检查未匹配样本

```bash
.venv/bin/python3 tests/fix_superseries_mapping.py
```

输出：
- `tests/output_superseries_fix/mapping_corrected.csv` - 修正后的 mapping
- `tests/output_superseries_fix/superseries_corrections_summary.csv` - 超系列修正统计

### 统计超系列影响

```bash
.venv/bin/python3 << 'EOF'
import pandas as pd
import json

with open("data_projects/v4_0811/cache/gse_cache.json") as f:
    gse_cache = json.load(f)

# 统计超系列
superseries = [gse for gse, entry in gse_cache.items()
               if any('SuperSeries of:' in str(rel) for rel in entry.get('relations', []))]

print(f"超系列数量: {len(superseries)}")

# 统计受影响的样本
mapping = pd.read_csv("data_projects/v4_0811/output/mapping.csv", dtype=str)
affected = mapping[mapping['gse_id'].isin(superseries)]

print(f"受影响的样本数: {len(affected)}")
print(f"占比: {len(affected)/len(mapping)*100:.2f}%")
EOF
```

## 总结

修改后：
- ✓ mapping.csv 保留原始 GSE（`original_gse_id` 列）
- ✓ 四类表保留原始超系列 GSE（`Original GSE ID` 列）
- ✓ 可以按原始 GSE 溯源和匹配
- ✓ 不影响现有的超系列展开逻辑
- ✓ 所有测试通过

这样既保留了原始数据的完整性，又不影响 cellcurator 的核心处理逻辑。
