"""Run independent sampling-location extraction.

Usage:
    uv run python normalize/sampling_location/run_sampling_location.py \
      --project data_projects/<name> [--no-llm]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_ROOT))

from models import LocationBatch  # noqa: E402
from pipeline import build_samples, extract, write_failures, write_output, write_summary  # noqa: E402
from prompts import sampling_location_prompt  # noqa: E402

logging.basicConfig(format="%(asctime)s %(levelname)-8s %(message)s", datefmt="%H:%M:%S", level=logging.INFO)
logger = logging.getLogger(__name__)


def build_llm(project: Path, output_dir: Path):
    try:
        from extraction.config import load_config
        from extraction.llm import create_chat_model
        from extraction.tasks import StructuredTaskRunner, TaskRegistry, TaskSpec, TokenPolicy
        from normalize.cancer_subtype.llm_adapter import StructuredFallbackModel
    except ImportError as exc:
        raise RuntimeError(f"LLM modules unavailable: {exc}") from exc

    # Keep every normalize branch on the same repository-level configuration.
    # extraction.config.load_config() loads this exact .env and applies the
    # existing process-environment precedence rules.
    shared_env = _ROOT / ".env"
    if not shared_env.is_file():
        raise RuntimeError(f"Shared configuration file not found: {shared_env}")
    config = load_config()
    logger.info("Using shared LLM configuration: %s (model=%s, max_concurrency=%d)",
                shared_env, config.llm.model, config.execution.max_concurrency)
    model = StructuredFallbackModel(create_chat_model(config.llm))
    registry = TaskRegistry(language="en")
    registry.register(TaskSpec(
        name="sampling_location",
        output_model=LocationBatch,
        prompt_builder=sampling_location_prompt,
        token_policy=TokenPolicy(max_input_tokens=12_000, expected_output_tokens=2_000, max_records=1),
    ))
    runner = StructuredTaskRunner(
        model=model,
        work_dir=output_dir / ".sampling_location_work" / "task_results",
        execution=config.execution,
    )
    return runner, registry.get("sampling_location"), config


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent sampling location extraction")
    parser.add_argument("--project", required=True, help="data_projects/<name>")
    parser.add_argument("--output", help="output directory; defaults to <project>/normalize/sampling_location")
    parser.add_argument("--no-llm", action="store_true", help="deterministic-only mode")
    parser.add_argument("--gse-ids", nargs="+", help="restrict to GSE IDs")
    args = parser.parse_args()

    project = Path(args.project).resolve()
    output_dir = Path(args.output).resolve() if args.output else project / "normalize" / "sampling_location"
    mapping = project / "output" / "mapping.csv"
    gsm_path = project / "cache" / "gsm_cache.json"
    gse_path = project / "cache" / "gse_cache.json"
    for required in (mapping, gsm_path, gse_path):
        if not required.exists():
            parser.error(f"Missing required file: {required}")
    gsm_cache = json.loads(gsm_path.read_text(encoding="utf-8"))
    gse_cache = json.loads(gse_path.read_text(encoding="utf-8"))
    selected = set(args.gse_ids or [])
    samples = build_samples(mapping, gsm_cache, gse_cache, selected or None)
    logger.info("Loaded %d mapping rows", len(samples))
    runner = spec = config = None
    if not args.no_llm:
        runner, spec, config = build_llm(project, output_dir)
    rows = extract(samples, runner, spec)
    output_dir.mkdir(parents=True, exist_ok=True)
    write_output(rows, output_dir / "sampling_location_axis.csv")
    write_summary(rows, output_dir / "sampling_location_axis_summary.txt")
    write_failures(rows, output_dir / "sampling_location_failures.csv")
    log_path = output_dir / "run_metadata.json"
    log_path.write_text(json.dumps({
        "created_at": datetime.now().isoformat(), "project": str(project),
        "rows": len(rows), "llm_enabled": bool(runner), "no_llm": args.no_llm,
        "llm_max_concurrency": getattr(getattr(runner, "execution", None), "max_concurrency", 0),
        "shared_config_path": str(_ROOT / ".env"),
        "llm_model": config.llm.model if config else None,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    logger.info("Wrote %d rows to %s", len(rows), output_dir / "sampling_location_axis.csv")


if __name__ == "__main__":
    main()