# =====================================================================
# Step 1: read the downloaded files under a given directory
#   conversion/collector.py
# =====================================================================
from __future__ import annotations

import csv
import re
import sys
import tarfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import settings
from loader import LowQualityAnnDataError

# Bookkeeping artifacts, not data files
SKIP_FILES = {"DOWNLOAD_COMPLETE", ".pending", ".pending.lock"}

# Ancillary file suffixes to drop from groups: local bookkeeping markers plus
# the non-expression supplementary formats configured in settings.SKIP_SUFFIXES
# (BigWig, gene annotation, R objects, ...). Lower-cased for endswith matching.
SKIP_SUFFIXES = tuple(
    sfx for sfx in (".pending", ".pending.lock", *settings.SKIP_SUFFIXES)
)

# Filename substrings marking non-expression companion files (VDJ contig
# annotations, clonotypes, per-cell mutation tables, ...). Matched against the
# lower-cased name with any trailing ".gz" removed. See settings.SKIP_NAME_PATTERNS.
SKIP_NAME_PATTERNS = tuple(p.lower() for p in getattr(settings, "SKIP_NAME_PATTERNS", {}))

# Leading GSM/GSE accession used as the grouping prefix (one sample per group)
ACCESSION_RE = re.compile(r"^(GS[EM]\d+)", re.IGNORECASE)

# GEO series-level archive bundling all per-GSM supplementary files, e.g.
# GSE123456_RAW.tar. Extracted in place before scanning so the inner GSM files
# become visible to group_files().
RAW_TAR_RE = re.compile(r"^GSE\d+_RAW\.tar$", re.IGNORECASE)

# Marker dropped after a RAW tar is fully extracted, so re-runs skip extraction.
# Hidden (leading dot) so it is excluded by the scan's hidden-file filter.
EXTRACT_MARKER = ".raw_tar_extracted"


def _is_within(base: Path, target: Path) -> bool:
    """Return True if target resolves to a path inside base (no traversal)."""
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def extract_raw_tars(subdir: Path) -> None:
    """Extract any GSE*_RAW.tar archives in a GSE directory, in place.

    Each archive's members are extracted directly into ``subdir`` so the
    per-GSM supplementary files inside become visible to the normal file scan.
    Extraction is idempotent: after a tar is fully extracted an
    ``<tar>.raw_tar_extracted`` marker is written and the archive is skipped on
    later runs. Members with unsafe paths (absolute or ``..`` traversal) are
    skipped defensively.

    Args:
        subdir: A single GSE directory that may contain one or more RAW tars.
    """
    for tar_path in sorted(subdir.iterdir()):
        if not tar_path.is_file() or not RAW_TAR_RE.match(tar_path.name):
            continue
        marker = subdir / (EXTRACT_MARKER + "." + tar_path.name)
        if marker.exists():
            continue
        with tarfile.open(tar_path) as tar:
            safe = [m for m in tar.getmembers() if _is_within(subdir, subdir / m.name)]
            skipped = len(tar.getmembers()) - len(safe)
            if skipped:
                print(f"Warning: {subdir.name}/{tar_path.name} — skip {skipped} unsafe member(s)")
            tar.extractall(subdir, members=safe)
        marker.write_text("")
        print(f"Extracted {subdir.name}/{tar_path.name} ({len(safe)} members)")


def load_expected_files(suppl_links: str | Path | None) -> dict[str, set[str]]:
    """Parse suppl_links.csv and return gse_id -> {supplementary filenames}.

    Only rows with a non-empty downloadable URL are included. Returns an empty
    dict when suppl_links is None or the file is missing; in that case scan_gse_files
    applies no download-manifest filtering (keeps every GSE directory).

    Args:
        suppl_links: Path to download_links.csv with columns such as
                     gse_id, gsm_id, source_url, file_url.

    Returns:
        dict[gse_id -> set(filename)]; empty dict when no manifest is given.
    """
    mapping: dict[str, set[str]] = defaultdict(set)
    if suppl_links is None:
        return mapping
    path = Path(suppl_links)
    if not path.exists():
        return mapping
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            gse = row.get("gse_id", "").strip()
            url = (
                row.get("file_url", "")
                or row.get("url", "")
                or row.get("source_url", "")
            ).strip()
            fname = Path(url).name
            if gse and fname:
                mapping[gse].add(fname)
    return mapping


