from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from anndata import AnnData

import numpy as np

# var index entries carrying a "GENE__chrXX" suffix
_CHR_SUFFIX = "__chr"

MIN_CELLS = 10
MIN_GENES = 200


class LowQualityAnnDataError(ValueError):
    """Raised when a loaded AnnData is valid but too small to write."""

    def __init__(self, message: str, var_report_rows: list[tuple[str, str, str]] | None = None):
        super().__init__(message)
        self.var_report_rows = var_report_rows or []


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
        skip_cell_qc: bool = False,
    ) -> "AnnData":
        """Standardize a freshly-loaded sample AnnData in place and return it.

        The pipeline:

          1. Gene-axis normalization: convert Ensembl IDs to gene symbols,
             strip ``__chrXX`` suffixes, and de-duplicate var names.
          2. Matrix sanity: coerce X to ``csr_matrix(float32)``, de-duplicate
             obs names, and stash raw counts in ``layers["counts"]``.
          3. Raw-count QC: for integer count matrices, drop low-quality genes /
             cells, MAD/IQR cell outliers, and predicted doublets.
          4. Provenance: record gse_id / gsm_id on obs and ``symbol_ratio`` on
             uns.

        Args:
            adata:        AnnData returned by :meth:`load`.
            gse_id:       Source GSE accession, written to ``obs["gse_id"]``.
            gsm_id:       Source GSM accession, written to ``obs["gsm_id"]``.
            mapping_path: Optional gene2ensembl reference path; defaults to the
                          packaged ``ref/gene2ensembl_human.tsv``.
            skip_cell_qc: Skip cell-level MAD/IQR and Scrublet doublet filters
                          after the basic min_cells/min_genes raw-count filter.
        Returns:
            The same AnnData object (modified in place).
        """
        import scanpy as sc
        import scipy.sparse as sp
        from loader.symbol_utils import symbol_ratio

        def assert_min_shape(adata: sc.AnnData, stage: str) -> None:
            if adata.n_obs < MIN_CELLS or adata.n_vars < MIN_GENES:
                raise LowQualityAnnDataError(
                    "Low-quality AnnData after "
                    f"{stage}: shape={adata.shape}; requires at least "
                    f"{MIN_CELLS} cells and {MIN_GENES} genes",
                    var_report_rows=adata.uns.get("_var_report_rows", []),
                )

        adata = self.preprocess_var(adata, mapping_path=mapping_path)
        adata = self._collapse_duplicate_gene_symbols(adata)
        adata = self._filter_genes_with_ensembl(adata)
        assert_min_shape(adata, "gene filtering")
        adata.uns["_var_report_rows"] = self._build_var_report_rows(adata)

        # --- 2) Basic matrix sanity ---
        if not sp.isspmatrix_csr(adata.X):
            adata.X = sp.csr_matrix(adata.X)
        if adata.X.dtype != "float32":
            adata.X = adata.X.astype("float32")
        adata.obs_names_make_unique()
        adata.layers["counts"] = adata.X.copy()  # preserve raw counts

        # --- 3) Raw-count QC ---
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

        def doublet_mask(adata: sc.AnnData) -> np.ndarray:
            """Run Scrublet per sample and return True for cells to keep."""
            adata.obs["doublet_score"] = np.nan
            adata.obs["predicted_doublet"] = False
            adata.obs["qc_doublet_keep"] = True

            n_prin_comps = min(30, adata.n_obs - 1, adata.n_vars - 1)
            summary = {
                "status": "skipped",
                "method": "scanpy.pp.scrublet",
                "n_cells_before": int(adata.n_obs),
                "n_cells_predicted_doublet": 0,
                "n_prin_comps": int(max(n_prin_comps, 0)),
                "threshold": None,
            }

            if n_prin_comps < 2:
                summary["reason"] = "too_few_cells_or_genes"
                adata.uns["doublet_filter"] = summary
                return np.ones(adata.n_obs, dtype=bool)

            try:
                sc.pp.scrublet(
                    adata,
                    n_prin_comps=n_prin_comps,
                    verbose=False,
                    random_state=0,
                )
            except Exception as exc:  # noqa: BLE001 - one fragile QC step should not abort conversion
                summary["status"] = "error"
                summary["reason"] = str(exc)
                adata.uns["doublet_filter"] = summary
                return np.ones(adata.n_obs, dtype=bool)

            predicted = (
                adata.obs["predicted_doublet"]
                .fillna(False)
                .astype(bool)
                .to_numpy()
            )
            keep = ~predicted
            adata.obs["qc_doublet_keep"] = keep
            summary["status"] = "ok"
            summary["n_cells_predicted_doublet"] = int(predicted.sum())
            summary["n_cells_after"] = int(keep.sum())
            adata.uns["doublet_filter"] = summary
            return keep

        def qc(adata: sc.AnnData) -> sc.AnnData:
            """
            Filter low-quality cells/genes and predicted doublets.
            """
            n_obs_input = int(adata.n_obs)
            n_vars_input = int(adata.n_vars)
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

            if skip_cell_qc:
                adata.obs["qc_cell_keep"] = True
                adata.uns["qc_summary"] = {
                    "skip_cell_qc": True,
                    "n_cells_input": n_obs_input,
                    "n_genes_input": n_vars_input,
                    "n_cells_after_min_genes": int(adata.n_obs),
                    "n_genes_after_min_cells": int(adata.n_vars),
                    "n_cells_dropped_total_counts_mad": 0,
                    "n_cells_dropped_n_genes_mad": 0,
                    "n_cells_dropped_pct_counts_mt_iqr": 0,
                    "n_cells_dropped_doublet": 0,
                    "n_cells_after_qc": int(adata.n_obs),
                }
                adata.uns["doublet_filter"] = {
                    "status": "skipped",
                    "method": "scanpy.pp.scrublet",
                    "reason": "skip_cell_qc",
                    "n_cells_before": int(adata.n_obs),
                    "n_cells_predicted_doublet": 0,
                    "n_cells_after": int(adata.n_obs),
                }
                return adata

            adata.var["mt"] = adata.var_names.str.upper().str.startswith("MT-")
            # inplace=False returns (per_cell_df, per_gene_df); we only need cells.
            cell_qc, _ = sc.pp.calculate_qc_metrics(
                adata, qc_vars=["mt"], percent_top=None, inplace=False
            )

            total_counts_keep = mad_mask(np.log1p(cell_qc["total_counts"]).values)
            n_genes_keep = mad_mask(np.log1p(cell_qc["n_genes_by_counts"]).values)
            mt_keep = iqr_mask(cell_qc["pct_counts_mt"].values, lower=False)
            doublet_keep = doublet_mask(adata)
            keep = (
                total_counts_keep
                & n_genes_keep
                & mt_keep
                & doublet_keep
            )
            adata.obs["qc_total_counts_mad_keep"] = total_counts_keep
            adata.obs["qc_n_genes_mad_keep"] = n_genes_keep
            adata.obs["qc_pct_counts_mt_iqr_keep"] = mt_keep
            adata.obs["qc_cell_keep"] = keep
            adata.uns["qc_summary"] = {
                "skip_cell_qc": False,
                "n_cells_input": n_obs_input,
                "n_genes_input": n_vars_input,
                "n_cells_after_min_genes": int(adata.n_obs),
                "n_genes_after_min_cells": int(adata.n_vars),
                "n_cells_dropped_total_counts_mad": int((~total_counts_keep).sum()),
                "n_cells_dropped_n_genes_mad": int((~n_genes_keep).sum()),
                "n_cells_dropped_pct_counts_mt_iqr": int((~mt_keep).sum()),
                "n_cells_dropped_doublet": int((~doublet_keep).sum()),
                "n_cells_after_qc": int(keep.sum()),
            }
            del adata.var["mt"]
            adata = adata[keep].copy()
            return adata

        if check_raw(adata):
            adata = qc(adata)
            assert_min_shape(adata, "raw-count QC")

        # --- 4) Provenance metadata ---
        adata.obs["gse_id"] = gse_id
        adata.obs["gsm_id"] = gsm_id
        adata.uns["symbol_ratio"] = symbol_ratio(adata)
        return adata

    def preprocess_var(
        self,
        adata: "AnnData",
        mapping_path: str | Path | None = None,
    ) -> "AnnData":
        """Standardize the gene axis only and return the same AnnData object."""

        from loader.symbol_utils import (
            GENE2ENSEMBL_VAR_FIELDS,
            DEFAULT_GENE2ENSEMBL_PATH,
            load_gene2ensembl_ref,
            normalize_feature_id,
            resolve_feature_match,
        )

        ref = load_gene2ensembl_ref(mapping_path or DEFAULT_GENE2ENSEMBL_PATH)

        def _clean(values) -> list[str]:
            return [str(v).strip() for v in values]

        def _format_conversion_type(source: str, steps: list[str], target: str) -> str:
            if steps:
                return f"{source}:{'+'.join(steps)}->{target}"
            return f"{source}->{target}"

        raw_names = _clean(adata.var_names)
        resolved_rows: list[dict[str, str] | None] = []
        gene_symbols: list[str] = []
        gene_features: list[str] = []
        conversion_types: list[str] = []
        lookup_status: list[str] = []
        lookup_source: list[str] = []

        for raw_name in raw_names:
            match = resolve_feature_match(raw_name, ref)
            normalized = normalize_feature_id(raw_name)
            resolved_rows.append(match.row if match.status == "ok" else None)
            lookup_status.append(match.status)
            lookup_source.append(match.source or match.status)

            if match.status == "ok" and match.row is not None:
                symbol = match.row.get("Symbol", "") or normalized
                if match.preserve_feature_name and match.feature_name:
                    gene_symbols.append(match.feature_name)
                    gene_features.append(match.feature_name)
                    conversion_types.append(
                        _format_conversion_type("var_names", match.steps, "compound_feature")
                    )
                else:
                    gene_symbols.append(symbol)
                    gene_features.append(normalized)
                    conversion_types.append(
                        _format_conversion_type("var_names", match.steps, "Symbol")
                    )
            else:
                gene_symbols.append(raw_name)
                gene_features.append(raw_name)
                conversion_types.append(
                    _format_conversion_type("var_names", match.steps, "raw_name")
                )

        adata.var["gene_feature"] = gene_features
        adata.var["Symbol"] = [
            row.get("Symbol", "") if row and row.get("Symbol") else ""
            for row in resolved_rows
        ]
        for out_field in GENE2ENSEMBL_VAR_FIELDS:
            adata.var[out_field] = [
                row.get(out_field, "") if row else ""
                for row in resolved_rows
            ]
        adata.var["lookup_status"] = lookup_status
        adata.var["lookup_source"] = lookup_source
        adata.var.index = gene_symbols
        adata.var.index.name = "gene_symbol"
        adata.uns["var_normalization"] = {
            "source": "var_names",
            "mode": "gene_symbol",
            "field": "",
            "mapping_ratio": (
                sum(1 for status in lookup_status if status == "ok") / len(lookup_status)
                if lookup_status
                else 0.0
            ),
            "regex_ratio": 0.0,
            "n_ambiguous": int(sum(1 for status in lookup_status if status == "ambiguous")),
            "n_miss": int(sum(1 for status in lookup_status if status == "miss")),
        }

        adata.var["raw_name"] = list(map(str, raw_names))
        adata.var["conversion_type"] = conversion_types

        # Drop any var column that collides with the var index name (e.g. a
        # file-provided "gene_symbol" column after the index was renamed to
        # "gene_symbol"): a same-named index and column with different values
        # makes anndata's write_h5ad fail.
        if adata.var.index.name in adata.var.columns:
            adata.var.drop(columns=adata.var.index.name, inplace=True)
        adata.var.index.name = "gene_symbol"
        return adata

    def _collapse_duplicate_gene_symbols(self, adata: "AnnData") -> "AnnData":
        """Collapse duplicate gene symbols by summing counts and joining metadata."""
        import anndata as ad
        import pandas as pd
        import scipy.sparse as sp

        group_values = pd.Index([str(v).strip() for v in adata.var_names])

        if group_values.is_unique:
            return adata

        groups = list(dict.fromkeys(group_values.tolist()))
        group_index = {symbol: i for i, symbol in enumerate(groups)}
        group_ids = np.asarray([group_index[symbol] for symbol in group_values], dtype=np.int32)

        def _join(values: list[object]) -> str:
            items = [str(v) for v in values if not pd.isna(v) and str(v) != ""]
            return ",".join(items)

        group_matrix = sp.csr_matrix(
            (
                np.ones(group_ids.size, dtype=adata.X.dtype),
                (np.arange(group_ids.size, dtype=np.int32), group_ids),
            ),
            shape=(group_ids.size, len(groups)),
            dtype=adata.X.dtype,
        )
        new_X = adata.X @ group_matrix
        new_X = new_X.tocsr() if sp.issparse(new_X) else sp.csr_matrix(new_X)

        rows: list[dict[str, str]] = []
        for group_id, symbol in enumerate(groups):
            idx = np.flatnonzero(group_ids == group_id)
            row = {
                col_name: _join(adata.var.iloc[idx][col_name].tolist())
                for col_name in adata.var.columns
            }
            rows.append(row)

        new_var = pd.DataFrame(rows, index=groups)
        new_var.index.name = adata.var.index.name

        collapsed = ad.AnnData(
            X=new_X,
            obs=adata.obs.copy(),
            var=new_var,
            uns=adata.uns.copy(),
        )
        return collapsed

    def _filter_genes_with_ensembl(self, adata: "AnnData") -> "AnnData":
        """Keep genes resolved to reference rows that carry an Ensembl ID."""
        if "lookup_status" not in adata.var.columns or "Ensembl" not in adata.var.columns:
            raise ValueError(
                "Gene reference columns missing after var preprocessing; "
                "cannot filter genes by Ensembl record"
            )

        def has_token(value: object, token: str) -> bool:
            return token in {part.strip() for part in str(value).split(",")}

        def has_valid_value(value: object) -> bool:
            return any(part.strip() and part.strip() != "-" for part in str(value).split(","))

        lookup_ok = adata.var["lookup_status"].map(lambda value: has_token(value, "ok"))
        has_ensembl = adata.var["Ensembl"].map(has_valid_value)
        keep = lookup_ok & has_ensembl
        adata.uns["ensembl_gene_filter"] = {
            "n_genes_before": int(adata.n_vars),
            "n_genes_after": int(keep.sum()),
            "n_genes_dropped": int((~keep).sum()),
        }
        return adata[:, keep.to_numpy()].copy()

    def _build_var_report_rows(self, adata: "AnnData") -> list[tuple[str, str, str]]:
        """Return unique var-name normalization rows for conversion reporting."""
        raw_names = (
            adata.var["raw_name"].fillna("").astype(str).tolist()
            if "raw_name" in adata.var.columns
            else [""] * adata.n_vars
        )
        conversion_types = (
            adata.var["conversion_type"].fillna("").astype(str).tolist()
            if "conversion_type" in adata.var.columns
            else [""] * adata.n_vars
        )
        rows = {
            (str(var_name), raw_name, conversion_type)
            for var_name, raw_name, conversion_type in zip(
                adata.var_names,
                raw_names,
                conversion_types,
            )
        }
        return sorted(rows)

    def file_paths(self, input_dir: Path, files: list[str]) -> list[Path]:
        """Resolve *files* to absolute paths under *input_dir*."""
        return [Path(input_dir) / f for f in files]

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}()"
