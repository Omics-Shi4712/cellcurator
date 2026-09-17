"""
download.py — CellCurator download pipeline entry point

Run GEO supplementary URL generation and listing resolution for a project.

Usage
-----
  conda run -n cellcurator python download.py --project /path/to/project --input /path/to/step_2.csv

Outputs are written under <project>/output/ and logs under <project>/logs/:

  <project>/
  ├── output/
  │   ├── suppl_links.csv
  │   └── download_links.csv
  └── logs/
      └── download_<timestamp>.log
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections import defaultdict
from pathlib import Path

# Make the download/ helper directory importable without packaging it.
sys.path.insert(0, str(Path(__file__).parent / "download"))

import scheduler as download_scheduler


def _setup_logger(name: str, log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        fh = logging.FileHandler(log_path, mode="w", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    return logger


def _summarize_gse_links(stats: list[dict[str, str]]) -> list[dict[str, object]]:
    grouped: dict[str, dict[str, object]] = defaultdict(
        lambda: {"gsm_files": 0, "gse_files": 0, "gsm_sources": set(), "gse_sources": set()}
    )
    for row in stats:
        gse_id = row.get("gse_id", "")
        if not gse_id:
            continue
        bucket = grouped[gse_id]
        source_url = row.get("source_url", "")
        if row.get("level") == "gsm":
            bucket["gsm_files"] = int(bucket["gsm_files"]) + 1
            if source_url:
                cast_set = bucket["gsm_sources"]
                assert isinstance(cast_set, set)
                cast_set.add(source_url)
        elif row.get("level") == "gse":
            bucket["gse_files"] = int(bucket["gse_files"]) + 1
            if source_url:
                cast_set = bucket["gse_sources"]
                assert isinstance(cast_set, set)
                cast_set.add(source_url)

    summary: list[dict[str, object]] = []
    for gse_id in sorted(grouped):
        bucket = grouped[gse_id]
        gsm_files = int(bucket["gsm_files"])
        gse_files = int(bucket["gse_files"])
        summary.append(
            {
                "gse_id": gse_id,
                "route": "gsm" if gsm_files else ("gse" if gse_files else "none"),
                "gsm_files": gsm_files,
                "gse_files": gse_files,
                "gsm_sources": len(bucket["gsm_sources"]),
                "gse_sources": len(bucket["gse_sources"]),
            }
        )
    return summary


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="download.py",
        description="CellCurator: generate GEO supplementary links and directory listings.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "--project",
        "-p",
        required=True,
        metavar="DIR",
        help="Project root directory. Outputs are written under <project>/output/.",
    )
    p.add_argument(
        "--input",
        "-i",
        required=True,
        metavar="CSV",
        help="CSV with columns gse_id and gsm_id.",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Print HTTP errors during supplementary directory listing.",
    )
    p.add_argument(
        "--resum",
        "--resume",
        action="store_true",
        help="Reuse output/download_links.csv and skip already successful URLs.",
    )
    return p.parse_args()


def run(args: argparse.Namespace) -> None:
    project_dir = Path(args.project).expanduser().resolve()
    input_path = Path(args.input).expanduser().resolve()

    if not input_path.exists():
        raise SystemExit(f"Input file not found: {input_path}")

    output_dir = project_dir / "output"
    log_dir = project_dir / "logs"
    output_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    ts = time.strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / f"download_{ts}.log"
    logger = _setup_logger("download", log_path)

    t_total = time.time()
    print("=" * 60)
    print("CellCurator download pipeline starting")
    print(f"  Project   : {project_dir}")
    print(f"  Input CSV : {input_path}")
    print(f"  Output dir: {output_dir}")
    print(f"  Resume    : {'enabled' if args.resum else 'disabled'}")
    print("=" * 60)
    print(f"Logging to {log_path}")
    logger.info("=" * 60)
    logger.info("CellCurator download pipeline starting")
    logger.info(f"Project   : {project_dir}")
    logger.info(f"Input CSV : {input_path}")
    logger.info(f"Output dir: {output_dir}")
    logger.info(f"Resume    : {'enabled' if args.resum else 'disabled'}")
    logger.info(f"Log file  : {log_path}")

    resume_from = output_dir / "download_links.csv" if args.resum else None
    if resume_from is not None:
        logger.info(f"Resume manifest: {resume_from}")
    result = download_scheduler.run(
        input_path=input_path,
        output_dir=output_dir,
        debug=args.debug,
        resume_from=resume_from,
        logger=logger,
    )

    suppl_path = result["suppl_path"]
    download_path = result["download_path"]
    rows = result["suppl_rows"]
    stats = result["download_rows"]
    failed_gses = result["failed_gses"]
    input_notes = result.get("input_notes", [])

    gse_files = [r for r in stats if r["level"] == "gse"]
    gsm_files = [r for r in stats if r["level"] == "gsm"]
    gses_via_gsm = len({r["gse_id"] for r in gsm_files})
    gses_via_gse = len({r["gse_id"] for r in gse_files})
    gse_summary = _summarize_gse_links(stats)

    logger.info(f"[suppl_links] written {len(rows)} rows -> {suppl_path}")
    logger.info(f"  GSEs resolved via GSM-level : {gses_via_gsm}  ({len(gsm_files)} files)")
    logger.info(f"  GSEs resolved via GSE-level : {gses_via_gse}  ({len(gse_files)} files)")
    if input_notes:
        logger.info("Input-level notes:")
        for note in input_notes:
            logger.info(
                f"  line={note['line_no']} gse={note['gse_id'] or '-'} gsm={note['gsm_id'] or '-'} "
                f"reason={note['reason']} msg={note['message']}"
            )
    logger.info("Per-GSE link summary:")
    for item in gse_summary:
        logger.info(
            f"  {item['gse_id']}: route={item['route']}, "
            f"gsm_files={item['gsm_files']} (source_urls={item['gsm_sources']}), "
            f"gse_files={item['gse_files']} (source_urls={item['gse_sources']})"
        )
    if failed_gses:
        logger.warning(f"  GSEs failed after retries   : {len(failed_gses)}  -> {failed_gses}")
    logger.info(f"[download_links] written {len(stats)} rows -> {download_path}")

    print("\n=== Final Summary ===")
    print(f"[suppl_links] Written {len(rows)} rows → {suppl_path}")
    print(f"  GSEs resolved via GSM-level : {gses_via_gsm}  ({len(gsm_files)} files)")
    print(f"  GSEs resolved via GSE-level : {gses_via_gse}  ({len(gse_files)} files)")
    print("  Per-GSE link summary written to log")
    if failed_gses:
        print(f"  GSEs failed after retries   : {len(failed_gses)}  → {failed_gses}")
    print(f"[download_links] Written {len(stats)} rows → {download_path}")
    print("\n" + "=" * 60)
    print("Pipeline complete.")
    print(f"  Suppl links : {suppl_path}")
    print(f"  Download    : {download_path}")
    print(f"  Log         : {log_path}")
    print(f"  Elapsed     : {time.time() - t_total:.1f}s")
    print("=" * 60)

    logger.info("=== Final Summary ===")
    logger.info("Pipeline complete.")
    logger.info(f"Suppl links : {suppl_path}")
    logger.info(f"Download    : {download_path}")
    logger.info(f"Log         : {log_path}")
    logger.info(f"Elapsed     : {time.time() - t_total:.1f}s")


if __name__ == "__main__":
    run(parse_args())
