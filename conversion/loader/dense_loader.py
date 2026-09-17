from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from loader.loader import Loader

if TYPE_CHECKING:
    from anndata import AnnData

_BARCODE = re.compile(r"^[ACGT]{8,20}(-\d+)?$")
_GENE = re.compile(r"^(ENSG\d+|[A-Z][A-Z0-9\-\.]{1,15})$")

# A GSM's dense group often bundles the count matrix with per-cell metadata
# (e.g. ``*_cell_info.txt.gz``, ``*_metadata.csv``). Those side-car files are
# NOT expression matrices: loading one as the matrix yields a (cells × few
# metadata columns) frame that empties out during QC and crashes downstream
# (GSE232733/GSM7372370: cell_info.txt.gz sorts before count.txt.gz, so the old
# files[0] pick grabbed metadata). Skip them and prefer the real matrix.
_META_NAME = re.compile(
    r"(cell[_\-.]?info|cell[_\-.]?metadata|metadata|meta[_\-.]?data|"
    r"annotation|cell[_\-.]?anno|barcodes?|features?|genes?|"
    r"_obs\b|_var\b|readme)",
    re.IGNORECASE,
)
_MATRIX_NAME = re.compile(
    r"(count|matrix|expr|tpm|fpkm|rpkm|umi|dge|raw|data)", re.IGNORECASE
)


def _pick_matrix_file(input_dir: Path, files: list[str]) -> str:
    """Choose the expression-matrix file from a GSM's dense file group.

    ``files`` is sorted alphabetically by the scheduler, so ``files[0]`` can be
    a metadata side-car (``cell_info`` sorts before ``count``). We instead:

      1. drop files whose name matches a known metadata pattern,
      2. among the rest, prefer names that look like a count matrix,
      3. break ties by largest on-disk size (the matrix dwarfs metadata).
    """
    if len(files) == 1:
        return files[0]

    candidates = [f for f in files if not _META_NAME.search(f)]
    if not candidates:
        # Everything looked like metadata; fall back to the original list so we
        # at least attempt a load rather than failing outright.
        candidates = list(files)

    preferred = [f for f in candidates if _MATRIX_NAME.search(f)]
    pool = preferred or candidates

    def _size(f: str) -> int:
        try:
            return (Path(input_dir) / f).stat().st_size
        except OSError:
            return 0

    return max(pool, key=_size)


def _detect_sep(path: Path) -> str:
    """Pick a field separator for *path*, preferring the file extension.

    ``pd.read_csv(sep=None)`` sniffing is unreliable on single-cell tables: it
    sometimes guesses a separator that yields a 3-4 row frame (column header vs
    parsed columns then mismatch) or an all-non-numeric frame. We instead key
    off the extension, then fall back to whichever candidate splits the header
    line into the most fields.
    """
    import bz2
    import gzip

    name = path.name.lower()
    # Strip a trailing compression suffix to read the real data extension.
    if name.endswith(".gz"):
        stem = name[:-3]
    elif name.endswith(".bz2"):
        stem = name[:-4]
    else:
        stem = name
    if stem.endswith(".csv"):
        return ","
    if stem.endswith((".tsv", ".txt")):
        return "\t"

    # Unknown extension: read the first line and choose the best-splitting char.
    if name.endswith(".gz"):
        opener = gzip.open
    elif name.endswith(".bz2"):
        opener = bz2.open
    else:
        opener = open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
            header = fh.readline()
    except OSError:
        return "\t"
    candidates = ["\t", ",", ";", " "]
    return max(candidates, key=lambda c: header.count(c))


def _genes_in_rows(df) -> bool:
    """Heuristic: do *df*'s rows look like genes (so it needs transposing)?"""

    def _score(names):
        sample = [str(x) for x in names[:200]]
        barcode = sum(bool(_BARCODE.match(x)) for x in sample)
        # A pure-ACGT barcode also matches the (loose) gene pattern, so exclude
        # barcode-looking names from the gene tally — otherwise a cell-barcode
        # axis scores as "genes" and the orientation check flips (see
        # GSE198141/GSM5939709: genes ended up in obs, barcodes in var).
        gene = sum(
            bool(_GENE.match(x)) and not _BARCODE.match(x) for x in sample
        )
        return barcode, gene

    idx_bc, idx_g = _score(df.index)
    col_bc, col_g = _score(df.columns)

    if idx_g > col_g:     # index looks more like genes
        return True
    if col_g > idx_g:     # columns look more like genes → already cells×genes
        return False
    if col_bc > idx_bc:   # columns look like barcodes → rows are genes
        return True
    if idx_bc > col_bc:   # rows look like barcodes → already cells×genes
        return False
    return df.shape[0] > df.shape[1]   # fallback


