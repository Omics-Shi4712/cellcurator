"""
Schema for TSV outputs: sample_level.tsv and database_level.tsv.

SampleColumn owns a list of columns (default: DEFAULT_COLUMNS) and exposes
instance methods to add, override, and remove entries, plus load_from_config()
to apply a YAML patch file in one call.

source_file values:
  - input  : raw row from the input TSV (database, dataset_id, gsm_id, pubmed_id)
  - pubmed : pubmed_cache.json record keyed by pubmed_id
             fields: pmid, title, abstract, journal, year, mesh_terms, keywords
  - gse    : gse_cache.json record keyed by gse_id
             fields: title, geo_accession, status, submission_date,
             last_update_date, summary, overall_design, type, platform_id,
             contact_*, sample_ids, pubmed_ids, supplementary_files,
             contributors, relations
  - gsm    : gsm_cache.json record keyed by gsm_id
             fields: title, geo_accession, status, submission_date,
             last_update_date, type, channel_count, source_name, organism,
             taxid, molecule, description, platform_id, contact_*,
             instrument_model, library_selection, library_source,
             library_strategy, growth_protocol, label, label_protocol,
             hyb_protocol, scan_protocol, data_row_count, characteristics,
             extract_protocol, treatment_protocol, data_processing,
             series_ids, relations, supplementary_files, srx_ids, biosample

key_path:
  Dot-separated path inside the source dict. `.0` indexes list element 0.

priority (larger = higher priority):
  - input  = 3   (ground-truth IDs from the curated input file)
  - gsm    = 2   (sample-level metadata, most specific)
  - gse    = 1   (series-level metadata, broader context)
  - pubmed = 1   (paper-level metadata)
  Within a column, entries at the same priority are consulted in list order
  as same-tier fallbacks.

method:
  - copy           : direct field copy
  - llm            : extracted by an LLM call
  - string mapping : keyword scan / rule-based composition over the field text

Config file (YAML):
  sc = SampleColumn()
  sc.load_from_config(path)   # or pass path= to __init__

  columns:
    - key: <column_key>
      action: add | override | remove
      sources:                        # required for add/override
        - source_file: gsm
          key_path: organism
          priority: 2
          method: copy

  Actions:
    add      — append a new column (error if key already exists)
    override — replace sources for an existing column (error if key absent)
    remove   — drop a column by key (error if key absent)
"""

from pathlib import Path
from typing import Dict, List, NamedTuple, Optional


class SourceSpec(NamedTuple):
    source_file: str   # input | pubmed | gse | gsm
    key_path: str      # dot-separated path inside the source dict
    priority: int      # higher = preferred (input=3, gsm=2, gse=pubmed=1)
    method: str        # copy | llm | string mapping
    match_keys: tuple = ()  # ((json_dot_path, col_name), ...) for source_file=input with ndjson


# Forward-declared here so DEFAULT_COLUMNS can be used as the __init__ default.
# Populated after the class definition.
DEFAULT_COLUMNS: List["ColumnSpec"] = []


class ColumnSpec(NamedTuple):
    key: str
    sources: List[SourceSpec]
    prompt: Optional[str] = None


