# CellCurator

A pipeline for single-cell RNA-seq dataset curation from GEO/PubMed through to standardized `.h5ad` matrices.

## Overview

Three-stage pipeline:

1. **Metadata fetching** (`query/`) — resolve GEO/PubMed IDs, build a `pubmed_id ↔ gse_id ↔ gsm_id` mapping table, cache SOFT records.
2. **LLM extraction** (`extraction/`) — extract structured sample-level fields (species, sequencing technology, perturbation type, etc.) from cached metadata using an LLM.
3. **Matrix conversion** (`conversion/`) — detect file formats of downloaded supplementary files, load each sample, and write a standardized `.h5ad` per GSM (with Ensembl→gene-symbol conversion and QC).

## Environment

```bash
conda activate cellcurator   # Python 3.9 at /gpfs/flash/home/sl/.conda/envs/cellcurator/
```

NCBI credentials (API key + email) live in `settings.py`. Never commit secrets.

## Usage

### Stage 1 — Fetch metadata

```bash
conda run -n cellcurator python query.py \
  --project data_projects/<name> \
  --input   data_projects/<name>/ids.tsv
```

Writes `cache/{gse,gsm,pubmed,srx_srr}_cache.json` and `output/mapping.csv`.

Optional flags: `--stages gse,gsm,pubmed,srx_srr` · `--geo-workers 20` · `--pubmed-workers 10` · `--no-cache`

### Stage 2 — LLM extraction

```bash
conda run -n cellcurator python extract.py \
  --project data_projects/<name> \
  [--columns columns.yaml] \
  [--llm-mode chatgpt]
```

Reads `mapping.csv`, writes `output/extraction.csv`.

### Stage 3 — Matrix conversion

```bash
conda run -n cellcurator python conversion.py \
  --project      data_projects/<name> \
  --input        <download_root> \
  --output       <h5ad_root> \
  [--suppl-links download_links.csv] \
  [--workers 10] \
  [--overwrite]  \
  [--keep-gse-level]
```

Writes `<h5ad_root>/<GSE>/<GSM>.h5ad`.

> **Note:** `conversion.py` currently caps runs at ~100 jobs (random sample + pinned set). Remove the sampling block for full runs.

## Project Layout

```
data_projects/<name>/
├── ids.tsv              # input: database, dataset_id, gsm_id, pubmed_id
├── columns.yaml         # optional: patch DEFAULT_COLUMNS
├── cache/               # gse/gsm/pubmed/srx_srr JSON caches + llm_cache/
├── output/
│   ├── mapping.csv
│   └── extraction.csv
└── logs/
```

## Input Format

`ids.tsv` columns: `database`, `dataset_id`, `gsm_id`, `pubmed_id`. All columns are optional — missing IDs are resolved by the fetcher from whichever IDs are present.

## Supported Matrix Formats

| Format | Loader |
|--------|--------|
| 10x MTX (v2/v3) | `TenXLoader` |
| Dense CSV/TSV/TXT | `DenseLoader` |
| H5 / H5AD | `H5adLoader` |
| Tar archive | `TarLoader` (re-classifies contents) |
| ZIP | skipped (`todo`) |

## Preprocessing

`preprocess()` runs on every loaded matrix:
- Ensembl ID → gene symbol conversion (ref: `conversion/ref/ensembl_mapping.json`)
- Raw counts preserved in `layers["counts"]`
- QC filtering (`filter_genes(min_cells=3)`, `filter_cells(min_genes=200)`, MAD/IQR masks) — **only on raw integer matrices**; normalized matrices skip QC
- `symbol_ratio` (fraction of recognized gene symbols) written to `uns`

## Isolated Testing

```bash
# Full query pipeline against test/ fixtures
conda run -n cellcurator python query/scheduler.py

# PubMed fetch only
conda run -n cellcurator python -m query.pubmed_query

# GEO dedup logic
conda run -n cellcurator python -m query.geo_query

# Conversion benchmark (run from inside conversion/)
cd conversion && conda run -n cellcurator python scheduler.py [input_dir]
```

## Customising Extracted Columns

Create a `columns.yaml` with patch operations applied on top of `DEFAULT_COLUMNS` (9 built-in fields):

```yaml
- action: add
  key: cell_type
  sources:
    - source_file: gsm
      key_path: characteristics_ch1
      method: llm
  prompt: "Extract the cell type from the sample characteristics."

- action: remove
  key: sampling_time
```

Actions: `add` · `override` · `remove`.
