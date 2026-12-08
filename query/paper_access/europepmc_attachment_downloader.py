"""Fetch PMC supplementary files through Europe PMC as a fallback."""

from __future__ import annotations

import argparse
import html
import io
import json
import logging
import mimetypes
import os
import re
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests

try:
    from .paper_attachment_downloader import is_table_candidate, sha256_file
except ImportError:  # pragma: no cover - direct script execution
    from paper_attachment_downloader import is_table_candidate, sha256_file


EUROPEPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
BIOC_URL = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode"
PMC_ARTICLE_URL = "https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
USER_AGENT = "cellcurator-paper-attachments/1.0"
REQUEST_TIMEOUT = (5, 20)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _safe_extract_zip(payload: bytes, destination: Path) -> None:
    destination_resolved = destination.resolve()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = []
        for member in archive.infolist():
            target = (destination / member.filename).resolve()
            if not str(target).startswith(str(destination_resolved) + os.sep):
                raise ValueError(f"unsafe archive member: {member.filename}")
            members.append(member)
        archive.extractall(destination, members=members)


def _get(session: requests.Session, url: str) -> requests.Response:
    last_response = None
    last_error = None
    for attempt in range(2):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT)
            last_response = response
            if response.status_code in RETRYABLE_STATUS and attempt == 0:
                continue
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            if attempt == 1:
                raise
    if last_response is not None:
        last_response.raise_for_status()
    raise last_error or requests.RequestException(f"request failed: {url}")


def _html_attachment_links(page: str, page_url: str) -> list[str]:
    links = []
    for href in re.findall(r"(?:href|data-href)=[\"']([^\"']+)[\"']", page, flags=re.I):
        href = html.unescape(href)
        lowered = href.casefold()
        if any(token in lowered for token in ("supp", "additional", "mmc", "download")):
            links.append(urljoin(page_url, href))
    return sorted(set(links))


def _download_html_attachments(
    session: requests.Session,
    page: str,
    page_url: str,
    destination: Path,
) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for index, url in enumerate(_html_attachment_links(page, page_url), 1):
        try:
            response = _get(session, url)
            name = Path(url.split("?", 1)[0]).name or f"attachment_{index}"
            target = destination / name
            target.write_bytes(response.content)
        except (OSError, requests.RequestException) as exc:
            logging.getLogger(__name__).info("attachment link failed %s: %s", url, exc)


def _candidate_records(project_dir: Path, pmid: str, pmcid: str, root: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not is_table_candidate(path):
            continue
        records.append({
            "name": path.name,
            "local_path": str(path.relative_to(project_dir)),
            "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
            "download_status": "ok",
            "source": "europepmc_supplementaryFiles",
            "pmid": pmid,
            "pmcid": pmcid,
        })
    return records


def download_fallbacks(
    project_dir: Path,
    *,
    session: requests.Session | None = None,
    logger: logging.Logger | None = None,
    max_records: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Try Europe PMC, NCBI BioC, and PMC HTML for PMC records."""
    session = session or requests.Session()
    logger = logger or logging.getLogger(__name__)
    session.headers.setdefault("User-Agent", USER_AGENT)
    cache = project_dir / "cache"
    accessions = json.loads((cache / "paper_accessions.json").read_text(encoding="utf-8"))
    manifest_path = cache / "paper_attachments.json"
    manifests = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    processed = 0
    for pmid, accession in sorted(accessions.items()):
        pmcid = accession.get("pmcid", "")
        if not pmcid or accession.get("package_url"):
            continue
        if max_records is not None and processed >= max_records:
            break
        processed += 1
        current = manifests.setdefault(pmid, {"pmid": pmid, "files": []})
        paper_dir = project_dir / "papers" / pmid / "europepmc"
        extracted_dir = paper_dir / "supplementary"
        supplementary_url = f"{EUROPEPMC_BASE}/{pmcid}/supplementaryFiles"
        try:
            archive_response = _get(session, supplementary_url)
            payload = archive_response.content
            if not zipfile.is_zipfile(io.BytesIO(payload)):
                raise ValueError("Europe PMC supplementaryFiles response is not a ZIP archive")
            archive_path = paper_dir / "supplementaryFiles.zip"
            paper_dir.mkdir(parents=True, exist_ok=True)
            archive_path.write_bytes(payload)
            extracted_dir.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(payload, extracted_dir)
            files = _candidate_records(project_dir, pmid, pmcid, extracted_dir)
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": "europepmc_ok" if files else "europepmc_no_table_candidates",
                "files": files,
                "source": "europepmc_supplementaryFiles",
            })
            continue
        except (OSError, ValueError, zipfile.BadZipFile, requests.RequestException) as exc:
            logger.info("PMID %s supplementary files unavailable: %s", pmid, exc)
            current["europepmc_supplementary_error"] = str(exc)

        xml_path = paper_dir / "fullTextXML.xml"
        xml_url = f"{EUROPEPMC_BASE}/{pmcid}/fullTextXML"
        try:
            xml_response = _get(session, xml_url)
            paper_dir.mkdir(parents=True, exist_ok=True)
            xml_path.write_bytes(xml_response.content)
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": "europepmc_xml_ok",
                "full_text_xml": str(xml_path.relative_to(project_dir)),
                "source": "europepmc_fullTextXML",
            })
        except (OSError, requests.RequestException) as exc:
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": "europepmc_request_failed",
                "error": str(exc),
            })
            logger.info("PMID %s Europe PMC fallback failed: %s", pmid, exc)

        # NCBI BioC is a separate public endpoint and may work when the PMC
        # OA utility or Europe PMC service is unavailable.
        bioc_url = BIOC_URL.format(pmcid=pmcid)
        try:
            bioc_response = _get(session, bioc_url)
            paper_dir.mkdir(parents=True, exist_ok=True)
            bioc_path = paper_dir / "bioc.json"
            bioc_path.write_bytes(bioc_response.content)
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": "ncbi_bioc_ok",
                "bioc": str(bioc_path.relative_to(project_dir)),
                "source": "ncbi_bioc",
            })
            continue
        except (OSError, requests.RequestException) as exc:
            current["ncbi_bioc_error"] = str(exc)

        # Last public fallback: fetch the PMC article HTML and follow links
        # whose names indicate supplementary/additional material.
        article_url = PMC_ARTICLE_URL.format(pmcid=pmcid)
        try:
            article_response = _get(session, article_url)
            html_dir = paper_dir / "html_attachments"
            _download_html_attachments(session, article_response.text, article_url, html_dir)
            files = _candidate_records(project_dir, pmid, pmcid, html_dir)
            html_path = paper_dir / "article.html"
            paper_dir.mkdir(parents=True, exist_ok=True)
            html_path.write_text(article_response.text, encoding="utf-8")
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": "pmc_html_ok" if files else "pmc_html_no_table_candidates",
                "files": files,
                "article_html": str(html_path.relative_to(project_dir)),
                "source": "pmc_article_html",
            })
            continue
        except (OSError, requests.RequestException) as exc:
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": "all_fallbacks_failed",
                "error": str(exc),
            })
            logger.warning("PMID %s all fallback sources failed: %s", pmid, exc)

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifests, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifests


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--max-records", type=int, default=None, help="process at most this many PMCID records")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = download_fallbacks(args.project, max_records=args.max_records)
    print(f"Saved {len(result)} attachment records to {args.project / 'cache' / 'paper_attachments.json'}")


if __name__ == "__main__":
    main()