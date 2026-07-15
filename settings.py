NCBI_API_KEY = "eb53a9a429519063b6f01c7e7eace2bbc508"
NCBI_EMAIL = "shi4712satan@gmail.com"


# gse_cache = Path(__file__).parent.parent / "test" / "gse_cache.json"
# pubmed_cache = Path(__file__).parent.parent / "test" / "pubmed_cache.json"
pubmed_cache = None
gse_cache = None

# Concurrency — NCBI allows 3 req/s without an API key;
GEO_MAX_WORKERS    = 20
PubMed_MAX_WORKERS = 10
PUBMED_BATCH_SIZE  = 50
LLM_MAX_WORKERS    = 100
CPU_MAX_WORKERS = 10

##### extraction settings
## LLM Settings
MODEL_ALIASES = {
    "haiku": "claude-haiku-4-5-20251001",
    "sonnet": "claude-sonnet-4-5",
    "qwen-plus": "qwen-plus",
    "qwen-turbo": "qwen-turbo",
    "qwen-max": "qwen-max",
    "gpt-5.4": "gpt-5.4",
}

LLM_PROVIDERS = {
    "qianwen": {
        "sdk": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "sk-173d910f51844372a53b9f7ec13f18a9",
        "default_model": "qwen-plus",
    },
    "chatgpt": {
        "sdk": "openai",
        "base_url": "https://yunwu.ai/v1",
        "api_key": "sk-EP30TOl3ZOs9sM2AXHMXNBWUOKLEOqsdtiRVZbVxESewokv4",
        "default_model": "gpt-5.4",
    },
    "anthropic": {
        "sdk": "anthropic",
        "base_url": "https://yunwu.ai",
        "api_key": "sk-BBUdhWFmgQOhJcGoo8O991nO0tUozpaXhDHGwbWmOlvc3CE9",
        "default_model": MODEL_ALIASES["haiku"],
    },
}

DEFAULT_LLM_MODE = "chatgpt"

####### convert settings
#### SKIP sup_files with suffix
SKIP_SUFFIXES: dict[str, str] = {
    ".bw":     "BigWig",
    ".gtf.gz": "Gene annotation — supplementary reference only",
    ".bed.gz": "Genomic intervals — not expression data",
    ".rds":    "R objects",
    ".RData":  "R objects",
    ".xlsx":   "Excel spreadsheet",
    ".xls":    "Excel spreadsheet",
}

#### SKIP sup_files whose name contains one of these substrings (lower-cased,
#### matched after stripping a trailing .gz). These are common GEO companion
#### files that are NOT gene-expression matrices and must not reach a Loader:
#### loading them as dense matrices yields wrong-shape/empty errors.
#### NOTE: keep patterns specific — e.g. avoid a bare "metadata", which would
#### also drop 10x "barcode_metadata.tsv" (a legitimate barcodes file).
SKIP_NAME_PATTERNS: dict[str, str] = {
    ".bad.":             "Downloader quarantine/retry artifact — not input data",
    "contig_annotations": "10x VDJ/TCR/BCR contig annotations — not expression",
    "filtered_contig":    "10x VDJ filtered contigs — not expression",
    "clonotype":          "10x VDJ clonotypes — not expression",
    "filteredcells":      "Per-cell mutation/UMI summary — not expression",
    "consensus_annotations": "10x VDJ consensus annotations — not expression",
}
