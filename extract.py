"""
extract.py — CellCurator extraction pipeline entry point

Run LLM-based field extraction for a given project, reading from the
project's GEO/PubMed caches and an NDJSON input file.

Usage
-----
  conda run -n cellcurator python extract.py --project /path/to/project --input /path/to/all_databases.ndjson

All output is written under <project>/output/extraction.csv.

Examples
--------
  python extract.py --project data_projects/test --input data_projects/test/all_databases.ndjson

  # Custom columns config:
  python extract.py --project data_projects/test --input data_projects/test/all_databases.ndjson \\
      --columns data_projects/test/columns_example.yaml

  # Override LLM concurrency and provider:
  python extract.py --project data_projects/test --input data_projects/test/all_databases.ndjson \\
      --workers 50 --llm-mode chatgpt

  # Demo mode: run only 5 samples to verify output quickly:
  python extract.py --project data_projects/test --input data_projects/test/all_databases.ndjson \\
      --demo --demo-n 5
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from extraction.extractor import Extractor, CachePaths
from extraction.llm_utils import LLMCaller, LLMCache
from extraction import scheduler as ext_scheduler
from query.scheduler import _setup_logger
import settings

import pandas as pd


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="extract.py",
        description="CellCurator: extract structured fields from GEO/PubMed caches via LLM.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--project", "-p", required=True, metavar="DIR",
                   help="Project root directory (must contain cache/ and output/mapping.csv).")
    p.add_argument("--input", "-i", default=None, metavar="NDJSON",
                   help="Path to the NDJSON input file (one record per line).")
    p.add_argument("--columns", "-c", default=None, metavar="YAML",
                   help="Columns config YAML (patch on top of DEFAULT_COLUMNS). Omit to use defaults.")
    p.add_argument("--workers", type=int, default=settings.LLM_MAX_WORKERS, metavar="N",
                   help=f"LLM thread-pool size (default: {settings.LLM_MAX_WORKERS}).")
    p.add_argument("--llm-mode", default=settings.DEFAULT_LLM_MODE, metavar="MODE",
                   help=f"LLM provider mode (default: {settings.DEFAULT_LLM_MODE}).")
    p.add_argument("--demo", action="store_true",
                   help="Demo mode: process only a small subset of samples.")
    p.add_argument("--demo-n", type=int, default=5, metavar="N",
                   help="Number of samples to process in demo mode (default: 5).")
    return p.parse_args()


def run(args: argparse.Namespace) -> None:
    project_dir  = Path(args.project).expanduser().resolve()
    input_file   = Path(args.input).expanduser().resolve() if args.input else None
    columns_yaml = Path(args.columns).expanduser().resolve() if args.columns else None
    cache_dir    = project_dir / "cache"

    if not (project_dir / "output" / "mapping.csv").exists():
        raise SystemExit(f"mapping.csv not found — run query.py first: {project_dir / 'output' / 'mapping.csv'}")

    settings.LLM_MAX_WORKERS = args.workers
    settings.DEFAULT_LLM_MODE = args.llm_mode

    from datetime import datetime
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    logger = _setup_logger("extraction", project_dir / "logs" / f"extraction_{ts}.log")
    caller = LLMCaller(cache=LLMCache(cache_dir=cache_dir / "llm_cache"))
    extractor = Extractor(
        input_file=input_file,
        cache_paths=CachePaths(
            gse=cache_dir / "gse_cache.json",
            gsm=cache_dir / "gsm_cache.json",
            pubmed=cache_dir / "pubmed_cache.json",
        ),
        llm_caller=caller,
        columns_config=columns_yaml,
        logger=logger,
    )
    mapping_df = pd.read_csv(project_dir / "output" / "mapping.csv", dtype=str)

    print(f"Project  : {project_dir}")
    print(f"Input    : {input_file}")
    print(f"Columns  : {columns_yaml or 'DEFAULT_COLUMNS'}")
    print(f"Workers  : {args.workers}  LLM mode: {args.llm_mode}")

    if args.demo:
        mapping_df = mapping_df.sample(min(args.demo_n, len(mapping_df)))
        print(f"[DEMO] Running on {len(mapping_df)} samples only.")

    result_df = ext_scheduler.main(
        project_dir=project_dir,
        columns_yaml=columns_yaml,
        extractor=extractor,
        caller=caller,
        mapping_df=mapping_df,
    )
    print(result_df)


if __name__ == "__main__":
    run(parse_args())
