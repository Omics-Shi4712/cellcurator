"""
Extractor: binds GEO_Solver, PubMed_Solver, and SampleColumn into one object.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

try:
    from .schema import SampleColumn
    from .llm_utils import LLMCaller, resolve_key_path
    from ..query.geo_query import GEO_Solver
    from ..query.pubmed_query import PubMed_Solver
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from extraction.schema import SampleColumn
    from extraction.llm_utils import LLMCaller, resolve_key_path
    from query.geo_query import GEO_Solver
    from query.pubmed_query import PubMed_Solver


@dataclass
class CachePaths:
    gse: Optional[Path] = None
    gsm: Optional[Path] = None
    pubmed: Optional[Path] = None


class Extractor:
    """
    Central object for the extraction pipeline.

    Args:
        mapping_df:     DataFrame with columns pubmed_id, gse_id, gsm_id.
        cache_paths:    CachePaths pointing to gse/gsm/pubmed JSON caches.
        columns_config: Path to a YAML patch file (columns_example.yaml style).
                        Pass None to use DEFAULT_COLUMNS unchanged.
        logger:         Optional logger; creates one from __name__ if omitted.
    """

    def __init__(
        self,
        cache_paths: CachePaths,
        llm_caller: LLMCaller,
        input_file: Optional[Path] = None,
        columns_config: Optional[Path] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        import json

        self.logger = logger or logging.getLogger(__name__)
        self.llm_caller = llm_caller

        if input_file is not None:
            with open(input_file, "r") as f:
                if input_file.suffix == ".ndjson":
                    self.input: list = [json.loads(line) for line in f if line.strip()]
                else:
                    self.input = json.load(f)
        else:
            self.input = None

        self.geo = GEO_Solver(
            gse_cache_path=cache_paths.gse,
            gem_cache_path=cache_paths.gsm,
            logger=self.logger,
        )
        self.pubmed = PubMed_Solver(
            pubmed_cache=cache_paths.pubmed,
            logger=self.logger,
        )

        self.schema = SampleColumn()
        if columns_config is not None:
            self.schema.load_from_config(columns_config)

        if self.input is None and any(
            s.source_file == "input"
            for col in self.schema.columns for s in col.sources
        ):
            raise ValueError("input_file is required: schema has columns with source_file='input'")

        # pre-split each column's sources by method — schema is immutable after init
        self._copy_cols: list = []  # [(col.key, [(source_file, key_path, priority, method), ...])]
        self._llm_cols:  list = []
        for col in self.schema.columns:
            copy_sources = [(s.source_file, s.key_path, s.priority, s.method)
                            for s in col.sources if s.method == "copy"]
            llm_sources  = [(s.source_file, s.key_path, s.priority, s.method)
                            for s in col.sources if s.method == "llm"]
            if copy_sources:
                self._copy_cols.append((col.key, copy_sources))
            if llm_sources:
                # pass ALL sources (copy + llm) so _build_painter_context can
                # include copy-sourced evidence in the LLM prompt, letting
                # priority govern across methods instead of LLM always winning.
                all_sources = [(s.source_file, s.key_path, s.priority, s.method)
                               for s in col.sources]
                self._llm_cols.append((col.key, all_sources))

        # pick one representative sample from the loaded caches to build prompts
        _gse_id, _gsm_id, _pubmed_id = next(
            (gse, info["sample_ids"][0], info["pubmed_ids"][0])
            for gse, info in self.geo.cache_gse.items()
            if info.get("sample_ids") and info.get("pubmed_ids")
        )
        self.col_prompts = self.build_col_prompts(
            gsm_id=_gsm_id,
            pubmed_id=_pubmed_id,
            gse_id=_gse_id,
        )

    def build_col_prompts(
        self,
        gsm_id: str,
        pubmed_id: str,
        gse_id: str,
    ) -> dict:
        """
        Generate the instruction string for every LLM column once, using a
        single representative sample as evidence context.

        Returns:
            dict mapping column key -> prompt string.
        """
        record_by_source = {
            "input":  self.input[0] if isinstance(self.input, list) else self.input,
            "gsm":    self.geo.cache_gsm.get(gsm_id, {}),
            "gse":    self.geo.cache_gse.get(gse_id, {}),
            "pubmed": self.pubmed.pubmed_cache.get(str(pubmed_id), {}),
        }
        col_prompts = {}
        for col in self.schema.columns:
            if any(s.method == "llm" for s in col.sources):
                col_prompts[col.key] = self.llm_caller.generate_prompt(
                    col, record_by_source, gsm_id
                )
        return col_prompts

    def _find_input_record(self, match_keys: tuple, row_context: dict) -> dict:
        for item in self.input:
            if all(
                resolve_key_path(item, path, "") == str(row_context.get(col, ""))
                for path, col in match_keys
            ):
                return item
        return {}

    def extract(
        self,
        gsm_id: str,
        pubmed_id: str,
        gse_id: str,
        row_context: Optional[dict] = None,
        col_prompts: Optional[dict] = None,
    ) -> dict:
        """
        Extract one sample row by resolving each column's sources against the
        appropriate solver cache.

        Source routing:
          input  -> self.input (loaded from input_file)
          gsm    -> geo.cache_gsm[gsm_id]
          gse    -> geo.cache_gse[gse_id]
          pubmed -> pubmed.pubmed_cache[pubmed_id]

        For method=copy the highest-priority non-empty value is used.
        For method=llm  columns are batched into a single LLMCaller call.

        Args:
            col_prompts: pre-built prompt dict from build_col_prompts(). When
                         None, prompts are generated inline (one sample only).

        Returns:
            dict mapping column key -> extracted value.
        """
        match_keys = next(
            (s.match_keys for col in self.schema.columns for s in col.sources
             if s.source_file == "input" and s.match_keys),
            ()
        )
        input_record = (
            self._find_input_record(match_keys, row_context)
            if match_keys and row_context
            else (self.input[0] if isinstance(self.input, list) else self.input)
        )
        record_by_source = {
            "input":  input_record,
            "gsm":    self.geo.cache_gsm.get(gsm_id, {}),
            "gse":    self.geo.cache_gse.get(gse_id, {}),
            "pubmed": self.pubmed.pubmed_cache.get(str(pubmed_id), {}),
        }

        result: dict = {}

        for col_key, copy_sources in self._copy_cols:
            best_priority, best_value = -1, ""
            for source_file, key_path, priority, _ in copy_sources:
                raw = resolve_key_path(record_by_source.get(source_file), key_path, gsm_id)
                if raw and priority >= best_priority:
                    best_priority, best_value = priority, raw
            result[col_key] = best_value

        if self._llm_cols:
            llm_result = self.llm_caller.extract_columns(
                self._llm_cols, record_by_source, gsm_id, col_prompts
            )
            result.update(llm_result)

        return result



def main(
    gse_cache: Path,
    gsm_cache: Path,
    pubmed_cache: Path,
    columns_config: Path,
) -> Extractor:
    extractor = Extractor(
        cache_paths=CachePaths(gse=gse_cache, gsm=gsm_cache, pubmed=pubmed_cache),
        columns_config=columns_config,
    )

    print(f"GEO cache  : {len(extractor.geo.cache_gse)} GSEs, {len(extractor.geo.cache_gsm)} GSMs")
    print(f"PubMed cache: {len(extractor.pubmed.pubmed_cache)} records")
    print(f"Columns    : {[c.key for c in extractor.schema.columns]}")

    return extractor


if __name__ == "__main__":
    import time

    _root = Path(__file__).parent.parent / "data_projects" / "test"
    _test = Path(__file__).parent.parent / "test"

    caller = LLMCaller()
    print(f"LLM provider : {caller.provider_name}  model: {caller.model_name}  available: {caller.available}\n")

    extractor = Extractor(
        input_file=_test / "gse_cache.json",
        cache_paths=CachePaths(
            gse=_test / "gse_cache.json",
            gsm=_test / "gsm_cache.json",
            pubmed=_test / "pubmed_cache.json",
        ),
        llm_caller=caller,
        columns_config=_root / "columns_example.yaml",
    )

    print(f"GEO   : {len(extractor.geo.cache_gse)} GSEs, {len(extractor.geo.cache_gsm)} GSMs")
    print(f"PubMed: {len(extractor.pubmed.pubmed_cache)} records")
    print(f"LLM columns: {[k for k, _ in extractor._llm_cols]}\n")

    # # --- test build_col_prompts with the representative sample already chosen in __init__ ---
    # row = extractor.geo.query_df.dropna(subset=["gsm_id", "gse_id"]).iloc[0]
    # print(f"Representative sample: GSM={row['gsm_id']}  GSE={row['gse_id']}  PMID={row['pubmed_id']}\n")

    # t0 = time.time()
    # col_prompts = extractor.build_col_prompts(
    #     gsm_id=row["gsm_id"],
    #     pubmed_id=row["pubmed_id"],
    #     gse_id=row["gse_id"],
    # )
    # elapsed = time.time() - t0

    # record_by_source = {
    #     "input":  extractor.input,
    #     "gsm":    extractor.geo.cache_gsm.get(row["gsm_id"], {}),
    #     "gse":    extractor.geo.cache_gse.get(row["gse_id"], {}),
    #     "pubmed": extractor.pubmed.pubmed_cache.get(str(row["pubmed_id"]), {}),
    # }
    # llm_cols_dict = dict(extractor._llm_cols)

    # print(f"build_col_prompts finished in {elapsed:.2f}s  ({len(col_prompts)} columns)\n")
    # for key, prompt in col_prompts.items():
    #     layers = caller._build_painter_context(llm_cols_dict.get(key, []), record_by_source, row["gsm_id"])
    #     painter_text = caller._format_evidence_block(layers)
    #     print(f"  [{key}]")
    #     print(f"  PROMPT:\n{prompt or '(empty)'}\n")
    #     print(f"  PAINTER:\n{painter_text}\n")

    # --- test extract() on 2 real samples ---
    samples = [
        ("GSM2758471", "GSE103224", "30041684"),
        ("GSM5788491", "GSE193304", "38099574"),
    ]
    for gsm, gse, pmid in samples:
        print(f"\n{'='*60}\nextract: GSM={gsm}  GSE={gse}  PMID={pmid}")
        result = extractor.extract(gsm_id=gsm, gse_id=gse, pubmed_id=pmid, col_prompts=extractor.col_prompts)
        for k, v in result.items():
            print(f"  {k}: {v}")

