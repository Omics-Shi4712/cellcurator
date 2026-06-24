from __future__ import annotations

import json
import re
from pathlib import Path

# Strip version suffix like ENSG00000141510.18 -> ENSG00000141510
_VERSION_RE = re.compile(r"\.[0-9]+$")

# Human Ensembl gene IDs, e.g. ENSG00000141510 or ENSG00000141510.18
_ENSG_RE = re.compile(r"^ENSG[0-9]+(\.[0-9]+)?$")

# Default mapping shipped alongside the reference GTF in <repo>/ref/
DEFAULT_MAPPING_PATH = Path(__file__).resolve().parent.parent / "ref" / "ensembl_mapping.json"

_MAPPING_CACHE: dict[str, dict[str, str]] = {}


def load_ensembl_mapping(path: str | Path = DEFAULT_MAPPING_PATH) -> dict[str, str]:
    """Load an Ensembl ID -> gene symbol mapping from a JSON file.

    Results are cached per-path so repeated calls (e.g. one per worker
    process) only hit disk once.
    """
    key = str(path)
    cached = _MAPPING_CACHE.get(key)
    if cached is not None:
        return cached
    with open(path) as f:
        mapping: dict[str, str] = json.load(f)
    _MAPPING_CACHE[key] = mapping
    return mapping


def looks_like_ensembl(adata, threshold: float = 0.5) -> bool:
    """Heuristic: does ``adata.var`` index consist mostly of Ensembl gene IDs?

    Returns True when the fraction of ``ENSG...`` entries meets *threshold*.
    """
    ids = list(adata.var.index)
    if not ids:
        return False
    n_ensg = sum(1 for i in ids if _ENSG_RE.match(str(i)))
    return n_ensg / len(ids) >= threshold


def symbol_ratio(adata, mapping: dict[str, str] | None = None) -> float:
    """Fraction of ``adata.var`` index entries that are gene symbols.

    An entry counts as a symbol when it does not match the ``ENSG...``
    pattern. If *mapping* is provided, an entry that is still an Ensembl ID
    but resolvable via the mapping is also counted as a symbol — this lets
    you measure coverage before applying the conversion.
    """
    ids = list(adata.var.index)
    if not ids:
        return 0.0
    n_symbol = 0
    for i in ids:
        s = str(i)
        if not _ENSG_RE.match(s):
            n_symbol += 1
        elif mapping is not None and resolve_ensembl_id(s, mapping) != s:
            n_symbol += 1
    return n_symbol / len(ids)


def resolve_ensembl_id(eid: str, mapping: dict[str, str]) -> str:
    """Resolve a single Ensembl ID to a gene symbol.

    Looks up *eid* directly; if not found, strips the version suffix
    (e.g. ENSG00000141510.18 -> ENSG00000141510) and retries. Falls back
    to returning the original ID unchanged when no mapping exists.
    """
    hit = mapping.get(eid)
    if hit:
        return hit

    stripped = _VERSION_RE.sub("", eid)
    if stripped != eid:
        hit = mapping.get(stripped)
        if hit:
            return hit

    return eid  # unmapped: keep original


def convert_ensembl_to_symbol(adata, mapping: dict[str, str]):
    """Convert ``adata.var`` index from Ensembl IDs to gene symbols in place.

    For each Ensembl ID:
      - look it up in *mapping*;
      - if missing, strip the version suffix and retry;
      - if still missing, keep the original ID.

    The original Ensembl IDs are backed up into ``adata.var["ensembl_id"]``,
    and the index is renamed to ``gene_symbol``.

    Returns:
        The same AnnData object (modified in place).
    """
    ids = list(adata.var.index)
    new_index = [resolve_ensembl_id(i, mapping) for i in ids]

    adata.var["ensembl_id"] = ids
    adata.var.index = new_index
    adata.var.index.name = "gene_symbol"
    return adata


def strip_chr_suffix(adata):
    """Strip a ``__chrXX`` suffix from ``adata.var`` index in place.

    Index entries like ``GENE__chrXX`` are split on ``__`` and the first
    segment is kept. The original IDs are backed up into
    ``adata.var["original_id"]`` and the index is renamed to ``gene_symbol``.

    Returns:
        The same AnnData object (modified in place).
    """
    ids = list(adata.var.index)
    new_index = [s.split("__")[0] for s in ids]

    adata.var["original_id"] = ids
    adata.var.index = new_index
    adata.var.index.name = "gene_symbol"
    return adata
