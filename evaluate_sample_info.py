from __future__ import annotations

import argparse
import json
from pathlib import Path

from extraction.config import load_config
from extraction.judge import (
    build_judge_registry,
    publish_langfuse_scores,
    run_judge,
    write_judge_result,
)
from extraction.llm import create_chat_model, optional_langfuse_handler
from extraction.tasks import StructuredTaskRunner


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a post-hoc LLM Judge for one extraction task")
    parser.add_argument("--input", required=True, help="JSON file with task_name/entity_id/evidence/candidate_output")
    parser.add_argument("--output-dir", required=True)
    return parser.parse_args()


def main(args: argparse.Namespace) -> None:
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    for key in ("task_name", "entity_id", "evidence", "candidate_output"):
        if key not in payload:
            raise ValueError(f"input missing {key}")
    cfg = load_config()
    model = create_chat_model(cfg.llm)
    output_dir = Path(args.output_dir).expanduser().resolve()
    handler = optional_langfuse_handler()
    runner = StructuredTaskRunner(model, output_dir / ".sample_info_work" / "v2" / "judge_results",
                                  cfg.execution,
                                  {"model": cfg.llm.model, "base_url": cfg.llm.base_url,
                                   "role": "judge"},
                                  callbacks=[handler] if handler else [],
                                  run_name=f"judge_{payload['task_name']}", tags=["judge", payload["task_name"]])
    result = run_judge(payload["task_name"], payload["entity_id"], payload["evidence"],
                       payload["candidate_output"], runner, build_judge_registry(), cfg.llm.model,
                       payload.get("source_prompt_version", "unknown"))
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "execution_report.json").write_text(
        json.dumps(runner.execution_report(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    path = write_judge_result(result, output_dir)
    published = publish_langfuse_scores(result)
    print(f"Saved Judge result to {path}")
    print(f"Published Langfuse scores: {'yes' if published else 'no'}")


if __name__ == "__main__":
    main(parse_args())