def scan_gse_files(
    input_dir: str | Path,
    suppl_links: str | Path | None = None,
    skip_gse_tar: bool = True,
) -> dict[str, list[str]]:
    """Scan GSE subdirectories under input_dir and return their data files.

    A directory is included only when:
      1. It has a ``DOWNLOAD_COMPLETE`` marker (download finished);
      2. If suppl_links is given, the GSE and filename must appear in that
         manifest (otherwise it is skipped).

    Args:
        input_dir:   Root directory with one subdirectory per GSE.
        suppl_links: Optional download_links.csv; when given, only files listed
                     in the manifest are kept.

    Returns:
        dict[gse_id -> sorted list of filenames] (names, not full paths).
        Bookkeeping files (DOWNLOAD_COMPLETE, .pending*) and hidden files are
        excluded.
    """
    root = Path(input_dir)
    expected = load_expected_files(suppl_links)
    result: dict[str, list[str]] = {}

    for subdir in sorted(root.iterdir()):
        if not subdir.is_dir():
            continue
        if expected and subdir.name not in expected:
            continue
        if not (subdir / "DOWNLOAD_COMPLETE").exists():
            print(f"Warning: skip {subdir.name} — download incomplete (no DOWNLOAD_COMPLETE)")
            continue

        # Extract any GSE*_RAW.tar bundles in place so the per-GSM files inside
        # are visible to the scan below (idempotent via .raw_tar_extracted marker).
        if not skip_gse_tar:
            extract_raw_tars(subdir)

        files = sorted(
            f.name
            for f in subdir.iterdir()
            if f.is_file()
            and f.name not in SKIP_FILES
            and not f.name.startswith(".")
            and not RAW_TAR_RE.match(f.name)
            and (not expected or f.name in expected[subdir.name])
        )
        result[subdir.name] = files

    return result

def group_files(files: list[str]) -> dict[str, list[str]]:
    """Group one GSE directory's flat file list by GSM/GSE accession prefix.

    Each group is one sample (one unit of conversion work). Files whose suffix
    matches SKIP_SUFFIXES are dropped as ancillary (checksums, logs). A trailing
    ``.gz`` is stripped before the match so compressed ancillary files (e.g.
    ``.xls.gz``) are recognised by their real suffix. Files with no recognisable
    accession prefix are collected under ``"__ungrouped__"``.

    Args:
        files: Flat list of filenames (as returned by scan_gse_files).

    Returns:
        dict[prefix -> sorted list of filenames], iterated in sorted-key order.
    """
    groups: dict[str, list[str]] = defaultdict(list)
    for fname in files:
        # Strip a trailing ".gz" before the skip check so compressed ancillary
        # files (e.g. ".xls.gz", ".xlsx.gz") are matched by their real suffix
        # in SKIP_SUFFIXES, not just the bare ".gz".
        lower = fname.lower()
        stem = lower[:-3] if lower.endswith(".gz") else lower
        if lower.endswith(SKIP_SUFFIXES) or stem.endswith(SKIP_SUFFIXES):
            continue
        # Drop non-expression companion files (VDJ contigs, clonotypes, mutation
        # tables) identified by a substring in their name.
        if any(pat in stem for pat in SKIP_NAME_PATTERNS):
            continue
        m = ACCESSION_RE.match(fname)
        key = m.group(1) if m else "__ungrouped__"
        groups[key].append(fname)
    return {k: sorted(v) for k, v in sorted(groups.items())}


def load_one(job: GSMJob) -> dict:
    """Worker: load one job in its own process and return a summary.

    AnnData objects are expensive to pickle back, so everything needed for the
    report (shape, timing, first names, status) is extracted here.
    """
    name = job.loader.__class__.__name__
    t0 = time.perf_counter()
    result = {"name": name, "gse_id": job.gse_id, "gsm_id": job.gsm_id}
    try:
        adata = job.loader_data()
        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "ok"
        result["shape"] = tuple(adata.shape)
        result["obs_names"] = list(map(str, adata.obs_names[:5]))
        result["var_names"] = list(map(str, adata.var_names[:5]))
    except NotImplementedError:
        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "todo"
    except Exception as e:  # noqa: BLE001 - one bad sample shouldn't stop the run
        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "err"
        result["error"] = str(e)
    return result