class SampleColumn:
    def __init__(
        self,
        key: str = "",
        sources: Optional[List[SourceSpec]] = None,
        columns: Optional[List[ColumnSpec]] = None,
    ):
        self.key = key
        self.sources = sources or []
        self.columns: List[ColumnSpec] = list(DEFAULT_COLUMNS) if columns is None else list(columns)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_sources(raw: list) -> List[SourceSpec]:
        result = []
        for s in raw:
            match_keys = tuple(
                (list(m.keys())[0], list(m.values())[0].lstrip("$"))
                for m in s.get("match", [])
            )
            result.append(SourceSpec(
                source_file=s["source_file"],
                key_path=s["key_path"],
                priority=int(s["priority"]),
                method=s["method"],
                match_keys=match_keys,
            ))
        return result

    def _keys(self) -> List[str]:
        return [c.key for c in self.columns]

    # ------------------------------------------------------------------
    # Mutation methods (return self for chaining)
    # ------------------------------------------------------------------

    def add(self, key: str, sources: list, prompt: Optional[str] = None) -> "SampleColumn":
        """Append a new column. Raises if key already exists."""
        if key in self._keys():
            raise ValueError(f"SampleColumn.add: column '{key}' already exists")
        self.columns.append(ColumnSpec(key, self._parse_sources(sources), prompt))
        return self

    def override(self, key: str, sources: list, prompt: Optional[str] = None) -> "SampleColumn":
        """Replace sources (and optionally prompt) for an existing column. Raises if key not found."""
        if key not in self._keys():
            raise ValueError(f"SampleColumn.override: column '{key}' not found")
        self.columns = [
            ColumnSpec(key, self._parse_sources(sources), prompt) if c.key == key else c
            for c in self.columns
        ]
        return self

    def remove(self, key: str) -> "SampleColumn":
        """Drop a column by key. Raises if key not found."""
        if key not in self._keys():
            raise ValueError(f"SampleColumn.remove: column '{key}' not found")
        self.columns = [c for c in self.columns if c.key != key]
        return self

    # ------------------------------------------------------------------
    # Config loading
    # ------------------------------------------------------------------

    def load_from_config(self, config_path: Path) -> "SampleColumn":
        """Patch self.columns from a YAML config file. Returns self for chaining."""
        import yaml  # deferred — only needed when a config is passed

        with open(config_path) as f:
            cfg = yaml.safe_load(f)

        _actions = {"add": self.add, "override": self.override, "remove": self.remove}

        for entry in cfg.get("columns", []):
            key = entry["key"]
            action = entry["action"]
            if action not in _actions:
                raise ValueError(f"load_from_config: unknown action '{action}' for column '{key}'")
            if action == "remove":
                self.remove(key)
            else:
                _actions[action](key, entry["sources"], entry.get("prompt"))

        return self


# Per-column instruction used in the LLM prompt. Keys must match
# SAMPLE_LEVEL_COLUMNS[*].key in scripts/summary/schema.py. Columns whose only
# sources are non-LLM (copy / string mapping) are intentionally absent.
COLUMN_PROMPTS: Dict[str, str] = {
    "sampling_time": (
        "The single sampling timepoint for THIS GSM sample (one GSM = one "
        "timepoint), e.g. \"Baseline\", \"Day 7\", \"Pre-treatment\", "
        "\"Post-treatment\", \"Primary\", \"Metastatic\". If the evidence "
        "lists multiple timepoints for the broader study, pick the one that "
        "applies to this sample. Use \"none\" if the sample is not part of a "
        "temporal/longitudinal design."
    ),
    "sequencing_technology": (
        "The sequencing technology used for this sample. "
        "Prefer one of these standard values when the evidence matches: "
        "\"scRNA-seq\", \"scATAC-seq\", \"bulk RNA-seq\", \"snRNA-seq\", "
        "\"snATAC-seq\", \"spatial transcriptomics\", \"multiome\", "
        "\"CITE-seq\", \"scTCR-seq\", \"scBCR-seq\", \"ChIP-seq\", "
        "\"ATAC-seq\", \"WGS\", \"WES\", \"proteomics\". "
        "If the technology is clear but not in the list, output its common "
        "abbreviation (e.g. \"Patch-seq\", \"Perturb-seq\"). "
        "Empty string if unknown."
    ),
    "perturb_type": (
        "The perturbation applied to this sample, normalized into a standardized format.\n\n"
        "Rules:\n\n"
        "1. For gene perturbations (CRISPR knockout, RNAi, shRNA, siRNA, CRISPRi, CRISPRa, "
        "overexpression, knock-in, transgene expression), output: gene(<gene_symbol>)\n"
        "   Examples: gene(TP53)  gene(MYC)  gene(SOX2)\n\n"
        "2. For drug, inhibitor, small molecule, chemical compound, or therapeutic treatment, "
        "output: drug(<drug_name>)\n"
        "   Examples: drug(trametinib)  drug(dexamethasone)  drug(5-azacytidine)\n\n"
        "3. If multiple perturbations are applied simultaneously, concatenate with '+' in the "
        "order mentioned: gene(TP53)+drug(nutlin-3a)\n\n"
        "4. Output \"control\" if the sample is explicitly an untreated or unperturbed control.\n\n"
        "5. Output empty string if no perturbation is mentioned or it cannot be determined.\n\n"
        "Return only the normalized annotation and no additional text."
    ),
}


