import os


# Keep credentials and identifying contact information out of the repository.
# NCBI_API_KEY is optional; set it only in the runtime environment when a
# higher NCBI request rate is needed. NCBI_EMAIL should be set to the operator's
# contact address before making NCBI requests.
NCBI_API_KEY = os.getenv("NCBI_API_KEY", "")
NCBI_EMAIL = os.getenv("NCBI_EMAIL", "")


# gse_cache = Path(__file__).parent.parent / "test" / "gse_cache.json"
# pubmed_cache = Path(__file__).parent.parent / "test" / "pubmed_cache.json"
pubmed_cache = None
gse_cache = None

# Concurrency — NCBI allows 3 req/s without an API key;
GEO_MAX_WORKERS    = 20
PubMed_MAX_WORKERS = 10
PUBMED_BATCH_SIZE  = 50
CPU_MAX_WORKERS = 10

####### convert settings
#### SKIP sup_files with suffix
SKIP_SUFFIXES: dict[str, str] = {
    ".bw":     "BigWig",
    ".gtf.gz": "Gene annotation — supplementary reference only",
    ".bed.gz": "Genomic intervals — not expression data",
    ".fragments.tsv.gz": "ATAC fragments — not expression data",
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
