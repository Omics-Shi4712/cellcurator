from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from loader.loader import Loader

if TYPE_CHECKING:
    from anndata import AnnData

# A .loom file (HDF5 under the hood), optionally gzip-wrapped by the GEO
# uploader. Matched against the lower-cased filename.
_LOOM_RE = re.compile(r"\.loom(\.gz)?$")

# Loom spec: row attrs commonly carry the gene name under one of these keys,
# col attrs the cell barcode. First match wins.
_GENE_KEYS = ("Gene", "gene", "GeneName", "gene_name", "var_names", "Accession")
_CELL_KEYS = ("CellID", "cell_id", "CellId", "Barcode", "barcode", "obs_names")


def _decode(values):
    """Decode HDF5 byte strings to ``str``; pass other dtypes through."""
    import numpy as np

    arr = np.asarray(values)
    if arr.dtype.kind in ("S", "O"):
        return np.array(
            [v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v) for v in arr]
        )
    return arr


def _pick_axis_names(attrs, keys: tuple[str, ...], fallback_n: int, prefix: str):
    """Pick an axis label vector from a loom attr group.

    Tries each name in *keys* in order; falls back to ``<prefix>0..N`` when none
    of the expected attributes are present.
    """
    import numpy as np

    for key in keys:
        if key in attrs:
            return _decode(attrs[key][:]).astype(str)
    return np.array([f"{prefix}{i}" for i in range(fallback_n)], dtype=str)


class LoomLoader(Loader):
    """Loader for .loom files (optionally gzip-compressed).

    Loom stores the main matrix as genes x cells in ``/matrix``, with gene names
    under ``/row_attrs`` and cell barcodes under ``/col_attrs``. ``loompy`` is
    not a dependency, so the HDF5 layout is read directly with ``h5py`` and
    transposed to the cells x genes (obs x var) orientation the pipeline expects.
    Any remaining row/col attributes are carried onto ``var`` / ``obs``.
    """

    def load(self, input_dir: Path, files: list[str]) -> "AnnData":
        import gzip
        import shutil
        import tempfile

        import anndata as ad
        import h5py
        import numpy as np
        import scipy.sparse as sp

        if not files:
            raise ValueError("LoomLoader requires at least one file")

        # A job's file group may include companions; pick the actual .loom rather
        # than blindly trusting files[0].
        loom_file = next((f for f in files if _LOOM_RE.search(f.lower())), files[0])
        src = input_dir / loom_file

        # h5py cannot read a gzip-wrapped HDF5; decompress to a temp file first.
        tmp_path = None
        if loom_file.lower().endswith(".gz"):
            with tempfile.NamedTemporaryFile(suffix=".loom", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            with gzip.open(src, "rb") as fin, open(tmp_path, "wb") as fout:
                shutil.copyfileobj(fin, fout)
            path = str(tmp_path)
        else:
            path = str(src)

        try:
            with h5py.File(path, "r") as f:
                if "matrix" not in f:
                    raise ValueError(f"{loom_file} has no /matrix dataset; not a loom file")

                # matrix is genes x cells; transpose to cells x genes.
                matrix = f["matrix"][:]
                X = sp.csr_matrix(np.asarray(matrix).T, dtype="float32")

                row_attrs = f["row_attrs"] if "row_attrs" in f else {}
                col_attrs = f["col_attrs"] if "col_attrs" in f else {}

                var_names = _pick_axis_names(row_attrs, _GENE_KEYS, X.shape[1], "gene_")
                obs_names = _pick_axis_names(col_attrs, _CELL_KEYS, X.shape[0], "cell_")

                adata = ad.AnnData(X=X)
                adata.var_names = var_names.astype(str)
                adata.obs_names = obs_names.astype(str)

                # Carry remaining 1-D attributes onto the matching axis frame.
                for key in row_attrs:
                    vals = _decode(row_attrs[key][:])
                    if vals.ndim == 1 and vals.shape[0] == adata.n_vars:
                        adata.var[key] = vals
                for key in col_attrs:
                    vals = _decode(col_attrs[key][:])
                    if vals.ndim == 1 and vals.shape[0] == adata.n_obs:
                        adata.obs[key] = vals

            return adata
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
