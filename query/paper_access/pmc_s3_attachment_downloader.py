"""Download PMC article media from the public PMC OA S3 bucket."""

from __future__ import annotations

import argparse
import io
import json
import logging
import mimetypes
import os
import tarfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

try:
    from .paper_attachment_downloader import is_table_candidate, sha256_file
except ImportError:  # pragma: no cover - direct script execution
    from paper_attachment_downloader import is_table_candidate, sha256_file


S3_BASE = "https://pmc-oa-opendata.s3.amazonaws.com"
USER_AGENT = "cellcurator-paper-attachments/1.0"
REQUEST_TIMEOUT = (5, 60)
ARCHIVE_SUFFIXES = {".zip", ".tar", ".gz", ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".svg"}
XML_ATTACHMENT_TAGS = {"supplementary-material", "media", "inline-supplementary-material"}
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"


def _https_url(value: str) -> str:
    if value.startswith("s3://pmc-oa-opendata/"):
        return S3_BASE + "/" + value.removeprefix("s3://pmc-oa-opendata/").split("?", 1)[0]
    return value


def _safe_extract_zip(payload: bytes, destination: Path) -> None:
    root = destination.resolve()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = []
        for member in archive.infolist():
            target = (destination / member.filename).resolve()
            if not str(target).startswith(str(root) + os.sep):
                raise ValueError(f"unsafe ZIP member: {member.filename}")
            members.append(member)
        archive.extractall(destination, members=members)


def _safe_extract_tar(path: Path, destination: Path) -> None:
    root = destination.resolve()
    with tarfile.open(path, "r:*") as archive:
        members = []
        for member in archive.getmembers():
            target = (destination / member.name).resolve()
            if not str(target).startswith(str(root) + os.sep):
                raise ValueError(f"unsafe TAR member: {member.name}")
            members.append(member)
        archive.extractall(destination, members=members)


def _get(session: requests.Session, url: str) -> requests.Response:
    response = session.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response


def _is_supplementary_candidate(name: str) -> bool:
    lowered = name.casefold()
    if Path(lowered).suffix != ".xlsx":
        return False
    return "__macosx" not in lowered and not Path(lowered).name.startswith("._")


def _xml_attachment_urls(payload: bytes, xml_url: str, include_graphics: bool = False) -> list[str]:
    root = ET.fromstring(payload)
    tags = XML_ATTACHMENT_TAGS | ({"graphic"} if include_graphics else set())
    urls = []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag not in tags:
            continue
        href = element.attrib.get(XLINK_HREF) or element.attrib.get("href")
        if href:
            urls.append(_https_url(urljoin(xml_url, href)))
    return sorted(set(urls))


def _metadata(session: requests.Session, pmcid: str, max_versions: int = 5) -> tuple[dict[str, Any], str]:
    for version in range(1, max_versions + 1):
        versioned = f"{pmcid}.{version}"
        url = f"{S3_BASE}/{versioned}/{versioned}.json"
        response = session.get(url, timeout=REQUEST_TIMEOUT)
        if response.status_code == 404:
            continue
        response.raise_for_status()
        metadata = response.json()
        return metadata, url
    raise FileNotFoundError(f"no S3 JSON metadata found for {pmcid}")


def _record(path: Path, project_dir: Path, source_url: str, pmid: str, pmcid: str) -> dict[str, Any]:
    return {
        "name": path.name,
        "local_path": str(path.relative_to(project_dir)),
        "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        "size": path.stat().st_size,
        "sha256": sha256_file(path),
        "download_status": "ok",
        "source": "pmc_oa_s3",
        "source_url": source_url,
        "pmid": pmid,
        "pmcid": pmcid,
    }


def _download_media(
    session: requests.Session,
    project_dir: Path,
    paper_dir: Path,
    media_url: str,
    pmid: str,
    pmcid: str,
    include_images: bool,
    allow_non_candidate: bool = False,
) -> list[dict[str, Any]]:
    source_url = _https_url(media_url)
    parsed = urlparse(source_url)
    name = Path(parsed.path).name
    if not name:
        return []
    if not include_images and Path(name.casefold()).suffix in IMAGE_SUFFIXES:
        return []
    if not _is_supplementary_candidate(name):
        return []
    target = paper_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(_get(session, source_url).content)

    extracted = paper_dir / f"{name}.extracted"
    try:
        if zipfile.is_zipfile(target):
            extracted.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(target.read_bytes(), extracted)
        elif tarfile.is_tarfile(target):
            extracted.mkdir(parents=True, exist_ok=True)
            _safe_extract_tar(target, extracted)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile):
        logging.getLogger(__name__).warning("Could not extract archive %s", target)

    records = [_record(target, project_dir, source_url, pmid, pmcid)]
    if extracted.exists():
        records.extend(
            _record(path, project_dir, source_url, pmid, pmcid)
            for path in sorted(extracted.rglob("*"))
            if path.is_file()
        )
    return records


