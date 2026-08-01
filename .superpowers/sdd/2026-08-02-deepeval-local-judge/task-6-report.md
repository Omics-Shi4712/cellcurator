# Task 6 report

## Status

Implemented: residual integration/privacy scan executed and cleaned; explicit no-network regression tests added; focused and full test suites, `git diff --check`, `uv sync --extra test`, and `evaluate_sample_info.py --help` all verified. Repository now has a clean local-only contract: no Langfuse/login/Confident/remote-telemetry wording remains in project source, tests, README, or tracked environment examples.

## Scan results and classification

Ran:

```bash
rg -n -i "langfuse|LANGFUSE|deepeval login|CONFIDENT_API_KEY|app\.confident-ai|posthog|sentry" . \
  -g '!uv.lock' -g '!data_projects/test/all_databases.ndjson' -g '!.git/**'
```

Hits classified as follows:

| Location | Classification | Action |
| --- | --- | --- |
| `README.md:130` (denial wording "不需要 Langfuse、Confident AI 或其他远程服务") | Residual remote-service wording in README | Reworded to a local-only statement with no vendor names (see Changes) |
| `docs/deepeval-local-judge/2026-08-02-deepeval-local-judge-design.md` (lines 7, 13, 27, 29, 51, 135, 140, 312, 324, 325) | Historical design/spec evidence; explanatory text configuring or testing local-only behavior (explicitly allowed by the brief) | Kept unchanged |
| `docs/superpowers/plans/2026-08-02-deepeval-local-judge.md` (Task 1–6 scan text, steps, acceptance criteria) | Approved plan document; must not be altered unnecessarily | Kept unchanged |

After the README fix, the scan matches only the design doc and the approved plan, i.e. no hits in project source, tests, README, `pyproject.toml`, `.env.example`, or any tracked environment example. `pyproject.toml` declares `deepeval>=4.0,<5` and no Langfuse dependency; `uv.lock` is excluded per the brief.

## Changes

- `README.md`: reworded the local Judge paragraph — removed the "不需要 Langfuse、Confident AI 或其他远程服务" wording (vendor names) and replaced it with "不依赖任何远程评测服务，也不会上传评测结果或遥测数据" (no remote evaluation service, no result/telemetry upload). Local-only contract and artifact-path statements preserved.
- `tests/test_deepeval_judge.py` (3 new tests, all no-network, all local fakes only):
  - `test_evaluator_metric_calls_are_local_only` — monkeypatches the DeepEval metric classes (`extraction.deepeval_judge.GEval` and `FaithfulnessMetric`) and the LLM runnable (fake chat model), runs a case through `evaluate_judge_input`, and asserts both `measure` calls received `_log_metric_to_confident=False` (verdict `pass`, combined 0.87).
  - `test_importing_evaluator_after_fixture_keeps_privacy_env` — with the conftest fixture values set (`DEEPEVAL_TELEMETRY_OPT_OUT=true`, `ERROR_REPORTING=false`), imports the evaluator module via `importlib.reload` (simulating import after the fixture ran) and asserts both environment values remain set.
  - `test_importing_evaluator_overrides_conflicting_privacy_env` — sets hostile values (`false`/`true`), imports the evaluator, and asserts the module-level enforcement restores `true`/`false`.
- `.superpowers/sdd/2026-08-02-deepeval-local-judge/task-6-report.md`: this report (force-added, matching the tracked task-2..5 reports).

Unchanged on purpose: `extraction/deepeval_judge.py` already enforces the two privacy variables at module import and passes `_log_metric_to_confident=False` in `run_geval`/`run_faithfulness` (verified by the new tests); the design doc and the approved plan remain untouched.

## Commands and outputs

- Residual scan (pre/post fix): see classification above; post-fix matches are design doc + plan only.
- `uv run pytest tests/test_sample_info.py tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_regression.py tests/test_evaluate_sample_info.py -q`: **90 passed in 0.48s**.
- `uv run pytest -q`: **97 passed in 0.45s** (94 before + 3 new).
- `git diff --check`: clean.
- `uv sync --extra test`: "Resolved 134 packages in 0.84ms / Audited 128 packages in 0.08s" — succeeds, no lock changes.
- `uv run python evaluate_sample_info.py --help`: prints usage with `--input`, `--batch`, `--project`, `--e2e`, `--gse-ids`, `--save-baseline`, `--baseline`, required `--output-dir`.
- `git status --short`: only `README.md` and `tests/test_deepeval_judge.py` modified; generated runtime directories (`.deepeval/` empty dir, `output/`, `.pytest_cache/`, caches) remain ignored/untracked.

## Final review checklist

- No Langfuse package, environment variable, callback, score publisher, or trace comment remains in source/tests/README/env examples. (Design doc and plan keep historical evidence only.)
- DeepEval never requires login; telemetry, error reporting, and Confident result logging are disabled and regression-tested.
- Four Judge tasks use fixed task-specific GEval steps and Faithfulness context (verified by existing tests).
- Valid results use the exact `0.7/0.3` combination and approved thresholds (existing tests).
- Metric failures never fabricate scores and surface as `uncertain` with human review (existing tests).
- Existing single-case output path `output/.sample_info_work/v2/judge_results/<task>/<entity>.json` preserved (existing test).
- Input/E2E regressions produce replayable local cases with explicit baseline comparisons (existing tests).
- Quality regressions report `review_required` without failing the command (existing tests).
- Extraction output behavior unchanged; full suite passes.

