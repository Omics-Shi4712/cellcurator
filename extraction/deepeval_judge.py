"""本地 DeepEval Judge 适配层与四类任务的评测规则。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from numbers import Real
from typing import Any

# These settings must be enforced before importing DeepEval.  The adapter is
# local-only even when a caller inherited conflicting process environment.
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "true"
os.environ["ERROR_REPORTING"] = "false"

import deepeval
from deepeval.metrics import FaithfulnessMetric, GEval
from deepeval.models import DeepEvalBaseLLM
from deepeval.test_case import LLMTestCase, SingleTurnParams
from pydantic import BaseModel

from .models import JudgeInput, JudgeMetricResult, JudgeResult, JudgeVerdict


GEVAL_WEIGHT = 0.7
FAITHFULNESS_WEIGHT = 0.3
PASS_SCORE_THRESHOLD = 0.80
PASS_FAITHFULNESS_THRESHOLD = 0.70
PARTIAL_SCORE_THRESHOLD = 0.50
DISAGREEMENT_THRESHOLD = 0.35
JUDGE_PROMPT_VERSION = "deepeval-v1"


@dataclass(frozen=True)
class MetricResult:
    """Normalized score and reason returned by one DeepEval metric."""

    score: float | None
    reason: str | None


@dataclass(frozen=True)
class TaskDefinition:
    """Stable rubric and evaluation steps for one production task."""

    name: str
    criteria: str
    evaluation_steps: tuple[str, ...]


TASK_DEFINITIONS: Mapping[str, TaskDefinition] = {
    "discover_experiment_designs": TaskDefinition(
        name="discover_experiment_designs",
        criteria=(
            "只依据提供的证据判断设计是否真正具有干预时序；检查干预臂拆分、至少两个明确采样阶段、"
            "伪时序排除、EMT 判定和 include/exclude/uncertain 的证据理由。不得使用外部知识补全事实。"
        ),
        evaluation_steps=(
            "只使用 retrieval_context 中的证据，不用外部知识补全实验事实。",
            "核对干预时序、干预臂、采样阶段和配对关系是否被候选输出正确表达。",
            "检查伪时序、EMT relevance 与 status/status_reason 是否符合证据边界。",
            "对证据未覆盖的结论降低评价，不因 JSON 结构完整而默认正确。",
            "给出候选输出中最具体的语义错误或证据支持理由。",
        ),
    ),
    "assign_gsms_to_designs": TaskDefinition(
        name="assign_gsms_to_designs",
        criteria=(
            "只依据提供的证据判断每个 GSM 是否被正确分配到实验设计；检查完整覆盖、共享 Baseline、"
            "多设计归属、未分配原因和设计准入边界，禁止凭空添加或遗漏 GSM。"
        ),
        evaluation_steps=(
            "只使用 retrieval_context 中的证据，不使用外部知识推断 GSM 归属。",
            "核对每个证据中的 GSM 是否被分配、未分配或按规则共享，且没有非法重复。",
            "检查 design_key、unassigned reason 和设计准入边界是否得到证据支持。",
            "把覆盖、重复和遗漏等确定性契约问题与语义问题分别考虑。",
            "证据不足时降低评价，并说明具体缺少的归属依据。",
        ),
    ),
    "extract_design_relationships": TaskDefinition(
        name="extract_design_relationships",
        criteria=(
            "只依据提供的证据判断关系字段是否严格归属于当前 GSM 和当前实验设计；检查 Patient ID 的"
            "广义实验单位语义、Therapeutic regimen recorded in the data source 与 Therapeutic regimen、"
            "Cancer subtype recorded in the data source 与 Cancer subtype 的原始/规范表达，以及剂量、"
            "Original response status、Response group 和 Response group category；禁止把组级信息无条件下推。"
        ),
        evaluation_steps=(
            "只使用 retrieval_context 中的证据，不用外部知识补足关系字段。",
            "逐条核对当前设计成员的 Patient ID、治疗、剂量、癌种和疗效字段来源。",
            "检查 recorded 与规范字段是否区分，并拒绝没有逐样本依据的组级下推。",
            "核对 records 是否与证据中的 GSM 一一对应且没有额外样本。",
            "证据不支持时要求 unknown 及具体原因，而不是猜测具体值。",
        ),
    ),
    "extract_gsm_facts": TaskDefinition(
        name="extract_gsm_facts",
        criteria=(
            "只依据提供的当前 GSM 证据判断 GSM-only 事实；检查 Sampling time 是否规范表达但未执行单位换算"
            "或日期计算、Sampling location 是否为最具体实际采样部位、Sampling cell 与 Cell sorting 是否区分、"
            "Technology 是否为建库技术且未混入 Platform，以及细胞数、年龄、测序方法和 unknown 回填；"
            "禁止借用其他样本或论文信息。"
        ),
        evaluation_steps=(
            "只使用 retrieval_context 中当前 GSM 的证据，不使用其他 GSM、论文或外部知识。",
            "核对九个事实字段是否来自当前 GSM，并区分采样细胞、最终入库细胞和分选信息。",
            "检查 Sampling time、Sampling location 和 Technology 是否按项目定义表达且未越界换算。",
            "未知字段必须写出非空的证据原因，不能通过猜测填充或删除样本。",
            "指出最具体的字段错误、证据支撑或证据缺口。",
        ),
    ),
}

# Kept as a small compatibility view for callers that only need rubric text.
JUDGE_TASKS: Mapping[str, str] = {
    name: definition.criteria for name, definition in TASK_DEFINITIONS.items()
}


def _json_default(value: Any) -> Any:
    """Convert supported structured values before compact JSON encoding."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=True)
    raise TypeError(f"value of type {type(value).__name__} is not JSON compatible")


