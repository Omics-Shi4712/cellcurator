# DeepEval Local Judge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove Langfuse and replace the post-hoc sample-information Judge with a local-only DeepEval evaluator that supports single-case and baseline regression runs.

**Architecture:** A new DeepEval adapter reuses the existing OpenAI-compatible YUNWU configuration through `DeepEvalBaseLLM`. Four task-specific `GEval` metrics and a `FaithfulnessMetric` produce raw scores and reasons; deterministic project checks map those results to the existing `JudgeResult`/`JudgeVerdict` contract. A regression module runs saved cases or cases generated from a fresh extraction, writes local artifacts, and compares explicit baselines without failing on quality regressions.

**Tech Stack:** Python 3.11-3.14, DeepEval 4.x, LangChain `ChatOpenAI`, Pydantic v2, pytest, uv.

## Global Constraints

- DeepEval must run locally only: set `DEEPEVAL_TELEMETRY_OPT_OUT=true`, `ERROR_REPORTING=false`, and call metrics with `_log_metric_to_confident=False`.
- Do not call `deepeval login`; do not read or create `CONFIDENT_API_KEY`; do not send test cases or metric results to Confident AI, PostHog, or Sentry.
- Reuse `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`; the current project `.env` resolves these from `YUNWU_BASE_URL`, `YUNWU_API_KEY`, and `deepseek-v4-flash`.
- Do not add `JUDGE_LLM_*` configuration; Judge and extraction use the same model and key.
- Keep the four task names and task boundaries: `discover_experiment_designs`, `assign_gsms_to_designs`, `extract_design_relationships`, and `extract_gsm_facts`.
- Keep the `JudgeResult`/`JudgeVerdict` field names; allow `JudgeVerdict.score` to be `null` only when no valid combined score exists after metric failure.
- Use `0.7 * geval_score + 0.3 * faithfulness_score` for a valid combined score.
- `pass` requires combined score `>= 0.80`, Faithfulness `>= 0.70`, and no deterministic violation; `partial` is combined score `>= 0.50` without pass or a minor rule risk; `fail` is combined score `< 0.50` or a clear hallucination/severe contract violation; otherwise use `uncertain` for metric errors, score disagreement `> 0.35`, unparseable reasons, or insufficient evidence.
- Set `needs_human_review` for `uncertain`, `partial`, `fail`, metric disagreement, deterministic risk, or model retry/degradation.
- Save raw GEval/Faithfulness scores and reasons, combined score, deterministic findings, DeepEval version, model name, run mode, input hash, evidence, and candidate output locally.
- Support input regression and end-to-end regression; baseline names are explicitly saved with `--save-baseline NAME` and compared with `--baseline NAME`; these options are mutually exclusive.
- Quality regression never causes the CLI to exit non-zero; invalid arguments, missing baselines, unwritable output, and unrecoverable infrastructure errors may fail the command.
- Every task must add or update focused tests before implementation, run those tests, and commit an atomic change using a Conventional Commit message with an English type/scope and Chinese description.
- Do not modify unrelated user changes or use destructive git commands.

---

## Task 1: Replace Dependencies and Establish Local-Only Evaluation Configuration

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock` by running `uv lock`
- Modify: `.env.example`
- Modify: `tests/conftest.py`
- Test: `tests/test_dependencies.py`

**Interfaces:**
- Produces the installable `deepeval` dependency and removes the `langfuse` dependency.
- Produces the process-level environment defaults used by later evaluator tests.

- [ ] **Step 1: Write dependency and privacy tests**

Create `tests/test_dependencies.py` with tests that read project configuration and assert:

```python
def test_deepeval_is_a_runtime_dependency_and_langfuse_is_absent():
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert '"deepeval>=4.0,<5"' in text
    assert "langfuse" not in text.lower()


def test_local_deepeval_settings_are_enabled_for_tests(monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "true")
    monkeypatch.setenv("ERROR_REPORTING", "false")
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "true"
    assert os.environ["ERROR_REPORTING"] == "false"
