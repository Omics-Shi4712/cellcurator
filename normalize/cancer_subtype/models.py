"""Pydantic models for the cancer-axis LLM output and the final output row."""
from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, ConfigDict, Field


class JsonModel(BaseModel):
    """Ignore extra fields from the model."""
    model_config = ConfigDict(extra="ignore")


# ---------------------------------------------------------------------------
# LLM output model (one record per GSM)
# ---------------------------------------------------------------------------

VALID_CANCER_SUBTYPES = {"Cancer", "Neoplasm", "Other disease", "Healthy", "Normal"}


class CancerJudgmentRecord(JsonModel):
    """One GSM's cancer-type judgment returned by the LLM."""

    sample_id: str = Field(alias="sample_id")
    cancer_subtype: str = Field(alias="cancer_subtype")
    normalized_diagnosis: str = Field(alias="normalized_diagnosis")
    is_primary_diagnosis: bool = Field(alias="is_primary_diagnosis", default=True)
    secondary_diagnoses: list[str] = Field(alias="secondary_diagnoses", default_factory=list)
    evidence_support: str = Field(alias="evidence_support", default="")

    def coerce_cancer_subtype(self) -> str:
        """Normalise and validate the cancer_subtype field."""
        v = self.cancer_subtype.strip()
        # allow "unknown: ..." values through
        if v.lower().startswith("unknown"):
            return v
        # case-insensitive match to allowed set
        for allowed in VALID_CANCER_SUBTYPES:
            if v.lower() == allowed.lower():
                return allowed
        # if model returned something unexpected, degrade to unknown
        return f"unknown: unrecognised subtype value from model: {v!r}"


class CancerJudgmentBatch(JsonModel):
    """Wrapper list returned by the LLM."""
    records: list[CancerJudgmentRecord]


# ---------------------------------------------------------------------------
# Output row (one per GSM in the final CSV)
# ---------------------------------------------------------------------------

OUTPUT_COLUMNS = [
    "Source dataset",
    "Sample ID",
    "Original GSE ID",
    "Dataset ID",                       # internal sample id from the source database (e.g. CPRCSdb)
    "Cancer subtype recorded in the data source",
    "Cancer subtype from paper attachment",
    "Final cancer subtype",
    # Cancer subtype: the specific, standard disease name that "DOID of cancer
    # subtype" maps to. This is what carries diagnostic granularity.
    "Cancer subtype",
    # Disease category: the 5-way coarse label (Cancer / Neoplasm / Other disease
    # / Healthy / Normal / unknown: <reason>). Kept separate from the specific
    # name so one column is aggregatable and the other is mappable.
    "Disease category",
    "Disease class",                    # 1-5, derived from the DOID ancestry
    "DOID of cancer subtype",
    "doid_verified_name",            # canonical name from doid.obo for the mapped DOID
    "DOID of final cancer subtype",
    "final_doid_verified_name",
    "Final disease class",
    "paper attachment evidence status",
    "resolve_tier",                  # audit: which pipeline tier was used
    "doid_confidence",               # high | medium | low | none
]

# Disease class integer codes
DISEASE_CLASS = {
    1: "1",   # cancer-related
    2: "2",   # neoplasm / cellular proliferation (non-malignant)
    3: "3",   # other disease
    4: "4",   # normal / healthy
    5: "5",   # unknown
}

DISEASE_CLASS_LABEL = {
    "1": "cancer-related disease",
    "2": "neoplasm-related disease (non-malignant)",
    "3": "non-neoplastic disease",
    "4": "normal/healthy",
    "5": "unknown",
}