def build_jobs(
    input_dir: str | Path,
    suppl_links: str | Path | None = None,
    skip_gse_level: bool = True,
    skip_gse_tar: bool = True,
) -> list["GSMJob"]:
    """Scan *input_dir*, group files per sample, and build one GSMJob each.

    Reuses :func:`scan_gse_files` (download-complete + manifest filtering) and
    :func:`group_files` (accession-prefix grouping), then attaches a Loader to
    every group via ``GSMJob.set_loader()``.

    Args:
        input_dir:      Root directory with one subdirectory per GSE.
        suppl_links:    Optional download_links.csv manifest; when given, only
                        GSEs listed there are kept.
        skip_gse_level: Drop GSE-level groups (series-wide supplementary files
                        whose prefix starts with "GSE"); keep only per-GSM data.

    Returns:
        A list of GSMJob, each with ``loader`` already assigned.
    """
    from loader import GSMJob

    root = Path(input_dir)
    gse_files = scan_gse_files(root, suppl_links, skip_gse_tar)

    jobs: list[GSMJob] = []
    for gse_id, files in gse_files.items():
        for prefix, grouped in group_files(files).items():
            if prefix == "__ungrouped__":
                continue
            if skip_gse_level and prefix.upper().startswith("GSE"):
                continue
            job = GSMJob(gse_id, prefix, root / gse_id, grouped)
            job.set_loader()
            jobs.append(job)
    return jobs


def convert_one(
    job: "GSMJob",
    output_dir: str | Path,
    overwrite: bool = False,
    skip_cell_qc: bool = False,
) -> dict:
    """Worker: load+preprocess one job and write ``<output_dir>/<gse>/<gsm>.h5ad``.

    Mirrors :func:`load_one`'s status/timing summary contract so results can be
    reported uniformly, but additionally persists the standardized AnnData.

    Returns a summary dict with ``status`` in {ok, skip, todo, err} plus shape,
    symbol_ratio, output path, and elapsed seconds.
    """
    name = job.loader.__class__.__name__
    t0 = time.perf_counter()
    out_path = Path(output_dir) / job.gse_id / f"{job.gsm_id}.h5ad"
    result = {
        "name": name,
        "gse_id": job.gse_id,
        "gsm_id": job.gsm_id,
        "path": str(out_path),
    }
    # Each worker is a fresh process; quiet scanpy/anndata warnings here too.
    import warnings
    warnings.filterwarnings("ignore")
    try:
        import scanpy as _sc
        _sc.settings.verbosity = 0
    except Exception:  # noqa: BLE001
        pass
    try:
        if out_path.exists() and not overwrite:
            result["status"] = "skip"
            result["reason"] = "exists"
            result["elapsed"] = time.perf_counter() - t0
            return result

        adata = job.loader_data(skip_cell_qc=skip_cell_qc)  # load() + preprocess(gse_id, gsm_id)
        result["var_report_rows"] = adata.uns.pop("_var_report_rows", [])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        adata.write_h5ad(out_path)

        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "ok"
        result["shape"] = tuple(adata.shape)
        result["symbol_ratio"] = float(adata.uns.get("symbol_ratio", float("nan")))
        result["obs_names"] = list(map(str, adata.obs_names[:5]))
        result["var_names"] = list(map(str, adata.var_names[:5]))
    except NotImplementedError:
        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "todo"
    except LowQualityAnnDataError as e:
        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "skip"
        result["reason"] = "low_quality"
        result["error"] = str(e)
        result["var_report_rows"] = e.var_report_rows
    except Exception as e:  # noqa: BLE001 - one bad sample shouldn't stop the run
        result["elapsed"] = time.perf_counter() - t0
        result["status"] = "err"
        result["error"] = str(e)
    return result


