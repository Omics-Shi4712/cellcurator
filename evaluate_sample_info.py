from __future__ import annotations

import argparse
import json
from pathlib import Path

from extraction.config import load_config
from extraction.deepeval_judge import build_deepeval_evaluator
from extraction.judge import (
    run_judge,
    write_judge_result,
)
from extraction.llm import create_chat_model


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
    evaluator = build_deepeval_evaluator(model, cfg.llm.model)
    result = run_judge(payload["task_name"], payload["entity_id"], payload["evidence"],
                       payload["candidate_output"], evaluator, cfg.llm.model,
                       payload.get("source_prompt_version", "unknown"))
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "execution_report.json").write_text(
        json.dumps(
            {
                "run_mode": result.details.run_mode,
                "task_name": result.task_name,
                "entity_id": result.entity_id,
                "model": result.model,
                "verdict": result.verdict.model_dump(mode="json"),
                "details": result.details.model_dump(mode="json"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    path = write_judge_result(result, output_dir)
    print(f"Saved Judge result to {path}")


if __name__ == "__main__":
    main(parse_args())