## Concerns

- `git add -A` alone does not stage this report because `.superpowers/sdd/.gitignore` contains `*`; the report is force-added like the previous task reports.
- The two privacy env tests use `importlib.reload` on `extraction.deepeval_judge`; module references held by other already-imported test modules still point at the old module object, which is harmless here because the reload's purpose is re-running the module-level env enforcement.
- The brief's scan pattern still matches the design doc and the approved plan; these are intentionally retained as explicitly allowed design/spec/plan evidence and should not be "cleaned" in future tasks.

---

# Final review fix round 1 (追加报告)

## 根因调查（生产代码变更前完成）

### 根因 1（Important）：并发回归共享可变 GEval/FaithfulnessMetric 实例

- 调用链：`run_regression`（`extraction/regression.py`）用 `ThreadPoolExecutor(max_workers=max_concurrency)` 并发调用 `evaluator.evaluate(case)`；`DeepEvalEvaluator.__init__`（`extraction/deepeval_judge.py:882-898`）为每个任务构建**一个** `GEval` 实例、**一个**共享 `FaithfulnessMetric` 实例并保存在 `self` 上；`evaluate()`（937/941 行）把这些共享实例直接传给 `run_geval`/`run_faithfulness`，随后读取 `metric.score`/`metric.reason`。
- 已通过安装的 DeepEval 4.1.5 源码确认：`GEval.measure` 会改写实例状态 `self.evaluation_cost/input_tokens/output_tokens/evaluation_steps/score/success/reason/verbose_logs`。因此线程 A 的 `measure` 可能在线程 B 的 `run_geval` 读取 `metric.score` 之前覆盖它 → 跨 case 的分数/reason 错配。
- 可复现：用“按 test_case 写入自身 score/reason + barrier 同步”的有状态假指标跑 `run_regression`，共享实例下多数 case 读到别的 case 的分数；每次评估新建实例则互不干扰。详见新增测试。

### 根因 2（Important）：结构化输出依赖 langchain-openai 默认 json_schema

- 调用链：`OpenAICompatibleDeepEvalLLM.generate/a_generate`（`extraction/deepeval_judge.py:206/214`）调用 `chat_model.with_structured_output(schema)`，未指定 `method`。已确认安装的 langchain-openai 签名为 `method: Literal['function_calling','json_mode','json_schema'] = 'json_schema'`，即默认走 OpenAI JSON Schema `response_format`。
- YUNWU/deepseek-v4-flash OpenAI 兼容网关对 OpenAI JSON Schema `response_format` 的支持**未经验证**（无凭据，不能假装验证真实端点）；现有测试只覆盖“`with_structured_output` 直接返回预解析 Pydantic 对象”的路径，AIMessage 携带 JSON 文本的解析路径没有回归测试。
- 对策：显式选择 `method="function_calling"`（OpenAI tools，OpenAI 兼容网关普遍支持）；运行时不接受 `method` 关键字（如测试 FakeChatModel、旧版 runnable）时回退到提供方默认行为；无论哪种路径，返回的 JSON 文本仍由 `_normalize_generation_result` 解析并按 schema 校验（prompt/schema 解析兜底）。

### Minor 复述（同一修复波次）

单模式下基线标志被静默忽略；基线名未校验可路径穿越；缺失基线报裸 FileNotFoundError；`test_build_e2e_cases_*` 存在空洞断言（truthiness 往返、`design_key` 值不在键集合中）；`APPLICATION_VERSION` 是硬编码字面量；`regression.py` 直接引用 `pipeline` 的私有助手 `_card`/`_gse_context`。

# Final review fix round 2（两处测试修正）

## 修正 1：test_structured_output_without_schema_never_calls_with_structured_output

- 失败原因：纯文本路径 `model.generate("hello")` 直接调用 `chat_model.invoke(prompt)`（`extraction/deepeval_judge.py:226`），测试替身 `RecordingModel` 只实现了 `with_structured_output` 而没有 `invoke`，抛 `AttributeError`。
- 修正：给 `RecordingModel` 增加 `invoke` 方法（返回 `AIMessage(content="plain text")`），使替身对纯文本路径合法；断言 `chat_model.calls == []` 不变，仍验证纯文本路径从未调用 `with_structured_output`。

## 修正 2：test_compare_baseline_missing_directory_raises_friendly_error

- 失败原因：断言期待 `"run with --save-baseline NAME first"`，而实现（`extraction/regression.py:248`）的友好文案是 `"(save one with --save-baseline NAME first)"`。
- 修正：断言改为匹配实现的 `"save one with --save-baseline NAME first"`；`pytest.raises(..., match="baseline not found")` 前缀检查保留，检查强度未降低。

## 结果

- 聚焦命令：`pytest tests/test_deepeval_judge.py::test_structured_output_without_schema_never_calls_with_structured_output tests/test_regression.py::test_compare_baseline_missing_directory_raises_friendly_error` → 2 passed。
- 受影响三个测试文件：89 passed；全量套件：134 passed；`git diff --check` 无输出。
