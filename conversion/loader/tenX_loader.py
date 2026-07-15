from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from loader.loader import Loader

if TYPE_CHECKING:
    from anndata import AnnData

# Column-name tokens that mark a header row in a features/barcodes file. Real
# 10x features.tsv / barcodes.tsv have NO header; some GEO exports add one.
_HEADER_TOKENS = {
    "gene_ids", "gene_id", "geneid", "gene", "genes", "name", "names",
    "symbol", "feature_types", "feature_type", "genome", "ensembl",
    "ensembl_id", "barcode", "barcodes", "cell", "cell_id", "cellid", "index",
}
# Data-row shape: a 10x cell barcode, or a gene id/symbol token.
_BARCODE_RE = re.compile(r"^[ACGT]{6,}([.\-]\d+)*$", re.IGNORECASE)
_GENE_RE = re.compile(r"^[A-Za-z0-9][\w.\-:]*$")

# Filename-role patterns: keyword followed by any suffix, ending in .tsv[.gz]
_BARCODES_FILE_RE = re.compile(r"barcodes?.*\.tsv(\.gz)?$|barcode_metadata", re.IGNORECASE)
_FEATURES_FILE_RE = re.compile(r"features?.*\.tsv(\.gz)?$", re.IGNORECASE)
_GENES_FILE_RE    = re.compile(r"genes\.tsv(\.gz)?$", re.IGNORECASE)


def _looks_like_data(field: str, kind: str) -> bool:
    """True if *field* (first column of a row) looks like real data, not a header."""
    f = field.strip().strip('"').strip()
    if not f or f.lower() in _HEADER_TOKENS:
        return False
    if kind == "barcode":
        return bool(_BARCODE_RE.match(f))
    return bool(_GENE_RE.match(f))


def _count_header_rows(path: Path, kind: str, max_rows: int = 10) -> int:
    """Count leading header rows in *path* until a data-looking row appears.

    Probes up to *max_rows* lines; blank lines are ignored (not counted). A row
    is a header when its first tab-field is a known column-name token or does
    not look like a gene/barcode (per *kind*). Returns the number of header rows
    to skip, i.e. ``skiprows=n``.
    """
    import gzip

    open_fn = gzip.open if str(path).endswith(".gz") else open
    n = 0
    try:
        with open_fn(path, "rt", encoding="utf-8", errors="replace") as fh:
            for _ in range(max_rows):
                line = fh.readline()
                if not line:
                    break
                if not line.strip():
                    continue  # ignore blank leading lines, don't count
                first = line.split("\t")[0]
                if _looks_like_data(first, kind):
                    break
                n += 1
    except OSError:
        return 0
    # If we never found a data row, we can't tell headers from non-standard data — skip nothing.
    return n if n < max_rows else 0


