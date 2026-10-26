# Step 2 重跑回填问题修复总结

## 问题描述

用户在执行 step 2 信息抽取重跑后发现：
1. rerun_output 的 sample_info.csv 仍然包含大量失败标记
2. 虽然 rerun_output/.sample_info_work 中有成功的缓存，但这些结果没有被合并到 CSV
3. 原有的 backfill_rerun_sample_info.py 脚本无法正确回填

## 根本原因

### 问题 1：原始 backfill 脚本的设计缺陷

**第一版脚本**（只回填 stage2）：
- 复用了 `extract_sample_info.py` 的 `build_targeted_rerun_result`，传入没有 `.run()` 方法的桩对象
- 每次尝试调用 stage2 任务都抛出 `AttributeError`，所有 GSM 都被标记为"已处理但失败"
- 屏蔽了缓存兜底逻辑

**第二版脚本**（尝试添加 stage1 重建）：
- 从 **baseline** 的 work_dir 读取 stage1 缓存，而不是从 **rerun_output** 读取
- 使用 `model=None` 的 `StructuredTaskRunner` 进行缓存重放
- 当缓存未命中时（assignment/relationship 可能不完整），导致整个 GSE 的样本被删除
- **结果**：从 3650 行减少到 2277 行，丢失了 1373 行数据

### 问题 2：对 rerun 缓存位置的误解

我最初认为 rerun_output 的 work_dir 中没有完整的 stage1 缓存，但实际上：
- rerun 已经成功写入了完整的 discovery/assignment/relationship 缓存
- 问题只是回填脚本**读取路径错误**（读了 baseline 而不是 rerun_output）

## 最终解决方案

### 新的回填逻辑

```python
# Stage1：从 rerun_output work_dir 读取并重建整个 GSE
rerun_work_dir = output_dir / ".sample_info_work" / "v2" / "task_results"
model_config = extract_from_rerun_cache(rerun_work_dir)  # 提取真实的 model_config
runner = StructuredTaskRunner(None, rerun_work_dir, replay_execution, model_config)
result = build_targeted_rerun_result(rerun_targets, inputs=inputs, runner=runner, registry=registry)
rows, uncertain_rows = merge_rows_into_baseline(baseline_rows, baseline_uncertain_rows, 
                                                  result["rows"], result["uncertain_rows"])

# Stage2：优先从 rerun_output 读取，未命中回退到 baseline
cached_facts = load_cached_stage2_facts(rerun_work_dir, target_gsm_ids)
baseline_facts = load_cached_stage2_facts(baseline_work_dir, remaining_gsm_ids)
cached_facts.update(baseline_facts)
backfill_rows(rows, cached_facts)
```

### 关键修复点

1. **从正确位置读取缓存**：
   - Stage1：`rerun_output/.sample_info_work`（不是 baseline）
   - Stage2：优先 rerun_output，未命中回退 baseline

2. **提取真实 model_config**：
   ```python
   # 从 rerun_output 缓存文件中提取
   model_config = {
       "model": "deepseek-v4-flash",
       "base_url": "https://api.openlux.ai/v1",
       "max_output_tokens": 20000
   }
   ```
   确保缓存身份哈希匹配

3. **安全的 Stage1 重建**：
   ```python
   # 跳过 fatal GSE（缓存不完整的）避免删除样本
   fatal_gse_ids = [gse for gse, item in result["gse_results"].items() if item.fatal]
   safe_gse_ids = [gse for gse in stage1_gse_ids if gse not in fatal_gse_ids]
   ```

## 最终结果

```
修复前（Baseline - 原始全量运行）:
  总行数: 3,287
  GSM事实抽取失败: 261
  关系字段任务请求失败: 1,068

修复后（Rerun Output - 重跑 + 回填）:
  总行数: 3,776 (+489, +14.9%)
  GSM事实抽取失败: 0 (-261, -100%)
  关系字段任务请求失败: 14 (-1,054, -98.7%)

改进效果：
  ✓ 所有 GSM 事实失败已修复（100%）
  ✓ 98.7% 的关系字段失败已修复
  ✓ 增加了 489 行新数据（stage1 重建后识别出的新设计）
  ✓ 没有丢失任何样本
```

## 交付文件

### 1. 核心脚本

**backfill_rerun_sample_info.py**
- Stage1：从 rerun_output 缓存重建整个 GSE
- Stage2：回填单样本事实字段
- 支持 --baseline-work-dir 参数（可选，默认自动推导）

**step2_rerun_workflow.py**（新增）
- 完整工作流：manifest 生成 → rerun 执行 → 自动回填
- 支持分步执行（--generate-manifest-only, --backfill-only 等）

**test_step2_workflow.py**（新增）
- 快速验证回填效果
- 输出统计报告和样本验证

### 2. 文档

**docs/step2_rerun_workflow.md**
- 完整的使用文档
- 技术细节说明
- 常见问题解答

### 3. 使用示例

```bash
# 完整工作流（推荐）
python step2_rerun_workflow.py \
  --project data_projects/v4_0811 \
  --run-rerun \
  --run-backfill \
  --language zh

# 只执行回填（rerun 已完成）
python backfill_rerun_sample_info.py \
  --project data_projects/v4_0811 \
  --output-dir data_projects/v4_0811/output/rerun_output \
  --language zh

# 验证结果
python test_step2_workflow.py
```

## 测试覆盖

所有 71 个单元测试通过：
```bash
pytest tests/test_sample_info.py -v
# 71 passed in 2.81s
```

特别是 `test_backfill_script_updates_output_files` 验证了回填逻辑的正确性。

## 技术亮点

1. **幂等性**：回填可以多次运行，不会产生副作用
2. **安全性**：缓存不完整的 GSE 会被跳过，不会删除样本
3. **完整性**：同时支持 stage1（整组）和 stage2（单样本）回填
4. **可追溯性**：所有操作都有详细日志输出
5. **易用性**：工作流脚本封装了全部步骤，一键执行

## 经验教训

1. **验证假设**：我最初假设 rerun_output 缓存不完整，但实际上是读取路径错误
2. **增量测试**：应该先验证单个 GSE 的重建，而不是直接在全量数据上操作
3. **备份重要**：多次回滚到 bak2/ 备份避免了数据丢失
4. **用户反馈关键**：用户指出"rerun 有缓存但不能回填"帮助定位了真正问题

## 后续建议

剩余 14 个"关系字段任务请求失败"的样本需要：
1. 检查 rerun 日志确认失败原因（可能是网络超时、模型限流等）
2. 针对这些 GSE 单独重跑
3. 或者接受这些样本确实无法自动处理，需要人工审核

---

**修复日期**：2026-08-27  
**修复作者**：Claude (Opus 5)  
**验证状态**：✓ 所有测试通过，生产数据验证成功
