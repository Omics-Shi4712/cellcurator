"""Recover PMC supplementary attachments through a browser as a last fallback.

This adapter keeps CellCurator's ``paper_attachments.json`` contract while
delegating article discovery, browser-session handling, range downloads, and
file verification to the vendored ``query.pmc_downloader`` package.
It only processes records with a PMCID and no successful attachment records.
"""

from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
import sys
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    from query.pmc_downloader import download
except ModuleNotFoundError:  # direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from query.pmc_downloader import download


LOGGER = logging.getLogger(__name__)


def _article_url(pmcid: str) -> str:
    return f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"


def _bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


def needs_browser_fallback(record: dict[str, Any]) -> bool:
    """Return whether the record has a PMCID but no successfully saved files."""
    return bool(record.get("pmcid") and not (record.get("files") or []))


def _valid_source_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return value


def _safe_extract_zip(zip_path: Path, destination: Path) -> None:
    """Extract a browser-downloaded ZIP without allowing path traversal."""
    destination_resolved = destination.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        members = []
        for member in archive.infolist():
            target = (destination / member.filename).resolve()
            if not str(target).startswith(str(destination_resolved) + os.sep):
                raise ValueError(f"unsafe archive member: {member.filename}")
            members.append(member)
        destination.mkdir(parents=True, exist_ok=True)
        archive.extractall(destination, members=members)


def _file_record(
    project_dir: Path,
    path: Path,
    *,
    pmid: str,
    pmcid: str,
    source_url: str,
    sha256: str | None = None,
) -> dict[str, Any]:
    from query.paper_access.paper_attachment_downloader import sha256_file

    return {
        "name": path.name,
        "local_path": str(path.relative_to(project_dir)),
        "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        "size": path.stat().st_size,
        "sha256": sha256 or sha256_file(path),
        "download_status": "ok",
        "source": "pmc_browser",
        "source_url": source_url,
        "pmid": pmid,
        "pmcid": pmcid,
    }


def _extract_zip_records(
    project_dir: Path,
    zip_path: Path,
    *,
    pmid: str,
    pmcid: str,
    source_url: str = "",
) -> list[dict[str, Any]]:
    """Extract one browser ZIP and return table records found inside it."""
    from query.paper_access.paper_attachment_downloader import is_table_candidate

    extracted_dir = zip_path.with_suffix("")
    if not extracted_dir.exists():
        _safe_extract_zip(zip_path, extracted_dir)
    records = []
    for extracted in sorted(extracted_dir.rglob("*")):
        if extracted.is_file() and is_table_candidate(extracted):
            records.append(_file_record(
                project_dir,
                extracted,
                pmid=pmid,
                pmcid=pmcid,
                source_url=source_url,
            ))
    return records


