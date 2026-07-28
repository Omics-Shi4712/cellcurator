from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence


@dataclass(frozen=True)
class ExtractionInputs:
    gse_ids: tuple[str, ...]
    entry_gse_ids: tuple[str, ...]
    gse_cache: dict[str, dict[str, Any]]
    gsm_cache: dict[str, dict[str, Any]]
    official_gsms: dict[str, tuple[str, ...]]
    entry_paths: dict[str, tuple[str, ...]]


def _load_object(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def resolve_gse_ids(mapping_path: Path, explicit_ids: Sequence[str] | None = None) -> list[str]:
    if explicit_ids:
        values = {part.strip() for item in explicit_ids for part in item.split(",") if part.strip()}
        return sorted(values)
    with mapping_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "gse_id" not in reader.fieldnames:
            raise ValueError(f"mapping has no gse_id column: {mapping_path}")
        return sorted({str(row.get("gse_id") or "").strip() for row in reader if row.get("gse_id")})


def load_extraction_inputs(cache_dir: Path, gse_ids: Sequence[str]) -> ExtractionInputs:
    gse_cache = _load_object(cache_dir / "gse_cache.json")
    gsm_cache = _load_object(cache_dir / "gsm_cache.json")
    entries = tuple(sorted(set(gse_ids)))
    if not entries:
        raise ValueError("no target GSE IDs were selected")
    missing_gses = [gse for gse in entries if gse not in gse_cache]
    if missing_gses:
        raise ValueError(f"GSE cache is missing: {', '.join(missing_gses)}")
    selected_paths: dict[str, tuple[str, ...]] = {}

    def resolve_actual(gse_id: str, path: tuple[str, ...]) -> None:
        if gse_id in path:
            raise ValueError(f"cyclic SuperSeries relation: {' -> '.join((*path, gse_id))}")
        metadata = gse_cache[gse_id]
        children: list[str] = []
        for relation in metadata.get("relations") or []:
            match = re.search(r"SuperSeries of:\s*(GSE\d+)", str(relation))
            if match:
                children.append(match.group(1))
        available = sorted({child for child in children if child in gse_cache})
        if available:
            for child in available:
                resolve_actual(child, (*path, gse_id))
            return
        selected_paths.setdefault(gse_id, (*path, gse_id))

    for entry in entries:
        resolve_actual(entry, ())

    selected = tuple(sorted(selected_paths))
    official: dict[str, tuple[str, ...]] = {}
    for gse in selected:
        raw = gse_cache[gse].get("sample_ids") or []
        if isinstance(raw, str):
            raw = [raw]
        ids = tuple(sorted({str(item).strip() for item in raw if str(item).strip()}))
        if not ids:
            raise ValueError(f"{gse} has no official sample_ids")
        missing = [gsm for gsm in ids if gsm not in gsm_cache]
        if missing:
            raise ValueError(f"GSM cache is missing official samples: {', '.join(missing)}")
        official[gse] = ids
    return ExtractionInputs(selected, entries, gse_cache, gsm_cache, official, selected_paths)
