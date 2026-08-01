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
