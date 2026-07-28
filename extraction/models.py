from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


SAMPLE_INFO_COLUMNS = (
    "Experiment design", "Sample ID", "Subject/Model ID", "Intervention",
    "Additional intervention information", "Intervention type", "Administration dosage",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Number of cells in the sample", "Source", "Source dataset",
    "Reference (PubMed ID)", "Technology", "Species", "Age", "Sequencing method",
    "EMT relevance", "Experiment design ID",
)


def valid_text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("empty strings are not allowed")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)


class DesignSummary(StrictModel):
    gsm_id: str
    design_summary: str

    _texts = field_validator("gsm_id", "design_summary")(valid_text)


class DesignSummaryResponse(StrictModel):
    summaries: list[DesignSummary]


class DesignPatternResponse(StrictModel):
    patterns: list[str]

    @field_validator("patterns")
    @classmethod
    def validate_patterns(cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError("at least one design pattern is required")
        return [valid_text(value) for value in values]


class DiscoveredDesign(StrictModel):
    subject_model_scope: str
    intervention_arm: str
    time_relationship: str
    pairing_description: str
    experiment_design: str
    assignment_criteria: str
    shared_baseline_criteria: str
    status: Literal["include", "exclude", "uncertain"]
    status_reason: Optional[str]
    emt_relevance: str

    @field_validator(
        "subject_model_scope", "intervention_arm", "time_relationship", "pairing_description",
        "experiment_design", "assignment_criteria", "shared_baseline_criteria", "emt_relevance",
    )
    @classmethod
    def validate_texts(cls, value: str) -> str:
        return valid_text(value)

class DesignDiscoveryResponse(StrictModel):
    gse_summary: str
    designs: list[DiscoveredDesign]

    _summary = field_validator("gse_summary")(valid_text)


class DesignAssignment(StrictModel):
    design_key: str
    gsm_ids: list[str]


class UnassignedGSM(StrictModel):
    gsm_id: str
    reason: str

    _texts = field_validator("gsm_id", "reason")(valid_text)


class AssignmentResponse(StrictModel):
    design_assignments: list[DesignAssignment]
    unassigned_gsms: list[UnassignedGSM]


class RelationFact(StrictModel):
    sample_id: str = Field(alias="Sample ID")
    subject_model_id: str = Field(alias="Subject/Model ID")
    intervention: str = Field(alias="Intervention")
    additional_intervention_information: str = Field(alias="Additional intervention information")
    intervention_type: str = Field(alias="Intervention type")
    administration_dosage: str = Field(alias="Administration dosage")
    cancer_subtype: str = Field(alias="Cancer subtype recorded in the data source")
    primary_or_metastatic: str = Field(alias="Primary or Metastatic")
    additional_cancer_information: str = Field(alias="Additional information about the cancer")

    @field_validator("*")
    @classmethod
    def validate_values(cls, value: str) -> str:
        return valid_text(value)

class RelationResponse(StrictModel):
    records: list[RelationFact]


class GSMFacts(StrictModel):
    sampling_time: str = Field(alias="Sampling time")
    sampling_location: str = Field(alias="Sampling location")
    sampling_location_category: str = Field(alias="Sampling location category")
    sampling_cell: str = Field(alias="Sampling cell")
    cell_sorting: str = Field(alias="Cell sorting")
    number_of_cells: str = Field(alias="Number of cells in the sample")
    technology: str = Field(alias="Technology")
    age: str = Field(alias="Age")
    sequencing_method: str = Field(alias="Sequencing method")

    @field_validator("*")
    @classmethod
    def validate_values(cls, value: str) -> str:
        return valid_text(value)