DEFAULT_COLUMNS: List[ColumnSpec] = [
    ColumnSpec("sample_id", [
        SourceSpec("gsm", "geo_accession", 2, "copy"),
    ], None),
    # ColumnSpec("database", [
    #     SourceSpec("input", "database", 3, "copy"),
    # ], None),
    ColumnSpec("pubmed_id", [
        SourceSpec("pubmed", "pmid", 1, "copy"),
    ], None),
    ColumnSpec("gse_id", [
        # SourceSpec("gsm", "series_ids", 2, "copy"),
        SourceSpec("gse", "geo_accession", 1, "copy"),
    ], None),
    ColumnSpec("gsm_id", [
        SourceSpec("gsm", "geo_accession", 2, "copy"),
    ], None),
    ColumnSpec("species", [
        SourceSpec("gsm", "organism", 2, "copy"),
    ], None),
    ColumnSpec("sequencing_technology", [
        SourceSpec("gsm", "library_strategy", 2, "llm"),
        SourceSpec("gsm", "library_source", 2, "llm"),
        SourceSpec("gsm", "library_selection", 2, "llm"),
        SourceSpec("gsm", "extract_protocol", 2, "llm"),
        SourceSpec("gse", "summary", 1, "llm"),
    ], COLUMN_PROMPTS["sequencing_technology"]),
    ColumnSpec("sampling_time", [
        SourceSpec("gsm", "characteristics", 2, "llm"),
        SourceSpec("gsm", "description", 2, "llm"),
        SourceSpec("gsm", "treatment_protocol", 2, "llm"),
        SourceSpec("gsm", "extract_protocol", 2, "llm"),
        SourceSpec("gsm", "title", 1, "llm"),
        SourceSpec("gsm", "source_name", 1, "llm"),
        SourceSpec("gsm", "supplementary_files", 1, "llm"),
        SourceSpec("gse", "overall_design", 1, "llm"),
        SourceSpec("gse", "summary", 1, "llm"),
        SourceSpec("pubmed", "abstract", 1, "llm"),
    ], COLUMN_PROMPTS["sampling_time"]),
    ColumnSpec("perturb_type", [
        SourceSpec("gsm", "treatment_protocol", 3, "llm"),
        SourceSpec("gsm", "characteristics", 3, "llm"),
        SourceSpec("gse", "summary", 2, "llm"),
        SourceSpec("pubmed", "title", 2, "llm"),
        SourceSpec("gsm", "supplementary_files", 2, "llm"),
        SourceSpec("gsm", "source_name", 2, "llm"),
        SourceSpec("gse", "overall_design", 2, "llm"),
        SourceSpec("pubmed", "abstract", 1, "llm"),
    ], COLUMN_PROMPTS["perturb_type"]),
]


if __name__ == "__main__":
    config = Path(__file__).parent.parent / "data_projects" / "test" / "columns_example.yaml"

    sc = SampleColumn()
    print("=== DEFAULT_COLUMNS ===")
    for col in sc.columns:
        print(f"  {col.key:30s}  sources={len(col.sources)}  prompt={'yes' if col.prompt else 'no'}")

    sc.load_from_config(config)
    print(f"\n=== After load_from_config({config.name}) ===")
    for col in sc.columns:
        print(f"  {col.key:30s}  sources={len(col.sources)}  prompt={'yes' if col.prompt else 'no'}")
        for s in col.sources:
            print(f"      {s.source_file:8s}  {s.key_path:30s}  priority={s.priority}  method={s.method}")