class DenseLoader(Loader):
    """Loader for dense count/TPM matrices stored as CSV/TXT/TSV (optionally gzipped/bzipped)."""

    number_var_list = ["Length"]

    def load(self, input_dir: Path, files: list[str]) -> "AnnData":
        import anndata as ad
        import pandas as pd
        import scipy.sparse as sp

        if not files:
            raise ValueError("DenseLoader requires at least one file")

        matrix_file = _pick_matrix_file(input_dir, files)
        path = input_dir / matrix_file
        sep = _detect_sep(path)
        df = pd.read_csv(path, sep=sep, engine="c", index_col=0, comment="#")

        # Guard against a mis-parsed table: a separator that splits poorly yields
        # a frame with only a handful of rows/cols, or no numeric columns at all.
        # Re-try with python-engine sniffing once before giving up.
        if df.shape[0] < 2 or df.shape[1] < 2:
            df = pd.read_csv(path, sep=None, engine="python", index_col=0)

        # Coerce every cell to numeric; non-numeric entries become NaN. This is
        # what lets us strip annotation tracks that live ALONG EITHER AXIS —
        # e.g. GSE148673 ships per-cell label rows (``copykat.pred``,
        # ``cluster.pred`` with values N/T) inside a genes×cells count matrix.
        # ``select_dtypes`` can't catch those: a single string makes the whole
        # column ``object``, and the same after transpose, so the entire frame
        # reads as non-numeric and nothing survives.
        num = df.apply(pd.to_numeric, errors="coerce")

        # A row/column that is *entirely* non-numeric is an annotation track,
        # not expression data:
        #   - bad rows (copykat.pred, cluster.pred): one label per column
        #   - bad cols (e.g. a string gene-name column):  one label per row
        bad_rows = list(num.index[num.isna().all(axis=1)])
        bad_cols = list(num.columns[num.isna().all(axis=0)])

        # Numeric-but-non-expression columns (e.g. gene ``Length``) are metadata
        # too, even though they survive coercion.
        meta_cols = bad_cols + [
            c for c in self.number_var_list if c in df.columns and c not in bad_cols
        ]

        # Per-column metadata (from annotation rows), reindexed onto the columns.
        col_meta = df.loc[bad_rows].T if bad_rows else None
        # Per-row metadata (from annotation/aux columns), indexed by rows.
        row_meta = df[meta_cols] if meta_cols else None

        # Expression block: drop annotation tracks, fill any stray NaN with 0.
        df = num.drop(index=bad_rows, columns=meta_cols).fillna(0)

        if df.shape[0] == 0 or df.shape[1] == 0:
            raise ValueError(
                f"No numeric expression data parsed from {matrix_file} "
                f"(sep={sep!r}, shape after numeric selection: {df.shape}); "
                "the file may be malformed or use an unexpected layout."
            )

        genes_in_rows = _genes_in_rows(df)
        if genes_in_rows:
            df = df.T

        adata = ad.AnnData(X=sp.csr_matrix(df.values, dtype="float32"))
        adata.obs_names = df.index.astype(str)
        adata.var_names = df.columns.astype(str)

        # Attach metadata to the correct axis given the final orientation.
        # After the optional transpose:
        #   genes_in_rows  -> obs = original columns, var = original rows
        #   not genes_in_rows -> obs = original rows,  var = original columns
        obs_meta = col_meta if genes_in_rows else row_meta
        var_meta = row_meta if genes_in_rows else col_meta
        if obs_meta is not None and not obs_meta.empty:
            adata.obs = obs_meta.reindex(adata.obs_names)
        if var_meta is not None and not var_meta.empty:
            adata.var = var_meta.reindex(adata.var_names)

        return adata
