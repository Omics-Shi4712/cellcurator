# Step 2 重跑与回填工作流文档

## 概述

Step 2 工作流包含三个步骤：
1. **生成 rerun manifest**：检测失败样本，生成重跑清单
2. **执行 rerun**：对失败样本重新运行信息抽取
3. **自动回填**：从缓存中回填成功但未合并的结果

## 核心逻辑

### 失败检测（generate_stage2_rerun_manifest.py）

**Stage1 失败（整组 GSE 重跑）**：
- 检测关键词：`关系字段任务请求失败`、`relationship task request failed`
- 范围：该 GSE 的所有样本
- 原因：discovery/assignment/relationship 任务失败会影响整个 GSE

**Stage2 失败（单样本 GSM 重跑）**：
- 检测关键词：`GSM事实抽取失败`、`fact extraction failed`
- 范围：单个 GSM
- 原因：单个样本的事实抽取失败，不影响其他样本

**非时序标记（可选重跑）**：
- 检测值：`不适用-非时序`
- 使用 `--include-nontimecourse-marker` 参数将这些样本纳入重跑范围
- 原因：这些样本在初次运行时被标记为非时序实验，但可能需要更精确的时间点描述

### 回填逻辑（backfill_rerun_sample_info.py）

**Stage1 回填（整组 GSE 重建）**：
1. 检测标记：`关系字段任务请求失败`
2. 从 `rerun_output/.sample_info_work` 读取 stage1 缓存（discovery/assignment/relationship）
3. 使用 `build_targeted_rerun_result` + `merge_rows_into_baseline` 重建整个 GSE
4. 替换 baseline 中该 GSE 的所有行

**Stage2 回填（单样本事实补齐）**：
1. 检测标记：`GSM事实抽取失败`
2. 可选：使用 `--include-nontimecourse-marker` 也回填 `不适用-非时序` 样本
3. 优先从 `rerun_output/.sample_info_work` 读取 extract_gsm_facts 缓存
4. 未命中则回退到 `baseline/output/.sample_info_work`
5. 原地补齐 9 个 GSMFacts 字段

### 为什么需要回填？

**问题场景**：
- Rerun 执行时，某些任务成功并写入了缓存
- 但由于 resume filter 或 merge 逻辑问题，这些成功结果没有被正确合并到 CSV
- 第二次重跑时，resume filter 检测到缓存存在就跳过了这些样本
- 导致"有缓存但 CSV 里仍显示失败"的矛盾状态

**回填的作用**：
- 直接从缓存读取成功结果，绕过 rerun 流程
- 修复 merge 逻辑遗漏的样本
- 避免重复调用模型（节省时间和成本）

## 使用方法

### 1. 完整工作流（推荐）

```bash
python step2_rerun_workflow.py \
  --project data_projects/v4_0811 \
  --run-rerun \
  --run-backfill \
  --language zh
```

这会依次执行：
1. 从 `data_projects/v4_0811/output/sample_info.csv` 检测失败样本
2. 生成 `data_projects/v4_0811/output/rerun_output/rerun_manifest.csv`
3. 执行 rerun，输出到 `data_projects/v4_0811/output/rerun_output/`
4. 自动回填所有有缓存的失败样本

### 2. 分步执行

**Step 1：只生成 manifest**
```bash
python step2_rerun_workflow.py \
  --project data_projects/v4_0811 \
  --generate-manifest-only
```

**Step 2：手动检查 manifest 后执行 rerun**
```bash
# 检查 manifest
head data_projects/v4_0811/output/rerun_output/rerun_manifest.csv

# 执行 rerun
python extract_sample_info.py \
  --project data_projects/v4_0811 \
  --output-dir data_projects/v4_0811/output/rerun_output \
  --baseline-output-dir data_projects/v4_0811/output \
  --rerun-manifest data_projects/v4_0811/output/rerun_output/rerun_manifest.csv \
  --language zh
```

**Step 3：Rerun 完成后执行回填**
```bash
python step2_rerun_workflow.py \
  --project data_projects/v4_0811 \
  --backfill-only
```

### 3. 只执行回填（已有 rerun 结果）

如果 rerun 已经完成，只需要回填：

