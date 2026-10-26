import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).parent.parent))
from query.geo_query import GEO_Solver
from query.pubmed_query import PubMed_Solver
import settings

_TEST_DIR = Path(__file__).parent.parent / "test"
_GSE_LOG_PATH = _TEST_DIR / "gse_scheduler.log"

PubMed_MAX_WORKERS = settings.PubMed_MAX_WORKERS
GEO_MAX_WORKERS    = settings.GEO_MAX_WORKERS
PUBMED_BATCH_SIZE  = settings.PUBMED_BATCH_SIZE


def _setup_logger(name: str, log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        fh = logging.FileHandler(log_path, mode="w", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    return logger


def load_ids(tsv_path: str | Path, pubmed_id_col: str = "pubmed_id", geo_id_col: str = "gsm_id") -> Tuple[List[str], List[str], List[int]]:
    """Read test_ids.tsv and return (gse_ids, gsm_ids, pubmed_ids)."""
    df = pd.read_csv(tsv_path, sep="\t", dtype=str)
    all_geo_ids: List[str] = df[geo_id_col].dropna().unique().tolist()
    gse_ids = [id for id in all_geo_ids if id.startswith("GSE")]
    gsm_ids = [id for id in all_geo_ids if id.startswith("GSM")]
    # pubmed_id 列可能形如 "35427494/36065294"（/ 分隔的多个 PMID 同属一个样本）。
    # 展开为独立 PMID 后统一去重、排序，保证 int 转换与后续逐条 elink 查询兼容。
    pubmed_ids: List[int] = sorted(
        {
            int(part)
            for cell in df[pubmed_id_col].dropna()
            for part in str(cell).split("/")
            if part.strip()
        }
    )
    return gse_ids, gsm_ids, pubmed_ids, df


def gse_downloader(
    solver: GEO_Solver,
    gse_ids: List[str],
    gsm_ids: List[str],
    pubmed_ids: List[int],
    gse_save_path: Path = _TEST_DIR / "gse_cache.json",
) -> None:
    """Resolve GSE IDs from PubMed/GSM inputs and fetch full GSE SOFT metadata."""
    # print(f"GSE IDs  ({len(gse_ids)})  : {gse_ids}")
    # print(f"GSM IDs  ({len(gsm_ids)})  : {gsm_ids}")
    # print(f"PubMed IDs ({len(pubmed_ids)}): {pubmed_ids}")
    print(f"GSE IDs  ({len(gse_ids)})")
    print(f"GSM IDs  ({len(gsm_ids)})")
    print(f"PubMed IDs ({len(pubmed_ids)})")

    print("\n=== Checking for new IDs to fetch ===")
    new_gsms, new_pmids = solver.get_gsm_pubmed_to_mapping(gsm_ids, [str(p) for p in pubmed_ids])
    print(f"New GSM IDs to fetch: {len(new_gsms)}")
    print(f"New PubMed IDs to fetch: {len(new_pmids)}")

    if new_pmids:
        with ThreadPoolExecutor(max_workers=PubMed_MAX_WORKERS) as pool:
            futures = {pool.submit(solver.fetch_gse_from_pubmed, pmid): pmid for pmid in new_pmids}
            with tqdm(total=len(futures), desc="PubMed → GSE", unit="pmid") as pbar:
                for fut in as_completed(futures):
                    results = fut.result()
                    for gse, _ in results:
                        gse_ids.append(gse)
                    pbar.update(1)
        print(f"  PubMed resolved {len(gse_ids)} GSE IDs so far")

    if new_gsms:
        with ThreadPoolExecutor(max_workers=GEO_MAX_WORKERS) as pool:
            futures = {pool.submit(solver.fetch_gse_from_gsm, gsm): gsm for gsm in new_gsms}
            with tqdm(total=len(futures), desc="GSM → GSE  ", unit="gsm") as pbar:
                for fut in as_completed(futures):
                    for gse, _ in fut.result():
                        gse_ids.append(gse)
                    pbar.update(1)
        print(f"  GSM resolved {len(gse_ids)} GSE IDs so far")

    unique_gse_ids = list(set(gse_ids))
    print(f"  Fetching SOFT for {len(unique_gse_ids)} unique GSE IDs ({len(unique_gse_ids) - len(solver.cache_gse)} not yet cached)")
    with ThreadPoolExecutor(max_workers=GEO_MAX_WORKERS) as pool:
        futures = [pool.submit(solver.get_gse_soft, gse_id) for gse_id in unique_gse_ids]
        with tqdm(total=len(futures), desc="GSE SOFT   ", unit="gse") as pbar:
            for fut in as_completed(futures):
                fut.result()
                pbar.update(1)

    with open(gse_save_path, "w") as f:
        json.dump(solver.cache_gse, f, indent=2)
    print(f"\nSaved {len(solver.cache_gse)} GSE records to {gse_save_path}")

    print("\n=== Final Mapping (pubmed_id ↔ gse_id ↔ gsm_id) ===")
    mapping_df = solver.get_mapping_df()
    print(f"\nTotal rows: {len(mapping_df)}, Unique GSEs: {mapping_df['gse_id'].nunique()}")


def gsm_downloader(
    solver: GEO_Solver,
    gsm_save_path: Path = _TEST_DIR / "gsm_cache.json",
) -> Dict[str, List[str]]:
    """Fetch full GSM SOFT metadata for every GSM listed in the solver's GSE cache."""
    gse_to_gsm = solver.return_gsm_ids()

    all_gsm_ids = list(set(gsm_id for gsm_ids in gse_to_gsm.values() for gsm_id in gsm_ids))
    cached_gsm = len(solver.cache_gsm)
    to_fetch = len([g for g in all_gsm_ids if g not in solver.cache_gsm])
    print(f"  {len(all_gsm_ids)} GSMs across {len(gse_to_gsm)} GSEs  |  {cached_gsm} cached  |  {to_fetch} to fetch")
    with ThreadPoolExecutor(max_workers=GEO_MAX_WORKERS) as pool:
        futures = [pool.submit(solver.get_gsm_soft, gsm_id) for gsm_id in all_gsm_ids]
        with tqdm(total=len(futures), desc="GSM SOFT", unit="gsm") as pbar:
            for fut in as_completed(futures):
                fut.result()
                pbar.update(1)

    print(f"Fetched {len(all_gsm_ids)} GSM records from {len(gse_to_gsm)} GSE entries")

    with open(gsm_save_path, "w") as f:
        json.dump(solver.cache_gsm, f, indent=2)
    print(f"Saved {len(solver.cache_gsm)} GSM records to {gsm_save_path}")

    return gse_to_gsm

def pubmed_downloader(
    solver: GEO_Solver,
    pubmed_cache_path: Optional[Path] = _TEST_DIR / "pubmed_cache.json",
    pubmed_save_path: Path = _TEST_DIR / "pubmed_cache.json",
) -> Dict[str, List[str]]:
    """Fetch full PubMed metadata for every PubMed ID linked in the solver's GSE cache."""
    gse_to_pubmed = solver.return_pubmed_ids()

    all_pmids = list(set(pmid for pmids in gse_to_pubmed.values() for pmid in pmids))
    pubmed_solver = PubMed_Solver(
        pubmed_cache=pubmed_cache_path if pubmed_cache_path and pubmed_cache_path.exists() else None,
        logger=solver.logger,
    )

    cached_before = len(pubmed_solver.pubmed_cache)
    uncached_pmids = [p for p in all_pmids if p not in pubmed_solver.pubmed_cache]
    print(f"  {len(all_pmids)} total PubMed IDs  |  {len(pubmed_solver.pubmed_cache)} cached  |  {len(uncached_pmids)} to fetch")
    fetched_pmids: set[str] = set()
    if uncached_pmids:
        batches = [uncached_pmids[i:i + PUBMED_BATCH_SIZE] for i in range(0, len(uncached_pmids), PUBMED_BATCH_SIZE)]
        with tqdm(total=len(uncached_pmids), desc="PubMed fetch", unit="pmid") as pbar:
            for batch in batches:
                records = pubmed_solver.fetch(batch)
                pubmed_solver.pubmed_cache.update(records)
                fetched_pmids.update(records.keys())
                pbar.update(len(batch))

    attempted_count = len(uncached_pmids)
    success_count = len(fetched_pmids)
    failed_count = attempted_count - success_count
    cached_after = len(pubmed_solver.pubmed_cache)
    print(
        f"PubMed fetch summary: attempted {attempted_count} new PMIDs from {len(gse_to_pubmed)} GSE entries | "
        f"succeeded {success_count} | failed {failed_count} | cache {cached_before} -> {cached_after}"
    )

    with open(pubmed_save_path, "w") as f:
        json.dump(pubmed_solver.pubmed_cache, f, indent=2)
    print(f"Saved {cached_after} PubMed records to {pubmed_save_path}")

    return gse_to_pubmed

def srx_srr_downloader(
    solver: GEO_Solver,
    srx_srr_save_path: Path = _TEST_DIR / "srx_srr_cache.json",
) -> None:
    """Fetch SRX/SRR accessions for every GSM in the solver's GSM cache."""
    all_gsm_ids = list(solver.cache_gsm.keys())
    to_fetch = [g for g in all_gsm_ids if g not in solver.cache_srx_srr]
    print(f"  {len(all_gsm_ids)} GSMs  |  {len(solver.cache_srx_srr)} cached  |  {len(to_fetch)} to fetch")

    with ThreadPoolExecutor(max_workers=PubMed_MAX_WORKERS) as pool:
        futures = [pool.submit(solver.get_srx_srr, gsm) for gsm in to_fetch]
        with tqdm(total=len(futures), desc="SRX/SRR    ", unit="gsm") as pbar:
            for fut in as_completed(futures):
                fut.result()
                pbar.update(1)

    to_save = {gsm: pairs for gsm, pairs in solver.cache_srx_srr.items()
               if all(srr is not None for _, srr in pairs)}
    with open(srx_srr_save_path, "w") as f:
        json.dump(to_save, f, indent=2)
    print(f"Saved {len(to_save)}/{len(solver.cache_srx_srr)} SRX/SRR records to {srx_srr_save_path}")


def main(
    tsv_path: Path = _TEST_DIR / "test_ids.tsv",
    gse_cache_path: Optional[Path] = _TEST_DIR / "gse_cache.json",
    gse_save_path: Path = _TEST_DIR / "gse_cache.json",
    gsm_save_path: Path = _TEST_DIR / "gsm_cache.json",
    pubmed_cache_path: Optional[Path] = _TEST_DIR / "pubmed_cache.json",
    pubmed_save_path: Path = _TEST_DIR / "pubmed_cache.json",
    srx_srr_save_path: Path = _TEST_DIR / "srx_srr_cache.json",
    mapping_save_path: Path = _TEST_DIR / "mapping.csv",
) -> None:
    print("=" * 60)
    print("CellCurator metadata pipeline starting")
    print(f"Input TSV : {tsv_path}")
    print(f"GSE cache : {gse_cache_path or '(live fetch)'}")
    print("=" * 60)

    gse_ids, gsm_ids, pubmed_ids, _ = load_ids(tsv_path)
    print(f"\n[Input] {len(gse_ids)} GSE  |  {len(gsm_ids)} GSM  |  {len(pubmed_ids)} PubMed IDs loaded")

    logger = _setup_logger("geo_solver", _GSE_LOG_PATH)
    solver = GEO_Solver(
        gse_cache_path=gse_cache_path if gse_cache_path and gse_cache_path.exists() else None,
        logger=logger,
    )
    print(f"[Cache]   {len(solver.cache_gse)} GSE records pre-loaded from cache\n")

    print("\n--- Stage 1/4: GSE download ---")
    t0 = time.time()
    gse_downloader(solver, gse_ids, gsm_ids, pubmed_ids, gse_save_path)
    print(f"[Stage 1 done in {time.time()-t0:.1f}s]")

    print("\n--- Stage 2/4: GSM download ---")
    t0 = time.time()
    gsm_downloader(solver, gsm_save_path)
    print(f"[Stage 2 done in {time.time()-t0:.1f}s]")

    print("\n--- Stage 3/4: PubMed download ---")
    t0 = time.time()
    pubmed_downloader(solver, pubmed_cache_path, pubmed_save_path)
    print(f"[Stage 3 done in {time.time()-t0:.1f}s]")

    print("\n--- Stage 4/4: SRX/SRR download ---")
    t0 = time.time()
    srr_srx_downloader(solver, srx_srr_save_path)
    print(f"[Stage 4 done in {time.time()-t0:.1f}s]")

    print("\n=== Final Mapping (pubmed_id ↔ gse_id ↔ gsm_id) ===")
    mapping_df = solver.get_mapping_df()
    mapping_df.to_csv(mapping_save_path, index=False)
    print(f"\nTotal rows: {len(mapping_df)}, Unique GSEs: {mapping_df['gse_id'].nunique()}")

    print("\n" + "=" * 60)
    print("Pipeline complete.")
    print(f"  GSE cache   : {gse_save_path}")
    print(f"  GSM cache   : {gsm_save_path}")
    print(f"  PubMed      : {pubmed_save_path}")
    print(f"  SRX/SRR     : {srx_srr_save_path}")
    print("=" * 60)


if __name__ == "__main__":
    main(tsv_path=_TEST_DIR / "test_ids.tsv", gse_cache_path=_TEST_DIR / "gse_cache.json")
