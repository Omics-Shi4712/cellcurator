"""
query.py — CellCurator pipeline entry point

Run the full 3-stage metadata pipeline (GSE → GSM → PubMed) for a given project.

Usage
-----
  conda run -n cellcurator python query.py --project /path/to/project --input ids.tsv

All output and cache files are written under <project>/cache/ and <project>/output/:

  <project>/
  ├── cache/
  │   ├── gse_cache.json      GSE SOFT metadata (warm cache for reruns)
  │   ├── gsm_cache.json      GSM SOFT metadata (warm cache for reruns)
  │   └── pubmed_cache.json   PubMed metadata   (warm cache for reruns)
  ├── output/
  │   └── mapping.csv         Final pubmed_id ↔ gse_id ↔ gsm_id table
  └── logs/
      └── geo_solver.log      Per-request debug log

Rerun behaviour
---------------
  Existing cache files are loaded automatically — only missing records are fetched.
  Delete or pass --no-cache to force a full live fetch from NCBI.

Examples
--------
  # First run (no cache yet):
  python query.py --project /data/my_project --input /data/my_project/ids.tsv

  # Rerun with warm cache (default):
  python query.py --project /data/my_project --input /data/my_project/ids.tsv

  # Force fresh fetch, ignore existing cache:
  python query.py --project /data/my_project --input /data/my_project/ids.tsv --no-cache

  # Override concurrency limits:
  python query.py --project /data/my_project --input /data/my_project/ids.tsv \\
      --geo-workers 10 --pubmed-workers 3 --pubmed-batch 50

  # Run only specific stages (comma-separated: gse, gsm, pubmed):
  python query.py --project /data/my_project --input /data/my_project/ids.tsv --stages gse,gsm
"""

import argparse
import contextlib
import sys
import time
from pathlib import Path

# Allow running from repo root without installing the package
sys.path.insert(0, str(Path(__file__).parent))

