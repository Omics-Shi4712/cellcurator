from __future__ import annotations

# =====================================================================
# Default per-loader test set + a small benchmark harness.
#   conda run -n cellcurator python conversion/benchmark.py
#   or one loader:  python conversion/benchmark.py TenXLoader
#
# Five real (gse_id, gsm_id) samples per loader type, picked from the
# cancer_sup corpus by GSMJob.set_loader(). Use these to time each loader
# (and spot-check shapes) once the loaders' load() bodies are implemented.
# Jobs run in parallel across a process pool (loading is CPU/IO heavy).
# =====================================================================
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scheduler import group_files, scan_gse_files
from loader import GSMJob

DEFAULT_INPUT_DIR = "/gpfs/hybrid/data/public/data_4712/cancer_sup"
DEFAULT_WORKERS = 8

# (gse_id, gsm_id) pairs grouped by the loader GSMJob.set_loader() assigns.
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


def build_test_jobs(
    loader_name: str | None = None,
    input_dir: str | Path = DEFAULT_INPUT_DIR,
) -> list[GSMJob]:
    """Build GSMJobs for the default test samples (optionally one loader only).

    File lists are resolved live from *input_dir* so the jobs carry the same
    files the real pipeline would see. Samples whose GSE directory is missing
    or whose accession prefix has no files are skipped with a warning.
    """
    input_dir = Path(input_dir)
    wanted = (
        {loader_name: DEFAULT_TEST_SAMPLES[loader_name]}
        if loader_name
        else DEFAULT_TEST_SAMPLES
    )

    jobs: list[GSMJob] = []
    for name, pairs in wanted.items():
        for gse_id, gsm_id in pairs:
            gse_dir = input_dir / gse_id
            if not gse_dir.is_dir():
                print(f"[skip] {gse_id}/{gsm_id}: GSE dir missing")
                continue
            files = sorted(
                f.name for f in gse_dir.iterdir()
                if f.is_file() and f.name.startswith(gsm_id)
            )
            if not files:
                print(f"[skip] {gse_id}/{gsm_id}: no files with that prefix")
                continue
            job = GSMJob(gse_id, gsm_id, gse_dir, files)
            job.set_loader()
            if job.loader.__class__.__name__ != name:
                print(
                    f"[warn] {gse_id}/{gsm_id}: classified as "
                    f"{job.loader.__class__.__name__}, expected {name}"
                )
            jobs.append(job)
    return jobs


def _load_one(job: GSMJob) -> dict:
    """Worker: load one job in its own process and return a summary.

    AnnData objects are expensive to pickle back, so everything needed for the
    report (shape, timing, first names, status) is extracted here.
    """
    name = job.loader.__class__.__name__
    t0 = time.perf_counter()
    result = {"name": name, "gse_id": job.gse_id, "gsm_id": job.gsm_id}
    try:
        adata = job.loader.load(job.input_dir, job.files)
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


def benchmark(loader_name: str | None = None, workers: int = DEFAULT_WORKERS) -> None:
    """Load every default test sample in parallel; report timing / shape / names."""
    jobs = build_test_jobs(loader_name)
    workers = max(1, min(workers, len(jobs)))
    print(f"\n[benchmark] {len(jobs)} sample(s), {workers} worker(s)\n")

    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_load_one, job): job for job in jobs}
        for fut in as_completed(futures):
            _print_result(fut.result())


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else None
    if target and target not in DEFAULT_TEST_SAMPLES:
        print(f"unknown loader {target!r}; choose from {list(DEFAULT_TEST_SAMPLES)}")
        sys.exit(1)
    benchmark(target)
