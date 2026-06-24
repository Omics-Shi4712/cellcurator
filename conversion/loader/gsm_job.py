from __future__ import annotations

import os

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from loader.dense_loader import DenseLoader
from loader.h5ad_loader import H5adLoader
from loader.loader import Loader
from loader.tar_loader import TarLoader
from loader.tenX_loader import TenXLoader

# Extension patterns, matched against lower-cased filenames (first match wins).
_TAR_RE = re.compile(r"\.tar(\.gz)?$|\.tgz$")
_ZIP_RE = re.compile(r"\.zip$")
_MTX_RE = re.compile(r"\.mtx(\.gz)?$")
_H5_RE = re.compile(r"\.(h5|h5ad)(\.gz)?$")
_DENSE_RE = re.compile(r"\.(csv|txt|tsv)(\.gz)?$")

mapping_path: str = os.path.join(os.path.dirname(__file__), "../ref", "ensembl_mapping.json")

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
            ``None`` when the sample should be skipped (e.g. an unsupported
            ``.zip`` archive).
        """
        lower = [f.lower() for f in self.files]

        if any(_ZIP_RE.search(f) for f in lower):
            # .zip archives are not handled yet — skip so the sample is reported
            # as 'todo' (see loader_data) instead of misrouting to TenXLoader and
            # failing with "Did not find file matrix.mtx.gz".
            loader: Optional[Loader] = None
        elif any(_TAR_RE.search(f) for f in lower):
            loader = TarLoader()            # archive first, classify inner contents
        elif any(_MTX_RE.search(f) for f in lower):
            loader = TenXLoader()           # 10x sparse matrix
        elif any(_H5_RE.search(f) for f in lower):
            loader = H5adLoader()           # prebuilt object
        elif any(_DENSE_RE.search(f) for f in lower):
            loader = DenseLoader()          # dense table
        else:
            loader = TenXLoader()           # fallback: try the 10x triplet

        self.loader = loader
        return loader

    def loader_data(self) -> sc.AnnData:
        """Load and preprocess the data for this job."""
        loader = self.loader
        if loader is None:
            # set_loader() chose to skip this sample (e.g. an unsupported .zip
            # archive). Signal 'todo' rather than crashing on None.load().
            raise NotImplementedError(
                f"No loader for {self.gse_id}/{self.gsm_id}; files={self.files}"
            )
        adata = loader.load(self.input_dir, self.files)
        adata = loader.preprocess(adata, self.gse_id, self.gsm_id, mapping_path)
        return adata