def serialize_evaluation_value(value: Any) -> str:
    """Return sorted-key compact JSON for evidence/candidate evaluation text."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=_json_default,
    )


def judge_prompt(context: dict[str, Any]) -> str:
    """Return the task rubric and fixed evaluation steps for compatibility callers."""
    task_name = context["task_name"]
    definition = TASK_DEFINITIONS.get(task_name)
    if definition is None:
        raise ValueError(f"no judge rubric for task: {task_name}")
    steps = "\n".join(f"{index}. {step}" for index, step in enumerate(definition.evaluation_steps, 1))
    return (
        "你是一个严格的 GEO 单细胞元数据抽取质量评审员。只依据提供的证据，不使用外部知识。\n"
        f"任务：{task_name}\n"
        f"评审标准：{definition.criteria}\n"
        f"固定评估步骤：\n{steps}\n"
        f"输入：{serialize_evaluation_value(context)}"
    )


def _normalize_response(response: Any) -> Any:
    """Extract the useful value from common LangChain and structured responses."""
    if hasattr(response, "content"):
        content = response.content
        if isinstance(content, (BaseModel, Mapping, str, bytes, bytearray, list)):
            return _normalize_response(content)
    if isinstance(response, (BaseModel, Mapping, str, bytes, bytearray)):
        return response
    content = response
    if isinstance(content, list):
        # OpenAI content blocks are text-bearing dictionaries.  Preserve other
        # blocks as stable JSON rather than exposing a provider-specific repr.
        text_parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                text_parts.append(part)
            elif isinstance(part, Mapping) and isinstance(part.get("text"), str):
                text_parts.append(part["text"])
            else:
                text_parts.append(serialize_evaluation_value(part))
        return "".join(text_parts)
    return content


def _strip_json_fence(value: str) -> str:
    text = value.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            return "\n".join(lines[1:-1]).strip()
    return text


class OpenAICompatibleDeepEvalLLM(DeepEvalBaseLLM):
    """Adapt a LangChain ChatOpenAI-compatible runnable to DeepEval.

    结构化输出兼容性假设：YUNWU/deepseek-v4-flash OpenAI 兼容网关对 OpenAI
    JSON Schema ``response_format``（langchain-openai 默认 ``json_schema``）
    的支持未经验证，因此本适配器显式选择 ``function_calling``（OpenAI tools，
    兼容网关普遍支持）。若运行时不接受 ``method`` 关键字（测试替身或旧版
    runnable），回退到提供方默认行为；任何路径下返回的 JSON 文本都会在
    ``_normalize_generation_result`` 中解析并按 schema 校验（prompt/schema
    解析兜底），失败由调用方按指标异常处理，绝不伪造分数。
    """

    def __init__(self, chat_model: Any, model_name: str):
        self._chat_model = chat_model
        self._model_name = model_name
        super().__init__(model=model_name)

    def load_model(self) -> Any:
        return self._chat_model

    def _structured_runnable(self, schema: type[BaseModel]) -> Any:
        """Build a schema-constrained runnable with an explicit gateway strategy."""
        factory = getattr(self._chat_model, "with_structured_output", None)
        if factory is None:
            return self._chat_model
        try:
            return factory(schema, method="function_calling")
        except TypeError:
            # 不接受 method 关键字（如测试 FakeChatModel 或旧版 runnable）时
            # 使用提供方默认策略；JSON 文本解析兜底仍然生效。
            return factory(schema)

    def generate(self, prompt: str, schema: type[BaseModel] | None = None) -> str | BaseModel:
        runnable = self._structured_runnable(schema) if schema is not None else self._chat_model
        return self._normalize_generation_result(runnable.invoke(prompt), schema)

    async def a_generate(
        self, prompt: str, schema: type[BaseModel] | None = None
    ) -> str | BaseModel:
        runnable = self._structured_runnable(schema) if schema is not None else self._chat_model
        return self._normalize_generation_result(await runnable.ainvoke(prompt), schema)

    def get_model_name(self) -> str:
        return self._model_name

    @staticmethod
    def _normalize_generation_result(
        response: Any, schema: type[BaseModel] | None
    ) -> str | BaseModel:
        normalized = _normalize_response(response)
        if schema is not None:
            if isinstance(normalized, schema):
                return normalized
            if isinstance(normalized, BaseModel):
                return schema.model_validate(normalized.model_dump(mode="python"))
            if isinstance(normalized, Mapping):
                return schema.model_validate(normalized)
            if isinstance(normalized, (bytes, bytearray)):
                normalized = normalized.decode("utf-8")
            if isinstance(normalized, str):
                parsed = json.loads(_strip_json_fence(normalized))
                return schema.model_validate(parsed)
            return schema.model_validate(normalized)

        if isinstance(normalized, BaseModel):
            return serialize_evaluation_value(normalized)
        if isinstance(normalized, Mapping):
            return serialize_evaluation_value(normalized)
        if isinstance(normalized, (bytes, bytearray)):
            return normalized.decode("utf-8")
        if isinstance(normalized, str):
            return normalized
        return serialize_evaluation_value(normalized)


def _model_name(chat_model: Any) -> str:
    for attribute in ("model_name", "model"):
        value = getattr(chat_model, attribute, None)
        if isinstance(value, str) and value:
            return value
    return "unknown"


def _metric_score(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    score = float(value)
    if not math.isfinite(score) or not 0 <= score <= 1:
        return None
    return score


def _metric_result(metric: Any, returned_score: Any) -> MetricResult:
    score_value = _metric_score(getattr(metric, "score", None))
    if score_value is None:
        score_value = _metric_score(returned_score)
    reason = getattr(metric, "reason", None)
    if reason is not None and not isinstance(reason, str):
        reason = None
    return MetricResult(score_value, reason)


def run_geval(metric: GEval, test_case: LLMTestCase) -> MetricResult:
    """Run GEval with local-only result logging disabled."""
    score = metric.measure(test_case, _log_metric_to_confident=False)
    return _metric_result(metric, score)


def run_faithfulness(metric: FaithfulnessMetric, test_case: LLMTestCase) -> MetricResult:
    """Run FaithfulnessMetric with local-only result logging disabled."""
    score = metric.measure(test_case, _log_metric_to_confident=False)
    return _metric_result(metric, score)


def _plain_value(value: Any) -> Any:
    """Return a JSON-compatible value, or ``None`` when conversion fails."""
    try:
        return json.loads(serialize_evaluation_value(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _is_empty_value(value: Any) -> bool:
    plain = _plain_value(value)
    if plain is None:
        return True
    if isinstance(plain, str):
        return not plain.strip()
    return isinstance(plain, (Mapping, list, tuple)) and len(plain) == 0


def _finding(tag: str, severity: str, message: str) -> dict[str, Any]:
    return {"tag": tag, "severity": severity, "message": message}


def _field_value(mapping: Mapping[str, Any], field: str) -> tuple[bool, Any]:
    aliases = [field]
    if field == "Sample ID":
        aliases.append("sample_id")
    elif field == "Patient ID":
        aliases.append("patient_id")
    elif field == "Therapeutic regimen recorded in the data source":
        aliases.append("therapeutic_regimen_recorded")
    elif field == "Therapeutic regimen":
        aliases.append("therapeutic_regimen")
    elif field == "Additional information about the therapeutic regimen":
        aliases.append("additional_therapeutic_regimen_information")
    elif field == "Drug type":
        aliases.append("drug_type")
    elif field == "Administration dosage":
        aliases.append("administration_dosage")
    elif field == "Cancer subtype recorded in the data source":
        aliases.append("cancer_subtype_recorded")
    elif field == "Cancer subtype":
        aliases.append("cancer_subtype")
    elif field == "Primary or Metastatic":
        aliases.append("primary_or_metastatic")
    elif field == "Additional information about the cancer":
        aliases.append("additional_cancer_information")
    elif field == "Original response status":
        aliases.append("original_response_status")
    elif field == "Response group":
        aliases.append("response_group")
    elif field == "Response group category":
        aliases.append("response_group_category")
    elif field == "Sampling time":
        aliases.append("sampling_time")
    elif field == "Sampling location":
        aliases.append("sampling_location")
    elif field == "Sampling location category":
        aliases.append("sampling_location_category")
    elif field == "Sampling cell":
        aliases.append("sampling_cell")
    elif field == "Cell sorting":
        aliases.append("cell_sorting")
    elif field == "Number of cells in the sample":
        aliases.append("number_of_cells")
    elif field == "Technology":
        aliases.append("technology")
    elif field == "Age":
        aliases.append("age")
    elif field == "Sequencing method":
        aliases.append("sequencing_method")
    for alias in aliases:
        if alias in mapping:
            return True, mapping[alias]
    return False, None


def _top_level_shape_findings(
    task_name: str, candidate: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Check container types separately from required-key checks."""
    findings: list[dict[str, Any]] = []
    containers: dict[str, tuple[tuple[str, type[Any]], ...]] = {
        "discover_experiment_designs": (("gse_summary", str), ("designs", list)),
        "assign_gsms_to_designs": (
            ("design_assignments", list),
            ("unassigned_gsms", list),
        ),
        "extract_design_relationships": (("records", list),),
        "extract_gsm_facts": tuple(
            (field, str)
            for field in (
                "Sampling time",
                "Sampling location",
                "Sampling location category",
                "Sampling cell",
                "Cell sorting",
                "Number of cells in the sample",
                "Technology",
                "Age",
                "Sequencing method",
            )
        ),
    }
    for field, expected_type in containers[task_name]:
        present, value = _field_value(candidate, field)
        if present and not isinstance(value, expected_type):
            findings.append(
                _finding(
                    "invalid_top_level_shape",
                    "severe",
                    f"{field} must be a {expected_type.__name__}",
                )
            )
    return findings