def _read_mtx_dims(path: Path) -> tuple[int, int] | None:
    """Return (n_rows, n_cols) from a MatrixMarket header, or None.

    Reads only the banner/comment lines plus the single size line
    ``"<rows> <cols> <nnz>"``; the matrix body is never loaded.
    """
    import gzip

    open_fn = gzip.open if str(path).endswith(".gz") else open
    try:
        with open_fn(path, "rt", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("%"):
                    continue
                parts = s.split()
                return int(parts[0]), int(parts[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _count_data_lines(path: Path) -> int:
    """Count non-blank lines in a (optionally gzipped) tsv. Header-free files only."""
    import gzip

    open_fn = gzip.open if str(path).endswith(".gz") else open
    n = 0
    try:
        with open_fn(path, "rt", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.strip():
                    n += 1
    except OSError:
        return 0
    return n


class TenXLoader(Loader):
    """Loader for 10x Genomics sparse matrices (.mtx[.gz] + barcodes/features).

    Also serves as the classifier fallback: when no extension matches, the
    sample is attempted as a 10x triplet.
    """

    def load(self, input_dir: Path, files: list[str]) -> "AnnData":
        import os
        import tempfile

        import scanpy as sc

        def _std(f: str) -> str | None:
            gz = ".gz" if f.endswith(".gz") else ""
            if _BARCODES_FILE_RE.search(f):
                return "barcodes.tsv" + gz
            if _GENES_FILE_RE.search(f):
                return "genes.tsv" + gz
            if _FEATURES_FILE_RE.search(f):
                # if content is 2-col, will be treated as legacy and written as genes.tsv
                return "features.tsv" + gz
            if f.endswith((".mtx.gz", ".mtx")):
                # velocyto splits into spliced/unspliced/ambiguous; use spliced as count matrix
                if "ambiguous" in f or "unspliced" in f:
                    return None
                return "matrix.mtx" + gz
            return None

        # Detect v2 by filename OR by content (2-column features.tsv mislabeled as v3)
        import gzip as _gz

        def _is_two_col(f: str) -> bool:
            src = input_dir / f
            open_fn = _gz.open if f.endswith(".gz") else open
            with open_fn(src, "rt") as fh:
                first = fh.readline()
            return first.count("\t") < 2

        gene_file = next((f for f in files if _GENES_FILE_RE.search(f) or _FEATURES_FILE_RE.search(f)), None)
        barcode_file = next((f for f in files if _BARCODES_FILE_RE.search(f)), None)
        # Real legacy v2 only when the file is literally named genes.tsv.
        is_v2 = any(_GENES_FILE_RE.search(f) for f in files)
        # A 2-column features.tsv is v3-mislabeled: pad it to 3 cols (keep v3) instead
        # of demoting to legacy. Third column = feature_type, value "Gene Expression".
        pad_features = (
            not is_v2
            and gene_file is not None
            and _FEATURES_FILE_RE.search(gene_file)
            and _is_two_col(gene_file)
        )

        # Some GEO exports prepend a header row to features/barcodes (e.g.
        # "gene_ids\tgene\t..."). 10x readers expect no header, so count and
        # strip them. A barcode file may also be a multi-column metadata table
        # (e.g. "*_barcode_metadata.tsv": barcode, hg19, mm10, call) — we take
        # its first column.
        gene_header = _count_header_rows(input_dir / gene_file, "gene") if gene_file else 0
        barcode_header = (
            _count_header_rows(input_dir / barcode_file, "barcode") if barcode_file else 0
        )
        # _is_two_col returns True when <2 tabs (i.e. 1 column). A barcode file
        # with >=2 tabs is multi-column metadata needing first-column extraction.
        barcode_multicol = bool(barcode_file) and not _is_two_col(barcode_file)

        needs_normalize = (
            pad_features
            or gene_header > 0
            or barcode_header > 0
            or barcode_multicol
            or (barcode_file is not None and barcode_file not in ("barcodes.tsv", "barcodes.tsv.gz"))
        )

        if all(f == _std(f) for f in files) and not needs_normalize:
            return self._read_10x_oriented(input_dir)

        # PLACEHOLDER_NORMALIZE
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            def _read_barcode_bytes(src: Path, gz: bool) -> bytes:
                """Read barcodes, unwrapping a tar.gz disguised as .tsv.gz; strip NULs/blanks.

                Also drops *barcode_header* leading header rows and, for a
                multi-column metadata table, keeps only the first column.
                """
                import io as _io
                import tarfile as _tf
                open_fn = _gz.open if gz else open
                with open_fn(src, "rb") as fh:
                    raw_bytes = fh.read()
                if _tf.is_tarfile(_io.BytesIO(raw_bytes)):
                    with _tf.open(fileobj=_io.BytesIO(raw_bytes)) as inner:
                        member = next(m for m in inner if "barcodes" in m.name.lower())
                        raw_bytes = inner.extractfile(member).read()
                raw = raw_bytes.replace(b"\x00", b"")
                lines = [l for l in raw.splitlines() if l.strip()]
                if barcode_header:
                    lines = lines[barcode_header:]
                if barcode_multicol:
                    lines = [l.split(b"\t", 1)[0] for l in lines]
                return b"\n".join(lines) + b"\n"

            def _handle_barcodes(src: Path, f: str):
                out = _read_barcode_bytes(src, f.endswith(".gz"))
                if is_v2:
                    # legacy mode needs uncompressed barcodes.tsv
                    (tmp_dir / "barcodes.tsv").write_bytes(out)
                else:
                    with _gz.open(tmp_dir / "barcodes.tsv.gz", "wb") as fh:
                        fh.write(out)

            def _pad_features_to_3col(src: Path, f: str):
                # 2-col features.tsv → pad to 3 cols (feature_type="Gene Expression"),
                # stay v3 (gzipped features.tsv.gz). Drops gene_header leading rows.
                open_fn = _gz.open if f.endswith(".gz") else open
                with open_fn(src, "rt") as fh:
                    raw = fh.read()
                lines = [l for l in raw.splitlines() if l.strip()]
                if gene_header:
                    lines = lines[gene_header:]
                rows = []
                for line in lines:
                    cols = line.split("\t")
                    if len(cols) < 3:
                        cols += ["Gene Expression"] * (3 - len(cols))
                    rows.append("\t".join(cols))
                with _gz.open(tmp_dir / "features.tsv.gz", "wt") as fh:
                    fh.write("\n".join(rows) + "\n")

            def _write_genes_stripped(src: Path, f: str, dst: str):
                # Rewrite a features/genes file with gene_header leading rows
                # removed, preserving the v2/v3 layout implied by *dst*.
                open_fn = _gz.open if f.endswith(".gz") else open
                with open_fn(src, "rt") as fh:
                    raw = fh.read()
                lines = [l for l in raw.splitlines() if l.strip()]
                if gene_header:
                    lines = lines[gene_header:]
                body = "\n".join(lines) + "\n"
                if is_v2:
                    # legacy mode needs plain text; features.tsv → genes.tsv
                    plain_name = dst.removesuffix(".gz")
                    if "features.tsv" in plain_name:
                        plain_name = "genes.tsv"
                    (tmp_dir / plain_name).write_text(body)
                elif dst.endswith(".gz"):
                    with _gz.open(tmp_dir / dst, "wt") as fh:
                        fh.write(body)
                else:
                    (tmp_dir / dst).write_text(body)

            def _handle_genes(src: Path, f: str, dst: str):
                if pad_features:
                    _pad_features_to_3col(src, f)
                elif gene_header:
                    # Header present: must rewrite (symlink would keep the header).
                    _write_genes_stripped(src, f, dst)
                elif is_v2 and f.endswith(".gz"):
                    # legacy mode needs plain text; features.tsv → genes.tsv
                    plain_name = dst.removesuffix(".gz")
                    if "features.tsv" in plain_name:
                        plain_name = "genes.tsv"
                    with _gz.open(src, "rb") as fh:
                        (tmp_dir / plain_name).write_bytes(fh.read())
                else:
                    os.symlink(src, tmp_dir / dst)

            for f in files:
                dst = _std(f)
                if dst is None:
                    continue
                src = input_dir / f
                if "barcodes.tsv" in dst:
                    _handle_barcodes(src, f)
                elif "genes.tsv" in dst or "features.tsv" in dst:
                    _handle_genes(src, f, dst)
                else:  # matrix.mtx[.gz]
                    # v2 legacy mode reads plain-text companions (barcodes.tsv /
                    # genes.tsv), so the matrix must be uncompressed too, else
                    # scanpy looks for matrix.mtx and misses the .gz symlink.
                    if is_v2 and f.endswith(".gz"):
                        with _gz.open(src, "rb") as fh:
                            (tmp_dir / "matrix.mtx").write_bytes(fh.read())
                    else:
                        os.symlink(src, tmp_dir / dst)

            return self._read_10x_oriented(tmp_dir)

    @staticmethod
    def _read_10x_oriented(read_dir: Path) -> "AnnData":
        """``sc.read_10x_mtx`` with a guard for transposed (cells x genes) MTX.

        Standard 10x stores the matrix genes x cells and ``read_10x_mtx``
        transposes it to obs x var. Some GEO exports store it already cells x
        genes; transposing that yields a var axis the wrong length, so
        ``read_10x_mtx`` raises a var_names length mismatch. We detect the flip
        by comparing the MTX header dims against the gene/barcode file line
        counts, and when the matrix is stored cells x genes we build the
        AnnData directly (the matrix is already obs x var), choosing the
        gene-symbol column from the features file by content rather than the
        fixed column-1 ``read_10x_mtx`` assumes — these flipped exports often
        also carry a non-standard features layout.
        """
        import scanpy as sc

        read_dir = Path(read_dir)

        def _find(*needles: str) -> Path | None:
            for p in sorted(read_dir.iterdir()):
                name = p.name.lower()
                if any(n in name for n in needles):
                    return p
            return None

        mtx = _find("matrix.mtx")
        genes = _find("features.tsv", "genes.tsv")
        barcodes = _find("barcodes.tsv")

        dims = _read_mtx_dims(mtx) if mtx else None
        if dims and genes and barcodes:
            rows, cols = dims
            n_genes = _count_data_lines(genes)
            n_barcodes = _count_data_lines(barcodes)
            # 10x convention: rows == genes, cols == barcodes. The flip
            # (rows == barcodes and cols == genes, and unambiguous) means the
            # file is stored cells x genes.
            transposed = (
                rows == n_barcodes
                and cols == n_genes
                and n_genes != n_barcodes
            )
            if transposed:
                return TenXLoader._build_transposed(mtx, genes, barcodes)

        return sc.read_10x_mtx(str(read_dir), var_names="gene_symbols", cache=False)

    @staticmethod
    def _build_transposed(mtx: Path, genes: Path, barcodes: Path) -> "AnnData":
        """Build AnnData from a cells x genes MTX (already obs x var; no transpose)."""
        import gzip as _gz

        import anndata as ad
        import scipy.io as sio
        import scipy.sparse as sp

        def _rows(path: Path) -> list[list[str]]:
            open_fn = _gz.open if str(path).endswith(".gz") else open
            with open_fn(path, "rt", encoding="utf-8", errors="replace") as fh:
                return [ln.rstrip("\n").split("\t") for ln in fh if ln.strip()]

        X = sp.csr_matrix(sio.mmread(str(mtx)))  # rows=cells, cols=genes == obs x var
        obs_names = [r[0] for r in _rows(barcodes)]
        gene_rows = _rows(genes)

        # Pick the gene-symbol column by content: prefer the column that is NOT
        # Ensembl-like and has the most distinct values (metadata columns like
        # feature_type/genome have very low cardinality). Falls back to col0.
        ncol = max((len(r) for r in gene_rows), default=1)

        def _col(i: int) -> list[str]:
            return [r[i] if i < len(r) else "" for r in gene_rows]

        def _ensembl_frac(vals: list[str]) -> float:
            if not vals:
                return 1.0
            n = sum(1 for v in vals if "ENS" in v.upper())
            return n / len(vals)

        best_i, best_card = 0, -1
        for i in range(ncol):
            vals = _col(i)
            if _ensembl_frac(vals) > 0.5:  # skip ensembl-id columns
                continue
            card = len(set(vals))
            if card > best_card:
                best_i, best_card = i, card
        var_names = _col(best_i)

        adata = ad.AnnData(X=X)
        adata.obs_names = obs_names
        adata.var_names = var_names
        adata.var_names_make_unique()
        return adata
