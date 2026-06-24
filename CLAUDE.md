# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

Pipeline for single-cell RNA-seq dataset curation:
1. **Metadata fetching** (`query/`): fetch and link GEO/PubMed metadata → `pubmed_id ↔ gse_id ↔ gsm_id` table + SOFT caches.
2. **LLM extraction** (`extraction/`): use LLM to extract structured sample-level fields (species, sequencing tech, perturbation type, etc.) from the cached metadata.
3. **Matrix conversion** (`conversion/`): scan downloaded supplementary files, group by GSM, detect their format, and load each sample into a standardized per-GSM `.h5ad` (with Ensembl→gene-symbol conversion + QC). Driven by the root CLI `conversion.py`. `download/` is still an empty scaffold for the eventual download stage.

## Environment & Execution

- Conda env: `cellcurator` at `/gpfs/flash/home/sl/.conda/envs/cellcurator/` (Python 3.9).
- NCBI credentials (API key + email) live in `settings.py` — never commit new secrets there. Both `settings.pubmed_cache` and `settings.gse_cache` are `None` by default; set them to Path objects to enable file-backed caching.
- Network queries to NCBI are lightweight and can run on Server1 (current host).

## Running

Primary CLI entry points:

```bash
# Stage 1: fetch metadata (GSE → GSM → PubMed → SRX/SRR), writes to data_projects/<name>/cache/ + output/mapping.csv
conda run -n cellcurator python query.py --project data_projects/<name> --input data_projects/<name>/ids.tsv

# Stage 2: LLM extraction, reads mapping.csv, writes extraction.csv
conda run -n cellcurator python extract.py --project data_projects/<name> [--columns columns.yaml] [--llm-mode chatgpt]

# Stage 3: matrix conversion, scans a download root → <output>/<GSE>/<GSM>.h5ad
conda run -n cellcurator python conversion.py --project data_projects/<name> --input <download_root> --output <h5ad_root> \
    [--suppl-links download_links.csv] [--workers 10] [--overwrite] [--keep-gse-level]

# Optional flags for query.py
#   --stages gse,gsm,pubmed,srx_srr   run only specified stages
#   --geo-workers 20                  parallel GEO fetch threads
#   --pubmed-workers 10               parallel PubMed/SRA threads (NCBI caps at 3 req/s with key)
#   --no-cache                        ignore existing cache, force full re-fetch
```

Module-level `__main__` blocks for isolated testing:

```bash
# Full 3-stage query pipeline against test/ fixtures
conda run -n cellcurator python query/scheduler.py

# Test PubMed fetch only (top-3 PMIDs from test_ids.tsv)
conda run -n cellcurator python -m query.pubmed_query

# Test GEO_Solver dedup logic against gse_cache.json
conda run -n cellcurator python -m query.geo_query

# Conversion benchmark: a curated (gse_id, gsm_id) sample per loader type.
# Uses flat imports, so run from inside conversion/.
cd conversion && conda run -n cellcurator python scheduler.py [input_dir]
```

`query/scheduler.py __main__` defaults to `gse_cache_path=test/gse_cache.json` (warm cache). Pass `gse_cache_path=None` to force a full live fetch.

## Architecture

### Data flow

```
<project>/ids.tsv  (database, dataset_id, gsm_id, pubmed_id)
        │
        ├─► scheduler.load_ids()                   splits into gse_ids, gsm_ids, pubmed_ids
        │
        ├─► [Stage 1] gse_downloader()
        │       ├─► GEO_Solver.fetch_gse_from_pubmed()    PubMed ID → GSE via eutils elink + esummary
        │       ├─► GEO_Solver.fetch_gse_from_gsm()       GSM ID → GSE via SOFT text (Sample_series_id)
        │       └─► GEO_Solver.get_gse_soft()             fetch & cache full GSE SOFT metadata → gse_cache.json
        │
        ├─► [Stage 2] gsm_downloader()
        │       └─► GEO_Solver.get_gsm_soft()             fetch all GSMs in cache → gsm_cache.json
        │
        ├─► [Stage 3] pubmed_downloader()
        │       └─► PubMed_Solver.fetch()                 batch-fetch PubMed metadata → pubmed_cache.json
        │
        └─► [Stage 4] srx_srr_downloader()
                └─► GEO_Solver.get_srx_srr()              GSM → [(SRX, SRR), ...] via SRA → srx_srr_cache.json

  then GEO_Solver.get_mapping_df(id_df) → output/mapping.csv
```

