"""主表逐格人工复核评估：对最终主表的每个可疑单元格做 pass/flag 判定。"""

from __future__ import annotations

import csv
import json
import os
import tempfile
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Sequence

from pydantic import BaseModel

from extraction.models import SAMPLE_INFO_COLUMNS, SAMPLE_INFO_NARROW_COLUMNS, NONTIMECOURSE_MARKER

from .deepeval_judge import _unknown_without_reason
from .inputs import ExtractionInputs
from .pipeline import DESIGN_FIELDS, FACT_FIELDS, card, gse_context
from .tasks import stable_hash

# 关系块共 14 列（含 Sample ID）；Sample ID 是确定性列，不参与逐格复核，
# 因此评估列是去掉 Sample ID 的 13 列。顺序与 SAMPLE_INFO_COLUMNS 一致。
RELATIONSHIP_COLUMNS = (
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
)
FACTS_COLUMNS = (
    "Sampling time", "Sampling location", "Sampling location category", "Sampling cell",
    "Cell sorting", "Number of cells in the sample", "Technology", "Age", "Sequencing method",
)
DESIGN_LEVEL_COLUMNS = ("Experiment design", "EMT relevance")
# Step 2 抽取任务整体失败时由 pipeline 生成的占位 unknown 原因短语。
# 一旦出现这些短语，说明该 GSM 的关系/事实任务整批失败，样本未被抽取，
# 而不是"来源确实无值"。评审必须识别为应填值，而不是交给 LLM 逐格碰运气。
# 同步更新时需同时维护 en/zh 两套；来源见 pipeline._unknown_relationship / ._unknown_facts。
EXTRACTION_FAILURE_PLACEHOLDERS = (
    "relationship task request failed",
    "GSM fact extraction failed",
    "关系字段任务请求失败",
    "GSM事实抽取失败",
)
# 空串 / 裸 unknown 等确定性 flag 的规范修正值：来源确实未记录该字段，写 unknown 时给出统一原因。
FALLBACK_UNKNOWN_VALUE = "unknown: 该字段证据不足/未记录"
# 行级逐格复核列 = 关系 13 + facts 9 = 22（spec 写 23 为含 Sample ID 的笔误）。
# 顺序必须与 SAMPLE_INFO_COLUMNS 一致：facts 块（Sampling time 等）在规范顺序中位于
# Original response status / Response group 等关系列之前，故不能简单 关系+facts 拼接，
# 而需按 SAMPLE_INFO_COLUMNS 过滤（见 test_row_evaluated_columns_keep_sample_info_order）。
ROW_EVALUATED_COLUMNS = tuple(
    c for c in SAMPLE_INFO_COLUMNS if c in RELATIONSHIP_COLUMNS + FACTS_COLUMNS
)
CELL_AUDIT_SUBDIR = ".sample_info_work/v2/cell_audit"
# 断点续跑缓存身份的一部分；修改下面任一评审规则/角色文案后必须手动 +1，
# 否则旧缓存会被误判为仍然有效（同类"手动同步维护"约定见 EXTRACTION_FAILURE_PLACEHOLDERS）：
# CELL_AUDIT_ROLE(_EN)、_CELL_ISSUES(_EN)、_ROW_RULES(_EN)、_DESIGN_RULES_ZH/_EN。
CELL_AUDIT_PROMPT_VERSION = 1


class CellIssue(StrEnum):
    UNSUPPORTED = "unsupported"
    SHOULD_BE_UNKNOWN = "should_be_unknown"
    SHOULD_HAVE_VALUE = "should_have_value"


class CellVerdict(BaseModel):
    cell: str
    verdict: Literal["pass", "flag"]
    issue: CellIssue | None = None
    evidence_source: Literal["gsm_facts", "design_relationship", "design_level"]
    reason: str = ""
    # flag 时 LLM 依据证据切片给出的建议修正值（可直接替换原单元格）；pass 必须为空。
    # 向后兼容：旧 rows/*.json 无此字段时解析为 None，融合逻辑按"无修正值"处理。
    corrected_value: str | None = None


class RowAuditCells(BaseModel):
    cells: list[CellVerdict]


class DesignAuditCells(BaseModel):
    cells: list[CellVerdict]


@dataclass(frozen=True)
class AuditedCell:
    verdict: CellVerdict
    deterministic: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {**self.verdict.model_dump(mode="json"), "deterministic": self.deterministic}


def _evidence_source(column: str) -> Literal["gsm_facts", "design_relationship", "design_level"]:
    if column in FACTS_COLUMNS:
        return "gsm_facts"
    if column in RELATIONSHIP_COLUMNS:
        return "design_relationship"
    return "design_level"


def _is_extraction_failure_placeholder(value: str) -> bool:
    """判断某格是否为 Step 2 抽取任务失败产生的占位 unknown 原因。

    这类占位表示该 GSM 的关系/事实任务整批失败，样本未被抽取，而不是来源
    确实没有该字段。命中即视为该 GSM 需要重跑，而非"证据不足写 unknown"。
    """
    text = value.strip()
    lowered = text.casefold()
    for marker in EXTRACTION_FAILURE_PLACEHOLDERS:
        if marker.casefold() in lowered:
            return True
    return False


