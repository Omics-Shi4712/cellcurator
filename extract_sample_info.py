#!/usr/bin/env python3
"""Extract a single sample-level intervention time-course table from GEO caches."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import settings
from extraction.inputs import load_extraction_inputs, resolve_gse_ids
from extraction.llm import LLMCache, LLMCaller
from extraction.pipeline import run_pipeline, write_outputs


def provider_api_key(provider: dict[str, str]) -> str:
    base_url = str(provider.get("base_url") or "").lower()
    if "yunwu.ai" in base_url:
        names = ("YUNWU_API_KEY", "OPENAI_API_KEY")
    elif provider.get("sdk") == "openai":
        names = ("OPENAI_API_KEY",)
    else:
        names = ("ANTHROPIC_API_KEY",)
    return next((os.environ[name] for name in names if os.environ.get(name)), str(provider.get("api_key") or ""))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GEO intervention time-course sample info extraction")
    parser.add_argument("--project", "-p", required=True, metavar="DIR")
    parser.add_argument("--gse-ids", nargs="+", metavar="GSE")
    parser.add_argument("--output-dir", metavar="DIR")
    parser.add_argument("--cache-dir", metavar="DIR")
    parser.add_argument("--llm-mode", default="chatgpt")
    parser.add_argument("--model", default="deepseek-v4-pro")
    parser.add_argument("--max-output-tokens", type=int, default=20000)
    parser.add_argument("--gse-workers", type=int, default=4)
    parser.add_argument("--gsm-workers", type=int, default=8)
    parser.add_argument("--request-timeout", type=float, default=180.0)
    parser.add_argument("--no-progress", action="store_true")
    return parser.parse_args()


def run(args: argparse.Namespace) -> tuple[Path, Path]:
    project = Path(args.project).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else project / "output"
    cache_dir = Path(args.cache_dir).expanduser().resolve() if args.cache_dir else project / "cache"
    gse_ids = resolve_gse_ids(project / "output" / "mapping.csv", args.gse_ids)
    inputs = load_extraction_inputs(cache_dir, gse_ids)
    if args.llm_mode not in settings.LLM_PROVIDERS:
        raise ValueError(f"unknown LLM mode: {args.llm_mode}")
    provider = settings.LLM_PROVIDERS[args.llm_mode]
    provider["api_key"] = provider_api_key(provider)
    if not provider["api_key"]:
        raise ValueError(f"no API key configured for LLM mode: {args.llm_mode}")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    caller = LLMCaller(
        provider_name=args.llm_mode,
        llm_model=args.model,
        max_tokens=args.max_output_tokens,
        request_timeout=args.request_timeout,
        cache=LLMCache(cache_dir=cache_dir / "llm_cache"),
    )
    result = run_pipeline(
        inputs, caller, output_dir, args.gse_workers, args.gsm_workers,
        progress=not args.no_progress, provider=args.llm_mode, model=args.model,
    )
    paths = write_outputs(result, output_dir)
    print(f"Saved {len(result.rows)} rows to {paths[0]}")
    print(f"Saved {len(result.reports)} GSE reports to {paths[1]}")
    return paths


if __name__ == "__main__":
    run(parse_args())