### Key classes

**[`query/geo_query.py`](query/geo_query.py) — `GEO_Solver`**
- Constructor accepts `gse_cache_path`, `gem_cache_path`, and `srx_srr_cache_path` (JSON files); if provided, `load_gse_cache()` reconstructs `self.query_df` and `self.cache_gse`, `load_gsm_cache()` populates `self.cache_gsm`, and `load_srx_srr_cache()` populates `self.cache_srx_srr`.
- `get_gsm_pubmed_to_mapping(gsm_ids, pubmed_ids)` — diffs inputs against `self.query_df` to return only IDs not yet resolved; call this before fetching to avoid redundant requests.
- `fetch_gse_from_pubmed(pmid)` → `[(gse_id, pmid), ...]` via NCBI eutils elink + esummary.
- `fetch_gse_from_gsm(gsm)` → `[(gse_id, gsm), ...]` by fetching GSM SOFT and reading `Sample_series_id` lines.
- `get_gse_soft(gse)` — fetches and caches a full GSE SOFT record in `self.cache_gse`.
- `get_srx_srr(gsm)` → `[(SRX, SRR), ...]` via SRA (the SRA connection can hang a worker, so a module-level socket timeout guards Stage 4).
- `get_mapping_df(id_df, ...)` — builds the final DataFrame, joining the resolved GSE/GSM rows back against the original input `id_df`.
- Two module-level schemas define the SOFT key→field mapping: `DEFAULT_GSM_SCHEMA` and `DEFAULT_GSE_SCHEMA`. Each has `single_fields`, `multi_fields`, and `key_map` dicts. `_parse_gsm_soft` additionally extracts `srx_ids` and `biosample` via regex on `!Sample_relation` lines (not in the key_map).

**[`query/pubmed_query.py`](query/pubmed_query.py) — `PubMed_Solver`**
- `fetch(pubmed_ids)` — calls `Bio.Entrez.efetch` in a single batch, walks the nested Medline dict using dot-path schema entries, dispatches to per-field processors (`_join_list`, `_mesh`, `_keywords`, `_year`).
- Returns a `dict[pmid_str → field_dict]`. No `to_dataframe()` method exists; callers wrap in `pd.DataFrame` directly.
- `load_cache(path)` pre-loads a JSON file to skip already-fetched IDs (checked in `fetch` via `self.pubmed_cache`).

**[`query/scheduler.py`](query/scheduler.py)** — orchestrator module (not a class). `load_ids()` reads the TSV; `main()` chains all four stages (gse, gsm, pubmed, srx_srr) and writes `gse_cache.json`, `gsm_cache.json`, `pubmed_cache.json`, `srx_srr_cache.json`, and `mapping.csv`. Concurrency (overridable via CLI / `settings.py`): `GEO_MAX_WORKERS=20` threads for GEO fetches, `PubMed_MAX_WORKERS=10` for PubMed/SRA. PubMed batched in groups of `PUBMED_BATCH_SIZE=50`.

### Caching & incremental runs

- GEO cache: `self.cache_gse` (dict of `gse_id → metadata`) and `self.cache_gsm` (dict of `gsm_id → metadata`) are kept in memory and persisted to JSON by the caller. `self.cache_srx_srr` holds GSM → SRX/SRR pairs.
- Per-project caches live under `data_projects/<name>/cache/`. `test/gse_cache.json` holds pre-fetched GSE records used as fixtures by the module `__main__` blocks.
- Incremental logic: `get_gsm_pubmed_to_mapping()` diffs new IDs against `self.query_df` before fetching; `get_gsm_soft` / `get_gse_soft` each check their respective cache dict before making HTTP requests.
- Rate limiting: 0.34 s sleep per request (NCBI 3 req/s limit with API key); exponential backoff (`backoff * attempt` seconds) on failure, up to `retries` attempts.

## Extraction Pipeline

