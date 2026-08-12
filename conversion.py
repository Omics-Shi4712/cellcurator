"""
conversion.py — CellCurator conversion pipeline entry point

Convert downloaded GEO supplementary files into one standardized ``.h5ad`` per
GSM sample. Scans a directory of GSE subdirectories, groups files by sample,
picks a Loader by file format, then loads + preprocesses + writes each sample.

Usage
-----
  conda run -n cellcurator python conversion.py --input /path/to/downloads --output /path/to/h5ad

The input directory holds one subdirectory per GSE (each with a
``DOWNLOAD_COMPLETE`` marker and GSM-prefixed supplementary files). Output is
written as ``<output>/<GSE>/<GSM>.h5ad``.

Examples
--------
  # Convert everything under a download root:
  python conversion.py --input /data/downloads --output /data/h5ad

  # Restrict to GSEs/GSMs listed in a download manifest:
  python conversion.py --input /data/downloads --output /data/h5ad \\
      --suppl-links /data/downloads/suppl_links.csv

  # Override worker count and re-convert existing files:
  python conversion.py --input /data/downloads --output /data/h5ad \\
      --workers 20 --overwrite

  # Also convert GSE-level (series-wide) file groups:
  python conversion.py --input /data/downloads --output /data/h5ad --keep-gse-level
  python conversion.py --input /data/downloads --output /data/h5ad --skip-gse-tar
"""

import argparse
import multiprocessing as mp
import logging
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from tqdm import tqdm

# Quiet scanpy/anndata chatter in the parent process; workers do the same on
# their own (see conversion.scheduler.convert_one).
warnings.filterwarnings("ignore")
try:
    import scanpy as _sc
    _sc.settings.verbosity = 0
except Exception:  # noqa: BLE001 - scanpy may be absent when only parsing args
    pass

# Allow running from repo root without installing the package. The conversion
# package uses flat imports (``from loader import ...``), so its own directory
# must be importable too.
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / "conversion"))

from conversion.scheduler import build_jobs, convert_one
import settings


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


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="conversion.py",
        description=(
            "CellCurator: convert downloaded GEO supplementary files into one "
            "standardized .h5ad per GSM sample.\n"
            "Writes <output>/<GSE>/<GSM>.h5ad."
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
            "Project root directory. The conversion log is written under "
            "<project>/logs/conversion_<timestamp>.log."
        ),
    )
    p.add_argument(
        "--input", "-i",
        required=True,
        metavar="DIR",
        help=(
            "Download root: one subdirectory per GSE, each with GSM-prefixed "
            "supplementary files and a DOWNLOAD_COMPLETE marker."
        ),
    )
    p.add_argument(
        "--output", "-o",
        required=True,
        metavar="DIR",
        help="Output root. Files are written as <output>/<GSE>/<GSM>.h5ad.",
    )

    # ── Sample selection ──────────────────────────────────────────────────────
    p.add_argument(
        "--suppl-links",
        default=None,
        metavar="CSV",
        help=(
            "Optional download_links.csv (columns gse_id, gsm_id, ...). When "
            "given, only GSEs listed in the manifest are converted."
        ),
    )
    p.add_argument(
        "--keep-gse-level",
        action="store_true",
        default=False,
        help=(
            "Also build jobs for GSE-level file groups (series-wide "
            "supplementary files). Off by default — only per-GSM data is kept."
        ),
    )
    p.add_argument(
        "--skip-gse-tar",
        action="store_true",
        default=False,
        help="Skip extracting GSE*_RAW.tar bundles. Off by default — extract them."
    )

    # ── Output control ────────────────────────────────────────────────────────
    p.add_argument(
        "--overwrite",
        action="store_true",
        default=False,
        help="Re-convert and overwrite samples whose .h5ad already exists.",
    )

    # ── Concurrency ───────────────────────────────────────────────────────────
    p.add_argument(
        "--workers",
        type=int,
        default=settings.CPU_MAX_WORKERS,
        metavar="N",
        help=f"Process-pool size for parallel conversion (default: {settings.CPU_MAX_WORKERS}).",
    )

    return p.parse_args()


def _log_result(logger: logging.Logger, r: dict) -> None:
    name, gse, gsm = r["name"], r["gse_id"], r["gsm_id"]
    if r["status"] == "ok":
        logger.info(
            f"[ok]   {name:11} {gse}/{gsm}  shape={r['shape']}  "
            f"symbol_ratio={r['symbol_ratio']:.3f}  time={r['elapsed']:.2f}s"
        )
        logger.info(f"       obs[:5] = {r.get('obs_names', [])}")
        logger.info(f"       var[:5] = {r.get('var_names', [])}")
    elif r["status"] == "skip":
        logger.info(f"[skip] {name:11} {gse}/{gsm}  exists (use --overwrite)")
    elif r["status"] == "todo":
        logger.warning(f"[todo] {name:11} {gse}/{gsm}  load() not implemented")
    else:
        logger.error(f"[err]  {name:11} {gse}/{gsm}  {r['error']} ({r['elapsed']:.2f}s)")