```

The first test is intentionally a repository contract test; it must not import DeepEval before the environment test has disabled telemetry.

- [ ] **Step 2: Run the focused tests and verify the dependency contract fails**

Run:

```bash
uv run pytest tests/test_dependencies.py -q
```

Expected: the dependency assertion fails because the current project still declares `langfuse` and does not declare `deepeval`.

- [ ] **Step 3: Update dependency and environment files**

In `pyproject.toml`, replace the Langfuse runtime dependency with:

```toml
"deepeval>=4.0,<5",
```

Keep existing LangChain dependencies because the production extraction pipeline still uses LangChain/LangGraph. Remove all Langfuse variables from `.env.example`; do not add Confident AI variables. Add these local-only settings to `.env.example` and comments documenting that the application adapter also enforces them:

```dotenv
DEEPEVAL_TELEMETRY_OPT_OUT=true
ERROR_REPORTING=false
```

Update `tests/conftest.py` to set the two DeepEval privacy variables in the autouse fixture and remove the old `LANGFUSE_PROMPTS_ENABLED` fixture setting.

- [ ] **Step 4: Regenerate the lockfile and run tests**

Run:

```bash
uv lock
uv run pytest tests/test_dependencies.py -q
```

Expected: lock resolution succeeds, the dependency contract passes, and no Langfuse package remains in `uv.lock`.

- [ ] **Step 5: Commit the dependency layer**

```bash
git add pyproject.toml uv.lock .env.example tests/conftest.py tests/test_dependencies.py
git commit -m "chore(eval): 切换 DeepEval 依赖并关闭遥测"
```

---

## Task 2: Implement the DeepEval Adapter and Task-Specific Metrics

**Files:**
- Create: `extraction/deepeval_judge.py`
- Modify: `extraction/models.py`
- Test: `tests/test_deepeval_judge.py`

**Interfaces:**
- Consumes: `LLMSettings`, `JudgeInput`, the four existing Judge task names, and a `ChatOpenAI`-compatible runnable.
- Produces: `OpenAICompatibleDeepEvalLLM`, `build_deepeval_evaluator`, `evaluate_judge_input`, `serialize_evaluation_value`, `deterministic_findings`, and the extended `JudgeResult` model.

- [ ] **Step 1: Write adapter and mapping tests with fake DeepEval metrics**

Add tests that cover these exact contracts without network calls. Define these test helpers in the same module:

```python
class ScoreReason(BaseModel):
    score: float
    reason: str


class FakeChatModel:
    def invoke(self, prompt):
        return AIMessage(content="model text")

    async def ainvoke(self, prompt):
        return AIMessage(content="model text")

    def with_structured_output(self, schema, include_raw=False):
        class Structured:
            def invoke(self, prompt):
                return schema(score=0.9, reason="structured result")

            async def ainvoke(self, prompt):
                return self.invoke(prompt)

        return Structured()


@pytest.fixture
def fake_chat_model():
    return FakeChatModel()
```

Import `AIMessage`, `BaseModel`, and `pytest`; the fake model must not make network calls.

```python
def test_serialize_evaluation_value_is_stable():
    assert serialize_evaluation_value({"b": 1, "a": [2, 3]}) == '{"a":[2,3],"b":1}'


def test_custom_deepeval_model_supports_text_and_schema(fake_chat_model):
    model = OpenAICompatibleDeepEvalLLM(fake_chat_model, "deepseek-v4-flash")
    assert model.get_model_name() == "deepseek-v4-flash"
    assert model.generate("hello") == "model text"
    assert model.generate("judge", schema=ScoreReason).score == 0.9


def test_build_deepeval_evaluator_has_four_task_rubrics():
    evaluator = build_deepeval_evaluator(fake_chat_model)
    assert set(evaluator.task_definitions) == {
        "discover_experiment_designs",
        "assign_gsms_to_designs",
        "extract_design_relationships",
        "extract_gsm_facts",
    }