def _download_xml_fallback(
    session: requests.Session,
    project_dir: Path,
    paper_dir: Path,
    xml_url: str,
    pmid: str,
    pmcid: str,
    include_graphics: bool,
) -> tuple[list[dict[str, Any]], Path, int]:
    source_url = _https_url(xml_url)
    xml_response = _get(session, source_url)
    xml_path = paper_dir / Path(urlparse(source_url).path).name
    if not xml_path.name.endswith(".xml"):
        xml_path = paper_dir / f"{pmcid}.xml"
    paper_dir.mkdir(parents=True, exist_ok=True)
    xml_path.write_bytes(xml_response.content)
    attachment_urls = _xml_attachment_urls(xml_response.content, source_url, include_graphics)
    files = []
    for attachment_url in attachment_urls:
        try:
            files.extend(
                _download_media(
                    session, project_dir, paper_dir, attachment_url, pmid, pmcid,
                    include_images=include_graphics, allow_non_candidate=True,
                )
            )
        except (OSError, requests.RequestException, ValueError) as exc:
            logging.getLogger(__name__).info("XML attachment failed %s: %s", attachment_url, exc)
    return files, xml_path, len(attachment_urls)


def download_s3_media(
    project_dir: Path,
    *,
    session: requests.Session | None = None,
    logger: logging.Logger | None = None,
    max_records: int | None = None,
    include_images: bool = False,
    include_xml_graphics: bool = False,
) -> dict[str, dict[str, Any]]:
    """Download media_urls from PMC OA S3 JSON metadata."""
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
        if not pmcid:
            continue
        if max_records is not None and processed >= max_records:
            break
        processed += 1
        current = manifests.setdefault(pmid, {"pmid": pmid, "files": []})
        paper_dir = project_dir / "papers" / pmid / "pmc_s3"
        try:
            metadata, metadata_url = _metadata(session, pmcid)
            metadata_path = paper_dir / f"{pmcid}.{metadata.get('version', 1)}.json"
            paper_dir.mkdir(parents=True, exist_ok=True)
            metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            files = []
            skipped_images = 0
            for media_url in metadata.get("media_urls", []):
                media_name = Path(urlparse(_https_url(media_url)).path).name
                if not include_images and Path(media_name.casefold()).suffix in IMAGE_SUFFIXES:
                    skipped_images += 1
                    continue
                try:
                    files.extend(_download_media(session, project_dir, paper_dir, media_url, pmid, pmcid, include_images))
                except (OSError, requests.RequestException, ValueError) as exc:
                    logger.info("PMID %s media failed: %s", pmid, exc)
            xml_path = None
            xml_attachment_count = 0
            status = "pmc_s3_ok" if files else "pmc_s3_no_media"
            if not files and metadata.get("xml_url"):
                try:
                    files, xml_path, xml_attachment_count = _download_xml_fallback(
                        session, project_dir, paper_dir, metadata["xml_url"], pmid, pmcid, include_xml_graphics
                    )
                    status = "pmc_s3_xml_ok" if files else "pmc_s3_xml_no_attachments"
                except (OSError, ET.ParseError, requests.RequestException, ValueError) as exc:
                    status = "pmc_s3_xml_failed"
                    current["xml_error"] = str(exc)
            current.update({
                "pmid": pmid,
                "pmcid": pmcid,
                "status": status,
                "metadata_path": str(metadata_path.relative_to(project_dir)),
                "metadata_url": metadata_url,
                "version": metadata.get("version"),
                "media_count": len(metadata.get("media_urls", [])),
                "skipped_image_count": skipped_images,
                "files": files,
                "source": "pmc_oa_s3",
            })
            if xml_path is not None:
                current.update({
                    "xml_path": str(xml_path.relative_to(project_dir)),
                    "xml_url": _https_url(metadata["xml_url"]),
                    "xml_attachment_count": xml_attachment_count,
                })
        except (OSError, ValueError, requests.RequestException, json.JSONDecodeError) as exc:
            current.update({"pmid": pmid, "pmcid": pmcid, "status": "pmc_s3_failed", "error": str(exc)})
            logger.warning("PMID %s PMC S3 failed: %s", pmid, exc)

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifests, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifests


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--max-records", type=int, default=None)
    parser.add_argument("--include-images", action="store_true", help="download image media as well as supplementary materials")
    parser.add_argument("--include-xml-graphics", action="store_true", help="download graphic elements discovered in XML")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = download_s3_media(
        args.project,
        max_records=args.max_records,
        include_images=args.include_images,
        include_xml_graphics=args.include_xml_graphics,
    )
    print(f"Saved {len(result)} attachment records to {args.project / 'cache' / 'paper_attachments.json'}")


if __name__ == "__main__":
    main()