#!/usr/bin/env python3
"""Filter cancer_axis_all_gse.csv by sample_info.csv sample pairs.

The allowed key pairs are read from sample_info.csv. The filtered output
contains complete rows from cancer_axis_all_gse.csv, keeping its original
column order and row order.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path


DEFAULT_AXIS_CSV = Path(
    "/gpfs/hybrid/zzh/work/GEO/normalize/cancer_subtype/output/20261204_attachment_v2/cancer_axis_all_gse.csv"
)
DEFAULT_SAMPLE_INFO_CSV = Path(
    "/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109/output/sample_info_filtered.csv"
)
DEFAULT_OUTPUT_CSV = Path(
    "/gpfs/hybrid/zzh/work/GEO/normalize/cancer_subtype/output/20261204_attachment_v2/cancer_axis_filtered.csv"
)
KEY_COLUMNS = ("Source dataset", "Sample ID")


def _normalise_key(row: dict[str, str | None]) -> tuple[str, ...]:
    """Return a stable matching key while ignoring CSV field padding."""
    return tuple((row.get(column) or "").strip() for column in KEY_COLUMNS)


def _read_keys(sample_info_csv: Path) -> set[tuple[str, ...]]:
    with sample_info_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        _check_columns(reader.fieldnames, sample_info_csv)
        return {_normalise_key(row) for row in reader}


def _check_columns(fieldnames: list[str] | None, path: Path) -> None:
    columns = set(fieldnames or [])
    missing = [column for column in KEY_COLUMNS if column not in columns]
    if missing:
        raise ValueError(
            f"{path} is missing required column(s): {', '.join(missing)}"
        )


def filter_cancer_axis(
    axis_csv: Path, sample_info_csv: Path, output_csv: Path
) -> tuple[int, int, int]:
    """Write matching cancer-axis rows and return (matched, total, key_count)."""
    keys = _read_keys(sample_info_csv)
    output_csv.parent.mkdir(parents=True, exist_ok=True)

    matched = 0
    total = 0
    with axis_csv.open("r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        _check_columns(reader.fieldnames, axis_csv)
        if reader.fieldnames is None:
            raise ValueError(f"{axis_csv} has no header row")

        with output_csv.open("w", encoding="utf-8", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                total += 1
                if _normalise_key(row) in keys:
                    writer.writerow(row)
                    matched += 1

    return matched, total, len(keys)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Filter cancer_axis_all_gse.csv by Source dataset and Sample ID "
            "values present in sample_info.csv."
        )
    )
    parser.add_argument("--axis-csv", type=Path, default=DEFAULT_AXIS_CSV)
    parser.add_argument("--sample-info-csv", type=Path, default=DEFAULT_SAMPLE_INFO_CSV)
    parser.add_argument("--output-csv", type=Path, default=DEFAULT_OUTPUT_CSV)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    matched, total, key_count = filter_cancer_axis(
        axis_csv=args.axis_csv,
        sample_info_csv=args.sample_info_csv,
        output_csv=args.output_csv,
    )
    print(f"Keys read from sample_info CSV: {key_count}")
    print(f"Rows scanned in cancer axis CSV: {total}")
    print(f"Rows written: {matched}")
    print(f"Output: {args.output_csv}")


if __name__ == "__main__":
    main()