def deterministic_cell_verdict(column: str, value: str) -> AuditedCell | None:
    """对单格应用确定性兜底：空串或裸 unknown（无非空原因）→ 直接 flag；否则 None 交给 LLM。"""
    if value == NONTIMECOURSE_MARKER:
        return AuditedCell(CellVerdict(
            cell=column, verdict="pass",
            evidence_source=_evidence_source(column),
            reason="非时序设计下该时序/疗效字段标记为不适用",
        ), deterministic=True)
    if not value.strip():
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_BE_UNKNOWN,
            evidence_source=_evidence_source(column),
            reason="单元格值为空串，证据不足时应写 unknown: <具体原因>",
            corrected_value=FALLBACK_UNKNOWN_VALUE,
        ), deterministic=True)
    if _is_extraction_failure_placeholder(value):
        # 抽取任务失败占位：corrected_value 恒为 None，融合逻辑保持原占位值并标 extraction_failed。
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_HAVE_VALUE,
            evidence_source=_evidence_source(column),
            reason="该GSM抽取任务失败，占位值不能代表证据不足；请重跑抽取后复核",
        ), deterministic=True)
    if _unknown_without_reason(value):
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_BE_UNKNOWN,
            evidence_source=_evidence_source(column),
            reason="unknown 缺少非空原因，应写 unknown: <具体原因>",
            corrected_value=FALLBACK_UNKNOWN_VALUE,
        ), deterministic=True)
    return None


def _design_status(row: dict[str, str]) -> str:
    """按行内 Experiment design type 列推导设计状态；缺省按时序 include。"""
    return "exclude" if row.get("Experiment design type") == "非时序" else "include"


def row_audit_context(row: dict[str, str], inputs: ExtractionInputs, *,
                      paper_briefs: Sequence[dict[str, str]] | None = None) -> dict[str, Any]:
    """构造行级逐格评审的完整证据切片与候选值（每格知道自己属于哪一片）。"""
    gse = row["Source dataset"]
    gsm = row["Sample ID"]
    metadata = inputs.gsm_cache[gsm]
    return {
        "row_identity": {
            "Source dataset": gse,
            "Experiment design ID": row["Experiment design ID"],
            "Sample ID": gsm,
        },
        "design_context": {
            "gse_context": gse_context(gse, inputs.gse_cache[gse]),
            "experiment_design": row.get("Experiment design", ""),
            "status": _design_status(row),
        },
        "facts_evidence": card(gsm, metadata, FACT_FIELDS),
        "relationship_evidence": {
            "gsm_card": card(gsm, metadata, DESIGN_FIELDS),
            "design_context": {"experiment_design": row.get("Experiment design", ""), "status": _design_status(row)},
            "paper_briefs": [dict(item) for item in (paper_briefs or [])],
        },
        "candidate_values": {column: row.get(column, "") for column in ROW_EVALUATED_COLUMNS},
    }


def design_audit_context(gse: str, design_id: str, design_rows: Sequence[dict[str, str]],
                         inputs: ExtractionInputs) -> dict[str, Any]:
    """构造设计级 2 格评审的证据切片：设计上下文 + 成员 GSM 卡片。"""
    first = design_rows[0]
    members = sorted({item["Sample ID"] for item in design_rows})
    # 候选值（Experiment design / EMT relevance）只进 candidate_values，不混入设计上下文：
    # 评审对象本身就是这些候选文本，若同时出现在证据里会让 judge 偏向 pass（循环证据）。
    return {
        "design_identity": {"Source dataset": gse, "Experiment design ID": design_id},
        "design_context": {
            "gse_context": gse_context(gse, inputs.gse_cache[gse]),
            "status": _design_status(first),
        },
        "member_gsms": [card(gsm, inputs.gsm_cache[gsm]) for gsm in members],
        "candidate_values": {column: first.get(column, "") for column in DESIGN_LEVEL_COLUMNS},
    }


CELL_AUDIT_ROLE = "你是一个严格的 GEO 单细胞元数据逐格复核评审员。只依据提供的证据切片判断每个单元格，不使用外部知识。"
CELL_AUDIT_ROLE_EN = (
    "You are a strict cell-level reviewer for GEO single-cell metadata extraction. "
    "Judge every cell only from the supplied evidence slices and never use outside knowledge."
)

_CELL_ISSUES = """三种问题判定（每格最多标一个主问题）：
- unsupported（证据不支持/幻觉）：格子写了具体值，但对应证据切片里找不到支撑，或值与证据冲突。
- should_be_unknown（应填 unknown）：证据不足或该 GSM 未记录，却写了具体值（而不是 unknown: <具体原因>）。
- should_have_value（不应是 unknown）：证据明确支撑某个值，却写了 unknown: <具体原因>。"""

_CELL_ISSUES_EN = """Three issue types (one primary issue per cell at most):
- unsupported: the cell holds a concrete value with no support in its evidence slice, or the value conflicts with the evidence.
- should_be_unknown: the evidence is insufficient or the GSM does not record the fact, yet a concrete value was written instead of `unknown: <specific reason>`.
- should_have_value: the evidence clearly supports a value, yet the cell was written as `unknown: <specific reason>`."""

_ROW_RULES = """判定原则：
1. 只依据证据切片，不使用外部知识、不推测。证据不足时单元格应当 unknown: <具体原因>，不能靠猜填值。
2. 一个单元格最多标记一个主问题；既找不到证据又写了具体值时归为 unsupported。
3. 证据切片与列的对应关系：facts 证据切片只用于判断 facts 列（Sampling time ~ Sequencing method）；
   关系证据切片只用于判断关系列（Patient ID ~ Response group category）。
4. 只对待判定列给出判定；其余列已被确定性规则处理，不要返回。
5. corrected_value 规则：verdict=pass 时必须为 null。verdict=flag 时依据证据切片给出应填的修正值：
   证据能支撑具体值就填具体值；证据确实缺失就填 unknown: <具体原因>。修正值必须能直接替换原单元格。"""

_ROW_RULES_EN = """Rules:
1. Judge only from the evidence slices; never use outside knowledge or guess. When evidence is insufficient, the cell should be `unknown: <specific reason>`.
2. Mark at most one primary issue per cell; when a cell has both no supporting evidence and a concrete value, use unsupported.
3. Evidence-to-column mapping: the facts evidence slice is used only for facts columns (Sampling time ~ Sequencing method);
   the relationship evidence slice is used only for relationship columns (Patient ID ~ Response group category).
4. Return verdicts only for the cells to judge; other cells have already been handled by deterministic rules.
5. corrected_value rule: must be null when verdict is pass. For a flag, give the value that should fill the cell
   from the evidence: a concrete value when the evidence supports one, otherwise `unknown: <specific reason>`.
   It must be ready to replace the original cell directly."""