**[`extraction/extractor.py`](extraction/extractor.py) — `Extractor`**
- Accepts `input_file` (JSON/NDJSON), `cache_paths` (gse/gsm/pubmed JSON paths), `llm_caller`, and `columns_config`.
- Pre-splits columns into `_copy_cols` (direct field copy) and `_llm_cols` (LLM inference).
- Picks one representative GSM sample at init to call `build_col_prompts()` once; reuses the result for all rows (amortizes LLM prompt-generation cost).
- `extract(gsm_id, pubmed_id, gse_id, row_context)` resolves copy columns by highest-priority non-empty source, then batches all LLM columns into a single `extract_columns()` call.

**[`extraction/schema.py`](extraction/schema.py) — `SampleColumn` / `ColumnSpec` / `SourceSpec`**
- `SourceSpec`: `source_file` (input | pubmed | gse | gsm), `key_path` (dot-separated), `priority` (3=input > 2=gsm > 1=gse/pubmed), `method` (copy | llm | string_mapping).
- `DEFAULT_COLUMNS` (9): `sample_id`, `database`, `pubmed_id`, `gse_id`, `gsm_id`, `species` (copy); `sequencing_technology`, `sampling_time`, `perturb_type` (LLM).
- `load_from_config(yaml_path)` applies patch operations (add/override/remove) on top of `DEFAULT_COLUMNS`. Patch YAML structure: list of `{action: add|override|remove, key: ..., sources: [...], prompt: ...}`.

**[`extraction/llm_utils.py`](extraction/llm_utils.py) — `LLMCaller` / `LLMCache`**
- `LLMCaller`: unified interface for Anthropic, OpenAI-compatible (Qianwen, ChatGPT); configured via `settings.LLM_PROVIDERS`. Auto-retries and JSON-parses responses.
- `build_extraction_prompt()` layers evidence using Painter's Algorithm: lower-priority sources are written first, higher-priority sources overwrite them.
- `LLMCache`: disk-backed, keyed by SHA-256(provider, model, max_tokens, prompt); one JSON file per call at `cache_dir/<hash[:2]>/<hash>.json`; thread-safe.
- `settings.DEFAULT_LLM_MODE` selects the active provider (`"chatgpt"` by default).

**[`extraction/scheduler.py`](extraction/scheduler.py)** — extraction orchestrator (not a class). `main()` reads `mapping.csv`, fans out `extractor.extract()` per row using `ThreadPoolExecutor` (`settings.LLM_MAX_WORKERS=100`), and writes `output/extraction.csv`.

## Conversion Pipeline (`conversion/`)

Converts downloaded GEO supplementary files into one standardized `.h5ad` per GSM. Driven by the root CLI [`conversion.py`](conversion.py), which calls `build_jobs()` + `convert_one()` from `conversion/scheduler.py`.

> Import style: the `conversion` package and its `loader/` subpackage use **flat imports** (`from loader import ...`, `from loader.gsm_job import GSMJob`), not package-relative. The CLI `conversion.py` makes this work by inserting both the repo root and `conversion/` onto `sys.path`. To run the benchmark `__main__` directly, run from *inside* `conversion/` (`cd conversion && conda run -n cellcurator python scheduler.py`). Running `python -m conversion.scheduler` will fail.

### Data flow

```
input_dir/<GSE>/<files>         (one subdir per GSE, files prefixed by GSM accession)
  + download_links.csv          (suppl_links: gse_id, gsm_id, ... — optional manifest)
        │
        ├─► scheduler.scan_gse_files()   keep GSE dirs with a DOWNLOAD_COMPLETE marker
        │                                (and, if a manifest is given, only listed GSEs)
        ├─► scheduler.group_files()      group a GSE's files by leading accession prefix;
        │                                drop SKIP_SUFFIXES / SKIP_NAME_PATTERNS companions
        │
        ├─► scheduler.build_jobs()       one GSMJob per (GSE, accession-prefix); skips
        │       └─► GSMJob.set_loader()        __ungrouped__ and (by default) GSE-level groups
        │
        └─► [conversion.py] ProcessPoolExecutor(settings.CPU_MAX_WORKERS)
                └─► scheduler.convert_one()   job.loader_data() → load() + preprocess()
                        ├─► symbol_utils: Ensembl→symbol, strip __chr, symbol_ratio
                        └─► write <output_dir>/<GSE>/<GSM>.h5ad   (status ok/skip/todo/err)
```

> Note: `conversion.py` currently caps a run at ~100 jobs (random sample plus a hard-coded `PINNED` set) — see the `build_jobs(...)` block in [`conversion.py`](conversion.py). Remove that sampling for full runs.