def _expand_existing_browser_zips(
    project_dir: Path,
    pmid: str,
    pmcid: str,
    files: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Backfill extraction for ZIPs downloaded by older adapter versions."""
    browser_dir = project_dir / "papers" / pmid / "pmc_browser"
    if not browser_dir.is_dir():
        return files
    expanded = list(files)
    known_paths = {item.get("local_path") for item in expanded}
    for zip_path in sorted(browser_dir.glob("*.zip")):
        try:
            source_url = next(
                (item.get("source_url", "") for item in expanded
                 if item.get("local_path") == str(zip_path.relative_to(project_dir))),
                "",
            )
            for record in _extract_zip_records(
                project_dir,
                zip_path,
                pmid=pmid,
                pmcid=pmcid,
                source_url=source_url,
            ):
                if record["local_path"] not in known_paths:
                    expanded.append(record)
                    known_paths.add(record["local_path"])
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            LOGGER.warning("Unable to extract existing browser ZIP for %s: %s", pmid, exc)
    return expanded


def _manifest_files(
    project_dir: Path,
    raw_dir: Path,
    pmid: str,
    pmcid: str,
    manifest: Path,
) -> list[dict[str, Any]]:
    import csv

    records: list[dict[str, Any]] = []
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("pmcid") != pmcid or row.get("status") not in {"downloaded", "skipped_existing"}:
                continue
            raw_path = Path(row.get("relative_path") or row.get("saved_path") or "")
            if not raw_path.is_absolute():
                raw_path = raw_dir / raw_path
            raw_path = raw_path.resolve()
            if not raw_path.is_file() or raw_path.parent != (raw_dir / pmcid).resolve():
                LOGGER.warning("Ignoring unsafe PMC browser path for %s: %s", pmid, raw_path)
                continue
            relative = Path("papers") / pmid / "pmc_browser" / raw_path.name
            target = project_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                # A second source must never overwrite an existing file.
                from query.paper_access.paper_attachment_downloader import sha256_file

                if sha256_file(target) != row.get("sha256"):
                    target = target.with_name(f"{target.stem}_pmc_browser{target.suffix}")
            if not target.exists():
                target.write_bytes(raw_path.read_bytes())
            source_url = _valid_source_url(row.get("attachment_url", ""))
            records.append(_file_record(
                project_dir,
                target,
                pmid=pmid,
                pmcid=pmcid,
                source_url=source_url,
                sha256=row.get("sha256", ""),
            ))
            if target.suffix.casefold() == ".zip":
                try:
                    records.extend(_extract_zip_records(
                        project_dir,
                        target,
                        pmid=pmid,
                        pmcid=pmcid,
                        source_url=source_url,
                    ))
                except (OSError, ValueError, zipfile.BadZipFile) as exc:
                    LOGGER.warning("Unable to extract browser ZIP for %s: %s", pmid, exc)
    return records


def _browser_options() -> dict[str, Any]:
    options: dict[str, Any] = {
        "headless": _bool_env("PMC_BROWSER_HEADLESS", True),
        "download_mode": os.environ.get("PMC_BROWSER_DOWNLOAD_MODE", "range"),
        "retries": int(os.environ.get("PMC_BROWSER_RETRIES", "3")),
        "verification_timeout": int(os.environ.get("PMC_BROWSER_VERIFICATION_TIMEOUT", "300")),
        "download_timeout": int(os.environ.get("PMC_BROWSER_DOWNLOAD_TIMEOUT", "21600")),
    }
    browser_path = os.environ.get("PMC_BROWSER_PATH", "").strip()
    if browser_path:
        options["browser_path"] = Path(browser_path)
    proxy = os.environ.get("PMC_BROWSER_PROXY", "").strip()
    if proxy:
        options["proxy"] = proxy
    return options


def download_browser_fallbacks(
    project_dir: Path,
    *,
    max_records: int | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, dict[str, Any]]:
    """Download missing supplementary attachments and update the shared manifest."""
    logger = logger or LOGGER
    project_dir = Path(project_dir).resolve()
    cache = project_dir / "cache"
    accession_path = cache / "paper_accessions.json"
    manifest_path = cache / "paper_attachments.json"
    accessions = json.loads(accession_path.read_text(encoding="utf-8"))
    manifests = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    options = _browser_options()
    processed = 0

    for pmid, accession in sorted(accessions.items()):
        current = manifests.setdefault(pmid, {"pmid": pmid, "files": []})
        pmcid = str(accession.get("pmcid") or current.get("pmcid") or "").upper()
        if pmcid:
            expanded_files = _expand_existing_browser_zips(
                project_dir,
                pmid,
                pmcid,
                current.get("files") or [],
            )
            if len(expanded_files) != len(current.get("files") or []):
                current.update({"pmcid": pmcid, "files": expanded_files})
        if not needs_browser_fallback({**current, "pmcid": accession.get("pmcid", "")}):
            continue
        if max_records is not None and processed >= max_records:
            break
        processed += 1
        pmcid = str(accession["pmcid"]).upper()
        raw_dir = project_dir / "papers" / pmid / "pmc_browser_raw"
        try:
            result = download([_article_url(pmcid)], output_dir=raw_dir, **options)
            raw_manifest = raw_dir / "download_manifest.csv"
            files = _manifest_files(project_dir, raw_dir, pmid, pmcid, raw_manifest) if raw_manifest.exists() else []
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "source": "pmc_browser",
                "browser_output": str(raw_dir.relative_to(project_dir)),
                "browser_result": result,
                "files": files,
                "status": "pmc_browser_ok" if files else "pmc_browser_no_attachments",
            })
            logger.info("PMID %s: PMC browser recovered %d attachment(s)", pmid, len(files))
        except Exception as exc:  # isolate one paper from a batch
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "source": "pmc_browser",
                "status": "pmc_browser_failed",
                "error": f"{type(exc).__name__}: {exc}",
            })
            logger.warning("PMID %s PMC browser fallback failed: %s", pmid, exc)

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifests, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifests


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--max-records", type=int, default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = download_browser_fallbacks(args.project, max_records=args.max_records)
    print(f"Saved {len(result)} attachment records to {args.project / 'cache' / 'paper_attachments.json'}")


if __name__ == "__main__":
    main()