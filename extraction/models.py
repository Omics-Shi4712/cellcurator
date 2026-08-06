"""结构化任务的 JSON 字段与基础容器类型。"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# 正式 CSV 的列顺序属于输出契约，写文件和合并阶段都必须复用此列表。
SAMPLE_INFO_COLUMNS = [
    "scCT-DB dataset ID", "Experiment design ID", "Sample ID", "Patient ID",
    "Source dataset", "Experiment design", "Experiment design type",
    "Therapeutic regimen recorded in the data source", "Therapeutic regimen",
    "Therapeutic regimen ID", "Additional information about the therapeutic regimen",
    "Drug type", "Administration dosage",
    "Cancer subtype recorded in the data source", "Cancer subtype",
    "DOID of cancer subtype", "Primary or Metastatic", "Pediatric oncology",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Number of cells in the sample", "Original response status", "Response group",
    "Response group category", "Source", "Reference(Pubmed ID)", "Technology",
    "Platform", "Species", "Age", "Sequencing method", "EMT relevance",
]

# 非时序（exclude）设计下时序强相关字段的统一标记与覆盖列。
NONTIMECOURSE_MARKER = "不适用-非时序"

NONTIMECOURSE_BLANKED_COLUMNS = (
    "Sampling time",
    "Original response status",
    "Response group",
    "Response group category",
    "EMT relevance",
)

SAMPLE_INFO_NARROW_COLUMNS = [
    "Sample ID", "Patient ID", "Source dataset", "Reference(Pubmed ID)",
    "Therapeutic regimen recorded in the data source",
    "Additional information about the therapeutic regimen",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Number of cells in the sample", "Source", "Technology", "Platform",
    "Therapeutic regimen", "Therapeutic regimen ID", "Drug type",
    "Administration dosage", "Cancer subtype", "DOID of cancer subtype",
    "Pediatric oncology", "Sampling location category", "Sampling cell",
    "Cell sorting", "Original response status", "Response group",
    "Response group category", "Experiment design type",
]

if not set(SAMPLE_INFO_NARROW_COLUMNS) <= set(SAMPLE_INFO_COLUMNS):
    raise ValueError("临时窄表字段必须全部属于完整主表字段")


class JsonModel(BaseModel):
    """只检查声明字段及其基础类型；模型多返回的字段直接忽略。"""

    model_config = ConfigDict(extra="ignore")


class DesignStatus(StrEnum):
    """设计准入状态：include 时序、exclude 非时序进入主表；uncertain 不进入。"""

    INCLUDE = "include"
    EXCLUDE = "exclude"
    UNCERTAIN = "uncertain"


# ---- 超长 GSE 的证据压缩模型 --------------------------------------------

class DesignSummary(JsonModel):
    """单个 GSM 的一行设计证据摘要。"""

    gsm_id: str
    design_summary: str


class DesignSummaryBatch(JsonModel):
    """一个摘要分块的完整结构化响应。"""

    summaries: list[DesignSummary]


# ---- 实验设计发现模型 -----------------------------------------------------

class ExperimentDesignBase(JsonModel):
    """设计发现必须返回的字段；字段语义统一由 Prompt 说明。"""

    subject_model_scope: str
    intervention_arm: str
    time_relationship: str
    pairing_description: str
    experiment_design: str
    assignment_criteria: str
    shared_baseline_criteria: str
    emt_relevance: str
    status: Literal[DesignStatus.INCLUDE, DesignStatus.EXCLUDE, DesignStatus.UNCERTAIN]
    status_reason: str | None


ExperimentDesign = ExperimentDesignBase


class DesignDiscoveryResult(JsonModel):
    """一个 GSE 的设计发现响应；此阶段不允许模型直接返回 GSM 成员。"""

    gse_summary: str
    designs: list[ExperimentDesign]


# ---- GSM 到设计的成员分配模型 -------------------------------------------

class DesignAssignment(JsonModel):
    """当前分块内属于某个设计的 GSM 列表。"""

    design_key: str
    gsm_ids: list[str]


class UnassignedGSM(JsonModel):
    """无法可靠归入任何设计的 GSM 及原因。"""

    gsm_id: str
    reason: str


class AssignmentResult(JsonModel):
    """成员分配响应；完整覆盖和重复引用由 validation.py 校验。"""

    design_assignments: list[DesignAssignment]
    unassigned_gsms: list[UnassignedGSM]


# ---- include 设计的跨样本关系模型 ---------------------------------------

class RelationshipRecord(JsonModel):
    """一个 GSM 在当前设计中的对象、干预与癌症背景字段。"""

    sample_id: str = Field(alias="Sample ID")
    patient_id: str = Field(alias="Patient ID")
    therapeutic_regimen_recorded: str = Field(alias="Therapeutic regimen recorded in the data source")
    therapeutic_regimen: str = Field(alias="Therapeutic regimen")
    additional_therapeutic_regimen_information: str = Field(alias="Additional information about the therapeutic regimen")
    drug_type: str = Field(alias="Drug type")
    administration_dosage: str = Field(alias="Administration dosage")
    cancer_subtype_recorded: str = Field(alias="Cancer subtype recorded in the data source")
    cancer_subtype: str = Field(alias="Cancer subtype")
    primary_or_metastatic: str = Field(alias="Primary or Metastatic")
    additional_cancer_information: str = Field(alias="Additional information about the cancer")
    original_response_status: str = Field(alias="Original response status")
    response_group: str = Field(alias="Response group")
    response_group_category: str = Field(alias="Response group category")

class RelationshipResult(JsonModel):
    """关系抽取分块响应，必须与输入 GSM 一一对应。"""

    records: list[RelationshipRecord]


# ---- 单 GSM 局部事实模型 -------------------------------------------------

class GSMFacts(JsonModel):
    """只能从当前 GSM 提取的九个局部字段。"""

    sampling_time: str = Field(alias="Sampling time")
    sampling_location: str = Field(alias="Sampling location")
    sampling_location_category: str = Field(alias="Sampling location category")
    sampling_cell: str = Field(alias="Sampling cell")
    cell_sorting: str = Field(alias="Cell sorting")
    number_of_cells: str = Field(alias="Number of cells in the sample")
    technology: str = Field(alias="Technology")
    age: str = Field(alias="Age")
    sequencing_method: str = Field(alias="Sequencing method")


class PaperBrief(JsonModel):
    """单篇论文的压缩简报，供关系字段任务引用。"""

    paper_id: str
    brief: str

# ---- 内部缓存引用与事后 Judge 模型 --------------------------------------

class JudgeVerdict(JsonModel):
    """事后大模型裁判的统一判决与评分。"""

    verdict: Literal["pass", "partial", "fail", "uncertain"]
    score: float | None = Field(default=None, ge=0, le=1)
    reasons: list[str] = Field(min_length=1)
    error_tags: list[str] = Field(default_factory=list)
    needs_human_review: bool


class JudgeInput(JsonModel):
    """Judge 输入快照：证据与候选输出必须一起保存以便复核。"""

    task_name: str
    entity_id: str
    evidence: Any
    candidate_output: Any
    rubric_version: str = "v1"
    source_prompt_version: str = "unknown"
    tags: list[str] = Field(default_factory=list)


class JudgeMetricResult(JsonModel):
    """DeepEval 原始指标、确定性检查与可重放输入的审计详情。"""

    geval_score: float | None = Field(default=None, ge=0, le=1)
    geval_reason: str | None = None
    faithfulness_score: float | None = Field(default=None, ge=0, le=1)
    faithfulness_reason: str | None = None
    combined_score: float | None = Field(default=None, ge=0, le=1)
    deterministic_findings: list[dict[str, Any]] = Field(default_factory=list)
    deepeval_version: str
    run_mode: str = "single"
    input_hash: str


class JudgeResult(JsonModel):
    """带任务、模型和版本信息的完整 Judge 结果。"""

    task_name: str
    entity_id: str
    verdict: JudgeVerdict
    rubric_version: str
    model: str
    judge_prompt_version: str
    details: JudgeMetricResult
    input_snapshot: JudgeInput
