from __future__ import annotations

from typing import Any, Literal, Optional, Union

from pydantic import ConfigDict, BaseModel, model_validator


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GSEContext(TaskInput):
    gse_id: str
    title: str
    summary: str
    overall_design: str


class DesignGSMCard(TaskInput):
    gsm_id: str
    title: Any
    source_name: Any
    characteristics: Any
    description: Any
    treatment_protocol: Any
    growth_protocol: Any


class SummarizedGSMCard(TaskInput):
    gsm_id: str
    title: str
    design_summary: str


class CompressionInput(TaskInput):
    gsms: list[DesignGSMCard]


class DiscoveryInput(TaskInput):
    gse: GSEContext
    gsms: Optional[list[Union[DesignGSMCard, SummarizedGSMCard]]] = None
    design_patterns: Optional[list[str]] = None

    @model_validator(mode="after")
    def exactly_one_evidence_form(self) -> "DiscoveryInput":
        if (self.gsms is None) == (self.design_patterns is None):
            raise ValueError("discovery requires exactly one evidence form")
        return self


class PatternInput(TaskInput):
    gse: GSEContext
    gsm_summaries: list[SummarizedGSMCard]


class PublicDesign(TaskInput):
    design_key: str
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


class AssignmentInput(TaskInput):
    gse: GSEContext
    designs: list[PublicDesign]
    gsms: list[Union[DesignGSMCard, SummarizedGSMCard]]


class RelationInput(TaskInput):
    gse: GSEContext
    design: PublicDesign
    member_gsms: list[DesignGSMCard]


class GSMFactsInput(TaskInput):
    gsm_id: str
    title: Any
    source_name: Any
    characteristics: Any
    description: Any
    treatment_protocol: Any
    growth_protocol: Any
    extract_protocol: Any
    data_processing: Any
    molecule: Any
    library_source: Any
    library_selection: Any
    library_strategy: Any
