"""Verify results against the saved section inventory, without network requests."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path

from .core import validate_download
from .ranges import validate_pdf


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, payload):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def verify(root, pmcids=None):
    root = Path(root).resolve()
    manifest = root / "download_manifest.csv"
    if not manifest.is_file():
        raise ValueError(f"找不到下载清单：{manifest}")
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    wanted = set(pmcids or [row["pmcid"] for row in rows])
    if not wanted:
        raise ValueError("下载清单没有文章记录，无法核验")
    by_key = {}
    errors = []
    for row in rows:
        if row["pmcid"] not in wanted:
            continue
        key = (row["pmcid"], row["attachment_url"])
        if key in by_key:
            errors.append(f"duplicate_manifest_record: {key}")
        by_key[key] = row
    results, articles = [], []
    for pmcid in sorted(wanted):
        inventory = root / pmcid / "attachment_inventory.json"
        article_errors = []
        expected = []
        if not inventory.is_file():
            article_errors.append("article_inventory_missing")
        else:
            try:
                item = json.loads(inventory.read_text(encoding="utf-8"))
                if item["pmcid"] != pmcid:
                    raise ValueError("inventory_pmcid_mismatch")
                expected = item["attachments"]
            except (ValueError, KeyError, TypeError) as exc:
                article_errors.append(f"invalid_inventory: {exc}")
        failure = by_key.get((pmcid, ""))
        if failure and failure["status"] == "failed":
            article_errors.append(failure.get("error") or "article_access_failed")
        expected_urls = {link["url"] for link in expected}
        for key in by_key:
            if key[0] == pmcid and key[1] and key[1] not in expected_urls:
                article_errors.append(f"unexpected_manifest_url: {key[1]}")
        article_files = []
        for link in expected:
            result = {"pmcid": pmcid, "attachment_url": link["url"], "attachment_name": link["filename"], "status": "failed"}
            row = by_key.get((pmcid, link["url"]))
            try:
                if row is None or row["status"] not in {"downloaded", "skipped_existing"}:
                    raise ValueError(row.get("error") or row["status"] if row else "manifest_record_missing")
                path = Path(row.get("relative_path") or row["saved_path"])
                if not path.is_absolute():
                    path = root / path
                path = path.resolve()
                if path.parent != root / pmcid:
                    raise ValueError("saved_path_outside_article_directory")
                valid, reason = validate_download(path)
                if not valid:
                    raise ValueError(reason)
                size = path.stat().st_size
                if size != int(row["bytes"]):
                    raise ValueError("manifest_size_mismatch")
                digest = sha256_file(path)
                if row.get("sha256") and row["sha256"] != digest:
                    raise ValueError("manifest_hash_mismatch")
                state_path = path.with_name(path.name + ".range.json")
                if state_path.exists():
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                    if state["url"] != link["url"] or state["total"] != size or state["sha256"] != digest:
                        raise ValueError("range_evidence_mismatch")
                    offset = 0
                    with path.open("rb") as stream:
                        for chunk in state["chunks"]:
                            length = chunk["size"]
                            if length <= 0 or length > 8 * 1024 * 1024:
                                raise ValueError("invalid_range_chunk_size")
                            data = stream.read(length)
                            if len(data) != length or hashlib.sha256(data).hexdigest() != chunk["sha256"]:
                                raise ValueError("range_chunk_hash_mismatch")
                            offset += length
                    if offset != size:
                        raise ValueError("range_chunk_coverage_mismatch")
                if path.suffix.lower() == ".pdf":
                    result["pages"] = validate_pdf(path)
                result.update(status="verified", saved_path=str(path), relative_path=path.relative_to(root).as_posix(), bytes=size, sha256=digest)
            except Exception as exc:
                result["error"] = str(exc)
            results.append(result)
            article_files.append(result)
        articles.append({"pmcid": pmcid, "expected": len(expected),
                         "verified": sum(f["status"] == "verified" for f in article_files),
                         "errors": article_errors})
        errors.extend(f"{pmcid}: {error}" for error in article_errors)
    report = {"checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
              "articles": articles, "expected": len(results),
              "verified": sum(r["status"] == "verified" for r in results),
              "failed": sum(r["status"] != "verified" for r in results),
              "errors": errors, "files": results}
    report["ok"] = not report["failed"] and not errors
    write_json(root / "verification.json", report)
    return report
