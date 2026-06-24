from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from anndata import AnnData

import numpy as np

# var index entries carrying a "GENE__chrXX" suffix
_CHR_SUFFIX = "__chr"


class Loader(ABC):
    """Abstract base class for all GEO supplementary-file loaders.

    A loader turns the raw supplementary files of a single sample (one GSM, or
    one accession-prefixed file group) into an in-memory :class:`AnnData`, then
    standardizes it via :meth:`preprocess`. Format-specific subclasses (10x MTX,
    dense table, prebuilt .h5/.h5ad, tar archive) implement :meth:`load`; the
    classifier picks one per sample and the scheduler calls
    ``loader.load(...)`` followed by ``loader.preprocess(...)`` in a worker
    process.

    Implementations of :meth:`load` should:
      * raise ``ValueError`` when *files* is empty or contains nothing loadable;
      * return cells x genes (obs x var) with ``str`` obs/var names;
      * leave gene-symbol normalization and QC to :meth:`preprocess` — a loader
        only reads the matrix, it does not filter or transform counts.
    """

    @abstractmethod
    def load(self, input_dir: Path, files: list[str]) -> "AnnData":
        """Load this sample's files and return an AnnData object.

        Args:
            input_dir: Directory containing *files* (one GSE's download dir).
            files:     Filenames (relative to *input_dir*) belonging to this
                       sample, as grouped by accession prefix.

        Returns:
            anndata.AnnData with the sample's count matrix (cells x genes).

        Raises:
            ValueError: when *files* is empty or no file can be loaded.
        """

    def preprocess(
        self,
        adata: "AnnData",
        gse_id: str,
        gsm_id: str,
        mapping_path: str | Path | None = None,
    ) -> "AnnData":
        """Standardize a freshly-loaded sample AnnData in place and return it.

        The pipeline (no filtering — variability is preserved for
        foundation-model training):

          1. Gene-axis normalization: convert Ensembl IDs to gene symbols,
             strip ``__chrXX`` suffixes, and de-duplicate var names.
          2. Matrix sanity: coerce X to ``csr_matrix(float32)``, de-duplicate
             obs names, and stash raw counts in ``layers["counts"]``.
          3. QC stats: flag mitochondrial genes and compute per-cell / per-gene
             QC metrics (computed only, nothing is dropped).
          4. Normalization: ``normalize_total`` + ``log1p`` (raw counts kept).
          5. Provenance: record gse_id / gsm_id on obs and ``symbol_ratio`` on
             uns.

        Args:
            adata:        AnnData returned by :meth:`load`.
            gse_id:       Source GSE accession, written to ``obs["gse_id"]``.
            gsm_id:       Source GSM accession, written to ``obs["gsm_id"]``.
            mapping_path: Optional Ensembl->symbol JSON path; defaults to the
                          packaged ``ref/ensembl_mapping.json``.
            target_sum:   Per-cell total used by ``normalize_total``.

        Returns:
            The same AnnData object (modified in place).
        """
        import scanpy as sc
        import scipy.sparse as sp

        from loader.symbol_utils import (
            convert_ensembl_to_symbol,
            load_ensembl_mapping,
            looks_like_ensembl,
            strip_chr_suffix,
            symbol_ratio,
        )

        # --- 1) Gene-axis normalization: unify var to gene_symbol ---
        if looks_like_ensembl(adata):
            mapping = (
                load_ensembl_mapping(mapping_path)
                if mapping_path is not None
                else load_ensembl_mapping()
            )
            convert_ensembl_to_symbol(adata, mapping)
        if any(_CHR_SUFFIX in str(v) for v in adata.var_names):
            strip_chr_suffix(adata)
        # adata.var_names_make_unique()

        # Drop any var column that collides with the var index name (e.g. a
        # file-provided "gene_symbol" column after the index was renamed to
        # "gene_symbol"): a same-named index and column with different values
        # makes anndata's write_h5ad fail.
        if adata.var.index.name in adata.var.columns:
            adata.var.drop(columns=adata.var.index.name, inplace=True)

        # --- 2) Basic matrix sanity (no row/col dropping) ---
        if not sp.isspmatrix_csr(adata.X):
            adata.X = sp.csr_matrix(adata.X)
        if adata.X.dtype != "float32":
            adata.X = adata.X.astype("float32")
        adata.obs_names_make_unique()
        adata.layers["counts"] = adata.X.copy()  # preserve raw counts

        # --- 3) QC stats (compute only, preserve variability) ---
        def check_raw(adata: sc.AnnData) -> None:
            """
            Check if the raw data in *X* is rounded.
            """
            X = adata.X
            if hasattr(X, "data"):  # sparse matrix
                vals = X.data
            else:
                vals = X.flatten()

            return np.allclose(vals, np.round(vals))

        def mad_mask(
            values: np.ndarray,
            n_mad: float = 4.0,
        ) -> np.ndarray:
            """
            Boolean mask of values within the MAD-based bounds
            """
            values = np.asarray(values, dtype=float)
            med = np.median(values)
            mad = np.median(np.abs(values - med))
            if mad == 0:
                # No spread (constant metric); keep everything.
                return np.ones(values.shape[0], dtype=bool)

            z = 0.6745 * (values - med) / mad

            return np.abs(z) < n_mad

        def iqr_mask(values: np.ndarray, lower: bool = True, upper: bool = True, k: float = 1.5) -> np.ndarray:
            """
            Boolean mask of values within the IQR-based bounds [Q1 - k*IQR, Q3 + k*IQR].
            Set *lower*/*upper* to disable the corresponding tail.
            """
            values = np.asarray(values, dtype=float)
            q1, q3 = np.percentile(values, [25, 75])
            iqr = q3 - q1
            mask = np.ones(values.shape[0], dtype=bool)
            if lower:
                mask &= values >= (q1 - k * iqr)
            if upper:
                mask &= values <= (q3 + k * iqr)
            return mask

        def qc(adata: sc.AnnData) -> sc.AnnData:
            """
            Compute QC metrics for *adata*.
            """
            sc.pp.filter_genes(adata, min_cells=3)
            sc.pp.filter_cells(adata, min_genes=200)

            # Gene/cell filtering can empty the matrix (e.g. a tiny or
            # mis-parsed sample). The MAD/IQR masks below call np.percentile,
            # which raises an opaque "index -1 is out of bounds for axis 0 with
            # size 0" on an empty array. Fail loudly with a clear message so the
            # sample is reported as an error instead of writing an empty .h5ad.
            if adata.n_obs == 0 or adata.n_vars == 0:
                raise ValueError(
                    "No cells/genes remain after QC filtering "
                    f"(min_cells=3, min_genes=200); shape={adata.shape}. "
                    "The sample is empty or the loaded file is not a valid "
                    "expression matrix."
                )

            adata.var["mt"] = adata.var_names.str.upper().str.startswith("MT-")
            # inplace=False returns (per_cell_df, per_gene_df); we only need cells.
            cell_qc, _ = sc.pp.calculate_qc_metrics(
                adata, qc_vars=["mt"], percent_top=None, inplace=False
            )

            keep = (
                mad_mask(np.log1p(cell_qc["total_counts"]).values)
                & mad_mask(np.log1p(cell_qc["n_genes_by_counts"]).values)
                & iqr_mask(cell_qc["pct_counts_mt"].values, lower=False)
            )
            del adata.var["mt"]
            adata = adata[keep].copy()
            return adata

        if check_raw(adata):
            adata = qc(adata) 

        # --- 5) Provenance metadata ---
        adata.obs["gse_id"] = gse_id
        adata.obs["gsm_id"] = gsm_id
        adata.uns["symbol_ratio"] = symbol_ratio(adata)
        return adata

    def file_paths(self, input_dir: Path, files: list[str]) -> list[Path]:
        """Resolve *files* to absolute paths under *input_dir*."""
        return [Path(input_dir) / f for f in files]

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}()"
