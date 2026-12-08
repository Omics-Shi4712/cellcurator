"""Download PMC OA packages and build a resumable paper attachment manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import mimetypes
import os
import tarfile
from pathlib import Path
from typing import Any

import requests

USER_AGENT = "cellcurator-paper-attachments/1.0"
TABLE_SUFFIXES = {".xlsx"}
TABLE_WORDS = ("supp", "supplement", "table", "clinical", "patient", "sample", "annotation", "characteristic", "diagnosis", "subtype", "cohort")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def is_table_candidate(path: Path) -> bool:
    name = path.name.lower()
    # Only real XLSX supplementary tables are cancer-attachment inputs.  In
    # particular, do not treat ZIP/TXT/XML/PDF files or macOS resource-fork
    # entries (``__MACOSX/._*``) as attachments.
    if path.suffix.lower() not in TABLE_SUFFIXES or name.startswith("._") or "__macosx" in {p.lower() for p in path.parts}:
        return False
    return True


def _safe_extract(tar_path: Path, destination: Path) -> None:
    destination_resolved = destination.resolve()
    with tarfile.open(tar_path, "r:*") as archive:
        members = []
        for member in archive.getmembers():
            target = (destination / member.name).resolve()
            if not str(target).startswith(str(destination_resolved) + os.sep):
                raise ValueError(f"unsafe archive member: {member.name}")
            members.append(member)
        archive.extractall(destination, members=members)


def _download(url: str, target: Path, session: requests.Session) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")
    with session.get(url, stream=True, timeout=120) as response:
        response.raise_for_status()
        with temporary.open("wb") as handle:
            for block in response.iter_content(1024 * 1024):
                if block:
                    handle.write(block)
    temporary.replace(target)


def download_packages(project_dir: Path, *, session: requests.Session | None = None, logger: logging.Logger | None = None) -> dict[str, dict[str, Any]]:
    """Download available OA packages and write ``paper_attachments.json``."""
    logger = logger or logging.getLogger(__name__)
    session = session or requests.Session()
    session.headers.setdefault("User-Agent", USER_AGENT)
    accession_path = project_dir / "cache" / "paper_accessions.json"
    manifest_path = project_dir / "cache" / "paper_attachments.json"
    accessions = json.loads(accession_path.read_text(encoding="utf-8"))
    manifests = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    papers_root = project_dir / "papers"
    for pmid, accession in sorted(accessions.items()):
        current = manifests.setdefault(pmid, {"pmid": pmid, "files": []})
        package_url = accession.get("package_url", "")
        if not package_url:
            status = accession.get("oa_status", "no_oa_package")
            current.update({
                "status": status,
                "pmcid": accession.get("pmcid", ""),
            })
            if accession.get("error"):
                current["error"] = accession["error"]
            continue
        paper_dir = papers_root / pmid
        package_path = paper_dir / "oa_package.tar.gz"
        extracted_dir = paper_dir / "package"
        try:
            if not package_path.exists():
                _download(package_url, package_path, session)
            if not extracted_dir.exists():
                extracted_dir.mkdir(parents=True, exist_ok=True)
                _safe_extract(package_path, extracted_dir)
            files = []
            for path in sorted(extracted_dir.rglob("*")):
                if path.is_file() and is_table_candidate(path):
                    files.append({
                        "name": path.name,
                        "local_path": str(path.relative_to(project_dir)),
                        "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                        "size": path.stat().st_size,
                        "sha256": sha256_file(path),
                        "download_status": "ok",
                    })
            current.update({"pmcid": accession.get("pmcid", ""), "status": "ok" if files else "no_table_candidates", "files": files})
        except (OSError, tarfile.TarError, ValueError, requests.RequestException) as exc:
            current.update({"status": "failed", "error": str(exc)})
            logger.warning("PMID %s failed: %s", pmid, exc)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifests, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifests


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = download_packages(args.project)
    print(f"Saved {len(result)} attachment records to {args.project / 'cache' / 'paper_attachments.json'}")


if __name__ == "__main__":
    main()