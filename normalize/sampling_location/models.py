"""Schemas and output contract for independent sampling-location extraction."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

VALID_CATEGORIES = {
    "Blood",
    "Bone marrow",
    "Tumor",
    "Ascites/Pleural fluid",
    "Cell/tissue culture",
    "Other biological material",
}


class JsonModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class LocationRecord(JsonModel):
    sample_id: str
    sampling_location: str = Field(default="")
    sampling_location_category: str = Field(default="")
    location_status: str = "unknown"
    category_status: str = "unknown"
    location_evidence_ids: list[str] = Field(default_factory=list)
    category_evidence_ids: list[str] = Field(default_factory=list)
    candidate_locations: list[str] = Field(default_factory=list)
    candidate_categories: list[str] = Field(default_factory=list)
    unknown_reason: str = ""
    conflict_reason: str = ""
    resolution_tier: str = "llm"
    confidence: str = "none"


class LocationBatch(JsonModel):
    records: list[LocationRecord]


OUTPUT_COLUMNS = [
    "Source dataset", "Sample ID", "Original GSE ID", "Dataset ID",
    "Sampling location", "Sampling location category", "location_status",
    "category_status", "location_evidence", "category_evidence",
    "evidence_source", "resolution_tier", "confidence",
    "candidate_locations", "candidate_categories", "unknown_reason",
    "conflict_reason",
]