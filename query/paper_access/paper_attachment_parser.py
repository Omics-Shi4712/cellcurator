"""Extract cancer-related rows from downloaded paper table candidates."""

from __future__ import annotations

import argparse
import csv
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterable

try:
    import pandas as pd
except ImportError:  # pragma: no cover
    pd = None


EVIDENCE_TERMS = ("cancer", "carcinoma", "tumor", "tumour", "malignan", "subtype", "histolog", "diagnos", "patholog", "metastatic", "triple-negative", "er+", "er-", "her2", "egfr", "kras", "idh", "adenocarcinoma", "squamous", "癌", "肿瘤", "亚型", "病理", "分型")
GSM_RE = re.compile(r"\bGSM\d+\b", re.I)
PATIENT_RE = re.compile(r"\b(?:patient|case|subject|donor)[ _-]?[A-Za-z0-9-]+\b", re.I)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _is_relevant(text: str) -> bool:
    lowered = text.casefold()
    return any(term.casefold() in lowered for term in EVIDENCE_TERMS)


def _read_delimited(path: Path) -> Iterable[tuple[str, str]]:
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        sample = handle.read(4096)
        handle.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
        except csv.Error:
            dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
        for number, row in enumerate(csv.reader(handle, dialect), 1):
            if number == 1 and path.suffix.lower() in {".csv", ".tsv"}:
                continue
            yield str(number), " | ".join(_text(value) for value in row)


def _read_spreadsheet(path: Path) -> Iterable[tuple[str, str]]:
    if pd is None:
        raise RuntimeError("pandas is required to parse spreadsheet files")
    engine = "openpyxl" if path.suffix.lower() == ".xlsx" else None
    sheets = pd.read_excel(path, sheet_name=None, dtype=str, engine=engine)
    for sheet, frame in sheets.items():
        frame = frame.fillna("")
        for index, row in frame.iterrows():
            values = [f"{column}: {_text(row[column])}" for column in frame.columns]
            yield f"{sheet}:row:{index + 2}", " | ".join(values)


def extract_evidence(project_dir: Path) -> list[dict[str, Any]]:
    manifest_path = project_dir / "cache" / "paper_attachments.json"
    output_path = project_dir / "cache" / "paper_evidence.jsonl"
    manifests = json.loads(manifest_path.read_text(encoding="utf-8"))
    evidence: list[dict[str, Any]] = []
    for pmid, record in sorted(manifests.items()):
        for file_record in record.get("files", []):
            path = project_dir / file_record["local_path"]
            try:
                if path.suffix.lower() in {".csv", ".tsv", ".txt"}:
                    rows = _read_delimited(path)
                elif path.suffix.lower() in {".xlsx", ".xls"}:
                    rows = _read_spreadsheet(path)
                else:
                    continue
                for location, text in rows:
                    if not _is_relevant(text):
                        continue
                    evidence.append({
                        "evidence_id": f"{pmid}:{path.name}:{location}",
                        "pmid": pmid,
                        "file_name": path.name,
                        "local_path": file_record["local_path"],
                        "location": location,
                        "text": text,
                        "gsm_ids": sorted(set(match.upper() for match in GSM_RE.findall(text))),
                        "patient_ids": sorted(set(PATIENT_RE.findall(text))),
                        "evidence_type": "supplementary_table",
                    })
            # A malformed workbook can raise different exception classes
            # depending on the pandas/openpyxl version.  Keep the failure
            # local to this attachment so the remaining papers are parsed.
            except Exception as exc:  # noqa: BLE001 - intentional per-file isolation
                evidence.append({
                    "pmid": pmid,
                    "file_name": path.name,
                    "local_path": file_record["local_path"],
                    "status": "parse_failed",
                    "error": f"{type(exc).__name__}: {exc}",
                })
    output_path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in evidence), encoding="utf-8")
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    args = parser.parse_args()
    result = extract_evidence(args.project)
    print(f"Saved {len(result)} evidence records to {args.project / 'cache' / 'paper_evidence.jsonl'}")


if __name__ == "__main__":
    main()