def run(args: argparse.Namespace) -> None:
    project_dir = Path(args.project).expanduser().resolve()
    input_dir   = Path(args.input).expanduser().resolve()
    output_dir  = Path(args.output).expanduser().resolve()
    suppl_links = Path(args.suppl_links).expanduser().resolve() if args.suppl_links else None

    if not input_dir.is_dir():
        raise SystemExit(f"Input directory not found: {input_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)

    ts = time.strftime("%Y%m%d_%H%M%S")
    log_path = project_dir / "logs" / f"conversion_{ts}.log"
    logger = _setup_logger("conversion", log_path)

    print("=" * 60)
    print("CellCurator conversion pipeline")
    print(f"  Project   : {project_dir}")
    print(f"  Input dir : {input_dir}")
    print(f"  Output dir: {output_dir}")
    print(f"  Manifest  : {suppl_links or '(none — scan all GSEs)'}")
    print(f"  GSE-level : {'kept' if args.keep_gse_level else 'skipped'}")
    print(f"  Overwrite : {args.overwrite}")
    print(f"  Workers   : {args.workers}")
    print("=" * 60)

    # Only the log-file location is echoed to the terminal; all per-sample
    # progress and the final summary go to the log file.
    print(f"Logging to {log_path}")

    jobs = build_jobs(
        input_dir,
        suppl_links=suppl_links,
        skip_gse_level=not args.keep_gse_level,
        skip_gse_tar=args.skip_gse_tar,
    )
    # # Curated (gse_id, gsm_id) samples to always include, regardless of the
    # # random draw below.
    # PINNED = {
    #     ("GSE236351", "GSM7528325"),
    # }
    # # Randomly sample jobs (reproducible via fixed seed) for a quick run, then
    # # union with the pinned samples so they are guaranteed to run.
    # import random
    # pinned_jobs = [j for j in jobs if (j.gse_id, j.gsm_id) in PINNED]
    # found = {(j.gse_id, j.gsm_id) for j in pinned_jobs}
    # missing = PINNED - found
    # if missing:
    #     print(f"[jobs] warning: pinned samples not found: {sorted(missing)}")
    # if len(jobs) > 100:
    #     rest = [j for j in jobs if (j.gse_id, j.gsm_id) not in PINNED]
    #     sampled = random.Random().sample(rest, max(0, 100 - len(pinned_jobs)))
    #     jobs = pinned_jobs + sampled


    print(f"[jobs] {len(jobs)} sample(s) to convert")
    if not jobs:
        print("Nothing to do.")
        return

    t_total = time.time()
    counts = {"ok": 0, "skip": 0, "todo": 0, "err": 0}
    ratios: list[float] = []

    ctx = mp.get_context("spawn")
    try:
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=ctx) as pool:
            futures = {
                pool.submit(convert_one, job, output_dir, args.overwrite): job
                for job in jobs
            }
            with tqdm(total=len(futures), desc="Converting", unit="sample") as bar:
                for fut in as_completed(futures):
                    r = fut.result()
                    _log_result(logger, r)
                    counts[r["status"]] = counts.get(r["status"], 0) + 1
                    if r["status"] == "ok":
                        ratios.append(r["symbol_ratio"])
                    bar.update(1)
                    bar.set_postfix(
                        ok=counts["ok"], skip=counts["skip"],
                        todo=counts["todo"], err=counts["err"],
                    )
    except BrokenProcessPool as e:
        raise SystemExit(
            "Process pool died abruptly. Re-run with --workers 1 to expose the "
            f"underlying sample-level error. Details: {e}"
        ) from e

    print("=" * 60)
    print(f"Conversion complete in {time.time() - t_total:.1f}s")
    print(
        f"  ok={counts['ok']}  skip={counts['skip']}  "
        f"todo={counts['todo']}  err={counts['err']}"
    )
    if ratios:
        mean_r = sum(ratios) / len(ratios)
        print(
            f"  symbol_ratio: mean={mean_r:.3f}  "
            f"min={min(ratios):.3f}  max={max(ratios):.3f}"
        )
    print(f"  Output: {output_dir}")
    print("=" * 60)


if __name__ == "__main__":
    run(parse_args())