def test_evaluate_judge_input_combines_scores_and_preserves_reasons(monkeypatch):
    monkeypatch.setattr("extraction.deepeval_judge.run_geval", lambda *args, **kwargs: MetricResult(0.9, "semantically sound"))
    monkeypatch.setattr("extraction.deepeval_judge.run_faithfulness", lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"))
    result = evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert result.verdict.score == pytest.approx(0.87)
    assert result.verdict.verdict == "pass"
    assert result.details.geval_reason == "semantically sound"
    assert result.details.faithfulness_reason == "supported by evidence"
```

Also test score disagreement, metric exception, empty evidence, severe deterministic violation, and `JudgeVerdict.score is None` when neither metric can produce a valid score.

- [ ] **Step 2: Run the focused tests to verify the new interfaces are missing**

Run:

```bash
uv run pytest tests/test_deepeval_judge.py -q
```

Expected: collection fails with missing adapter/model symbols.

- [ ] **Step 3: Extend the result models without changing existing field names**

In `extraction/models.py`, add a serializable details model with optional fields:

```python
class JudgeMetricResult(JsonModel):
    geval_score: float | None = None
    geval_reason: str | None = None
    faithfulness_score: float | None = None
    faithfulness_reason: str | None = None
    combined_score: float | None = None
    deterministic_findings: list[dict[str, Any]] = Field(default_factory=list)
    deepeval_version: str
    run_mode: str = "single"
    input_hash: str


class JudgeResult(JsonModel):
    task_name: str
    entity_id: str
    verdict: JudgeVerdict
    rubric_version: str
    model: str
    judge_prompt_version: str
    details: JudgeMetricResult
    input_snapshot: JudgeInput
```

Change only the `score` type in `JudgeVerdict` to `float | None`, keeping the same JSON key and `0 <= score <= 1` constraint when non-null. Existing consumers that only inspect verdict labels continue to work; metric failures are represented honestly with JSON `null`.

- [ ] **Step 4: Implement stable serialization and the custom model adapter**

Implement:

```python
def serialize_evaluation_value(value: Any) -> str:
    """Return sorted-key compact JSON for evidence/candidate evaluation text."""


class OpenAICompatibleDeepEvalLLM(DeepEvalBaseLLM):
    def __init__(self, chat_model: Any, model_name: str): ...
    def load_model(self) -> Any: ...
    def generate(self, prompt: str, schema: type[BaseModel] | None = None) -> str | BaseModel: ...
    async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None) -> str | BaseModel: ...
    def get_model_name(self) -> str: ...
```

The adapter must use `with_structured_output(schema)` for schema calls and normalize `AIMessage.content`, Pydantic objects, and dictionaries. It must not log prompts, API keys, or response headers. Async generation may call the runnable's `ainvoke`; it must preserve the same schema behavior as sync generation.

- [ ] **Step 5: Implement task metrics, deterministic findings, and mapping**

Define a task definition for each existing task with fixed `evaluation_steps` and `SingleTurnParams` containing `INPUT`, `ACTUAL_OUTPUT`, and `RETRIEVAL_CONTEXT`. Use task-specific criteria describing the existing rubric and the evidence-only rule.

Implement these interfaces:

```python
@dataclass(frozen=True)
class MetricResult:
    score: float | None
    reason: str | None


@dataclass(frozen=True)
class TaskDefinition:
    name: str
    criteria: str
    evaluation_steps: tuple[str, ...]


class DeepEvalEvaluator:
    task_definitions: Mapping[str, TaskDefinition]
    def evaluate(self, payload: JudgeInput, *, run_mode: str = "single") -> JudgeResult: ...


