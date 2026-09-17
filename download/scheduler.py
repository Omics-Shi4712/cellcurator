"""
Build GEO supplementary-file URLs for every GSE/GSM pair in a CSV.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from urllib.parse import urljoin

from downloader_core import collect_file_stats, load_cached_listing_files

BASE_URL = "https://ftp.ncbi.nlm.nih.gov/geo/"


def _geo_prefix(geo_id: str) -> str:
    """GSE213275 → GSE213nnn, GSM5695556 → GSM5695nnn"""
    prefix, digits = geo_id[:3], geo_id[3:]
    if len(digits) <= 3:
        return prefix + "n" * len(digits)
    return prefix + digits[:-3] + "nnn"


def _suppl_url(geo_id: str, base: str) -> str:
    subdir = "series" if geo_id.startswith("GSE") else "samples"
    return urljoin(base, f"{subdir}/{_geo_prefix(geo_id)}/{geo_id}/suppl/")


def url_generate(input_path: Path) -> tuple[list, list]:
    rows = []
    notes = []
    seen_gse: set[str] = set()
    with input_path.open(encoding="utf-8") as fh:
        for line_no, rec in enumerate(csv.DictReader(fh), start=2):
            gse, gsm = rec["gse_id"].strip(), rec["gsm_id"].strip()
            if not gse and not gsm:
                notes.append(
                    {
                        "line_no": line_no,
                        "gse_id": "",
                        "gsm_id": "",
                        "reason": "missing_gse_and_gsm",
                        "message": "skipped row because both gse_id and gsm_id are empty",
                    }
                )
                continue
            if not gse:
                notes.append(
                    {
                        "line_no": line_no,
                        "gse_id": "",
                        "gsm_id": gsm,
                        "reason": "missing_gse_id",
                        "message": "skipped row because gse_id is empty",
                    }
                )
                continue
            if gse not in seen_gse:
                rows.append(
                    {
                        "gse_id": gse,
                        "gsm_id": "",
                        "level": "gse",
                        "url": _suppl_url(gse, BASE_URL),
                    }
                )
                seen_gse.add(gse)
            if gsm:
                rows.append(
                    {
                        "gse_id": gse,
                        "gsm_id": gsm,
                        "level": "gsm",
                        "url": _suppl_url(gsm, BASE_URL),
                    }
                )
            else:
                notes.append(
                    {
                        "line_no": line_no,
                        "gse_id": gse,
                        "gsm_id": "",
                        "reason": "gse_only_input",
                        "message": "kept GSE-level link only because gsm_id is empty",
                    }
                )
    return rows, notes


def run(
    input_path: Path,
    output_dir: Path,
    debug: bool = False,
    resume_from: str | Path | None = None,
    logger=None,
) -> dict[str, object]:
    rows, notes = url_generate(input_path)

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / "suppl_links.csv"
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["gse_id", "gsm_id", "level", "url"])
        writer.writeheader()
        writer.writerows(rows)

    cached_url_to_files = load_cached_listing_files(resume_from)
    if logger is not None:
        logger.info(f"[collect] listing {len(rows)} supplementary URL(s)")
    stats, failed_gses = collect_file_stats(
        rows,
        debug=debug,
        cached_url_to_files=cached_url_to_files,
        logger=logger,
    )
    stats_path = out_path.with_name("download_links.csv")
    with stats_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["gse_id", "gsm_id", "level", "source_url", "file_url"])
        writer.writeheader()
        writer.writerows(stats)
    if logger is not None:
        logger.info(f"[collect] resolved {len(stats)} file row(s); {len(failed_gses)} GSE(s) fully failed")

    return {
        "suppl_path": out_path,
        "download_path": stats_path,
        "suppl_rows": rows,
        "download_rows": stats,
        "failed_gses": failed_gses,
        "input_notes": notes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", required=True, help="CSV with gse_id and gsm_id columns")
    parser.add_argument("--output", required=True, help="Output directory for suppl_links.csv and download_links.csv")
    parser.add_argument("--resum", "--resume", action="store_true", help="Reuse output/download_links.csv and skip already successful URLs")
    parser.add_argument("--debug", action="store_true", help="print HTTP errors during file listing")
    args = parser.parse_args()

    resume_from = Path(args.output) / "download_links.csv" if args.resum else None
    result = run(Path(args.input), Path(args.output), debug=args.debug, resume_from=resume_from)

    suppl_path = result["suppl_path"]
    download_path = result["download_path"]
    rows = result["suppl_rows"]
    stats = result["download_rows"]
    failed_gses = result["failed_gses"]

    print(f"[suppl_links] Written {len(rows)} rows → {suppl_path}\n")
    gse_files = [r for r in stats if r["level"] == "gse"]
    gsm_files = [r for r in stats if r["level"] == "gsm"]
    gses_via_gsm = len({r["gse_id"] for r in gsm_files})
    gses_via_gse = len({r["gse_id"] for r in gse_files})
    print(f"  GSEs resolved via GSM-level : {gses_via_gsm}  ({len(gsm_files)} files)")
    print(f"  GSEs resolved via GSE-level : {gses_via_gse}  ({len(gse_files)} files)")
    if failed_gses:
        print(f"  GSEs failed after retries   : {len(failed_gses)}  → {failed_gses}")
    print(f"\n[download_links] Written {len(stats)} rows → {download_path}")


if __name__ == "__main__":
    main()
