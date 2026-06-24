import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import pandas as pd
from tqdm import tqdm

sys.path.insert(0, str(Path(__file__).parent.parent))
from extraction.extractor import Extractor, CachePaths
from extraction.llm_utils import LLMCaller, LLMCache
from query.scheduler import _setup_logger
import settings

_ROOT = Path(__file__).parent.parent


def main(
    project_dir: Path,
    columns_yaml: Path,
    caller: LLMCaller,
    extractor: Extractor,
    mapping_df: pd.DataFrame,
) -> pd.DataFrame:
    print(f"GSE: {len(extractor.geo.cache_gse)}  GSM: {len(extractor.geo.cache_gsm)}  PubMed: {len(extractor.pubmed.pubmed_cache)}")
    print(f"Columns: {[c.key for c in extractor.schema.columns]}")
    print(f"Extracting {len(mapping_df)} samples with {settings.LLM_MAX_WORKERS} workers")

    samples = list(mapping_df.itertuples(index=False))

    def _extract(row):
        try:
            result = extractor.extract(
                gsm_id=row.gsm_id,
                gse_id=row.gse_id,
                pubmed_id=row.pubmed_id,
                row_context=row._asdict(),
                col_prompts=extractor.col_prompts,
            )
            empty = [k for k, v in result.items() if not v]
            if empty:
                extractor.logger.warning(f"GSM={row.gsm_id}: empty fields {empty}")
            else:
                extractor.logger.info(f"GSM={row.gsm_id}: OK")
            return result
        except Exception as e:
            print(f"GSM={row.gsm_id}: failed — {e}")
            return {}

    with ThreadPoolExecutor(max_workers=settings.LLM_MAX_WORKERS) as pool:
        futures = {pool.submit(_extract, row): i for i, row in enumerate(samples)}
        rows = [None] * len(samples)
        with tqdm(total=len(samples), desc="Extracting", unit="gsm") as pbar:
            for fut in as_completed(futures):
                rows[futures[fut]] = fut.result()
                pbar.update(1)

    result_df = pd.DataFrame(rows)
    output_path = project_dir / "output" / "extraction.csv"
    result_df.to_csv(output_path, index=False)
    print(f"Saved {len(result_df)} rows → {output_path}")
    return result_df


if __name__ == "__main__":
    ## input parameters
    project_dir=_ROOT / "data_projects/test"
    mapping_df = pd.read_csv(project_dir / "output" / "mapping.csv", dtype=str)


    cache_dir = project_dir / "cache"
    caller = LLMCaller(cache=LLMCache(cache_dir=cache_dir / "llm_cache"))
    
    logger = _setup_logger("extraction", project_dir / "logs" / "extraction.log")

    extractor = Extractor(
        input_file=project_dir / "all_databases.ndjson",
        cache_paths=CachePaths(
            gse=cache_dir / "gse_cache.json",
            gsm=cache_dir / "gsm_cache.json",
            pubmed=cache_dir / "pubmed_cache.json",
        ),
        llm_caller=caller,
        columns_config=columns_yaml if columns_yaml.exists() else None,
        logger=logger,
    )

    result_df = main(
        project_dir=project_dir,
        columns_yaml=project_dir / "columns_example.yaml",
        caller=caller,
        extractor=extractor,
        mapping_df=mapping_df,
    )
    print(result_df)
