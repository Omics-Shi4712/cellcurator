from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from loader.loader import Loader

if TYPE_CHECKING:
    from anndata import AnnData

# A real HDF5 object file (10x .h5 or AnnData .h5ad), optionally gzip-wrapped by
# the GEO uploader. Matched against the lower-cased filename.
_H5_RE = re.compile(r"\.(h5|h5ad)(\.gz)?$")


class H5adLoader(Loader):
    """Loader for prebuilt .h5 / .h5ad objects (optionally gzip-compressed)."""

    def load(self, input_dir: Path, files: list[str]) -> "AnnData":
        import gzip
        import shutil
        import tempfile

        import scanpy as sc

        if not files:
            raise ValueError("H5adLoader requires at least one file")

        # A job's file group may include non-HDF5 companions (e.g. a *_fbc.csv.gz
        # alongside the matrix .h5) that can sort ahead of the real object, so
        # pick the actual .h5/.h5ad rather than blindly trusting files[0].
        h5_file = next((f for f in files if _H5_RE.search(f.lower())), files[0])
        src = input_dir / h5_file

        # scanpy/h5py cannot read a gzip-wrapped HDF5; decompress to a temp file.
        tmp_path = None
        if h5_file.lower().endswith(".gz"):
            suffix = ".h5ad" if ".h5ad" in h5_file.lower() else ".h5"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp_path = Path(tmp.name)
            with gzip.open(src, "rb") as fin, open(tmp_path, "wb") as fout:
                shutil.copyfileobj(fin, fout)
            path = str(tmp_path)
        else:
            path = str(src)

        try:
            try:
                return sc.read_h5ad(path)
            except (TypeError, OSError):
                return sc.read_10x_h5(path)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
