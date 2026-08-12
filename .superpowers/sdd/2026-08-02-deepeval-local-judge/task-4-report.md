# Task 4 implementation report

## Scope

Implemented local batch regression and explicit baseline support in `extraction/regression.py`. The Task 5 CLI/E2E surface was not changed.

## Delivered behavior

- Loads JSON lists and `{\"cases\": [...]}` envelopes, validates required fields and task names, preserves tags, and rejects malformed or duplicate cases.
- Computes a stable SHA-256 hash from the complete, sorted compact JSON representation of `JudgeInput`.
- Runs cases through a bounded `ThreadPoolExecutor`, preserves input ordering, and converts evaluator exceptions into `uncertain` results tagged `model_error`.
- Writes run artifacts under `.sample_info_work/v2/regression_runs/<run_id>/`: cases, results, report, and Markdown summary.
- Aggregates non-null metric averages, verdict counts, uncertainty, human review, deterministic findings, and errors.
- Saves explicit baseline manifests/results/summaries under `.sample_info_work/v2/baselines/<name>/`, refuses overwrite, and excludes secrets.
- Compares average and per-case score drops, case additions/removals, input hashes, deterministic findings, and human-review counts. It writes a comparison report and returns either `no_material_regression` or `review_required` without failing on quality regressions.
- Added optional `tags` to `JudgeInput` because tags are part of the regression case input contract.

## Verification

- `uv run pytest tests/test_regression.py -q` -> 14 passed
- `uv run pytest -q` -> 76 passed
- `git diff --check` -> passed

## Self-review notes

The implementation keeps model configuration and API credentials out of hashes and manifests. Run IDs use UTC timestamps plus a random filesystem-safe suffix. The executor's `map` preserves result order while limiting active workers. Comparison output is written beside the current run artifacts and uses the baseline's configured threshold.

## Round 1 fix report

Addressed all review findings for Task 4; Task 5 remains out of scope.

- Deterministic findings are counted and compared by their actual `tag` field.
- Baseline metadata reads installed project and DeepEval versions, derives rubric versions from run data, and fingerprints evaluation steps from task definitions.
- Manifest thresholds include combined pass, faithfulness pass, partial, disagreement, and comparison thresholds.
- Run reports list independently readable per-case JSON artifact paths.
- Baseline comparison recomputes hashes from persisted input snapshots and current run cases, ignoring stale detail hashes.
- Indexed worker outcomes make error collection deterministic under concurrency.
- Stable input and manifest hashes use one sorted, compact canonical JSON encoding.
- Added focused tests for tag counts, result paths, stale hashes, and changed inputs.

## Round 1 verification

- `uv run pytest tests/test_regression.py -q` -> 16 passed
- `uv run pytest -q` -> 78 passed
- `git diff --check` -> passed

## Round 2 fix report

- Per-case result artifacts now use zero-padded input indexes only, preventing entity IDs from creating nested or invalid paths while preserving `result_paths` ordering.
- Added a focused regression test using an entity ID containing path separators.
