"""
Fetch and classify GEO supplementary directory listings.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import csv

import requests
from tqdm import tqdm

_RETRY_STATUS = {429, 500, 502, 503, 504}


def _listing_url_from_file_url(file_url: str) -> str:
    """Derive the supplementary listing URL from a downloaded file URL."""
    if "/" not in file_url:
        return file_url
    return file_url.rsplit("/", 1)[0] + "/"


def load_cached_listing_files(path: str | Path | None) -> dict[str, list[str]]:
    """Load source listing URL -> file URLs from a previous download_links.csv."""
    cached: dict[str, list[str]] = {}
    if path is None:
        return cached
    csv_path = Path(path)
    if not csv_path.exists():
        return cached
    with csv_path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            file_url = row.get("file_url", "").strip()
            if not file_url:
                continue
            source_url = row.get("source_url", "").strip() or _listing_url_from_file_url(file_url)
            cached.setdefault(source_url, []).append(file_url)
    return cached


def list_suppl_files(
    url: str,
    session: requests.Session,
    debug: bool = False,
    retries: int = 4,
    backoff: float = 1.0,
) -> list[str]:
    """List supplementary file URLs at `url`."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, timeout=30)
            if resp.status_code == 404:
                return []
            if resp.status_code in _RETRY_STATUS:
                resp.raise_for_status()
            resp.raise_for_status()
            hrefs = re.findall(r'href="([^"?#/][^"]*)"', resp.text)
            return [
                requests.compat.urljoin(url, h)
                for h in hrefs
                if not h.startswith("..") and not h.lower().endswith(".html")
            ]
        except requests.RequestException as e:
            last_exc = e
            status = getattr(e.response, "status_code", None)
            if status is not None and 400 <= status < 500 and status != 429:
                if debug:
                    print(f"  [WARN] {url}  →  {e} (non-retryable)")
                raise
            if attempt < retries:
                delay = backoff * (2 ** attempt)
                if debug:
                    print(
                        f"  [RETRY {attempt + 1}/{retries}] {url}  →  {e}  "
                        f"(sleep {delay:.1f}s)"
                    )
                time.sleep(delay)
            else:
                if debug:
                    print(f"  [FAIL] {url}  →  {e}  (exhausted {retries} retries)")
    raise last_exc  # type: ignore[misc]


def collect_file_stats(
    rows: list,
    workers: int = 8,
    debug: bool = False,
    cached_url_to_files: dict[str, list[str]] | None = None,
    logger: logging.Logger | None = None,
) -> tuple[list, list]:
    """
    For each GSE: if any GSM has suppl files -> return GSM-level file URLs.
    Otherwise fall back to GSE-level suppl files.
    """
    from collections import defaultdict

    cached_url_to_files = cached_url_to_files or {}

    def fetch(row):
        session = requests.Session()
        session.headers["User-Agent"] = "Mozilla/5.0 (compatible; geo-downloader/1.0)"
        try:
            if row["url"] in cached_url_to_files:
                return row["url"], cached_url_to_files[row["url"]], None
            return row["url"], list_suppl_files(row["url"], session, debug), None
        except requests.RequestException as e:
            return row["url"], None, e

    url_to_files: dict[str, list[str]] = dict(cached_url_to_files)
    failed_urls: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch, row): row for row in rows}
        completed = 0
        resolved = len(url_to_files)
        with tqdm(total=len(futures), desc="Listing URLs", unit="url") as pbar:
            for f in as_completed(futures):
                url, files, err = f.result()
                completed += 1
                if err is not None:
                    failed_urls[url] = str(err)
                else:
                    url_to_files[url] = files
                    resolved += 1
                pbar.update(1)
                pbar.set_postfix(done=completed, ok=resolved, fail=len(failed_urls))

    by_gse = defaultdict(lambda: {"gse_row": None, "gsm_rows": []})
    for row in rows:
        if row["level"] == "gse":
            by_gse[row["gse_id"]]["gse_row"] = row
        else:
            by_gse[row["gse_id"]]["gsm_rows"].append(row)

    output = []
    failed_gses: list[str] = []
    for gse_id, group in by_gse.items():
        urls = [r["url"] for r in group["gsm_rows"]]
        if group["gse_row"]:
            urls.append(group["gse_row"]["url"])
        if urls and all(u in failed_urls for u in urls):
            failed_gses.append(gse_id)
            continue

        gsm_files = [(r, url_to_files.get(r["url"], [])) for r in group["gsm_rows"]]
        if any(files for _, files in gsm_files):
            for row, files in gsm_files:
                for f in files:
                    output.append(
                        {
                            "gse_id": gse_id,
                            "gsm_id": row["gsm_id"],
                            "level": "gsm",
                            "source_url": row["url"],
                            "file_url": f,
                        }
                    )
        elif group["gse_row"]:
            for f in url_to_files.get(group["gse_row"]["url"], []):
                output.append(
                    {
                        "gse_id": gse_id,
                        "gsm_id": "",
                        "level": "gse",
                        "source_url": group["gse_row"]["url"],
                        "file_url": f,
                    }
                )

    if failed_urls:
        message = (
            f"  [WARN] {len(failed_urls)} URL listing(s) failed after retries "
            f"across {len(failed_gses)} fully-failed GSE(s)."
        )
        print(message)
        if logger is not None:
            logger.warning(message.strip())
        if failed_gses:
            detail = f"         failed GSEs: {sorted(failed_gses)}"
            print(detail)
            if logger is not None:
                logger.warning(detail.strip())

    return sorted(output, key=lambda r: (r["gse_id"], r["level"], r["gsm_id"])), sorted(failed_gses)