def build_deepeval_evaluator(chat_model: Any) -> DeepEvalEvaluator: ...
def evaluate_judge_input(payload: JudgeInput, evaluator: DeepEvalEvaluator, *, run_mode: str = "single") -> JudgeResult: ...
def deterministic_findings(task_name: str, evidence: Any, candidate_output: Any) -> list[dict[str, Any]]: ...
def run_geval(metric: GEval, test_case: LLMTestCase) -> MetricResult: ...
def run_faithfulness(metric: FaithfulnessMetric, test_case: LLMTestCase) -> MetricResult: ...
```

`GEval` and `FaithfulnessMetric` must be constructed with the custom model, `async_mode=False`, and `verbose_mode=False`. Call `.measure(test_case, _log_metric_to_confident=False)` for both metrics. Use the stable text forms as `actual_output` and `retrieval_context`; do not set `expected_output`.

Deterministic findings must at minimum validate: known task name; non-empty JSON-compatible candidate output; task-specific top-level shape; required fields for the four task outputs; duplicate/omitted sample IDs where evidence exposes the expected GSM IDs; and `unknown` values carrying a non-empty reason. Findings have `tag`, `severity` (`minor` or `severe`), and `message`.

Use `0.7` and `0.3` weights and the exact thresholds from Global Constraints. Preserve raw reasons in `details`; make `JudgeVerdict.reasons` a concise non-empty list. Do not invent a score after an exception. A severe deterministic finding forces `fail`; a minor finding prevents `pass`; metric disagreement or insufficient evidence forces `uncertain`.

- [ ] **Step 6: Run focused tests and commit the core evaluator**

Run:

```bash
uv run pytest tests/test_deepeval_judge.py -q
```

Expected: all adapter, metric mapping, deterministic finding, and exception tests pass.

```bash
git add extraction/deepeval_judge.py extraction/models.py tests/test_deepeval_judge.py
git commit -m "feat(eval): 实现本地 DeepEval Judge"
```

---

## Task 3: Replace the Legacy Single-Case Judge and Remove Langfuse Hooks

**Files:**
- Modify: `extraction/judge.py`
- Modify: `evaluate_sample_info.py`
- Modify: `extraction/llm.py`
- Modify: `extract_sample_info.py`
- Modify: `extraction/pipeline.py`
- Modify: `tests/test_sample_info.py`
- Test: `tests/test_single_judge.py`

**Interfaces:**
- Consumes: `DeepEvalEvaluator` and `evaluate_judge_input` from Task 2.
- Produces: `run_judge(task_name, entity_id, evidence, candidate_output, evaluator, model_name, ...) -> JudgeResult` and the same `write_judge_result(result, output_dir) -> Path` path contract.

- [ ] **Step 1: Replace legacy Judge tests with DeepEval-backed fakes**

Create `tests/test_single_judge.py` and update the old `test_judge_*` tests in `tests/test_sample_info.py` so they no longer construct `StructuredTaskRunner` or a Langfuse handler. Assert:

```python
def test_run_judge_uses_deepeval_and_keeps_artifact_path(tmp_path, fake_evaluator):
    result = run_judge(
        "extract_gsm_facts", "GSM1", {"title": "evidence"},
        {"Sampling time": "Baseline"}, fake_evaluator, "deepseek-v4-flash",
    )
    path = write_judge_result(result, tmp_path / "out")
    assert result.task_name == "extract_gsm_facts"
    assert path.parts[-3:-1] == ("judge_results", "extract_gsm_facts")
    assert json.loads(path.read_text(encoding="utf-8"))["details"]["run_mode"] == "single"


def test_single_cli_does_not_reference_langfuse():
    assert "langfuse" not in Path("evaluate_sample_info.py").read_text(encoding="utf-8").lower()
```

Retain tests for all four rubric names and the existing input-required error messages.

- [ ] **Step 2: Run the focused single-Judge tests and verify the old path fails**

Run:

```bash
uv run pytest tests/test_single_judge.py tests/test_sample_info.py -q
```

Expected: the new fake evaluator tests fail until the legacy function signatures and CLI are replaced; unrelated extraction tests should remain green.

- [ ] **Step 3: Rewrite `extraction/judge.py` as a compatibility façade**

Keep the task rubric text and fixed evaluation steps defined by Task 2 as the single source of truth. Re-export `JUDGE_TASKS` and `judge_prompt` from `extraction.deepeval_judge` for compatibility, import the DeepEval evaluator, and expose:

```python
def run_judge(
    task_name: str,
    entity_id: str,
    evidence: Any,
    candidate_output: Any,
    evaluator: DeepEvalEvaluator,
    model_name: str,
    source_prompt_version: str = "unknown",
    run_mode: str = "single",
) -> JudgeResult: ...


