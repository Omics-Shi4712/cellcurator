from __future__ import annotations

import os

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from loader.dense_loader import DenseLoader
from loader.h5ad_loader import H5adLoader
from loader.loader import Loader
from loader.loom_loader import LoomLoader
from loader.tar_zip_loader import TarZipLoader
from loader.tenX_loader import TenXLoader

if TYPE_CHECKING:
    from anndata import AnnData

# Extension patterns, matched against lower-cased filenames (first match wins).
_ARCHIVE_RE = re.compile(r"\.tar(\.gz)?$|\.tgz$|\.zip$")
_MTX_RE = re.compile(r"\.mtx(\.gz)?$")
_H5_RE = re.compile(r"\.(h5|h5ad)(\.gz)?$")
_LOOM_RE = re.compile(r"\.loom(\.gz)?$")
_DENSE_RE = re.compile(r"\.(csv|txt|tsv)(\.(gz|bz2))?$")

mapping_path: str = os.path.join(os.path.dirname(__file__), "../ref", "gene2ensembl_human.tsv")

@dataclass
class GSMJob:
    """One unit of conversion work: all files belonging to a single accession.

    A job groups every supplementary file sharing a leading GSM/GSE accession
    prefix (one sample). :meth:`classify` assigns a :class:`Loader`, then the
    scheduler calls ``loader.load(input_dir, files)`` followed by
    ``loader.preprocess(...)`` to produce one standardized ``<gsm_id>.h5ad``.
    """

    gse_id: str
    gsm_id: str                 # leading accession prefix, e.g. "GSM2779721"
    input_dir: Path             # absolute path to the GSE directory
    files: list[str] = field(default_factory=list)  # names relative to input_dir
    loader: Optional[Loader] = None

    def __post_init__(self) -> None:
        # Accept str paths from JSON schedules / CLI and normalize to Path.
        self.input_dir = Path(self.input_dir)

    def file_paths(self) -> list[Path]:
        """Absolute paths for every file in this job."""
        return [self.input_dir / f for f in self.files]

    def set_loader(self) -> Loader:
        """Pick a loader for this job by inspecting its file extensions.

        First match wins, so order matters: archives are unpacked before their
        inner formats are considered, and the 10x triplet is the fallback when
        no extension matches. The chosen loader is stored on ``self.loader`` and
        returned.

        Returns:
            A :class:`Loader` instance suited to this sample's files, or
            ``None`` when no loader applies.
        """
        lower = [f.lower() for f in self.files]

        if any(_ARCHIVE_RE.search(f) for f in lower):
            loader: Optional[Loader] = TarZipLoader()  # tar/tgz/zip: classify inner contents
        elif any(_MTX_RE.search(f) for f in lower):
            loader = TenXLoader()           # 10x sparse matrix
        elif any(_H5_RE.search(f) for f in lower):
            loader = H5adLoader()           # prebuilt object
        elif any(_LOOM_RE.search(f) for f in lower):
            loader = LoomLoader()           # loom (HDF5) matrix
        elif any(_DENSE_RE.search(f) for f in lower):
            loader = DenseLoader()          # dense table
        else:
            loader = TenXLoader()           # fallback: try the 10x triplet

        self.loader = loader
        return loader

    def loader_data(self, skip_cell_qc: bool = False) -> "AnnData":
        """Load and preprocess the data for this job."""
        loader = self.loader
        if loader is None:
            # set_loader() found no applicable loader. Signal 'todo' rather than
            # crashing on None.load().
            raise NotImplementedError(
                f"No loader for {self.gse_id}/{self.gsm_id}; files={self.files}"
            )
        adata = loader.load(self.input_dir, self.files)
        adata = loader.preprocess(
            adata,
            self.gse_id,
            self.gsm_id,
            mapping_path,
            skip_cell_qc=skip_cell_qc,
        )
        return adata

    def loader_data_var(self) -> "AnnData":
        """Load data and run var-only preprocessing for this job."""
        loader = self.loader
        if loader is None:
            # set_loader() found no applicable loader. Signal 'todo' rather than
            # crashing on None.load().
            raise NotImplementedError(
                f"No loader for {self.gse_id}/{self.gsm_id}; files={self.files}"
            )
        adata = loader.load(self.input_dir, self.files)
        adata = loader.preprocess_var(
            adata,
            mapping_path=mapping_path,
        )
        return adata
