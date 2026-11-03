"""Evaluate DOID name mapping against the metadata gold-truth TSV."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any

from .doid_solver import DOIDResolver


DEFAULT_TSV = (
    Path(__file__).resolve().parents[2]
    / "test" / "metadata" / "gold_truth" / "scCT-DB" / "SampleInfo_1026_v1.tsv"
)
SOURCE_COL = "Cancer subtype recorded in the data source"
CANONICAL_COL = "Cancer subtype"
GOLD_COL = "DOID of cancer subtype"


def evaluate_tsv(tsv_path: str | Path, resolver: DOIDResolver) -> dict[str, Any]:
    """Map both name columns and score only explicit DOID gold labels."""
    path = Path(tsv_path)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        required = {SOURCE_COL, CANONICAL_COL, GOLD_COL}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing required TSV columns: {sorted(missing)}")
        rows = list(reader)

    unique_inputs = {
        column: {row[column].strip() for row in rows}
        for column in (SOURCE_COL, CANONICAL_COL)
    }
    mapped = {
        column: resolver.resolve_many(sorted(names, key=str.casefold))
        for column, names in unique_inputs.items()
    }
    summaries: dict[str, Any] = {}
    for column in (SOURCE_COL, CANONICAL_COL):
        status_counts: Counter[str] = Counter()
        eligible = mapped_rows = correct = 0
        for row in rows:
            result = mapped[column][row[column].strip()]
            status_counts[result.status] += 1
            gold = row[GOLD_COL].strip().upper()
            if gold.startswith("DOID:"):
                eligible += 1
                if result.doid:
                    mapped_rows += 1
                    correct += result.doid.upper() == gold
        summaries[column] = {
            "unique_names": len(unique_inputs[column]),
            "rows": len(rows),
            "gold_doid_rows": eligible,
            "mapped_gold_doid_rows": mapped_rows,
            "correct_rows": correct,
            "accuracy_on_mapped_gold_doid": correct / mapped_rows if mapped_rows else None,
            "coverage_on_gold_doid": mapped_rows / eligible if eligible else None,
            "status_counts": dict(sorted(status_counts.items())),
        }

    non_id_gold = Counter(row[GOLD_COL].strip() for row in rows if not row[GOLD_COL].strip().upper().startswith("DOID:"))
    disagreement = sum(
        mapped[SOURCE_COL][row[SOURCE_COL].strip()].doid
        != mapped[CANONICAL_COL][row[CANONICAL_COL].strip()].doid
        for row in rows
    )
    return {
        "tsv": str(path),
        "row_count": len(rows),
        "non_doid_gold_rows": sum(non_id_gold.values()),
        "non_doid_gold_labels": dict(sorted(non_id_gold.items())),
        "source_vs_canonical_mapping_disagreements": disagreement,
        "columns": summaries,
        "mapped_names": {
            column: {name: result.as_dict() for name, result in sorted(values.items())}
            for column, values in mapped.items()
        },
    }


def _print_summary(report: dict[str, Any]) -> None:
    """Print compact metrics without dumping all per-name audit records."""
    summary = {key: value for key, value in report.items() if key != "mapped_names"}
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tsv", type=Path, default=DEFAULT_TSV)
    parser.add_argument("--obo", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON audit report path")
    parser.add_argument("--no-embedding", action="store_true", help="Evaluate exact names and synonyms only")
    args = parser.parse_args()
    report = evaluate_tsv(args.tsv, DOIDResolver(args.obo, auto_embed=not args.no_embedding))
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
    _print_summary(report)
    if args.output:
        print(f"Full audit report: {args.output}")


if __name__ == "__main__":
    main()