def write_judge_result(result: JudgeResult, output_dir: Path) -> Path: ...
```

`run_judge` must create `JudgeInput`, validate the task name through the evaluator, and delegate the actual metric work to `evaluate_judge_input`. Remove `build_judge_registry`, `publish_langfuse_scores`, and all `StructuredTaskRunner` imports from this module. Keep `judge_prompt` only if existing tests or callers need it; if retained, make it a pure rubric text helper with no model invocation.

- [ ] **Step 4: Update the single-case CLI**

In `evaluate_sample_info.py`, load the existing config, create the LangChain chat model with `create_chat_model`, construct a DeepEval evaluator, call `run_judge`, write the result and a local execution report, and print the local result path. Remove callback construction, Langfuse score publication, and the old runner directory. Continue requiring `--input` and `--output-dir` in single-case mode.

- [ ] **Step 5: Remove Langfuse from extraction and pipeline plumbing**

In `extraction/llm.py`, keep only `create_chat_model`; remove `optional_langfuse_handler`, its environment checks, and the Langfuse-oriented module docstring.

In `extract_sample_info.py`, remove handler construction, callback lists, graph callback config, handler flushing, and Langfuse comments. Construct `StructuredTaskRunner` without callbacks; it still records local task attempts for the production extraction flow.

In `extraction/pipeline.py`, remove `contextvars` imports and the `contextvars.copy_context().run` wrapper. `_bounded_parallel_map` should submit `guarded` directly and preserve the same shared semaphore behavior. Update comments/docstrings that mention Langfuse or trace context.

- [ ] **Step 6: Run tests, scan for legacy references, and commit**

Run:

```bash
uv run pytest tests/test_single_judge.py tests/test_sample_info.py -q
rg -n -i "langfuse|optional_langfuse|publish_langfuse" . -g '!uv.lock' -g '!data_projects/test/all_databases.ndjson'
```

Expected: focused tests pass and the search returns no source, test, README, or environment reference. Any remaining dependency-lock reference must be removed by Task 1; if present, fix it before commit.

```bash
git add extraction/judge.py evaluate_sample_info.py extraction/llm.py extract_sample_info.py extraction/pipeline.py tests/test_sample_info.py tests/test_single_judge.py
git commit -m "refactor(eval): 移除旧 Judge 与 Langfuse 接入"
```

---

## Task 4: Add Local Batch Regression and Explicit Baselines

**Files:**
- Create: `extraction/regression.py`
- Modify: `extraction/models.py` only if shared regression models are needed
- Test: `tests/test_regression.py`

**Interfaces:**
- Consumes: `JudgeInput`, `JudgeResult`, `DeepEvalEvaluator`, `write_judge_result` behavior, and `ExecutionSettings` concurrency values.
- Produces: `load_regression_cases`, `run_regression`, `save_baseline`, `compare_baseline`, and local run/baseline artifact contracts.

- [ ] **Step 1: Write regression and baseline tests**

Use fake evaluators that return deterministic `JudgeResult` objects. Define a small test helper returning a valid result with `details.combined_score` set to the supplied value, and cover:

```python
def test_load_regression_cases_accepts_cases_envelope(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"cases": [valid_case_dict("GSE1")]}), encoding="utf-8")
    assert load_regression_cases(path)[0].entity_id == "GSE1"


def test_run_regression_continues_after_one_uncertain_case(tmp_path):
    report = run_regression(cases, fake_evaluator_with_one_error, tmp_path, max_concurrency=2)
    assert report.summary.total_cases == 2
    assert report.summary.uncertain_cases == 1
    assert (tmp_path / "regression_runs" / report.run_id / "results.json").exists()


def test_baseline_compare_reports_score_drop_without_failing(tmp_path):
    baseline = save_baseline(make_run_report(score=0.90), tmp_path, "initial")
    comparison = compare_baseline(make_run_report(score=0.75), baseline)
    assert comparison.status == "review_required"
    assert comparison.dropped_cases