def _required_field_findings(
    task_name: str, candidate: Mapping[str, Any]
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    top_level: dict[str, tuple[str, ...]] = {
        "discover_experiment_designs": (("gse_summary",), ("designs",)),
        "assign_gsms_to_designs": (("design_assignments",), ("unassigned_gsms",)),
        "extract_design_relationships": (("records",),),
        "extract_gsm_facts": tuple(
            (field,) for field in (
                "Sampling time",
                "Sampling location",
                "Sampling location category",
                "Sampling cell",
                "Cell sorting",
                "Number of cells in the sample",
                "Technology",
                "Age",
                "Sequencing method",
            )
        ),
    }
    for aliases in top_level[task_name]:
        if not any(_field_value(candidate, alias)[0] for alias in aliases):
            findings.append(
                _finding(
                    "missing_required_field",
                    "severe",
                    f"candidate output is missing required field {aliases[0]}",
                )
            )

    def check_items(field: str, required: tuple[str, ...], label: str) -> None:
        present, items = _field_value(candidate, field)
        if not present or not isinstance(items, list):
            return
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                findings.append(
                    _finding(
                        "invalid_nested_shape",
                        "severe",
                        f"{label}[{index}] must be an object",
                    )
                )
                continue
            for required_field in required:
                if not _field_value(item, required_field)[0]:
                    findings.append(
                        _finding(
                            "missing_required_field",
                            "severe",
                            f"{label}[{index}] is missing required field {required_field}",
                        )
                    )

    if task_name == "discover_experiment_designs":
        check_items(
            "designs",
            (
                "subject_model_scope",
                "intervention_arm",
                "time_relationship",
                "pairing_description",
                "experiment_design",
                "assignment_criteria",
                "shared_baseline_criteria",
                "emt_relevance",
                "status",
                "status_reason",
            ),
            "designs",
        )
    elif task_name == "assign_gsms_to_designs":
        check_items("design_assignments", ("design_key", "gsm_ids"), "design_assignments")
        check_items("unassigned_gsms", ("gsm_id", "reason"), "unassigned_gsms")
    elif task_name == "extract_design_relationships":
        check_items(
            "records",
            (
                "Sample ID",
                "Patient ID",
                "Therapeutic regimen recorded in the data source",
                "Therapeutic regimen",
                "Additional information about the therapeutic regimen",
                "Drug type",
                "Administration dosage",
                "Cancer subtype recorded in the data source",
                "Cancer subtype",
                "Primary or Metastatic",
                "Additional information about the cancer",
                "Original response status",
                "Response group",
                "Response group category",
            ),
            "records",
        )
    return findings


_ID_KEY_RE = re.compile(r"(?:gsm|sample)[ _-]*id(?:s)?$", re.IGNORECASE)
_GSM_RE = re.compile(r"^GSM[0-9A-Za-z_.-]+$", re.IGNORECASE)


def _collect_expected_ids(value: Any) -> list[str]:
    ids: list[str] = []

    def add(item: Any) -> None:
        if isinstance(item, str) and _GSM_RE.fullmatch(item.strip()):
            item = item.strip()
            if item not in ids:
                ids.append(item)
        elif isinstance(item, list):
            for nested in item:
                add(nested)

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            for key in sorted(node, key=str):
                nested = node[key]
                if isinstance(key, str) and _ID_KEY_RE.search(key):
                    add(nested)
                visit(nested)
        elif isinstance(node, list):
            for nested in node:
                visit(nested)

    visit(value)
    return ids


def _assignment_ids(candidate: Mapping[str, Any]) -> tuple[list[str], list[set[str]]]:
    assigned: list[str] = []
    groups: list[set[str]] = []
    groups_value = candidate.get("design_assignments", [])
    if isinstance(groups_value, list):
        for item in groups_value:
            if not isinstance(item, Mapping):
                continue
            ids = item.get("gsm_ids", [])
            if isinstance(ids, list):
                groups.append(set(str(value) for value in ids if isinstance(value, str)))
                assigned.extend(value for value in ids if isinstance(value, str))
    unassigned = candidate.get("unassigned_gsms", [])
    if isinstance(unassigned, list):
        ids = [
            item.get("gsm_id")
            for item in unassigned
            if isinstance(item, Mapping) and isinstance(item.get("gsm_id"), str)
        ]
        groups.append(set(ids))
        assigned.extend(ids)
    return assigned, groups


def _relationship_ids(candidate: Mapping[str, Any]) -> list[str]:
    records = candidate.get("records", [])
    if not isinstance(records, list):
        return []
    ids: list[str] = []
    for item in records:
        if isinstance(item, Mapping):
            present, value = _field_value(item, "Sample ID")
            if present and isinstance(value, str):
                ids.append(value)
    return ids


def _id_findings(
    task_name: str, evidence: Any, candidate: Mapping[str, Any]
) -> list[dict[str, Any]]:
    if task_name not in {"assign_gsms_to_designs", "extract_design_relationships"}:
        return []
    expected = set(_collect_expected_ids(evidence))
    if task_name == "assign_gsms_to_designs":
        actual, _ = _assignment_ids(candidate)
        findings: list[dict[str, Any]] = []
        design_assignments = candidate.get("design_assignments", [])
        if isinstance(design_assignments, list):
            for item in design_assignments:
                if isinstance(item, Mapping) and isinstance(item.get("gsm_ids"), list):
                    values = [value for value in item["gsm_ids"] if isinstance(value, str)]
                    duplicates = sorted({value for value in values if values.count(value) > 1})
                    if duplicates:
                        findings.append(
                            _finding(
                                "duplicate_sample_id",
                                "severe",
                                f"a design assignment repeats GSM IDs: {', '.join(duplicates)}",
                            )
                        )
        unassigned = candidate.get("unassigned_gsms", [])
        if isinstance(unassigned, list):
            values = [
                item.get("gsm_id")
                for item in unassigned
                if isinstance(item, Mapping) and isinstance(item.get("gsm_id"), str)
            ]
            duplicates = sorted({value for value in values if values.count(value) > 1})
            if duplicates:
                findings.append(
                    _finding(
                        "duplicate_sample_id",
                        "severe",
                        f"unassigned GSM IDs repeat: {', '.join(duplicates)}",
                    )
                )
        assigned_ids: set[str] = set()
        if isinstance(design_assignments, list):
            for item in design_assignments:
                if isinstance(item, Mapping) and isinstance(item.get("gsm_ids"), list):
                    assigned_ids.update(value for value in item["gsm_ids"] if isinstance(value, str))
        unassigned_ids: set[str] = set()
        if isinstance(unassigned, list):
            unassigned_ids = {
                item.get("gsm_id")
                for item in unassigned
                if isinstance(item, Mapping) and isinstance(item.get("gsm_id"), str)
            }
        overlap = sorted(assigned_ids & unassigned_ids)
        if overlap:
            findings.append(
                _finding(
                    "overlapping_sample_id",
                    "severe",
                    f"GSM IDs are both assigned and unassigned: {', '.join(overlap)}",
                )
            )
    else:
        actual = _relationship_ids(candidate)
        findings = []
        duplicates = sorted({value for value in actual if actual.count(value) > 1})
        if duplicates:
            findings.append(
                _finding(
                    "duplicate_sample_id",
                    "severe",
                    f"relationship records repeat GSM IDs: {', '.join(duplicates)}",
                )
            )
    if expected:
        actual_set = set(actual)
        omitted = sorted(expected - actual_set)
        unexpected = sorted(actual_set - expected)
        if omitted:
            findings.append(
                _finding(
                    "omitted_sample_id",
                    "severe",
                    f"candidate output omits expected GSM IDs: {', '.join(omitted)}",
                )
            )
        if unexpected:
            findings.append(
                _finding(
                    "unexpected_sample_id",
                    "severe",
                    f"candidate output contains un evidenced GSM IDs: {', '.join(unexpected)}",
                )
            )
    return findings


def _unknown_without_reason(value: str) -> bool:
    text = value.strip()
    lowered = text.casefold()
    if lowered in {"unknown", "未知"}:
        return True
    for prefix in ("unknown", "未知"):
        if lowered.startswith(prefix):
            remainder = text[len(prefix):].strip()
            if remainder.startswith((":", "：", "-", "—", ";")):
                remainder = remainder[1:].strip()
            return not remainder
    return False


def _unknown_findings(candidate: Any) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    def visit(node: Any, path: str) -> None:
        if isinstance(node, Mapping):
            for key in sorted(node, key=str):
                value = node[key]
                visit(value, f"{path}.{key}" if path else str(key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                visit(value, f"{path}[{index}]")
        elif isinstance(node, str) and _unknown_without_reason(node):
            findings.append(
                _finding(
                    "unknown_without_reason",
                    "minor",
                    f"{path} uses unknown without a non-empty evidence reason",
                )
            )

    visit(candidate, "")
    return findings


def _has_non_identifier_evidence(evidence: Any) -> bool:
    plain = _plain_value(evidence)
    if plain is None:
        return False

    def visit(node: Any, key: str | None = None) -> bool:
        if isinstance(node, Mapping):
            return any(visit(value, str(name)) for name, value in node.items())
        if isinstance(node, list):
            return any(visit(value, key) for value in node)
        if key and _ID_KEY_RE.search(key):
            return False
        if node is None:
            return False
        if isinstance(node, str):
            return bool(node.strip())
        return True

    return visit(plain)


def deterministic_findings(
    task_name: str, evidence: Any, candidate_output: Any
) -> list[dict[str, Any]]:
    """Apply stable schema, coverage, evidence, and unknown-value checks."""
    findings: list[dict[str, Any]] = []
    if task_name not in TASK_DEFINITIONS:
        findings.append(
            _finding("unknown_task", "severe", f"unknown Judge task name: {task_name}")
        )

    if _plain_value(evidence) is None:
        findings.append(
            _finding("invalid_evidence", "severe", "evidence is not JSON compatible")
        )
    elif _is_empty_value(evidence) or not _has_non_identifier_evidence(evidence):
        findings.append(
            _finding(
                "insufficient_evidence",
                "minor",
                "evidence has no substantive field value for an evidence-only evaluation",
            )
        )

    candidate = _plain_value(candidate_output)
    if candidate is None:
        findings.append(
            _finding(
                "invalid_candidate_output",
                "severe",
                "candidate output is not JSON compatible",
            )
        )
        return findings
    if _is_empty_value(candidate):
        findings.append(
            _finding("empty_candidate_output", "severe", "candidate output must be non-empty")
        )
    if task_name not in TASK_DEFINITIONS:
        return findings
    if not isinstance(candidate, Mapping):
        findings.append(
            _finding(
                "invalid_top_level_shape",
                "severe",
                f"{task_name} candidate output must be a JSON object",
            )
        )
        return findings

    findings.extend(_required_field_findings(task_name, candidate))
    findings.extend(_top_level_shape_findings(task_name, candidate))
    findings.extend(_id_findings(task_name, evidence, candidate))
    findings.extend(_unknown_findings(candidate))
    return findings


def _input_hash(payload: JudgeInput) -> str:
    try:
        serialized = serialize_evaluation_value(payload.model_dump(mode="json"))
    except (TypeError, ValueError, OverflowError):
        # Invalid inputs are still identified without putting their repr in a
        # log or error message.  Normal JudgeInput values use the branch above.
        fallback = {
            "task_name": payload.task_name,
            "entity_id": payload.entity_id,
            "rubric_version": payload.rubric_version,
            "source_prompt_version": payload.source_prompt_version,
            "evidence_type": type(payload.evidence).__name__,
            "candidate_output_type": type(payload.candidate_output).__name__,
        }
        serialized = serialize_evaluation_value(fallback)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _short_reason(prefix: str, reason: str | None) -> str | None:
    if not reason or not reason.strip():
        return None
    text = " ".join(reason.split())
    if len(text) > 220:
        text = f"{text[:217]}..."
    return f"{prefix}: {text}"


def _error_tags(
    findings: list[dict[str, Any]],
    *,
    metric_disagreement: bool,
    model_error: bool,
    parse_error: bool,
    faithfulness_score: float | None,
) -> list[str]:
    tags: set[str] = set()
    schema_tags = {
        "invalid_candidate_output",
        "empty_candidate_output",
        "invalid_top_level_shape",
        "invalid_nested_shape",
        "missing_required_field",
        "duplicate_sample_id",
        "omitted_sample_id",
        "unexpected_sample_id",
        "overlapping_sample_id",
        "unknown_task",
    }
    business_tags = {"unknown_without_reason", "invalid_evidence"}
    for item in findings:
        if item["tag"] in schema_tags:
            tags.add("schema")
        if item["tag"] in business_tags:
            tags.add("business_rule")
        if item["tag"] == "insufficient_evidence":
            tags.add("insufficient_evidence")
    if faithfulness_score is not None and faithfulness_score < PASS_FAITHFULNESS_THRESHOLD:
        tags.add("faithfulness")
    if metric_disagreement:
        tags.add("metric_disagreement")
    if model_error:
        tags.add("model_error")
    if parse_error:
        tags.add("parse_error")
    order = (
        "faithfulness",
        "schema",
        "business_rule",
        "metric_disagreement",
        "insufficient_evidence",
        "model_error",
        "parse_error",
    )
    return [tag for tag in order if tag in tags]


class DeepEvalEvaluator:
    """Run task-specific GEval and evidence-faithfulness metrics locally.

    线程安全说明：DeepEval 4.x 的 ``measure`` 会改写实例状态（score、reason、
    verbose_logs、token 计数等），因此每次评估都新建指标实例，避免并发回归
    （``run_regression`` 的 ThreadPoolExecutor）下跨 case 的分数/reason 错配，
    同时保留有界并发。
    """

    task_definitions: Mapping[str, TaskDefinition]

    def __init__(
        self,
        chat_model: Any,
        model_name: str | None = None,
        task_definitions: Mapping[str, TaskDefinition] | None = None,
    ) -> None:
        self.model_name = model_name or _model_name(chat_model)
        self.llm = (
            chat_model
            if isinstance(chat_model, OpenAICompatibleDeepEvalLLM)
            else OpenAICompatibleDeepEvalLLM(chat_model, self.model_name)
        )
        self.task_definitions = dict(task_definitions or TASK_DEFINITIONS)
        self.evaluation_params = [
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
            SingleTurnParams.RETRIEVAL_CONTEXT,
        ]

    def _geval(self, task_name: str) -> GEval:
        definition = self.task_definitions[task_name]
        return GEval(
            name=task_name,
            criteria=definition.criteria,
            evaluation_steps=list(definition.evaluation_steps),
            evaluation_params=self.evaluation_params,
            model=self.llm,
            async_mode=False,
            verbose_mode=False,
        )

    def _faithfulness(self) -> FaithfulnessMetric:
        return FaithfulnessMetric(
            model=self.llm,
            async_mode=False,
            verbose_mode=False,
        )

    def evaluate(self, payload: JudgeInput, *, run_mode: str = "single") -> JudgeResult:
        input_hash = _input_hash(payload)
        findings = deterministic_findings(
            payload.task_name, payload.evidence, payload.candidate_output
        )
        geval_result: MetricResult | None = None
        faithfulness_result: MetricResult | None = None
        model_error = False
        parse_error = False

        try:
            candidate_text = serialize_evaluation_value(payload.candidate_output)
            evidence_text = serialize_evaluation_value(payload.evidence)
        except (TypeError, ValueError, OverflowError):
            parse_error = True
            candidate_text = None
            evidence_text = None

        if candidate_text is not None and evidence_text is not None and payload.task_name in self.task_definitions:
            definition = self.task_definitions[payload.task_name]
            test_case = LLMTestCase(
                input=(
                    f"评测任务：{definition.name}\n"
                    f"评测标准：{definition.criteria}\n"
                    f"实体：{payload.entity_id}"
                ),
                actual_output=candidate_text,
                retrieval_context=[evidence_text],
                metadata={
                    "task_name": payload.task_name,
                    "entity_id": payload.entity_id,
                    "rubric_version": payload.rubric_version,
                    "source_prompt_version": payload.source_prompt_version,
                    "input_hash": input_hash,
                },
            )
            try:
                geval_result = run_geval(self._geval(payload.task_name), test_case)
            except Exception:
                model_error = True
            try:
                faithfulness_result = run_faithfulness(self._faithfulness(), test_case)
            except Exception:
                model_error = True
        else:
            if payload.task_name not in self.task_definitions:
                parse_error = True

        geval_score = geval_result.score if geval_result is not None else None
        faithfulness_score = (
            faithfulness_result.score if faithfulness_result is not None else None
        )
        geval_reason = geval_result.reason if geval_result is not None else None
        faithfulness_reason = (
            faithfulness_result.reason if faithfulness_result is not None else None
        )
        if geval_result is not None and geval_score is None:
            parse_error = True
        if faithfulness_result is not None and faithfulness_score is None:
            parse_error = True
        if geval_result is not None and not geval_reason:
            parse_error = True
        if faithfulness_result is not None and not faithfulness_reason:
            parse_error = True

        combined_score: float | None = None
        if geval_score is not None and faithfulness_score is not None:
            combined_score = GEVAL_WEIGHT * geval_score + FAITHFULNESS_WEIGHT * faithfulness_score

        metric_disagreement = (
            geval_score is not None
            and faithfulness_score is not None
            and abs(geval_score - faithfulness_score) > DISAGREEMENT_THRESHOLD
        )
        tags = _error_tags(
            findings,
            metric_disagreement=metric_disagreement,
            model_error=model_error,
            parse_error=parse_error,
            faithfulness_score=faithfulness_score,
        )
        severe = any(item["severity"] == "severe" for item in findings)
        minor = any(item["severity"] == "minor" for item in findings)
        hard_empty_evidence = _is_empty_value(payload.evidence)
        metric_uncertain = (
            model_error
            or parse_error
            or metric_disagreement
            or combined_score is None
            or hard_empty_evidence
        )

        if severe:
            verdict_label = "fail"
        elif metric_uncertain:
            verdict_label = "uncertain"
        elif combined_score is not None and combined_score < PARTIAL_SCORE_THRESHOLD:
            verdict_label = "fail"
        elif (
            combined_score is not None
            and combined_score >= PASS_SCORE_THRESHOLD
            and faithfulness_score is not None
            and faithfulness_score >= PASS_FAITHFULNESS_THRESHOLD
            and not minor
        ):
            verdict_label = "pass"
        else:
            verdict_label = "partial"

        reasons: list[str] = []
        if severe and findings:
            reasons.append(str(findings[0]["message"]))
        elif "insufficient_evidence" in tags:
            reasons.append("evidence is empty or insufficient for an evidence-only evaluation")
        elif metric_disagreement:
            reasons.append("GEval and Faithfulness scores disagree")
        elif model_error:
            reasons.append("a DeepEval metric failed")
        elif parse_error:
            reasons.append("a metric score or reason could not be parsed")
        elif combined_score is None:
            reasons.append("no valid combined metric score is available")
        elif combined_score < PARTIAL_SCORE_THRESHOLD:
            reasons.append("combined score is below 0.50")
        elif minor:
            reasons.append("a deterministic rule risk requires review")
        else:
            reasons.extend(
                item
                for item in (
                    _short_reason("GEval", geval_reason),
                    _short_reason("Faithfulness", faithfulness_reason),
                )
                if item is not None
            )
        if not reasons:
            reasons.append(f"Judge verdict: {verdict_label}")

        verdict = JudgeVerdict(
            verdict=verdict_label,
            score=combined_score,
            reasons=reasons,
            error_tags=tags,
            needs_human_review=(
                verdict_label != "pass"
                or bool(findings)
                or metric_disagreement
                or model_error
                or parse_error
            ),
        )
        details = JudgeMetricResult(
            geval_score=geval_score,
            geval_reason=geval_reason,
            faithfulness_score=faithfulness_score,
            faithfulness_reason=faithfulness_reason,
            combined_score=combined_score,
            deterministic_findings=findings,
            deepeval_version=getattr(deepeval, "__version__", "unknown"),
            run_mode=run_mode,
            input_hash=input_hash,
        )
        return JudgeResult(
            task_name=payload.task_name,
            entity_id=payload.entity_id,
            verdict=verdict,
            rubric_version=payload.rubric_version,
            model=self.model_name,
            judge_prompt_version=JUDGE_PROMPT_VERSION,
            details=details,
            input_snapshot=payload,
        )


def build_deepeval_evaluator(
    chat_model: Any, model_name: str | None = None
) -> DeepEvalEvaluator:
    """Build a local evaluator around an existing ChatOpenAI-compatible runnable."""
    return DeepEvalEvaluator(chat_model, model_name=model_name)


def evaluate_judge_input(
    payload: JudgeInput,
    evaluator: DeepEvalEvaluator,
    *,
    run_mode: str = "single",
) -> JudgeResult:
    """Evaluate one persisted Judge input through the local adapter."""
    return evaluator.evaluate(payload, run_mode=run_mode)