if __name__ == "__main__":
    # DEFAULT_INPUT_DIR = "/gpfs/hybrid/data/public/data_4712/cancer_sup"
    # DEFAULT_SUPPL_LINKS = "/gpfs/hybrid/data/public/data_4712/cancer_sup/suppl_links.csv"
    # input_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_INPUT_DIR
    # suppl_links = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_SUPPL_LINKS

    # print(f"[scan] input_dir = {input_dir}")
    # print(f"[scan] suppl_links = {suppl_links}")

    # gse_files = scan_gse_files(input_dir, suppl_links)
    # gse_files = dict(list(gse_files.items()))  # cap to first 30 GSE dirs

    # total_files = sum(len(v) for v in gse_files.values())
    # print(f"[scan] {len(gse_files)} GSE directories, {total_files} data files total\n")

    # --- Fixed benchmark: curated (gse_id, gsm_id) samples per loader type,
    #     used to test code performance / correctness across every loader path.
    DEFAULT_INPUT_DIR = "/gpfs/hybrid/data/public/data_4712/cancer_sup"
    input_dir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_INPUT_DIR

    DEFAULT_TEST_SAMPLES: dict[str, list[tuple[str, str]]] = {
        "DenseLoader": [
            ("GSE123902", "GSM3516662"),
            ("GSE123902", "GSM3516663"),
            ("GSE123902", "GSM3516664"),
            ("GSE123902", "GSM3516665"),
            ("GSE123902", "GSM3516666"),
        ],
        "H5adLoader": [
            ("GSE135564", "GSM4017198"),
            ("GSE135564", "GSM4017199"),
            ("GSE138433", "GSM4107899"),
            ("GSE138433", "GSM4107900"),
            ("GSE138433", "GSM4107901"),
        ],
        "TarZipLoader": [
            ("GSE140312", "GSM4159164"),
            ("GSE140312", "GSM4159165"),
            ("GSE143317", "GSM4257051"),
            ("GSE143317", "GSM4257052"),
            ("GSE154392", "GSM4670320"),
        ],
        "TenXLoader": [
            ("GSE107747", "GSM2877959"),
            ("GSE107747", "GSM2877960"),
            ("GSE113660", "GSM3110765"),
            ("GSE122703", "GSM3478791"),
            ("GSE122703", "GSM3478792"),
        ],
    }

    print(f"[scan] input_dir = {input_dir}")

    # Restrict the per-GSE file scan to only the GSMs named in the benchmark, so
    # the downstream grouping/job pipeline runs on exactly these samples.
    wanted_gsms: dict[str, set[str]] = defaultdict(set)
    for _samples in DEFAULT_TEST_SAMPLES.values():
        for _gse, _gsm in _samples:
            wanted_gsms[_gse].add(_gsm)

    root = Path(input_dir)
    gse_files: dict[str, list[str]] = {}
    for gse_id, keep_gsms in wanted_gsms.items():
        gse_dir = root / gse_id
        if not gse_dir.is_dir():
            print(f"Warning: skip {gse_id} — directory not found")
            continue
        gse_files[gse_id] = sorted(
            f.name
            for f in gse_dir.iterdir()
            if f.is_file()
            and f.name not in SKIP_FILES
            and not f.name.startswith(".")
            and ACCESSION_RE.match(f.name)
            and ACCESSION_RE.match(f.name).group(1) in keep_gsms
        )

    total_files = sum(len(v) for v in gse_files.values())
    print(f"[scan] {len(gse_files)} GSE directories, {total_files} data files total\n")

    # Group every GSE's files by accession prefix (one group == one sample)
    all_groups: dict[tuple[str, str], list[str]] = {}
    ungrouped: dict[str, list[str]] = {}
    for gse_id, files in gse_files.items():
        for prefix, grouped in group_files(files).items():
            if prefix == "__ungrouped__":
                ungrouped[gse_id] = grouped
                continue
            all_groups[(gse_id, prefix)] = grouped

    ## print the "__ungrouped__" groups
    n_ungrouped_files = sum(len(v) for v in ungrouped.values())
    print(
        f"[group] {len(all_groups)} sample group(s); "
        f"{n_ungrouped_files} file(s) with no accession prefix "
        f"across {len(ungrouped)} GSE(s)"
    )
    for gse_id, files in sorted(ungrouped.items()):
        print(f"  [__ungrouped__] {gse_id}: {len(files)} file(s)")
        for f in files[:4]:
            print(f"      - {f}")
        if len(files) > 4:
            print(f"      ... (+{len(files) - 4} more)")
    print()

    ## import gsm_job and set loader
    from loader import GSMJob

    # Skip GSE-level groups (prefix starts with "GSE"): these are series-wide
    # supplementary files, not per-sample data. Set False to also build jobs
    # for them.
    skip_gse_level = True

    jobs: list[GSMJob] = []
    skipped_gse = 0
    for (gse_id, prefix), grouped in all_groups.items():
        if skip_gse_level and prefix.upper().startswith("GSE"):
            skipped_gse += 1
            continue
        job = GSMJob(gse_id, prefix, Path(input_dir) / gse_id, grouped)
        job.set_loader()  # picks a Loader from file extensions, stores on job.loader
        jobs.append(job)

    if skip_gse_level and skipped_gse:
        print(f"[jobs] skipped {skipped_gse} GSE-level group(s)")

    def _print_result(r: dict) -> None:
        name, gse, gsm = r["name"], r["gse_id"], r["gsm_id"]
        if r["status"] == "ok":
            print(f"[ok]  {name:11} {gse}/{gsm}  "
                f"shape={r['shape']}  time={r['elapsed']:.2f}s")
            print(f"      obs[:5] = {r['obs_names']}")
            print(f"      var[:5] = {r['var_names']}")
        elif r["status"] == "todo":
            print(f"[todo] {name:11} {gse}/{gsm}  load() not implemented")
        else:
            print(f"[err] {name:11} {gse}/{gsm}  {r['error']} ({r['elapsed']:.2f}s)")
    
    with ProcessPoolExecutor(max_workers=settings.CPU_MAX_WORKERS) as pool:
        futures = {pool.submit(load_one, job): job for job in jobs}
        for fut in as_completed(futures):
            _print_result(fut.result())
