from __future__ import annotations

import re
import tarfile
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from loader.loader import Loader

if TYPE_CHECKING:
    from anndata import AnnData

_TAR_RE = re.compile(r"\.tar(\.gz)?$|\.tgz$", re.IGNORECASE)
_ZIP_RE = re.compile(r"\.zip$", re.IGNORECASE)
_ARCHIVE_RE = re.compile(r"\.tar(\.gz)?$|\.tgz$|\.zip$", re.IGNORECASE)
_MTX_RE = re.compile(r"\.mtx(\.gz)?$", re.IGNORECASE)
_H5_RE = re.compile(r"\.(h5|h5ad)$", re.IGNORECASE)
_DENSE_RE = re.compile(
    r"\.(csv|csv\.gz|csv\.bz2|txt|txt\.gz|txt\.bz2|tsv|tsv\.gz|tsv\.bz2)$",
    re.IGNORECASE,
)


def _classify_inner(files: list[str]) -> Loader | None:
    """Pick a loader for an archive's extracted contents (mtx > h5 > dense)."""
    from loader.dense_loader import DenseLoader
    from loader.h5ad_loader import H5adLoader
    from loader.tenX_loader import TenXLoader

    if any(_MTX_RE.search(f) for f in files):
        return TenXLoader()
    if any(_H5_RE.search(f) for f in files):
        return H5adLoader()
    if any(_DENSE_RE.search(f) for f in files):
        return DenseLoader()
    return None


def _find_data_dir(root: Path) -> tuple[Path, list[str]]:
    """Return the extracted directory holding the most files and its filenames."""
    all_files = [p for p in root.rglob("*") if p.is_file()]
    if not all_files:
        return root, []
    best = Counter(p.parent for p in all_files).most_common(1)[0][0]
    return best, [p.name for p in all_files if p.parent == best]


def _extract(archive: Path, dest: str) -> None:
    """Extract a tar/tgz or zip archive into ``dest``."""
    if _ZIP_RE.search(archive.name):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        with tarfile.open(archive) as tf:
            tf.extractall(dest)


class TarZipLoader(Loader):
    """Loader for tar/tgz/zip archives: extract, then classify and load inner files."""

    def load(self, input_dir: Path, files: list[str]) -> "AnnData":
        archive = next(f for f in files if _ARCHIVE_RE.search(f))
        with tempfile.TemporaryDirectory() as tmp:
            _extract(input_dir / archive, tmp)
            data_dir, inner = _find_data_dir(Path(tmp))
            sub = _classify_inner(inner)
            if sub is None:
                raise ValueError(f"Cannot classify contents of {archive}: {inner}")
            return sub.load(data_dir, inner)