### Key pieces

- **[`conversion.py`](conversion.py)** — CLI entry point. Required: `--project`, `--input` (download root), `--output`. Optional: `--suppl-links`, `--keep-gse-level`, `--overwrite`, `--workers`. Logs per-sample results to `<project>/logs/conversion_<ts>.log`; prints an ok/skip/todo/err summary and mean/min/max `symbol_ratio`.
- **`conversion/scheduler.py`** — file scanning, grouping, job building, and the per-job workers. `scan_gse_files()` requires a `DOWNLOAD_COMPLETE` marker per GSE dir (and filters by manifest if given). `group_files()` buckets by accession prefix and drops ancillary files via `settings.SKIP_SUFFIXES` (BigWig, GTF/BED, RDS/RData, Excel) and `settings.SKIP_NAME_PATTERNS` (VDJ contigs, clonotypes, …). `convert_one()` is the production worker (writes `.h5ad`); `load_one()` is a load-only benchmark worker. Status values: `ok | skip | todo | err`.
- **`conversion/loader/gsm_job.py`** — `GSMJob` dataclass (gse_id, gsm_id prefix, input_dir, files, loader). `set_loader()` does extension-based format detection, **first match wins**: `.zip` → `None` (skipped → reported `todo`); tar/tgz → `TarLoader`; `.mtx[.gz]` → `TenXLoader`; `.h5`/`.h5ad` → `H5adLoader`; dense (`.csv/.txt/.tsv[.gz]`) → `DenseLoader`; **fallback → `TenXLoader`** (tries the 10x triplet). `loader_data()` runs `loader.load()` then `loader.preprocess()`.
- **`conversion/loader/loader.py`** — `Loader` ABC. Each concrete loader implements only `load(input_dir, files) -> AnnData`; the shared `preprocess()` (defined on the base class) does symbol normalization, raw-count preservation in `layers["counts"]`, provenance on `obs`, and `symbol_ratio` on `uns`. **Despite the "no filtering" docstring, `preprocess()` DOES run QC filtering** (`filter_genes(min_cells=3)`, `filter_cells(min_genes=200)`, MAD/IQR cell masks) **when the matrix looks like raw integer counts** (`check_raw()` is true); already-normalized matrices skip QC. An empty matrix after QC raises rather than writing an empty `.h5ad`.
- **`conversion/loader/`** — concrete loaders: `TenXLoader` (10x MTX; normalizes filenames to barcodes/genes/features+matrix, detects v2 vs v3, picks the spliced matrix from velocyto splits), `DenseLoader` (orientation auto-detected via gene-vs-barcode regex scoring), `H5adLoader` (falls back to `read_10x_h5`), `TarLoader` (extracts, then re-classifies inner files). The `loader/__init__.py` import bug noted in earlier docs is **fixed** — it imports `loader.tenX_loader` correctly.
- **`conversion/loader/symbol_utils.py`** — Ensembl→symbol conversion. `looks_like_ensembl()` (≥50% of var names match Ensembl pattern), `load_ensembl_mapping()`, `convert_ensembl_to_symbol()`, `resolve_ensembl_id()` (strips version suffix), `symbol_ratio()` (fraction of non-Ensembl var names — the conversion quality metric), `strip_chr_suffix()`. Mapping JSON is `conversion/ref/ensembl_mapping.json` (present, ~1.3 MB).

### Project layout

```
data_projects/<name>/
├── ids.tsv              # input: database, dataset_id, gsm_id, pubmed_id
├── columns.yaml         # optional: patch DEFAULT_COLUMNS for this project
├── cache/
│   ├── gse_cache.json
│   ├── gsm_cache.json
│   ├── pubmed_cache.json
│   ├── srx_srr_cache.json   # GSM → (SRX, SRR) pairs (Stage 4)
│   └── llm_cache/           # SHA-256 sharded LLM response cache
├── output/
│   ├── mapping.csv      # written by query.py
│   └── extraction.csv   # written by extract.py
└── logs/
    ├── geo_solver_<ts>.log
    ├── extraction_<ts>.log
    └── conversion_<ts>.log

# Converted matrices are written outside the project dir, at the --output root:
<h5ad_root>/<GSE>/<GSM>.h5ad
```
