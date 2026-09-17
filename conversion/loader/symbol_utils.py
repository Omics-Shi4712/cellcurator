from __future__ import annotations

import json
import re
import csv
from dataclasses import dataclass
from pathlib import Path

# Common genome-build prefixes in GEO exports.
_GENOME_PREFIX_RE = re.compile(r"^(hg19|hg38|mm10|mm39)_", re.IGNORECASE)

# Strip version suffix like ENSG00000141510.18 -> ENSG00000141510
_VERSION_RE = re.compile(r"\.[0-9]+$")

# Ensembl gene IDs, e.g. ENSG00000141510 or ENSMUSG00000000001.
_ENSEMBL_GENE_RE = re.compile(r"^ENS[A-Z]*G[0-9]+(\.[0-9]+)?$")

# Any terminal version suffix, used for RNA accessions and Ensembl IDs.
_VERSION_SUFFIX_RE = re.compile(r"\.[0-9]+$")
_WHITESPACE_RE = re.compile(r"\s+")
_COMMON_SPLIT_RE = re.compile(r"[-_.]")
_SUFFIX_ENSEMBL_PAIR_RE = re.compile(
    r"^(?P<prefix>.+?)\s*(?P<sep>[:|;,/\\])\s*(?P<ensembl>ENS[A-Z]*G\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)

DEFAULT_GENE2ENSEMBL_PATH = Path(__file__).resolve().parent.parent / "ref" / "gene2ensembl_human.tsv"

GENE2ENSEMBL_FIELDS = (
    "GeneID",
    "Ensembl",
    "HGNC",
    "RNA_nucleotide_accession.version",
)

GENE2ENSEMBL_VAR_FIELDS = (
    "GeneID",
    "Ensembl",
    "HGNC",
    "RNA_nucleotide_accession.version",
)

GENE2ENSEMBL_SCORE_FIELDS = (
    "Ensembl",
    "HGNC",
    "RNA_nucleotide_accession.version",
)

_GENEID_RE = re.compile(r"^\d+$")
_ENSEMBL_GENE_ID_RE = re.compile(r"^ENS[A-Z]*G\d+$")
_HGNC_RE = re.compile(r"^HGNC:\d+$", re.IGNORECASE)
_REFSEQ_RNA_RE = re.compile(r"^(?:N[MR]|X[MR])_\d+(?:\.\d+)?$")

_GENE2ENSEMBL_CACHE: dict[str, "Gene2EnsemblRef"] = {}


@dataclass(frozen=True)
class Gene2EnsemblRef:
    rows: list[dict[str, str]]
    indexes: dict[str, dict[str, list[int]]]
    symbol_index: dict[str, list[int]]
    alias_index: dict[str, list[int]]
    field_names: tuple[str, ...]


@dataclass(frozen=True)
class FeatureMatch:
    status: str
    row: dict[str, str] | None
    source: str
    steps: list[str]
    entity_keys: tuple[str, ...] = ()
    feature_name: str = ""
    preserve_feature_name: bool = False


def _read_tsv_rows(path: str | Path) -> list[dict[str, str]]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def _with_alias_fields(row: dict[str, str]) -> dict[str, str]:
    return dict(row)


def _split_aliases(value: str) -> list[str]:
    if not value:
        return []
    parts = re.split(r"[|;,]", value)
    return [part.strip() for part in parts if part and part.strip() and part.strip() != "-"]


def _index_append(index: dict[str, list[int]], key: str, row_idx: int) -> None:
    if not key:
        return
    index.setdefault(key, []).append(row_idx)


def _row_entity_key(row: dict[str, str]) -> str:
    geneid = normalize_gene2ensembl_value(row.get("GeneID", ""), field="GeneID")
    if geneid and geneid != "-":
        return f"GeneID:{geneid}"
    symbol = normalize_symbol_lookup_value(row.get("Symbol", ""))
    if symbol:
        return f"Symbol:{symbol}"
    ensembl = normalize_gene2ensembl_value(row.get("Ensembl", ""), field="Ensembl")
    if ensembl and ensembl != "-":
        return f"Ensembl:{ensembl}"
    hgnc = normalize_gene2ensembl_value(row.get("HGNC", ""), field="HGNC")
    if hgnc and hgnc != "-":
        return f"HGNC:{hgnc}"
    return f"row:{id(row)}"


def _dedupe_rows(rows: list[dict[str, str]]) -> tuple[list[dict[str, str]], tuple[str, ...]]:
    seen: set[str] = set()
    unique_rows: list[dict[str, str]] = []
    entity_keys: list[str] = []
    for row in rows:
        key = _row_entity_key(row)
        if key in seen:
            continue
        seen.add(key)
        unique_rows.append(row)
        entity_keys.append(key)
    return unique_rows, tuple(entity_keys)


def _lookup_rows(index: dict[str, list[int]], key: str, ref: Gene2EnsemblRef) -> list[dict[str, str]]:
    idxs = index.get(key, [])
    return [ref.rows[idx] for idx in idxs]


def _symbol_lookup_rows(candidate: str, ref: Gene2EnsemblRef) -> tuple[list[dict[str, str]], str]:
    key = normalize_symbol_lookup_value(candidate)
    rows = _lookup_rows(ref.symbol_index, key, ref)
    if rows:
        return rows, "Symbol"
    rows = _lookup_rows(ref.alias_index, key, ref)
    if rows:
        return rows, "Synonyms"
    return [], ""


def normalize_gene2ensembl_value(value: str, field: str | None = None) -> str:
    """Normalize a value before looking it up in gene2ensembl_human.tsv."""
    s = normalize_feature_id(value)
    if field == "Ensembl":
        s = _VERSION_SUFFIX_RE.sub("", s)
    elif field == "HGNC":
        s = re.sub(r"^hgnc:", "HGNC:", s, flags=re.IGNORECASE)
    elif field == "RNA_nucleotide_accession.version":
        s = _VERSION_SUFFIX_RE.sub("", s)
    return s


def _matches_gene2ensembl_format(value: str, field: str) -> bool:
    """Return True when *value* matches the expected raw-field format."""
    normalized = normalize_feature_id(value)
    if not normalized:
        return False
    if field == "GeneID":
        return bool(_GENEID_RE.fullmatch(normalized))
    if field == "Ensembl":
        return bool(_ENSEMBL_GENE_ID_RE.fullmatch(normalized))
    if field == "HGNC":
        return bool(_HGNC_RE.fullmatch(normalized))
    if field == "RNA_nucleotide_accession.version":
        return bool(_REFSEQ_RNA_RE.fullmatch(normalized))
    return False


def load_gene2ensembl_ref(path: str | Path = DEFAULT_GENE2ENSEMBL_PATH) -> Gene2EnsemblRef:
    """Load the human gene2ensembl table plus its Symbol column."""
    key = str(path)
    cached = _GENE2ENSEMBL_CACHE.get(key)
    if cached is not None:
        return cached

    table_path = Path(path)
    if table_path.suffix.lower() == ".json":
        with open(table_path) as f:
            mapping: dict[str, str] = json.load(f)
        rows = [
            _with_alias_fields(
                {
                    "GeneID": "",
                    "Symbol": symbol,
                    "Ensembl": ensembl_id,
                    "HGNC": "",
                    "RNA_nucleotide_accession.version": "",
                }
            )
            for ensembl_id, symbol in mapping.items()
        ]
        indexes: dict[str, dict[str, list[int]]] = {field: {} for field in GENE2ENSEMBL_FIELDS}
        symbol_index: dict[str, list[int]] = {}
        alias_index: dict[str, list[int]] = {}
        for idx, row in enumerate(rows):
            for field in GENE2ENSEMBL_FIELDS:
                value = normalize_gene2ensembl_value(row.get(field, ""), field=field)
                if not value or value == "-":
                    continue
                _index_append(indexes[field], value, idx)
            symbol = normalize_symbol_lookup_value(row.get("Symbol", ""))
            if symbol:
                symbol_index.setdefault(symbol, []).append(idx)
        ref = Gene2EnsemblRef(
            rows=rows,
            indexes=indexes,
            symbol_index=symbol_index,
            alias_index=alias_index,
            field_names=tuple(rows[0].keys()) if rows else tuple(),
        )
        _GENE2ENSEMBL_CACHE[key] = ref
        return ref

    rows = [_with_alias_fields(row) for row in _read_tsv_rows(table_path)]

    if rows and "Symbol" not in rows[0]:
        symbol_path = table_path.with_name(f"{table_path.stem}_symbol.tsv")
        if symbol_path.exists():
            symbol_rows = _read_tsv_rows(symbol_path)
            if len(symbol_rows) == len(rows):
                for row, symbol_row in zip(rows, symbol_rows):
                    row["Symbol"] = symbol_row.get("Symbol", "")

    indexes: dict[str, dict[str, list[int]]] = {field: {} for field in GENE2ENSEMBL_FIELDS}
    symbol_index: dict[str, list[int]] = {}
    alias_index: dict[str, list[int]] = {}
    for idx, row in enumerate(rows):
        for field in GENE2ENSEMBL_FIELDS:
            value = normalize_gene2ensembl_value(row.get(field, ""), field=field)
            if not value or value == "-":
                continue
            _index_append(indexes[field], value, idx)
        symbol = normalize_symbol_lookup_value(row.get("Symbol", ""))
        if symbol:
            symbol_index.setdefault(symbol, []).append(idx)
        for alias in _split_aliases(row.get("Synonyms", "")):
            alias_key = normalize_symbol_lookup_value(alias)
            if alias_key:
                alias_index.setdefault(alias_key, []).append(idx)

    ref = Gene2EnsemblRef(
        rows=rows,
        indexes=indexes,
        symbol_index=symbol_index,
        alias_index=alias_index,
        field_names=tuple(rows[0].keys()) if rows else tuple(),
    )
    _GENE2ENSEMBL_CACHE[key] = ref
    return ref


def resolve_gene2ensembl_row(
    value: str,
    ref: Gene2EnsemblRef,
    field: str,
) -> dict[str, str] | None:
    idxs = ref.indexes.get(field, {}).get(normalize_gene2ensembl_value(value, field=field), [])
    if not idxs:
        return None
    return ref.rows[idxs[0]]


def gene2ensembl_match_ratio(
    values: list[str],
    field: str,
) -> float:
    return gene2ensembl_format_ratio(values, field)


def gene2ensembl_format_ratio(
    values: list[str],
    field: str,
) -> float:
    if not values:
        return 0.0
    hits = sum(1 for v in values if _matches_gene2ensembl_format(v, field))
    return hits / len(values)


def normalize_symbol_lookup_value(value: str) -> str:
    """Normalize a candidate gene symbol for exact dictionary lookup."""
    return re.sub(r"\s+", "", normalize_feature_id(value)).upper().strip()


def iter_symbol_candidates(value: str) -> list[tuple[str, list[str]]]:
    """Yield Symbol lookup candidates in priority order.

    The returned tuples contain ``(candidate_key, normalization_steps)`` where
    ``normalization_steps`` describes how the candidate was derived from the
    raw input.
    """
    base_steps: list[str] = []
    raw = str(value).strip()
    if re.match(r"^(hg19|hg38|mm10|mm39)_", raw, flags=re.IGNORECASE):
        base_steps.append("strip_genome_prefix")
    if "__" in raw:
        base_steps.append("strip_chr_suffix")

    base = normalize_feature_id(raw).upper().strip()
    if not base:
        return []

    candidates: list[tuple[str, list[str]]] = []
    seen: set[str] = set()

    def _add(candidate_value: str, steps: list[str]) -> None:
        if candidate_value and candidate_value not in seen:
            seen.add(candidate_value)
            candidates.append((candidate_value, steps))

    _add(base, base_steps)

    no_space = _WHITESPACE_RE.sub("", base)
    if no_space != base:
        _add(no_space, base_steps + ["strip_spaces"])

    no_version = _VERSION_SUFFIX_RE.sub("", no_space)
    if no_version != no_space:
        _add(no_version, base_steps + (["strip_spaces"] if no_space != base else []) + ["strip_version"])

    if re.fullmatch(r"MT-[A-Z0-9]+", no_version):
        _add(
            no_version.replace("-", "", 1),
            base_steps
            + (["strip_spaces"] if no_space != base else [])
            + (["strip_version"] if no_version != no_space else [])
            + ["strip_mitochondrial_hyphen"],
        )

    for token in _COMMON_SPLIT_RE.split(no_version):
        token = token.strip()
        if token:
            _add(
                token,
                base_steps
                + (["strip_spaces"] if no_space != base else [])
                + (["strip_version"] if no_version != no_space else [])
                + ["split_common_separators"],
            )

    return candidates


def resolve_feature_match(
    value: str,
    ref: Gene2EnsemblRef,
) -> FeatureMatch:
    """Resolve a raw gene name to a canonical gene row, if possible.

    Matching rules:
      1. Try exact gene2ensembl field matches first (GeneID/Ensembl/HGNC/
         RNA accession).
      2. For compound ``prefix:Ensembl``-like IDs, resolve only by the
         Ensembl suffix and preserve a unique feature name.
      3. Then try exact Symbol / Synonyms matches.
      4. Then try derived symbol candidates in order.
      5. Only unique gene entities are accepted; multiple entities are
         reported as ambiguous.
    """
    normalized = normalize_feature_id(value)
    pair = _SUFFIX_ENSEMBL_PAIR_RE.fullmatch(normalized)
    if pair:
        steps = _normalization_steps(value) + ["split_suffix_ensembl_pair"]
        prefix = pair.group("prefix").strip()
        ensembl = normalize_gene2ensembl_value(pair.group("ensembl"), field="Ensembl")
        rows = _lookup_rows(ref.indexes.get("Ensembl", {}), ensembl, ref)
        rows, entity_keys = _dedupe_rows(rows)
        if len(entity_keys) == 1:
            return FeatureMatch(
                status="ok",
                row=rows[0],
                source="Ensembl",
                steps=steps,
                entity_keys=entity_keys,
                feature_name=f"{prefix}|{ensembl}",
                preserve_feature_name=True,
            )
        if len(entity_keys) > 1:
            return FeatureMatch(
                status="ambiguous",
                row=None,
                source="Ensembl",
                steps=steps,
                entity_keys=entity_keys,
            )
        return FeatureMatch(status="miss", row=None, source="", steps=steps)

    candidates = iter_symbol_candidates(value)
    if not candidates:
        return FeatureMatch(status="miss", row=None, source="", steps=[])

    for field in GENE2ENSEMBL_FIELDS:
        if not _matches_gene2ensembl_format(normalized, field):
            continue
        rows = _lookup_rows(ref.indexes.get(field, {}), normalize_gene2ensembl_value(normalized, field=field), ref)
        rows, entity_keys = _dedupe_rows(rows)
        if len(entity_keys) == 1:
            return FeatureMatch(
                status="ok",
                row=rows[0],
                source=field,
                steps=_normalization_steps(value),
                entity_keys=entity_keys,
            )
        if len(entity_keys) > 1:
            return FeatureMatch(
                status="ambiguous",
                row=None,
                source=field,
                steps=_normalization_steps(value),
                entity_keys=entity_keys,
            )

    symbol_key = normalize_symbol_lookup_value(normalized)
    rows = _lookup_rows(ref.symbol_index, symbol_key, ref) + _lookup_rows(ref.alias_index, symbol_key, ref)
    rows, entity_keys = _dedupe_rows(rows)
    if len(entity_keys) == 1:
        return FeatureMatch(
            status="ok",
            row=rows[0],
            source="Symbol" if _lookup_rows(ref.symbol_index, symbol_key, ref) else "Synonyms",
            steps=_normalization_steps(value),
            entity_keys=entity_keys,
        )
    if len(entity_keys) > 1:
        return FeatureMatch(
            status="ambiguous",
            row=None,
            source="Symbol" if _lookup_rows(ref.symbol_index, symbol_key, ref) else "Synonyms",
            steps=_normalization_steps(value),
            entity_keys=entity_keys,
        )

    for candidate, steps in candidates:
        rows, source = _symbol_lookup_rows(candidate, ref)
        if not rows:
            continue
        rows, entity_keys = _dedupe_rows(rows)
        if len(entity_keys) == 1:
            return FeatureMatch(
                status="ok",
                row=rows[0],
                source=source,
                steps=_normalization_steps(value) + steps,
                entity_keys=entity_keys,
            )
        if len(entity_keys) > 1:
            return FeatureMatch(
                status="ambiguous",
                row=None,
                source=source,
                steps=_normalization_steps(value) + steps,
                entity_keys=entity_keys,
            )

    return FeatureMatch(status="miss", row=None, source="", steps=_normalization_steps(value))


def resolve_symbol_row(
    value: str,
    ref: Gene2EnsemblRef,
) -> tuple[dict[str, str] | None, list[str]]:
    match = resolve_feature_match(value, ref)
    if match.status != "ok":
        return None, match.steps
    return match.row, match.steps


def _normalization_steps(raw_value: str) -> list[str]:
    steps: list[str] = []
    if re.match(r"^(hg19|hg38|mm10|mm39)_", raw_value, flags=re.IGNORECASE):
        steps.append("strip_genome_prefix")
    if "__" in raw_value:
        steps.append("strip_chr_suffix")
    no_prefix = re.sub(r"^(hg19|hg38|mm10|mm39)_", "", raw_value, flags=re.IGNORECASE)
    no_suffix = no_prefix.split("__", 1)[0]
    if _ENSEMBL_GENE_RE.match(no_suffix) and _VERSION_SUFFIX_RE.search(no_suffix):
        steps.append("strip_ensembl_version")
    return steps


def symbol_ratio(adata, mapping: dict[str, str] | None = None) -> float:
    """Fraction of ``adata.var`` index entries that are gene symbols."""
    ids = list(adata.var.index)
    if not ids:
        return 0.0
    n_symbol = 0
    for i in ids:
        s = str(i)
        if not _ENSEMBL_GENE_RE.match(normalize_feature_id(s)):
            n_symbol += 1
        elif mapping is not None:
            # Keep backward compatibility for callers that still provide a
            # mapping-like object by treating any non-empty lookup as covered.
            if isinstance(mapping, dict) and mapping.get(normalize_feature_id(s)):
                n_symbol += 1
    return n_symbol / len(ids)


def normalize_feature_id(value: str) -> str:
    """Normalize a feature ID before symbol lookup or symbol cleanup.

    The normalization strips common genome-build prefixes (``hg19_``,
    ``hg38_``, ``mm10_``, ``mm39_``), strips ``__chr...`` suffixes, and removes
    Ensembl version suffixes only when the remaining token is an Ensembl gene
    ID.
    """
    s = str(value).strip()
    s = _GENOME_PREFIX_RE.sub("", s)
    if "__" in s:
        s = s.split("__", 1)[0]
    if _ENSEMBL_GENE_RE.match(s):
        s = _VERSION_RE.sub("", s)
    return s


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