import query.scheduler as scheduler
from query.scheduler import (
    _setup_logger,
    gse_downloader,
    gsm_downloader,
    load_ids,
    pubmed_downloader,
    srx_srr_downloader,
)
from query.geo_query import GEO_Solver
import settings


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for stream in self.streams:
            stream.write(data)

    def flush(self):
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        return any(getattr(stream, "isatty", lambda: False)() for stream in self.streams)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="query.py",
        description=(
            "CellCurator: fetch and link GEO/PubMed metadata for scRNA-seq datasets.\n"
            "Outputs gse_cache.json, gsm_cache.json, pubmed_cache.json, and mapping.csv\n"
            "under <project>/cache/ and <project>/output/."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # ── Required ──────────────────────────────────────────────────────────────
    p.add_argument(
        "--project", "-p",
        required=True,
        metavar="DIR",
        help=(
            "Project root directory. Cache and output files are written here "
            "(subdirs cache/ and output/ are created automatically)."
        ),
    )
    p.add_argument(
        "--input", "-i",
        required=True,
        metavar="TSV",
        help=(
            "Tab-separated file with columns: database, dataset_id, gsm_id, pubmed_id. "
            "Values in gsm_id may be GSE* or GSM* IDs."
        ),
    )

    p.add_argument(
        "--pubmed-id-col",
        default="pubmed_id",
        help="Column name in input file with PubMed IDs (default: pubmed_id).",
    )

    p.add_argument(
        "--geo-id-col",
        default="gsm_id",
        help="Column name in input file with GEO IDs (default: gsm_id).",
    )

    # ── Cache control ─────────────────────────────────────────────────────────
    cache_grp = p.add_argument_group("cache control")
    cache_grp.add_argument(
        "--no-cache",
        action="store_true",
        default=False,
        help="Ignore existing cache files and perform a full live fetch from NCBI.",
    )

    # ── Stage selection ───────────────────────────────────────────────────────
    stage_grp = p.add_argument_group("stage selection")
    stage_grp.add_argument(
        "--stages",
        metavar="STAGES",
        default="gse,gsm,pubmed,srx_srr",
        help=(
            "Comma-separated list of stages to run (default: gse,gsm,pubmed,srx_srr). "
            "Valid values: gse, gsm, pubmed, srx_srr. "
            "Example: --stages gse,gsm  (skips PubMed fetch)."
        ),
    )

    # ── Concurrency ───────────────────────────────────────────────────────────
    conc_grp = p.add_argument_group("concurrency")
    conc_grp.add_argument(
        "--geo-workers",
        type=int,
        default=settings.GEO_MAX_WORKERS,
        metavar="N",
        help=f"Thread-pool size for GEO (GSE/GSM) fetches (default: {settings.GEO_MAX_WORKERS}).",
    )
    conc_grp.add_argument(
        "--pubmed-workers",
        type=int,
        default=settings.PubMed_MAX_WORKERS,
        metavar="N",
        help=(
            f"Thread-pool size for PubMed → GSE elink fetches (default: {settings.PubMed_MAX_WORKERS}). "
            "NCBI allows 3 req/s with an API key; do not raise above 3."
        ),
    )
    conc_grp.add_argument(
        "--pubmed-batch",
        type=int,
        default=settings.PUBMED_BATCH_SIZE,
        metavar="N",
        help=f"Number of PubMed IDs per efetch batch (default: {settings.PUBMED_BATCH_SIZE}).",
    )

    return p.parse_args()


def _validate_stages(raw: str) -> list[str]:
    valid = {"gse", "gsm", "pubmed", "srx_srr"}
    stages = [s.strip().lower() for s in raw.split(",") if s.strip()]
    unknown = set(stages) - valid
    if unknown:
        raise SystemExit(f"Unknown stage(s): {', '.join(sorted(unknown))}. Valid: {', '.join(sorted(valid))}")
    return stages


def run(args: argparse.Namespace) -> None:
    project_dir = Path(args.project).expanduser().resolve()
    tsv_path    = Path(args.input).expanduser().resolve()

    if not tsv_path.exists():
        raise SystemExit(f"Input file not found: {tsv_path}")

    # Build project-local subdirs
    cache_dir  = project_dir / "cache"
    output_dir = project_dir / "output"
    log_dir    = project_dir / "logs"
    for d in (cache_dir, output_dir, log_dir):
        d.mkdir(parents=True, exist_ok=True)

    gse_cache_path    = cache_dir / "gse_cache.json"
    gsm_cache_path    = cache_dir / "gsm_cache.json"
    pubmed_cache_path = cache_dir / "pubmed_cache.json"
    srx_srr_cache_path = cache_dir / "srx_srr_cache.json"
    mapping_save_path = output_dir / "mapping.csv"
    ts       = time.strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / f"geo_solver_{ts}.log"

    # Apply concurrency overrides to scheduler module globals
    scheduler.GEO_MAX_WORKERS    = args.geo_workers
    scheduler.PubMed_MAX_WORKERS = args.pubmed_workers
    scheduler.PUBMED_BATCH_SIZE  = args.pubmed_batch

    stages = _validate_stages(args.stages)
    use_cache = not args.no_cache

    logger = _setup_logger("geo_solver", log_path)

    # Mirror terminal output to the log file as well.
    with open(log_path, "a", encoding="utf-8") as log_file, \
            contextlib.redirect_stdout(Tee(sys.stdout, log_file)), \
            contextlib.redirect_stderr(Tee(sys.stderr, log_file)):
        print("=" * 60)
        print("CellCurator metadata pipeline")
        print(f"  Project   : {project_dir}")
        print(f"  Input TSV : {tsv_path}")
        print(f"  Cache dir : {cache_dir}")
        print(f"  Output dir: {output_dir}")
        print(f"  Stages    : {', '.join(stages)}")
        print(f"  Cache     : {'warm (reuse existing)' if use_cache else 'disabled (full live fetch)'}")
        print(f"  Workers   : GEO={args.geo_workers}, PubMed={args.pubmed_workers}, batch={args.pubmed_batch}")
        print("=" * 60)

        gse_ids, gsm_ids, pubmed_ids, id_df = load_ids(tsv_path, pubmed_id_col=args.pubmed_id_col, geo_id_col=args.geo_id_col)
        print(f"\n[Input] {len(gse_ids)} GSE  |  {len(gsm_ids)} GSM  |  {len(pubmed_ids)} PubMed IDs loaded")

        solver = GEO_Solver(
            gse_cache_path=(gse_cache_path if use_cache and gse_cache_path.exists() else None),
            gem_cache_path=(gsm_cache_path  if use_cache and gsm_cache_path.exists() else None),
            srx_srr_cache_path=(srx_srr_cache_path if use_cache and srx_srr_cache_path.exists() else None),
            logger=logger,
        )

        print(f"[Cache]   {len(solver.cache_gse)} GSE  |  {len(solver.cache_gsm)} GSM records pre-loaded\n")

        t_total = time.time()

        if "gse" in stages:
            print("\n--- Stage 1/4: GSE download ---")
            t0 = time.time()
            gse_downloader(solver, gse_ids, gsm_ids, pubmed_ids, gse_cache_path)
            print(f"[Stage 1 done in {time.time() - t0:.1f}s]")

        if "gsm" in stages:
            print("\n--- Stage 2/4: GSM download ---")
            t0 = time.time()
            gsm_downloader(solver, gsm_cache_path)
            print(f"[Stage 2 done in {time.time() - t0:.1f}s]")

        if "pubmed" in stages:
            print("\n--- Stage 3/4: PubMed download ---")
            t0 = time.time()
            pubmed_downloader(
                solver,
                pubmed_cache_path=(pubmed_cache_path if use_cache else None),
                pubmed_save_path=pubmed_cache_path,
            )
            print(f"[Stage 3 done in {time.time() - t0:.1f}s]")

        if "srx_srr" in stages:
            print("\n--- Stage 4/4: SRX/SRR download ---")
            t0 = time.time()
            srx_srr_downloader(solver, srx_srr_cache_path)
            print(f"[Stage 4 done in {time.time() - t0:.1f}s]")

        

        # Always write the mapping if GSE stage ran (or cache was loaded)
        print("\n=== Writing final mapping ===")
        mapping_df = solver.get_mapping_df(id_df=id_df, pubmed_id_col=args.pubmed_id_col, geo_id_col=args.geo_id_col)
        mapping_df.to_csv(mapping_save_path, index=False)
        print(f"Rows: {len(mapping_df)}, Unique GSEs: {mapping_df['gse_id'].nunique()}")
        print(f"Saved → {mapping_save_path}")

        print("\n" + "=" * 60)
        print(f"Pipeline complete in {time.time() - t_total:.1f}s")
        print(f"  GSE cache   : {gse_cache_path}")
        print(f"  GSM cache   : {gsm_cache_path}")
        print(f"  PubMed cache: {pubmed_cache_path}")
        print(f"  Mapping     : {mapping_save_path}")
        print(f"  Log         : {log_path}")
        print("=" * 60)
    return


if __name__ == "__main__":
    run(parse_args())