```bash
python backfill_rerun_sample_info.py \
  --project data_projects/v4_0811 \
  --output-dir data_projects/v4_0811/output/rerun_output \
  --language zh
```

## 验证结果

```bash
cd data_projects/v4_0811/output

# 检查失败标记数量
echo "Baseline 失败标记:"
grep -c "GSM事实抽取失败\|关系字段任务请求失败" sample_info.csv

echo "Rerun 后失败标记:"
grep -c "GSM事实抽取失败\|关系字段任务请求失败" rerun_output/sample_info.csv

# 检查行数
wc -l sample_info.csv rerun_output/sample_info.csv

# 验证特定样本
python3 -c "
import csv
rerun = list(csv.DictReader(open('rerun_output/sample_info.csv', encoding='utf-8')))
sample = rerun[0]
print(f'Sample ID: {sample[\"Sample ID\"]}')
print(f'Sampling time: {sample[\"Sampling time\"][:50]}')
print(f'Patient ID: {sample[\"Patient ID\"][:50]}')
"
```

## 常见问题

### Q1: 回填后行数变多/变少了？

**变多**：正常现象。Stage1 重建后，某些设计被重新识别，可能产生新的行。

**变少**：检查是否有 GSE 的 stage1 缓存不完整。脚本会跳过这些 GSE 并打印 warning。

### Q2: 为什么有些样本回填后仍显示失败？

这些样本在 rerun 时确实失败了，缓存中也没有成功结果。需要：
- 检查 rerun 日志查看失败原因
- 修复问题后重新运行 rerun
- 或者手动检查这些样本是否真的需要重跑

### Q3: 可以多次运行回填吗？

可以。回填是幂等操作，多次运行不会产生副作用。

### Q4: Stage1 重建会覆盖哪些字段？

Stage1 重建会替换整个 GSE 的所有行，包括：
- Experiment design ID
- 所有关系字段（Patient ID、Therapeutic regimen、Cancer subtype 等）
- Stage2 事实字段（如果缓存中有）

**注意**：如果只想回填 stage2 事实字段而不触碰 stage1，可以手动编辑 CSV 去掉"关系字段任务请求失败"标记，脚本就会跳过该 GSE 的 stage1 重建。

## 技术细节

### 缓存身份匹配

回填脚本从 `rerun_output/.sample_info_work` 的缓存文件中提取真实的 `model_config`：

```python
model_config = {
    "model": "deepseek-v4-flash",
    "base_url": "https://api.openlux.ai/v1", 
    "max_output_tokens": 20000
}
```

这确保 `StructuredTaskRunner.run()` 计算的缓存身份哈希与写入时一致，从而能够命中缓存。

### Stage1 重建流程

```python
runner = StructuredTaskRunner(None, rerun_work_dir, replay_execution, model_config)
result = build_targeted_rerun_result(rerun_targets, inputs=inputs, runner=runner, registry=registry)
rows, uncertain_rows = merge_rows_into_baseline(baseline_rows, baseline_uncertain_rows, 
                                                  result["rows"], result["uncertain_rows"], 
                                                  rerun_targets)
```

- `model=None`：不发起真实模型调用，只读取缓存
- 缓存未命中时会标记为 `fatal=True`，脚本会跳过该 GSE 避免删除样本

### Stage2 回填流程

```python
# 优先从 rerun_work_dir 读取
cached_facts = load_cached_stage2_facts(rerun_work_dir, target_gsm_ids)

# 未命中则回退到 baseline_work_dir  
remaining = [gsm for gsm in target_gsm_ids if gsm not in cached_facts]
baseline_facts = load_cached_stage2_facts(baseline_work_dir, remaining)
cached_facts.update(baseline_facts)

# 原地补齐 9 个字段
for row in rows:
    if row_needs_backfill(row):
        fact = cached_facts.get(row["Sample ID"])
        if fact:
            row.update(fact.model_dump(by_alias=True))
```

## 测试

运行单元测试验证回填逻辑：

```bash
python -m pytest tests/test_sample_info.py::test_backfill_script_updates_output_files -v
python -m pytest tests/test_sample_info.py -v  # 运行所有测试
```