```

The helper must construct the public result types; it must not bypass JSON serialization or write files directly.

Also test malformed case input, duplicate case IDs, explicit baseline overwrite refusal, changed input hashes, no-material-regression status, and `report.json`/`summary.md` creation.

- [ ] **Step 2: Run focused regression tests and verify missing interfaces**

Run:

```bash
uv run pytest tests/test_regression.py -q
```

Expected: collection fails because `extraction.regression` does not yet exist.

- [ ] **Step 3: Define batch data structures and JSON input validation**

Implement a `RegressionCase` loader accepting either a JSON list or an object with a `cases` list. Each case must contain `task_name`, `entity_id`, `evidence`, and `candidate_output`; optional fields are `source_prompt_version` and `tags`. Reject missing keys, unknown task names, duplicate `(task_name, entity_id)` pairs, and non-object cases with actionable `ValueError` messages.

Use a stable input hash based on sorted compact JSON of the full `JudgeInput` payload. Do not include API keys or full model settings in hashes or manifests.

- [ ] **Step 4: Implement bounded batch execution and local artifacts**

Implement:

```python
def run_regression(
    cases: Sequence[JudgeInput],
    evaluator: DeepEvalEvaluator,
    output_dir: Path,
    *,
    max_concurrency: int,
    run_mode: str = "input",
) -> RegressionRun: ...


def save_baseline(run: RegressionRun, output_dir: Path, name: str) -> Path: ...
def compare_baseline(run: RegressionRun, baseline_dir: Path) -> RegressionComparison: ...
```

Define `RegressionRun` with `run_id`, ordered `cases`, ordered `results`, `summary`, and `artifact_dir`. Define `RegressionSummary` with `total_cases`, `average_score`, `average_geval_score`, `average_faithfulness_score`, `verdict_counts`, `uncertain_cases`, `human_review_cases`, `deterministic_finding_counts`, and `errors`. Define `RegressionComparison` with `status`, `baseline_name`, `average_score_delta`, `dropped_cases`, `new_cases`, `missing_cases`, `changed_input_cases`, `finding_delta`, `human_review_delta`, and `report_path`.

Use a `ThreadPoolExecutor` capped by `max_concurrency`; each case must be isolated so one evaluator exception becomes an `uncertain` `JudgeResult` with `model_error` and the remaining cases continue. Preserve input order in `results.json`. Write:

```text
output/.sample_info_work/v2/regression_runs/<run_id>/
  cases.json
  results.json
  report.json
  summary.md
```

`run_id` must be unique and filesystem-safe. A run report must include total cases, average combined/GEval/Faithfulness scores over non-null values, verdict counts, human-review count, deterministic finding counts, per-case result paths, and errors.

- [ ] **Step 5: Implement baseline save and comparison**

Write baselines to:

```text
output/.sample_info_work/v2/baselines/<name>/
  manifest.json
  results.json
  summary.md
```

Refuse to overwrite an existing baseline unless the caller explicitly passes a separate replacement operation; the CLI will not expose replacement in this feature. Manifest fields must include name, run ID, creation time, Python/project/DeepEval versions, model name, rubric/evaluation-steps version, input manifest hash, metric weights, score thresholds, and comparison threshold `0.10`.

Compare averages, per-case combined score drops over `0.10`, new/missing cases, input hash changes, deterministic finding count changes, and human-review count changes. Return `no_material_regression` only when none of those review signals occur. This function reports status and never raises because of quality regression.

- [ ] **Step 6: Run focused tests and commit**

Run:

```bash
uv run pytest tests/test_regression.py -q
```

Expected: all loader, execution, artifact, baseline, and comparison tests pass.

```bash
git add extraction/regression.py tests/test_regression.py
git commit -m "feat(eval): 增加本地回归与基线报告"
```

---

## Task 5: Add End-to-End Case Construction and CLI Modes

**Files:**
- Modify: `evaluate_sample_info.py`
- Modify: `extract_sample_info.py` only if extraction orchestration must be factored for reuse
- Modify: `extraction/regression.py`
- Modify: `README.md`
- Test: `tests/test_evaluate_sample_info.py`
- Test: `tests/test_regression.py`

**Interfaces:**
- Consumes: `load_extraction_inputs`, `build_graph`, the existing extraction result objects, `run_regression`, `save_baseline`, and `compare_baseline`.
- Produces: single, batch-input, and `--e2e` CLI modes with mutually exclusive argument validation and replayable `cases.json`.

- [ ] **Step 1: Write CLI and end-to-end case tests**

Add tests for:

```python
def test_cli_parser_rejects_batch_and_input_together():
    with pytest.raises(SystemExit):
        parse_args(["--input", "one.json", "--batch", "many.json", "--output-dir", "out"])


