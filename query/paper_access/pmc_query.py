"""Discover PMC accessions and open-access packages for PubMed records."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any, Iterable
import xml.etree.ElementTree as ET

import requests

try:
    from .. import settings
except ImportError:  # pragma: no cover
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import settings


ID_CONVERTER_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
OA_FC_GI_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi"
USER_AGENT = "cellcurator-paper-attachments/1.0"


def normalize_pmids(values: Iterable[Any]) -> list[str]:
    """Return stable, numeric PMID strings without duplicates."""
    return sorted({str(value).strip() for value in values if str(value).strip().isdigit()})


def load_project_pmids(project_dir: Path) -> list[str]:
    """Collect PMID keys from the project's GSE-linked PubMed cache."""
    path = project_dir / "cache" / "pubmed_cache.json"
    with path.open(encoding="utf-8") as handle:
        cache = json.load(handle)
    return normalize_pmids(cache.keys())


def _request_params() -> dict[str, str]:
    params = {"tool": "cellcurator", "email": settings.NCBI_EMAIL}
    api_key = getattr(settings, "NCBI_API_KEY", "")
    if api_key:
        params["api_key"] = api_key
    return params


def _oa_request_params(pmcid: str) -> dict[str, str]:
    """Build parameters for PMC OA service without an API key.

    The OA service accepts tool/email identification, but an API key is not
    needed for this endpoint. Keeping it separate from ID Converter avoids
    turning a credential/configuration issue into a false no-package result.
    """
    return {"tool": "cellcurator", "email": settings.NCBI_EMAIL, "id": pmcid}


def _id_converter(session: requests.Session, pmids: list[str]) -> list[dict[str, Any]]:
    if not pmids:
        return []
    response = session.get(
        ID_CONVERTER_URL,
        params={**_request_params(), "ids": ",".join(pmids), "format": "json"},
        timeout=60,
    )
    response.raise_for_status()
    return response.json().get("records", [])


def _oa_record(session: requests.Session, pmcid: str) -> dict[str, str]:
    response = session.get(
        OA_FC_GI_URL,
        params=_oa_request_params(pmcid),
        timeout=60,
    )
    # A normal OA-service response is XML, including the XML error response
    # for an article that is not in the OA package.  An HTML 404 from a proxy,
    # gateway, or changed endpoint must not be mistaken for that condition.
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError:
        response.raise_for_status()
        raise
    record = root.find(".//record")
    if record is None:
        error = root.find(".//error")
        if error is not None:
            code = error.get("code", "no_oa_package")
            return {
                "oa_status": "no_oa_package" if code == "idIsNotOpenAccess" else code,
                "package_url": "",
                "oa_error": (error.text or "").strip(),
            }
        response.raise_for_status()
        return {"oa_status": "no_oa_record", "package_url": ""}
    return {
        "oa_status": "ok" if record.get("error") is None else record.get("error", "failed"),
        "license": record.get("license", ""),
        "citation": record.get("citation", ""),
        "package_url": record.get("href", "") or record.get("links", ""),
    }


def discover_accessions(
    project_dir: Path,
    *,
    session: requests.Session | None = None,
    batch_size: int = 200,
    logger: logging.Logger | None = None,
) -> dict[str, dict[str, Any]]:
    """Create ``cache/paper_accessions.json`` for all cached PubMed records."""
    logger = logger or logging.getLogger(__name__)
    session = session or requests.Session()
    session.headers.setdefault("User-Agent", USER_AGENT)
    pmids = load_project_pmids(project_dir)
    output: dict[str, dict[str, Any]] = {
        pmid: {
            "pmid": pmid,
            "pmcid": "",
            "doi": "",
            "id_converter_status": "not_returned",
            "oa_status": "not_checked",
            "package_url": "",
        }
        for pmid in pmids
    }
    for start in range(0, len(pmids), batch_size):
        for record in _id_converter(session, pmids[start : start + batch_size]):
            pmid = str(record.get("pmid", "")).strip()
            if not pmid:
                continue
            item: dict[str, Any] = {
                "pmid": pmid,
                "pmcid": record.get("pmcid", ""),
                "doi": record.get("doi", ""),
                "id_converter_status": "ok" if record.get("pmcid") else "no_pmc",
                "oa_status": "not_checked",
                "package_url": "",
            }
            if item["pmcid"]:
                try:
                    item.update(_oa_record(session, item["pmcid"]))
                except (requests.RequestException, ET.ParseError) as exc:
                    item.update({"oa_status": "request_failed", "error": str(exc)})
                    logger.warning("PMCID %s OA lookup failed: %s", item["pmcid"], exc)
            output[pmid] = item
    cache_path = project_dir / "cache" / "paper_accessions.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = discover_accessions(args.project)
    print(f"Saved {len(result)} accession records to {args.project / 'cache' / 'paper_accessions.json'}")


if __name__ == "__main__":
    main()