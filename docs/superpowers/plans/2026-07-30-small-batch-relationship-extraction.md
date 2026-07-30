# 小批次关系字段抽取 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将关系字段任务从单 GSM 请求调整为同一设计内每批最多 10 个 GSM，并通过 Prompt 让模型横向比较和统一关系字段。

**Architecture:** 继续使用现有 `_prompt_chunks()`、`RelationshipResult`、覆盖校验、缓存和合并逻辑，只把关系任务记录上限从 1 调整为 10。Prompt 使用当前实验设计和当前批次 GSM，在保留每个样本真实差异的前提下统一 `Patient ID`、治疗、癌种和疗效表达。

**Tech Stack:** Python 3.12、LangGraph、LangChain structured output、Pydantic、pytest、uv

---

### Task 1: 调整关系任务和 Prompt

**Files:**
- Modify: `extraction/pipeline.py:140-151`
- Modify: `extraction/pipeline.py:190-226`
- Modify: `extraction/pipeline.py:321-350`
- Modify: `extraction/prompts.py:63-83`

- [ ] **Step 1: 将关系任务上限改为 10**

```python
registry.register(TaskSpec(
    "extract_design_relationships",
    RelationshipResult,
    relationship_prompt,
    TokenPolicy(18000, 12000, 10),
))
```

- [ ] **Step 2: 将 Prompt 改为批次联合抽取**

任务说明必须包含以下边界：

```text
为当前 include 设计下的当前批次 GSM 联合抽取关系字段，每个输入 GSM 正好返回一条记录。
横向比较当前批次的样本名、对象编号、组别、治疗状态、时间点、癌种和疗效标签。
同一患者或实验单位的 Patient ID 使用一致表达；相同治疗、癌种和疗效概念的规范字段使用一致写法。
原始表达字段保留各 GSM 的数据源表述。
不得为了统一而覆盖不同患者、剂量、时间点或治疗状态等真实差异。
不得按 GSM 编号顺序、相邻编号或无证据的相似命名推断关系。
```

- [ ] **Step 3: 更新局部注释**

把 `_extract_relation_chunk()` 和 Stage 1C 中的单 GSM 描述恢复为「当前关系字段分块」，不修改函数签名、Schema 或错误处理。

### Task 2: 调整现有测试夹具和文档

**Files:**
- Modify: `tests/test_sample_info.py:54-75`
- Modify: `tests/test_sample_info.py:234-250`
- Modify: `docs/sample_info_v2_field_spec.md:63-66`
- Modify: `README.md:92-99`

- [ ] **Step 1: 恢复 FakeModel 的批量关系响应**

`RelationshipResult` 测试夹具重新一次返回 `GSM1` 和 `GSM2` 两条记录，使现有图测试能够验证批量响应与输入一一对应。

- [ ] **Step 2: 删除单 GSM 分块专用测试**

删除 `test_relationship_prompt_chunks_use_one_gsm_per_request()`。按用户要求不新增 10 条或 11 条 GSM 的细粒度分块测试。

- [ ] **Step 3: 同步文档表述**

字段规范写明「当前设计 + 当前批次最多 10 个 GSM」，README 写明「按小批次联合抽取关系字段」。

### Task 3: 验证、真实试跑和提交

**Files:**
- Runtime output: `data_projects/test/output_v2_small_batch/`

- [ ] **Step 1: 运行现有完整检查**

```bash
uv lock --check
uv run pytest -q
uv run python -m compileall -q .
git diff --check
```

Expected: 现有测试全部通过，其他命令返回 0。

- [ ] **Step 2: 运行五个真实 GSE**

```bash
uv run python extract_sample_info.py \
  --project data_projects/test \
  --cache-dir /Users/guagua/code/cellcurator/data_projects/cancer/cache \
  --output-dir data_projects/test/output_v2_small_batch \
  --gse-ids GSE116481 GSE147989 GSE152469 GSE155953 GSE168668
```

检查 14 行预期、任务失败数，并人工比较 `GSE116481` 与 `GSE155953` 的 `Patient ID` 和治疗字段一致性。

- [ ] **Step 3: 整理提交**

实现与测试夹具使用中文提交，README 和字段规范可并入同一提交。试跑输出由 `.gitignore` 排除，不进入提交。不合并、不推送、不删除 worktree 或 stash。