def test_cli_parser_accepts_e2e_with_project_and_gse_ids():
    args = parse_args(["--project", "data_projects/test", "--e2e", "--output-dir", "out"])
    assert args.e2e is True


def test_build_e2e_cases_keeps_gsm_facts_evidence_local(fake_inputs, fake_graph_result):
    cases = build_e2e_cases(fake_inputs, fake_graph_result)
    fact_cases = [case for case in cases if case.task_name == "extract_gsm_facts"]
    assert all("member_gsms" not in case.evidence for case in fact_cases)
```

Use fake `ExtractionInputs` and result objects; no network or real LLM is allowed in these tests. Test `--save-baseline` and `--baseline` dispatch to the corresponding regression functions, and test that quality `review_required` still returns process success.

- [ ] **Step 2: Run focused CLI tests and verify missing batch/e2e options**

Run:

```bash
uv run pytest tests/test_evaluate_sample_info.py -q
```

Expected: new parser/case-builder tests fail until the CLI and case construction are added.

- [ ] **Step 3: Implement replayable end-to-end case construction**

Add to `extraction/regression.py`:

```python
def build_e2e_cases(inputs: ExtractionInputs, graph_result: Mapping[str, Any]) -> list[JudgeInput]: ...
```

Construct four task families with explicit evidence boundaries:

- `discover_experiment_designs`: GSE context and official GSM design cards; candidate is the serialized GSE discovery/design result.
- `assign_gsms_to_designs`: GSE context, discovered designs, and the exact assignment GSM cards; candidate is the serialized assigned/unassigned result reconstructed from `GSEResult`.
- `extract_design_relationships`: GSE context, one design, its member GSM cards, and paper briefs if present; candidate is the relation mapping for that design.
- `extract_gsm_facts`: only the current GSM `FACT_FIELDS` card; candidate is the corresponding `GSMFacts` object. Do not include GSE context or other GSMs in this case.

The builder must produce deterministic case IDs and preserve the official input order. It must serialize intermediate result dataclasses to plain JSON before constructing `JudgeInput`. Every generated case gets `source_prompt_version` set to the current application version string and can be written directly to `regression_runs/<run_id>/cases.json` for input-mode replay.

- [ ] **Step 4: Extend the CLI with the complete mode matrix**

Update `parse_args` to support:

- existing single mode: `--input PATH --output-dir PATH`;
- input regression: `--batch PATH --output-dir PATH`;
- end-to-end regression: `--project PATH [--gse-ids ...] --e2e --output-dir PATH`;
- baseline controls: `--save-baseline NAME` or `--baseline NAME`.

Validate:

1. exactly one of `--input`, `--batch`, or `--e2e` is selected;
2. `--input` cannot be combined with `--batch`, `--project`, or `--e2e`;
3. `--batch` cannot be combined with `--project` or `--e2e`;
4. `--save-baseline` and `--baseline` are mutually exclusive;
5. `--project` is required for `--e2e` and forbidden in single mode;
6. `--output-dir` is always required.

For single mode, preserve the existing local result path behavior. For input regression, load cases, run the evaluator with `run_mode="input"`, then save or compare the baseline. For end-to-end mode, load config and extraction inputs, run the existing graph into the requested output directory, build cases, run DeepEval with `run_mode="e2e"`, then save or compare the baseline. Do not write or overwrite `sample_info.csv` during evaluation; if the extraction graph naturally writes it, use a temporary evaluation output directory and copy only local evaluation artifacts into the requested result directory.

If a comparison returns `review_required`, print the report path and return normally. If a case fails, include it in the report as `uncertain` and continue.

- [ ] **Step 5: Document local Judge and regression usage**

Update `README.md` to remove all Langfuse configuration and wording. Document:

- DeepEval is local-only and uses the existing YUNWU-backed `LLM_*` variables.
- single Judge usage;
- input regression with `--save-baseline initial`;
- baseline comparison with `--baseline initial`;
- end-to-end mode with `--e2e`;
- local artifact paths;
- no-label limitation: reports show relative drift/risk, not accuracy.

Do not add Confident AI login instructions or any remote service configuration.

- [ ] **Step 6: Run focused CLI/e2e tests and commit**

Run:

```bash
uv run pytest tests/test_evaluate_sample_info.py tests/test_regression.py -q
```

Expected: all CLI validation, dispatch, end-to-end boundary, and report status tests pass.

```bash
git add evaluate_sample_info.py extract_sample_info.py extraction/regression.py README.md tests/test_evaluate_sample_info.py tests/test_regression.py
git commit -m "feat(eval): 接入批量评测命令与端到端回归"
```

---

## Task 6: Remove Residual Langfuse References and Complete Verification

**Files:**
- Modify: any remaining source, test, or documentation files reported by the scans below
- Test: `tests/test_sample_info.py`, `tests/test_deepeval_judge.py`, `tests/test_single_judge.py`, `tests/test_regression.py`, `tests/test_evaluate_sample_info.py`

**Interfaces:**
- Consumes: all implementation tasks.
- Produces: a clean repository-wide local-only contract and verified full test suite.

- [ ] **Step 1: Scan for residual integration and privacy violations**

Run:

```bash
rg -n -i "langfuse|LANGFUSE|deepeval login|CONFIDENT_API_KEY|app\.confident-ai|posthog|sentry" . -g '!uv.lock' -g '!data_projects/test/all_databases.ndjson'
```

Expected: no Langfuse, login, Confident API key, or remote telemetry references in project source, tests, README, or tracked environment examples. DeepEval privacy variable names and explanatory design/spec text are allowed only where they configure or test local-only behavior.

- [ ] **Step 2: Add explicit no-network regression tests**

Add a test that monkeypatches the DeepEval metric classes and the LLM runnable, runs a case, and asserts the metric calls receive `_log_metric_to_confident=False`. Add a test that imports the evaluator after the test fixture sets `DEEPEVAL_TELEMETRY_OPT_OUT=true` and `ERROR_REPORTING=false`, then asserts the corresponding environment values remain set.

- [ ] **Step 3: Run focused and full test suites**

Run:

```bash
uv run pytest tests/test_sample_info.py tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_regression.py tests/test_evaluate_sample_info.py -q
uv run pytest -q
git diff --check
```

Expected: all tests pass, the full suite has no failures, and `git diff --check` is clean.

- [ ] **Step 4: Verify dependency and artifact behavior**

Run:

```bash
uv sync --extra test
uv run python evaluate_sample_info.py --help
git status --short
```

Expected: environment sync succeeds, help lists single/batch/e2e and baseline options, generated runtime directories remain ignored, and only intended source/docs changes are present.

- [ ] **Step 5: Commit final cleanup**

```bash
git add -A
git commit -m "test(eval): 完成 DeepEval 本地评测验收"
```

---

## Final Review Checklist

- [ ] No Langfuse package, environment variable, callback, score publisher, or trace comment remains.
- [ ] DeepEval never requires login and its telemetry/error reporting/result logging are disabled.
- [ ] The four Judge tasks use fixed task-specific GEval steps and Faithfulness context.
- [ ] A valid result uses the exact `0.7/0.3` score combination and approved thresholds.
- [ ] Metric failures never create fabricated scores and are represented as `uncertain` with human review.
- [ ] Existing single-case output path remains `output/.sample_info_work/v2/judge_results/<task>/<entity>.json`.
- [ ] Input and end-to-end regressions produce replayable local cases and explicit baseline comparisons.
- [ ] Quality regressions report `review_required` but do not make the command fail.
- [ ] Existing extraction output behavior remains unchanged outside removal of Langfuse hooks.
- [ ] Full tests pass.
