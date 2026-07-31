from __future__ import annotations

import argparse
import json
from pathlib import Path

from extraction.config import load_config
from extraction.inputs import load_extraction_inputs, resolve_gse_ids
from extraction.llm import create_chat_model, optional_langfuse_handler
from extraction.pipeline import build_graph, build_registry, write_outputs
from extraction.tasks import StructuredTaskRunner


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract GEO intervention time-course sample information")
    parser.add_argument("--project", "-p", required=True)
    parser.add_argument("--gse-ids", nargs="+")
    parser.add_argument("--output-dir")
    parser.add_argument("--cache-dir")
    parser.add_argument("--language", "-l", choices=("zh", "en"), default="zh",
                        help="output language for model-generated fields (default: zh)")
    parser.add_argument("--no-progress", action="store_true")
    return parser.parse_args()


def main(args: argparse.Namespace) -> None:
    # 主流程：读取项目输入和环境变量配置，构建 LangGraph，然后统一落盘结果与 GSE 报告。
    project = Path(args.project).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else project / "output"
    cache_dir = Path(args.cache_dir).expanduser().resolve() if args.cache_dir else project / "cache"
    gse_ids = resolve_gse_ids(project / "output" / "mapping.csv", args.gse_ids)
    inputs = load_extraction_inputs(cache_dir, gse_ids)
    cfg = load_config()
    model = create_chat_model(cfg.llm)
    handler = optional_langfuse_handler()
    work_dir = output_dir / ".sample_info_work" / "v2" / "task_results"
    runner = StructuredTaskRunner(model, work_dir, cfg.execution,
                                  {"model": cfg.llm.model, "base_url": cfg.llm.base_url,
                                   "max_output_tokens": cfg.llm.max_output_tokens},
                                  callbacks=[handler] if handler is not None else [])
    # LangGraph 中 Stage 1（按 GSE 识别设计）和 Stage 2（按 GSM 抽取事实）会并行执行。
    graph = build_graph(inputs, runner, build_registry(args.language), max_concurrency=cfg.execution.max_concurrency)
    config = {"configurable": {"max_concurrency": cfg.execution.max_concurrency},
              "max_concurrency": cfg.execution.max_concurrency}
    if handler is not None:
        config["callbacks"] = [handler]
    # 当前使用非流式 invoke：节点完成后才返回，因此大请求期间不会持续输出 token。
    try:
        result = graph.invoke({}, config)
    finally:
        output_dir.mkdir(parents=True, exist_ok=True)
        report = runner.execution_report()
        (output_dir / "execution_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    # 合并两个阶段的结果；已进入 include 设计的 GSM 即使部分字段未知也保留。
    csv_path = write_outputs(result["rows"], output_dir)
    reports_dir = output_dir / "gse_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    for gse_id, item in result["gse_results"].items():
        lines = [f"# {gse_id} 抽取简报", "", "## GSE 概况", "", f"- 状态：{'失败' if item.fatal else '完成'}", f"- 摘要：{item.gse_summary}", "", "## 识别出的实验设计", ""]
        if not item.designs:
            lines.append("无可用设计结果。")
        for design in item.designs:
            d = design.design
            output_count = sum(row["Experiment design ID"] == d["design_id"] for row in result["rows"])
            label = "进入主表" if d["status"] == "include" and output_count else "未进入主表"
            lines.extend([f"### {d['design_key']}：{label}", "", f"- Experiment design ID：{d['design_id']}", f"- 设计说明：{d['experiment_design']}", f"- 干预臂：{d['intervention_arm']}", f"- 时间关系：{d['time_relationship']}", f"- 配对情况：{d['pairing_description']}", f"- 相关 GSM：{', '.join(design.members) or '无'}", f"- 输出行数：{output_count}", f"- 原因：{design.error or d.get('status_reason') or '无'}", ""])
        unassigned_lines = [f"- {x['gsm_id']}：无法归入任何已识别设计；{x['reason']}" for x in item.unassigned] or ["无（所有 GSM 都已归入某个实验设计）"]
        excluded_lines = [
            f"- {gsm}：已分配到 {design.design['design_key']}，但该设计未进入主表（{design.design.get('status_reason') or '设计准入条件不满足'}）"
            for design in item.designs
            if design.design.get("status") != "include"
            for gsm in design.members
        ] or ["无"]
        paper_warning_lines = [f"- {x}" for x in item.paper_warnings] or ["无"]
        error_lines = [f"- {x}" for x in item.errors] or ["无"]
        relevant_gsms = sorted({gsm for design in item.designs if design.design.get("status") == "include" for gsm in design.members})
        fact_warnings = []
        for gsm in relevant_gsms:
            fact = result["facts"].get(gsm)
            if isinstance(fact, Exception):
                fact_warnings.append(f"- {gsm}：GSM事实抽取失败，九个字段已回填 unknown：{fact}")
            elif fact is not None:
                if fact.sampling_time.startswith("unknown:"):
                    fact_warnings.append(f"- {gsm}：{fact.sampling_time}")
                if fact.sequencing_method.startswith("unknown:"):
                    fact_warnings.append(f"- {gsm}：{fact.sequencing_method}")
        lines.extend(["## 未分配 GSM", "", *unassigned_lines, "", "## 已分配但未进入主表的 GSM", "", *excluded_lines, "", "## 论文摘要缺失", "", *paper_warning_lines, "", "## Stage 2 字段提示", "", *(fact_warnings or ["无"]), "", "## 执行错误", "", *error_lines, ""])
        (reports_dir / f"{gse_id}.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Saved {len(result['rows'])} rows to {csv_path}")
    if handler is not None:
        try:
            handler.client.flush()
        except Exception:
            pass


if __name__ == "__main__":
    main(parse_args())