_DESIGN_RULES_ZH = """判定原则：
1. 只依据提供的 gse_context、设计描述与成员 GSM 卡片，不使用外部知识、不推测。证据不足时单元格应当 unknown: <具体原因>。
2. 一个单元格最多标记一个主问题；既找不到证据又写了具体值时归为 unsupported。
3. Experiment design 应反映设计上下文中的时序、干预臂与配对方式；EMT relevance 只能由明确研究/诱导/抑制/追踪 EMT 的来源支撑，无法判断时应写 unknown。
4. corrected_value 规则：verdict=pass 时必须为 null。verdict=flag 时依据证据切片给出应填的修正值，
   证据能支撑具体值就填具体值；证据确实缺失就填 unknown: <具体原因>。修正值必须能直接替换原单元格。"""

_DESIGN_RULES_EN = """Rules:
1. Judge only from the supplied gse_context, design description, and member GSM cards; never use outside knowledge or guess. When evidence is insufficient, the cell should be `unknown: <specific reason>`.
2. Mark at most one primary issue per cell; when a cell has both no supporting evidence and a concrete value, use unsupported.
3. Experiment design must reflect the timeline, intervention arm, and pairing in the design context; EMT relevance requires an explicit source that studies/induces/inhibits/tracks EMT, and must be `unknown` when unsupported.
4. corrected_value rule: must be null when verdict is pass. For a flag, give the value that should fill the cell
   from the evidence: a concrete value when the evidence supports one, otherwise `unknown: <specific reason>`.
   It must be ready to replace the original cell directly."""

_OUTPUT_SCHEMA_ZH = '输出：{{"cells":[{{"cell":"<列名>","verdict":"pass"|"flag","issue":"unsupported"|"should_be_unknown"|"should_have_value"|null,"evidence_source":"gsm_facts"|"design_relationship"|"design_level","reason":"<原因>","corrected_value":"<修正值>"|null}}]}}。verdict=pass 时 issue 与 corrected_value 为 null。必须覆盖待判定列，不多不少。'
_OUTPUT_SCHEMA_EN = 'Output: {{"cells":[{{"cell":"<column>","verdict":"pass"|"flag","issue":"unsupported"|"should_be_unknown"|"should_have_value"|null,"evidence_source":"gsm_facts"|"design_relationship"|"design_level","reason":"<reason>","corrected_value":"<corrected value>"|null}}]}}. Set issue and corrected_value to null when verdict is pass. Cover exactly the cells to judge, no more and no fewer.'


