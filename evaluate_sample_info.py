from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from extraction.cell_audit import read_table_rows, run_cell_audit
from extraction.config import load_config
from extraction.deepeval_judge import OpenAICompatibleDeepEvalLLM, build_deepeval_evaluator
from extraction.inputs import load_extraction_inputs, resolve_gse_ids
from extraction.judge import run_judge, write_judge_result
from extraction.llm import create_chat_model
from extraction.pipeline import build_graph, build_registry
from extraction.regression import (build_e2e_cases, compare_baseline, load_regression_cases,
                                    run_regression, save_baseline, validate_baseline_name)
from extraction.tasks import StructuredTaskRunner


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the local sample-info Judge")
    parser.add_argument("--input")
    parser.add_argument("--batch")
    parser.add_argument("--project")
    parser.add_argument("--e2e", action="store_true")
    parser.add_argument("--gse-ids", nargs="+")
    parser.add_argument("--save-baseline")
    parser.add_argument("--baseline")
    parser.add_argument("--audit-table")
    parser.add_argument("--paper-briefs")
    parser.add_argument("--language", choices=("zh", "en"), default="en")
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args(argv)
    selected = sum(bool(x) for x in (args.input, args.batch, args.e2e, args.audit_table))
    invalid = bool(selected != 1)
    invalid |= bool(args.input and (args.batch or args.project or args.e2e or args.audit_table))
    invalid |= bool(args.batch and (args.project or args.e2e or args.audit_table))
    invalid |= bool(args.audit_table and not args.project)
    invalid |= bool(args.audit_table and (args.gse_ids or args.save_baseline or args.baseline))
    invalid |= bool(args.e2e and not args.project)
    # --language 默认 en，仅当显式改为非默认语言时才要求配合 --audit-table。
    invalid |= bool(args.language != "en" and not args.audit_table)
    invalid |= bool(args.save_baseline and args.baseline)
    invalid |= bool(args.project and not (args.e2e or args.audit_table))
    invalid |= bool(args.gse_ids and not args.e2e)
    # 单模式与审计模式不支持基线标志；基线名必须安全，防止路径穿越。
    invalid |= bool((args.input or args.audit_table) and (args.save_baseline or args.baseline))
    for flag_value in (args.save_baseline, args.baseline):
        if flag_value is not None:
            try:
                validate_baseline_name(flag_value)
            except ValueError:
                invalid = True
    if invalid:
        parser.error("invalid mode or option combination")
    return args


def _regression(args, cases, cfg, output_dir, run_mode):
    model = create_chat_model(cfg.llm)
    evaluator = build_deepeval_evaluator(model, cfg.llm.model)
    run = run_regression(cases, evaluator, output_dir, max_concurrency=cfg.execution.max_concurrency, run_mode=run_mode)
    if args.save_baseline:
        print(f"Saved baseline to {save_baseline(run, output_dir, args.save_baseline)}")
    elif args.baseline:
        baseline_name = validate_baseline_name(args.baseline)
        path = output_dir / ".sample_info_work" / "v2" / "baselines" / baseline_name
        if not path.is_dir():
            raise ValueError(
                f"baseline not found: {path} (run with --save-baseline {baseline_name} first)"
            )
        comparison = compare_baseline(run, path)
        print(f"{comparison.status}: {comparison.report_path}")
    return 0


def _audit_table(args, cfg) -> int:
    table_path = Path(args.audit_table).expanduser().resolve()
    rows = read_table_rows(table_path)
    gse_ids = sorted({row["Source dataset"] for row in rows})
    if not gse_ids:
        raise ValueError(f"主表没有可审计的行：{table_path}")
    project = Path(args.project).expanduser().resolve()
    inputs = load_extraction_inputs(project / "cache", gse_ids)
    model = create_chat_model(cfg.llm)
    llm = OpenAICompatibleDeepEvalLLM(model, cfg.llm.model)
    paper_briefs = None
    if args.paper_briefs:
        payload = json.loads(Path(args.paper_briefs).read_text(encoding="utf-8"))
        paper_briefs = payload if isinstance(payload, dict) else None
    output_dir = Path(args.output_dir).expanduser().resolve()
    report_path = run_cell_audit(
        rows, inputs, llm, output_dir=output_dir, model_name=cfg.llm.model,
        max_concurrency=cfg.execution.max_concurrency, language=args.language,
        paper_briefs=paper_briefs,
    )
    print(f"Saved cell audit checklist to {report_path}")
    return 0


def main(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir).expanduser().resolve()
    if args.input:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        for key in ("task_name", "entity_id", "evidence", "candidate_output"):
            if key not in payload: raise ValueError(f"input missing {key}")
        cfg = load_config(); model = create_chat_model(cfg.llm)
        result = run_judge(payload["task_name"], payload["entity_id"], payload["evidence"], payload["candidate_output"],
                            build_deepeval_evaluator(model, cfg.llm.model), cfg.llm.model, payload.get("source_prompt_version", "unknown"))
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "execution_report.json").write_text(json.dumps({"run_mode": result.details.run_mode, "task_name": result.task_name, "entity_id": result.entity_id, "model": result.model, "verdict": result.verdict.model_dump(mode="json"), "details": result.details.model_dump(mode="json")}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved Judge result to {write_judge_result(result, output_dir)}")
        return 0
    cfg = load_config()
    if args.audit_table:
        return _audit_table(args, cfg)
    if args.batch:
        return _regression(args, load_regression_cases(Path(args.batch)), cfg, output_dir, "input")
    project = Path(args.project).expanduser().resolve()
    ids = resolve_gse_ids(project / "output" / "mapping.csv", args.gse_ids)
    inputs = load_extraction_inputs(project / "cache", ids)
    with TemporaryDirectory(prefix="sample-info-e2e-") as temp:
        model = create_chat_model(cfg.llm)
        runner = StructuredTaskRunner(model, Path(temp) / "task_results", cfg.execution, {"model": cfg.llm.model, "base_url": cfg.llm.base_url, "max_output_tokens": cfg.llm.max_output_tokens})
        result = build_graph(inputs, runner, build_registry("zh"), max_concurrency=cfg.execution.max_concurrency).invoke({}, {"max_concurrency": cfg.execution.max_concurrency})
        return _regression(args, build_e2e_cases(inputs, result), cfg, output_dir, "e2e")


if __name__ == "__main__":
    raise SystemExit(main(parse_args()))
