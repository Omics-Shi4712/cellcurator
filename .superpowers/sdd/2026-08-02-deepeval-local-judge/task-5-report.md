# Task 5 report

## Status

Implemented the local DeepEval single, batch-input, and end-to-end regression modes. Existing Task 3 single mode and Task 4 regression APIs remain compatible.

## Changes

- Added `APPLICATION_VERSION` and deterministic `build_e2e_cases` construction with official GSM ordering and task-specific evidence boundaries.
- Added parser validation for `--input`, `--batch`, `--project`, `--e2e`, `--gse-ids`, `--save-baseline`, `--baseline`, and required `--output-dir`.
- Added batch dispatch, baseline save/compare dispatch, and normal success handling for `review_required`.
- Added temporary extraction output for E2E execution so evaluation does not overwrite `sample_info.csv`.
- Documented local-only DeepEval usage, replay artifacts, baseline workflows, E2E mode, and the no-label limitation.

## Verification

- `uv run pytest tests/test_evaluate_sample_info.py tests/test_regression.py -q`: 30 passed.
- `uv run pytest -q`: 92 passed.
- Self-review completed: changes are limited to Task 5 production files and this report; no Task 6 behavior was added.

## Known concerns

E2E assumes the existing project layout (`cache/` and `output/mapping.csv`) and uses the existing extraction registry language default. Failed evaluator cases are converted to `uncertain` by the regression runner and do not abort the run.

## Fix round 1 (reviewer finding: paper briefs never reach E2E relation cases)

**Status:** Fixed and committed.

**Finding:** `build_e2e_cases` read `graph_result.get("paper_briefs", {})`, but the production graph never writes that top-level key — `run_gse` kept compressed paper briefs in a local variable and `PipelineState`/`GSEResult` had no field for them. The old test faked the top-level key and hid the gap.

**Changes:**

- `extraction/pipeline.py`: added `paper_briefs: list[dict[str, str]] = field(default_factory=list)` to `GSEResult`; `run_gse` now assigns the compressed briefs (`out.paper_briefs = paper_briefs`) so they ride through the existing graph result (`gse_results` → `PipelineState`) with no new state key. `merge_rows` and all other consumers are unaffected.
- `extraction/regression.py`: `build_e2e_cases` now consumes `result.paper_briefs` per GSE from the production `GSEResult`, keeping a legacy fallback to the old top-level `paper_briefs` graph key only when the result carries none.
- `tests/test_regression.py`: `test_build_e2e_cases_preserves_official_order_and_serializes_results` now uses the production shape (briefs inside `GSEResult`, no top-level fake key); added `test_build_e2e_cases_falls_back_to_legacy_top_level_paper_briefs` for the compat path; factored shared `_e2e_inputs`/`_e2e_gse_result` helpers.
- `tests/test_sample_info.py`: added `test_run_gse_result_paper_briefs_reach_relation_e2e_case`, which runs a real `build_graph(...).invoke({})` with pubmed cache and asserts the generated `extract_design_relationships` case evidence carries the same briefs as `GSEResult.paper_briefs`.

**Serialization/compatibility audit:** `GSEResult` is only consumed by `merge_rows`, `build_e2e_cases`, and tests; no production code `asdict`/JSON-serializes it (`asdict` is used only for `RegressionSummary`/`BaselineComparison`). New field has a default, so positional/keyword constructions and `cases.json` replay are unchanged.

**Verification:**

- `uv run pytest tests/test_regression.py tests/test_sample_info.py -q`: 46 passed.
- `uv run pytest tests/test_evaluate_sample_info.py -q`: 12 passed.
- `uv run pytest -q`: 94 passed (92 before + 2 new).

**Commit:** fix(eval): 端到端用例接入 GSEResult 携带的论文简报