def _json(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", by_alias=True)
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def row_audit_prompt(context: dict[str, Any], *, language: str = "zh") -> str:
    judge = [c for c in context["cells_to_judge"]]
    candidates = {c: context["candidate_values"][c] for c in judge}
    if language == "en":
        return f"""{CELL_AUDIT_ROLE_EN}
Task: below is one row of the main table's candidate cells. For each cell in "Cells to judge", decide pass/flag against its evidence slice.
{_CELL_ISSUES_EN}
{_ROW_RULES_EN}
Row identity: {_json(context['row_identity'])}
Design context: {_json(context['design_context'])}
Facts evidence slice: {_json(context['facts_evidence'])}
Relationship evidence slice: {_json(context['relationship_evidence'])}
Candidate values (each labeled with its column): {_json(candidates)}
Cells to judge: {_json(judge)}
{_OUTPUT_SCHEMA_EN}"""
    return f"""{CELL_AUDIT_ROLE}
任务：下面给出一行主表的候选单元格。请对待判定列中的每个列名，依据对应证据切片给出 pass/flag 判定。
{_CELL_ISSUES}
{_ROW_RULES}
行身份：{_json(context['row_identity'])}
设计上下文：{_json(context['design_context'])}
facts 证据切片：{_json(context['facts_evidence'])}
关系证据切片：{_json(context['relationship_evidence'])}
候选值（每格标列名）：{_json(candidates)}
待判定列：{_json(judge)}
{_OUTPUT_SCHEMA_ZH}"""


def design_audit_prompt(context: dict[str, Any], *, language: str = "zh") -> str:
    judge = [c for c in context["cells_to_judge"]]
    candidates = {c: context["candidate_values"][c] for c in judge}
    if language == "en":
        return f"""{CELL_AUDIT_ROLE_EN}
Task: below is one include design's design-level cells. For each cell in "Cells to judge", decide pass/flag against the design context and member GSM evidence.
{_CELL_ISSUES_EN}
{_DESIGN_RULES_EN}
Design identity: {_json(context['design_identity'])}
Design context: {_json(context['design_context'])}
Member GSM evidence: {_json(context['member_gsms'])}
Candidate values (each labeled with its column): {_json(candidates)}
Cells to judge: {_json(judge)}
{_OUTPUT_SCHEMA_EN}"""
    return f"""{CELL_AUDIT_ROLE}
任务：下面给出一个 include 设计的设计级单元格。请对待判定列中的每个列名，依据设计上下文与成员 GSM 证据给出 pass/flag 判定。
{_CELL_ISSUES}
{_DESIGN_RULES_ZH}
设计身份：{_json(context['design_identity'])}
设计上下文：{_json(context['design_context'])}
成员 GSM 证据：{_json(context['member_gsms'])}
候选值（每格标列名）：{_json(candidates)}
待判定列：{_json(judge)}
{_OUTPUT_SCHEMA_ZH}"""


from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel


class CellAuditLLM(Protocol):
    model_name: str

    def generate(self, prompt: str, schema: type[BaseModel] | None = None) -> Any: ...


@dataclass
class RowAudit:
    source_dataset: str
    experiment_design_id: str
    sample_id: str
    status: Literal["pass", "flag", "uncertain"]
    cells: list[AuditedCell]
    error: str | None = None
    missing_cells: list[str] = field(default_factory=list)
    cache_key: str | None = None


def _extract_json(text: str) -> Any:
    """从模型纯文本回复中提取 JSON：先剥代码围栏，再取首个 {…} 块。"""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        stripped = "\n".join(lines[1:-1]) if len(lines) >= 3 else ""
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("模型回复中未找到 JSON 对象")
    return json.loads(stripped[start:end + 1])


def _request_cells(llm: CellAuditLLM, prompt: str,
                   schema: type[RowAuditCells] | type[DesignAuditCells]) -> list[CellVerdict]:
    """按 schema 调 LLM；网关拒绝 json_schema 结构化输出时，回退为纯文本调用并解析 JSON。

    结构化与文本两条路径都失败时异常向上抛出，由调用方把该行/设计标为 uncertain。
    """
    try:
        parsed = llm.generate(prompt, schema=schema)
    except Exception:
        text = llm.generate(prompt)  # schema=None → 纯文本，不依赖 response_format
        parsed = schema.model_validate(_extract_json(text))
    if not isinstance(parsed, schema):
        parsed = schema.model_validate(parsed)
    return list(parsed.cells)


def run_row_audit(row: dict[str, str], inputs: ExtractionInputs, llm: CellAuditLLM, *,
                  language: str = "zh", paper_briefs: Sequence[dict[str, str]] | None = None) -> RowAudit:
    """对一行主表做逐格复核：确定性兜底优先，未命中的列交 LLM。"""
    try:
        context = row_audit_context(row, inputs, paper_briefs=paper_briefs)
    except Exception as exc:
        return RowAudit(row["Source dataset"], row["Experiment design ID"], row["Sample ID"],
                        "uncertain", [], error=f"行级逐格评审失败：{exc}")
    deterministic: dict[str, AuditedCell] = {}
    for column in ROW_EVALUATED_COLUMNS:
        hit = deterministic_cell_verdict(column, row.get(column, ""))
        if hit is not None:
            deterministic[column] = hit
    llm_columns = [c for c in ROW_EVALUATED_COLUMNS if c not in deterministic]
    llm_cells: list[CellVerdict] = []
    error: str | None = None
    if llm_columns:
        prompt = row_audit_prompt({**context, "cells_to_judge": llm_columns}, language=language)
        try:
            llm_cells = _request_cells(llm, prompt, RowAuditCells)
        except Exception as exc:
            error = f"行级逐格评审失败：{exc}"
    merged = {**{cell.cell: AuditedCell(cell) for cell in llm_cells}, **deterministic}
    merged = {c: merged[c] for c in ROW_EVALUATED_COLUMNS if c in merged}
    missing = [c for c in ROW_EVALUATED_COLUMNS if c not in merged]
    if error is not None or missing:
        status: Literal["pass", "flag", "uncertain"] = "uncertain"
    elif any(cell.verdict.verdict == "flag" for cell in merged.values()):
        status = "flag"
    else:
        status = "pass"
    ordered = [merged[c] for c in ROW_EVALUATED_COLUMNS if c in merged]
    return RowAudit(row["Source dataset"], row["Experiment design ID"], row["Sample ID"],
                    status, ordered, error, missing)


@dataclass
class DesignAudit:
    source_dataset: str
    experiment_design_id: str
    status: Literal["pass", "flag", "uncertain"]
    cells: list[AuditedCell]
    error: str | None = None
    missing_cells: list[str] = field(default_factory=list)
    cache_key: str | None = None


def run_design_audit(gse: str, design_id: str, design_rows: Sequence[dict[str, str]],
                     inputs: ExtractionInputs, llm: CellAuditLLM, *, language: str = "zh") -> DesignAudit:
    """对每个 include 设计做设计级 2 格复核：确定性兜底优先，未命中列交 LLM。"""
    try:
        context = design_audit_context(gse, design_id, design_rows, inputs)
    except Exception as exc:
        return DesignAudit(gse, design_id, "uncertain", [], error=f"设计级评审失败：{exc}")
    first = design_rows[0]
    deterministic: dict[str, AuditedCell] = {}
    for column in DESIGN_LEVEL_COLUMNS:
        hit = deterministic_cell_verdict(column, first.get(column, ""))
        if hit is not None:
            deterministic[column] = hit
    llm_columns = [c for c in DESIGN_LEVEL_COLUMNS if c not in deterministic]
    llm_cells: list[CellVerdict] = []
    error: str | None = None
    if llm_columns:
        prompt = design_audit_prompt({**context, "cells_to_judge": llm_columns}, language=language)
        try:
            llm_cells = _request_cells(llm, prompt, DesignAuditCells)
        except Exception as exc:
            error = f"设计级评审失败：{exc}"
    merged = {**{cell.cell: AuditedCell(cell) for cell in llm_cells}, **deterministic}
    merged = {c: merged[c] for c in DESIGN_LEVEL_COLUMNS if c in merged}
    missing = [c for c in DESIGN_LEVEL_COLUMNS if c not in merged]
    if error is not None or missing:
        status: Literal["pass", "flag", "uncertain"] = "uncertain"
    elif any(cell.verdict.verdict == "flag" for cell in merged.values()):
        status = "flag"
    else:
        status = "pass"
    ordered = [merged[c] for c in DESIGN_LEVEL_COLUMNS if c in merged]
    return DesignAudit(gse, design_id, status, ordered, error, missing)


def run_row_audit_resumable(row: dict[str, str], inputs: ExtractionInputs, llm: CellAuditLLM, base: Path, *,
                            language: str = "zh", paper_briefs: Sequence[dict[str, str]] | None = None,
                            model_name: str = "unknown") -> RowAudit:
    """行级评审的断点续跑包装：证据切片不变时命中磁盘缓存，跳过 LLM 调用。"""
    try:
        context = row_audit_context(row, inputs, paper_briefs=paper_briefs)
    except Exception as exc:
        return RowAudit(row["Source dataset"], row["Experiment design ID"], row["Sample ID"],
                        "uncertain", [], error=f"行级逐格评审失败：{exc}")
    key = _cache_key(context, ROW_EVALUATED_COLUMNS, language=language, model_name=model_name)
    path = _row_result_path(base, row["Source dataset"], row["Experiment design ID"], row["Sample ID"])
    cached = _load_cached_row_audit(path, key)
    if cached is not None:
        return cached
    audit = run_row_audit(row, inputs, llm, language=language, paper_briefs=paper_briefs)
    audit.cache_key = key
    if audit.status in ("pass", "flag"):
        _atomic_write_json(path, {
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "sample_id": audit.sample_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
            "cache_key": audit.cache_key,
        })
    return audit


def run_design_audit_resumable(gse: str, design_id: str, design_rows: Sequence[dict[str, str]],
                               inputs: ExtractionInputs, llm: CellAuditLLM, base: Path, *,
                               language: str = "zh", model_name: str = "unknown") -> DesignAudit:
    """设计级评审的断点续跑包装：证据切片不变时命中磁盘缓存，跳过 LLM 调用。"""
    try:
        context = design_audit_context(gse, design_id, design_rows, inputs)
    except Exception as exc:
        return DesignAudit(gse, design_id, "uncertain", [], error=f"设计级评审失败：{exc}")
    key = _cache_key(context, DESIGN_LEVEL_COLUMNS, language=language, model_name=model_name)
    path = _design_result_path(base, gse, design_id)
    cached = _load_cached_design_audit(path, key)
    if cached is not None:
        return cached
    audit = run_design_audit(gse, design_id, design_rows, inputs, llm, language=language)
    audit.cache_key = key
    if audit.status in ("pass", "flag"):
        _atomic_write_json(path, {
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
            "cache_key": audit.cache_key,
        })
    return audit


from collections import Counter
from datetime import UTC, datetime
from pathlib import Path


def _safe_component(value: str) -> str:
    """校验 cell_audit 路径组件，防止路径穿越。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("unsafe cell-audit path component: must be a non-empty string")
    if value in {".", ".."} or "/" in value or "\\" in value or "\x00" in value:
        raise ValueError(f"unsafe cell-audit path component: {value!r}")
    return value


def _row_result_path(base: Path, gse: str, design_id: str, gsm: str) -> Path:
    """行级评审结果落盘路径；同一路径既是最终交付物也是断点续跑缓存。"""
    return base / "rows" / _safe_component(gse) / _safe_component(design_id) / f"{_safe_component(gsm)}.json"


def _design_result_path(base: Path, gse: str, design_id: str) -> Path:
    """设计级评审结果落盘路径；同一路径既是最终交付物也是断点续跑缓存。"""
    return base / "designs" / _safe_component(gse) / f"{_safe_component(design_id)}.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """先写同目录临时文件再原子替换，避免进程中断留下半份 JSON（比照 tasks.py._atomic_write）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _cache_key(context: dict[str, Any], columns: Sequence[str], *, language: str, model_name: str) -> str:
    """断点续跑缓存身份：证据切片/候选值变化、评审规则版本升级都会让哈希改变而自动失效。"""
    return stable_hash({
        "context": context, "columns": list(columns), "language": language,
        "model": model_name, "prompt_version": CELL_AUDIT_PROMPT_VERSION,
    })


def _load_cached_row_audit(path: Path, cache_key: str) -> RowAudit | None:
    """读取并校验行级续跑缓存；任一身份或状态不匹配都视为缓存未命中，绝不抛异常。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("cache_key") != cache_key or payload.get("status") not in ("pass", "flag"):
            return None
        cells = [AuditedCell(CellVerdict.model_validate({k: v for k, v in cell.items() if k != "deterministic"}),
                             deterministic=cell.get("deterministic", False))
                for cell in payload["cells"]]
        return RowAudit(payload["source_dataset"], payload["experiment_design_id"], payload["sample_id"],
                        payload["status"], cells, payload.get("error"), payload.get("missing_cells", []),
                        cache_key=cache_key)
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return None


def _load_cached_design_audit(path: Path, cache_key: str) -> DesignAudit | None:
    """读取并校验设计级续跑缓存；任一身份或状态不匹配都视为缓存未命中，绝不抛异常。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("cache_key") != cache_key or payload.get("status") not in ("pass", "flag"):
            return None
        cells = [AuditedCell(CellVerdict.model_validate({k: v for k, v in cell.items() if k != "deterministic"}),
                             deterministic=cell.get("deterministic", False))
                for cell in payload["cells"]]
        return DesignAudit(payload["source_dataset"], payload["experiment_design_id"],
                           payload["status"], cells, payload.get("error"), payload.get("missing_cells", []),
                           cache_key=cache_key)
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return None


def _issue_breakdown(counts: Counter[str]) -> dict[str, int]:
    """issue 计数降序排序；issue=None（未分类）的 flag 归为 flag_unclassified，不丢弃。"""
    renamed = {("flag_unclassified" if key is None else key): value for key, value in counts.items()}
    return dict(sorted(renamed.items()))


def write_cell_audit_outputs(row_audits: Sequence[RowAudit], design_audits: Sequence[DesignAudit],
                             output_dir: Path, *, model_name: str = "unknown",
                             language: str = "zh") -> Path:
    """落盘每行/每设计 verdict 与 report.json；返回 report.json 路径。"""
    base = Path(output_dir) / CELL_AUDIT_SUBDIR
    flagged_cells: list[dict[str, Any]] = []
    flagged_design_cells: list[dict[str, Any]] = []
    uncertain_rows: list[dict[str, Any]] = []
    per_gse: dict[str, Counter[str]] = {}

    def ensure_gse(gse: str) -> Counter[str]:
        if gse not in per_gse:
            per_gse[gse] = Counter()
        return per_gse[gse]

    for audit in row_audits:
        ensure_gse(audit.source_dataset).update(rows=1)
        gse_dir = _safe_component(audit.source_dataset)
        design_dir = _safe_component(audit.experiment_design_id)
        sample_file = f"{_safe_component(audit.sample_id)}.json"
        row_path = _row_result_path(base, audit.source_dataset, audit.experiment_design_id, audit.sample_id)
        evidence_path = f"{CELL_AUDIT_SUBDIR}/rows/{gse_dir}/{design_dir}/{sample_file}"
        row_path.parent.mkdir(parents=True, exist_ok=True)
        row_path.write_text(json.dumps({
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "sample_id": audit.sample_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
            "cache_key": audit.cache_key,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        if audit.status == "uncertain":
            uncertain_rows.append({
                "source_dataset": audit.source_dataset,
                "experiment_design_id": audit.experiment_design_id,
                "sample_id": audit.sample_id,
                "reason": audit.error or f"缺少 verdict 的列：{', '.join(audit.missing_cells)}",
            })
        for cell in audit.cells:
            if cell.verdict.verdict == "flag":
                ensure_gse(audit.source_dataset).update(flag_cells=1)
                flagged_cells.append({
                    "source_dataset": audit.source_dataset,
                    "experiment_design_id": audit.experiment_design_id,
                    "sample_id": audit.sample_id,
                    "cell": cell.verdict.cell,
                    "issue": cell.verdict.issue.value if cell.verdict.issue else None,
                    "evidence_source": cell.verdict.evidence_source,
                    "reason": cell.verdict.reason,
                    "deterministic": cell.deterministic,
                    "evidence_path": evidence_path,
                })
    for audit in design_audits:
        gse_dir = _safe_component(audit.source_dataset)
        design_dir = _safe_component(audit.experiment_design_id)
        design_path = _design_result_path(base, audit.source_dataset, audit.experiment_design_id)
        design_evidence_path = f"{CELL_AUDIT_SUBDIR}/designs/{gse_dir}/{design_dir}.json"
        design_path.parent.mkdir(parents=True, exist_ok=True)
        design_path.write_text(json.dumps({
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
            "cache_key": audit.cache_key,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        for cell in audit.cells:
            if cell.verdict.verdict == "flag":
                flagged_design_cells.append({
                    "source_dataset": audit.source_dataset,
                    "experiment_design_id": audit.experiment_design_id,
                    "cell": cell.verdict.cell,
                    "issue": cell.verdict.issue.value if cell.verdict.issue else None,
                    "evidence_source": cell.verdict.evidence_source,
                    "reason": cell.verdict.reason,
                    "deterministic": cell.deterministic,
                    "evidence_path": design_evidence_path,
                })

    issue_counts = Counter(item["issue"] for item in flagged_cells)
    design_issue_counts = Counter(item["issue"] for item in flagged_design_cells)
    summary = {
        "total_rows": len(row_audits),
        "flagged_rows": sum(1 for a in row_audits if a.status == "flag"),
        "uncertain_rows": len(uncertain_rows),
        "flag_cells": len(flagged_cells),
        "designs_flagged": sum(1 for a in design_audits if a.status == "flag"),
        "designs_uncertain": sum(1 for a in design_audits if a.status == "uncertain"),
        "design_flag_cells": len(flagged_design_cells),
        "design_by_issue": _issue_breakdown(design_issue_counts),
        "by_issue": _issue_breakdown(issue_counts),
        "per_gse": {gse: dict(counts) for gse, counts in sorted(per_gse.items())},
    }
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "model": model_name,
        "language": language,
        "summary": summary,
        "flagged_cells": flagged_cells,
        "flagged_design_cells": flagged_design_cells,
        "uncertain_rows": uncertain_rows,
    }
    report_path = base / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return report_path


def _verdict_mark(cell: AuditedCell | None) -> str:
    """把单格 verdict 渲染成表情符质量标记，并保留 flag 原因和证据来源。"""
    if cell is None:
        return "⚠️ 评测结果缺失"
    if cell.verdict.verdict == "pass":
        return "✅"
    issue = cell.verdict.issue.value if cell.verdict.issue else "flag"
    reason = cell.verdict.reason or "未提供原因"
    evidence_source = getattr(cell.verdict, "evidence_source", None) or "unknown"
    return f"❌ [{issue}] {reason}（证据来源：{evidence_source}）"


def write_quality_table(rows: Sequence[dict[str, str]], row_audits: Sequence[RowAudit],
                        design_audits: Sequence[DesignAudit], output_dir: Path, *,
                        language: str = "zh") -> Path:
    """把主表数据行与逐格质量行交错落盘成 CSV，返回 CSV 路径。

    每个数据行正下方紧跟一行质量行：评估列用表情符标记（✅ 通过、❌ 问题、⚠️ 待确认），
    问题标记保留 issue 类型、原因及证据来源；Sample ID 显示 QUALITY，非评估列留空。
    """
    base = Path(output_dir) / CELL_AUDIT_SUBDIR
    base.mkdir(parents=True, exist_ok=True)
    row_by_key = {(a.source_dataset, a.experiment_design_id, a.sample_id): a for a in row_audits}
    design_by_key = {(a.source_dataset, a.experiment_design_id): a for a in design_audits}

    def cell_mark(audit: RowAudit | DesignAudit | None, column: str) -> str:
        if audit is None:
            return "⚠️ 评测结果缺失"
        cell = next((c for c in audit.cells if c.verdict.cell == column), None)
        if cell is None and audit.status == "uncertain" and audit.error:
            return f"⚠️ {audit.error}"
        return _verdict_mark(cell)

    def quality_row(row: dict[str, str]) -> dict[str, str]:
        gse, design_id, gsm = row["Source dataset"], row["Experiment design ID"], row["Sample ID"]
        audit = row_by_key.get((gse, design_id, gsm))
        design = design_by_key.get((gse, design_id))
        out: dict[str, str] = {}
        for column in SAMPLE_INFO_COLUMNS:
            if column == "Sample ID":
                out[column] = "QUALITY"
            elif column in ROW_EVALUATED_COLUMNS:
                out[column] = cell_mark(audit, column)
            elif column in DESIGN_LEVEL_COLUMNS:
                out[column] = cell_mark(design, column)
            else:
                out[column] = ""
        return out

    csv_path = base / "table_with_quality.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAMPLE_INFO_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in SAMPLE_INFO_COLUMNS})
            writer.writerow(quality_row(row))
    return csv_path


def write_narrow_quality_table(source_csv: Path, output_csv: Path) -> None:
    """从完整交错质量表裁切临时窄表。

    输入应为 ``table_with_quality.csv``：首行为完整主表表头，随后数据行与
    QUALITY 行交错排列。裁切仅选择 ``SAMPLE_INFO_NARROW_COLUMNS``，保持原行序，
    因而评测说明（包括 flag 原因与证据来源）会原样保留。
    """
    with Path(source_csv).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        missing = [column for column in SAMPLE_INFO_NARROW_COLUMNS if column not in fieldnames]
        if missing:
            raise ValueError(f"完整质量表缺少窄表字段：{', '.join(missing)}")
        rows = list(reader)

    output_csv = Path(output_csv)
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    narrow_rows = [{column: row.get(column, "") or "" for column in SAMPLE_INFO_NARROW_COLUMNS}
                   for row in rows]

    with output_csv.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAMPLE_INFO_NARROW_COLUMNS)
        writer.writeheader()
        writer.writerows(narrow_rows)


ACTION_SUMMARY_COLUMN = "Action summary"
# action → 汇总列文案（顺序即汇总列显示顺序）。
_ACTION_LABELS = {"corrected": "已修正", "extraction_failed": "抽取失败", "needs_review": "需复核"}
_CHANGE_COLUMNS = [
    "source_dataset", "experiment_design_id", "sample_id", "cell", "issue",
    "evidence_source", "original_value", "corrected_value", "action", "reason",
]


def _merged_action(cell: AuditedCell, original: str) -> str | None:
    """按 issue/占位/修正值判定融合动作：corrected / extraction_failed / needs_review / None（不改）。

    - pass → None；issue=None → needs_review；
    - should_have_value + 抽取失败占位 → extraction_failed（保持原占位值，不重抽）；
    - flag 但无修正值（旧 JSON / LLM 未给）→ needs_review，不自动改。
    """
    verdict = cell.verdict
    if verdict.verdict == "pass":
        return None
    if verdict.issue is None:
        return "needs_review"
    if verdict.issue == CellIssue.SHOULD_HAVE_VALUE and _is_extraction_failure_placeholder(original):
        return "extraction_failed"
    if verdict.corrected_value is None or not verdict.corrected_value.strip():
        return "needs_review"
    return "corrected"


def _merged_display(cell: AuditedCell | None, original: str) -> str:
    """渲染融合格：所有参与评审的列都融合显示 `原值 => 评审结果`；未评审列保持原值。

    - pass：`原值 => ✅`
    - flag：`原值 => ❌ [issue] 原因（证据来源：xxx）`
    """
    if cell is None:
        return original
    verdict = cell.verdict
    if verdict.verdict == "pass":
        return f"{original} => ✅"
    # flag 分支：显示完整评审信息（类似 QUALITY 行的格式）
    issue = verdict.issue.value if verdict.issue else "flag"
    reason = verdict.reason or "未提供原因"
    evidence_source = verdict.evidence_source or "unknown"
    return f"{original} => ❌ [{issue}] {reason}（证据来源：{evidence_source}）"


def _action_summary(counts: Counter[str]) -> str:
    """把 action 计数渲染为 `已修正 N / 抽取失败 N / 需复核 N`，无 flag 时返回空串。"""
    parts = [f"{_ACTION_LABELS[action]} {counts[action]}"
             for action in ("corrected", "extraction_failed", "needs_review")
             if counts[action]]
    return " / ".join(parts)


def _change_row(gse: str, design_id: str, sample_id: str, column: str,
                cell: AuditedCell, original: str, action: str) -> dict[str, str]:
    verdict = cell.verdict
    return {
        "source_dataset": gse,
        "experiment_design_id": design_id,
        "sample_id": sample_id,
        "cell": column,
        "issue": verdict.issue.value if verdict.issue else "",
        "evidence_source": verdict.evidence_source,
        "original_value": original,
        "corrected_value": verdict.corrected_value or "",
        "action": action,
        "reason": verdict.reason,
    }


def write_merged_table(rows: Sequence[dict[str, str]], row_audits: Sequence[RowAudit],
                       design_audits: Sequence[DesignAudit],
                       output_dir: Path) -> tuple[Path, Path, Path]:
    """产出表格2：融合宽表 + 窄版融合表 + 修改明细长表，返回 (宽表, 窄表, 明细) 路径。

        - 宽表：每行一个 GSM（不再交错 QUALITY 行），主表列 + 末尾 `Action summary` 汇总列；
            flag 格按 §5 融合规则渲染为单格合并文本：`原值 => 评审结果/元信息`。
    - 窄版：从宽表裁切 SAMPLE_INFO_NARROW_COLUMNS，与现有窄表对称。
    - 明细：只含 flag 格，逐格前后对照（extraction_failed / needs_review 的 corrected_value 为空）。
    本函数只产出建议层文件，绝不回写正式主表。
    """
    base = Path(output_dir) / CELL_AUDIT_SUBDIR
    base.mkdir(parents=True, exist_ok=True)
    row_by_key = {(a.source_dataset, a.experiment_design_id, a.sample_id): a for a in row_audits}
    design_by_key = {(a.source_dataset, a.experiment_design_id): a for a in design_audits}
    # 设计级原始值取该设计首行（设计内共享）。
    design_first_value: dict[tuple[str, str], dict[str, str]] = {}
    for row in rows:
        design_first_value.setdefault(
            (row["Source dataset"], row["Experiment design ID"]),
            {c: row.get(c, "") for c in DESIGN_LEVEL_COLUMNS},
        )

    fieldnames = [*SAMPLE_INFO_COLUMNS, ACTION_SUMMARY_COLUMN]
    merged_rows: list[dict[str, str]] = []
    changes: list[dict[str, str]] = []
    for row in rows:
        gse, design_id, gsm = row["Source dataset"], row["Experiment design ID"], row["Sample ID"]
        audit = row_by_key.get((gse, design_id, gsm))
        design = design_by_key.get((gse, design_id))
        counts: Counter[str] = Counter()
        out: dict[str, str] = {}
        for column in SAMPLE_INFO_COLUMNS:
            original = row.get(column, "")
            if column in ROW_EVALUATED_COLUMNS:
                cell = next((c for c in audit.cells if c.verdict.cell == column), None) if audit else None
            elif column in DESIGN_LEVEL_COLUMNS:
                cell = next((c for c in design.cells if c.verdict.cell == column), None) if design else None
            else:
                cell = None
            out[column] = _merged_display(cell, original)
            if cell is not None:
                action = _merged_action(cell, original)
                if action is not None:
                    counts[action] += 1
                    if column not in DESIGN_LEVEL_COLUMNS:
                        changes.append(_change_row(gse, design_id, gsm, column, cell, original, action))
        out[ACTION_SUMMARY_COLUMN] = _action_summary(counts)
        merged_rows.append(out)
    # 设计级 flag 格：每个设计一行（sample_id 为空），避免按 GSM 重复进明细。
    for audit in design_audits:
        key = (audit.source_dataset, audit.experiment_design_id)
        originals = design_first_value.get(key, {})
        for cell in audit.cells:
            if cell.verdict.verdict != "flag":
                continue
            column = cell.verdict.cell
            action = _merged_action(cell, originals.get(column, ""))
            changes.append(_change_row(audit.source_dataset, audit.experiment_design_id, "",
                                       column, cell, originals.get(column, ""), action or ""))

    wide_path = base / "table_with_quality_merged.csv"
    with wide_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(merged_rows)

    narrow_path = Path(output_dir) / "sample_info_narrow_merged.csv"
    write_narrow_quality_table(wide_path, narrow_path)

    changes_path = base / "merged_changes.csv"
    with changes_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CHANGE_COLUMNS)
        writer.writeheader()
        writer.writerows(changes)

    return wide_path, narrow_path, changes_path



def read_table_rows(path: Path) -> list[dict[str, str]]:
    """读主表 CSV 为行字典；字符串统一去空格。"""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "Source dataset" not in reader.fieldnames:
            raise ValueError(f"主表缺少 Source dataset 列：{path}")
        return [{key: str(value).strip() for key, value in row.items()} for row in reader]


def _group_designs(rows: Sequence[dict[str, str]]) -> "OrderedDict[tuple[str, str], list[dict[str, str]]]":
    groups: OrderedDict[tuple[str, str], list[dict[str, str]]] = OrderedDict()
    for row in rows:
        groups.setdefault((row["Source dataset"], row["Experiment design ID"]), []).append(row)
    return groups


def run_cell_audit(rows: Sequence[dict[str, str]], inputs: ExtractionInputs, llm: CellAuditLLM, *,
                   output_dir: Path, model_name: str | None = None, max_concurrency: int = 1,
                   language: str = "zh",
                   paper_briefs: dict[str, Sequence[dict[str, str]]] | None = None) -> Path:
    """对主表全部行 + 全部 include 设计执行逐格复核并落盘，返回 report.json 路径。

    行/设计结果一旦得出 pass/flag 即刻落盘，并作为断点续跑缓存：对同一 output_dir 重跑时，
    证据切片、候选值、评审规则版本均未变化的行/设计会跳过 LLM 调用直接复用（uncertain 会重试）。
    """
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    resolved_model_name = model_name or getattr(llm, "model_name", None) or "unknown"
    base = Path(output_dir) / CELL_AUDIT_SUBDIR
    design_audits = [
        run_design_audit_resumable(gse, design_id, group, inputs, llm, base,
                                   language=language, model_name=resolved_model_name)
        for (gse, design_id), group in _group_designs(rows).items()
    ]

    def execute(row: dict[str, str]) -> RowAudit:
        briefs = paper_briefs.get(row["Source dataset"]) if isinstance(paper_briefs, dict) else None
        return run_row_audit_resumable(row, inputs, llm, base, language=language,
                                       paper_briefs=briefs, model_name=resolved_model_name)

    if max_concurrency == 1 or len(rows) <= 1:
        row_audits = [execute(row) for row in rows]
    else:
        with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
            row_audits = list(pool.map(execute, rows))
    report_path = write_cell_audit_outputs(
        row_audits, design_audits, output_dir,
        model_name=resolved_model_name,
        language=language,
    )
    write_quality_table(rows, row_audits, design_audits, output_dir, language=language)
    write_narrow_quality_table(
        output_dir / CELL_AUDIT_SUBDIR / "table_with_quality.csv",
        output_dir / "sample_info_narrow_with_quality.csv",
    )
    write_merged_table(rows, row_audits, design_audits, output_dir)
    return report_path
