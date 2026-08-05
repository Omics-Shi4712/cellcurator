"""主表逐格人工复核评估：对最终主表的每个可疑单元格做 pass/flag 判定。"""

from __future__ import annotations

import csv
import json
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Sequence

from pydantic import BaseModel

from extraction.models import SAMPLE_INFO_COLUMNS, SAMPLE_INFO_NARROW_COLUMNS

from .deepeval_judge import _unknown_without_reason
from .inputs import ExtractionInputs
from .pipeline import DESIGN_FIELDS, FACT_FIELDS, card, gse_context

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
# 行级逐格复核列 = 关系 13 + facts 9 = 22（spec 写 23 为含 Sample ID 的笔误）。
# 顺序必须与 SAMPLE_INFO_COLUMNS 一致：facts 块（Sampling time 等）在规范顺序中位于
# Original response status / Response group 等关系列之前，故不能简单 关系+facts 拼接，
# 而需按 SAMPLE_INFO_COLUMNS 过滤（见 test_row_evaluated_columns_keep_sample_info_order）。
ROW_EVALUATED_COLUMNS = tuple(
    c for c in SAMPLE_INFO_COLUMNS if c in RELATIONSHIP_COLUMNS + FACTS_COLUMNS
)
CELL_AUDIT_SUBDIR = ".sample_info_work/v2/cell_audit"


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


def deterministic_cell_verdict(column: str, value: str) -> AuditedCell | None:
    """对单格应用确定性兜底：空串或裸 unknown（无非空原因）→ 直接 flag；否则 None 交给 LLM。"""
    if not value.strip():
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_BE_UNKNOWN,
            evidence_source=_evidence_source(column),
            reason="单元格值为空串，证据不足时应写 unknown: <具体原因>",
        ), deterministic=True)
    if _unknown_without_reason(value):
        return AuditedCell(CellVerdict(
            cell=column,
            verdict="flag",
            issue=CellIssue.SHOULD_BE_UNKNOWN,
            evidence_source=_evidence_source(column),
            reason="unknown 缺少非空原因，应写 unknown: <具体原因>",
        ), deterministic=True)
    return None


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
            "status": "include",
        },
        "facts_evidence": card(gsm, metadata, FACT_FIELDS),
        "relationship_evidence": {
            "gsm_card": card(gsm, metadata, DESIGN_FIELDS),
            "design_context": {"experiment_design": row.get("Experiment design", ""), "status": "include"},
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
            "status": "include",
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
4. 只对待判定列给出判定；其余列已被确定性规则处理，不要返回。"""

_ROW_RULES_EN = """Rules:
1. Judge only from the evidence slices; never use outside knowledge or guess. When evidence is insufficient, the cell should be `unknown: <specific reason>`.
2. Mark at most one primary issue per cell; when a cell has both no supporting evidence and a concrete value, use unsupported.
3. Evidence-to-column mapping: the facts evidence slice is used only for facts columns (Sampling time ~ Sequencing method);
   the relationship evidence slice is used only for relationship columns (Patient ID ~ Response group category).
4. Return verdicts only for the cells to judge; other cells have already been handled by deterministic rules."""

_DESIGN_RULES_ZH = """判定原则：
1. 只依据提供的 gse_context、设计描述与成员 GSM 卡片，不使用外部知识、不推测。证据不足时单元格应当 unknown: <具体原因>。
2. 一个单元格最多标记一个主问题；既找不到证据又写了具体值时归为 unsupported。
3. Experiment design 应反映设计上下文中的时序、干预臂与配对方式；EMT relevance 只能由明确研究/诱导/抑制/追踪 EMT 的来源支撑，无法判断时应写 unknown。"""

_DESIGN_RULES_EN = """Rules:
1. Judge only from the supplied gse_context, design description, and member GSM cards; never use outside knowledge or guess. When evidence is insufficient, the cell should be `unknown: <specific reason>`.
2. Mark at most one primary issue per cell; when a cell has both no supporting evidence and a concrete value, use unsupported.
3. Experiment design must reflect the timeline, intervention arm, and pairing in the design context; EMT relevance requires an explicit source that studies/induces/inhibits/tracks EMT, and must be `unknown` when unsupported."""

_OUTPUT_SCHEMA_ZH = '输出：{{"cells":[{{"cell":"<列名>","verdict":"pass"|"flag","issue":"unsupported"|"should_be_unknown"|"should_have_value"|null,"evidence_source":"gsm_facts"|"design_relationship"|"design_level","reason":"<原因>"}}]}}。verdict=pass 时 issue 为 null。必须覆盖待判定列，不多不少。'
_OUTPUT_SCHEMA_EN = 'Output: {{"cells":[{{"cell":"<column>","verdict":"pass"|"flag","issue":"unsupported"|"should_be_unknown"|"should_have_value"|null,"evidence_source":"gsm_facts"|"design_relationship"|"design_level","reason":"<reason>"}}]}}. Set issue to null when verdict is pass. Cover exactly the cells to judge, no more and no fewer.'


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


def _issue_breakdown(counts: Counter[str]) -> dict[str, int]:
    """issue 计数降序前过滤 None 键：flag 格可能携带 issue=None，排序时会崩。"""
    return dict(sorted((k, v) for k, v in counts.items() if k is not None))


def write_cell_audit_outputs(row_audits: Sequence[RowAudit], design_audits: Sequence[DesignAudit],
                             output_dir: Path, *, model_name: str = "unknown",
                             language: str = "zh") -> Path:
    """落盘每行/每设计 verdict、report.json 与 summary.md；返回 report.json 路径。"""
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
        row_dir = base / "rows" / gse_dir / design_dir
        row_dir.mkdir(parents=True, exist_ok=True)
        evidence_path = f"{CELL_AUDIT_SUBDIR}/rows/{gse_dir}/{design_dir}/{sample_file}"
        (row_dir / sample_file).write_text(json.dumps({
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "sample_id": audit.sample_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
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
        design_root = base / "designs" / gse_dir
        design_root.mkdir(parents=True, exist_ok=True)
        design_evidence_path = f"{CELL_AUDIT_SUBDIR}/designs/{gse_dir}/{design_dir}.json"
        (design_root / f"{design_dir}.json").write_text(json.dumps({
            "source_dataset": audit.source_dataset,
            "experiment_design_id": audit.experiment_design_id,
            "status": audit.status,
            "error": audit.error,
            "missing_cells": audit.missing_cells,
            "cells": [cell.to_dict() for cell in audit.cells],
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

    lines = [
        "# Cell audit summary", "",
        f"- 模型：{model_name}",
        f"- 总行数：{summary['total_rows']}",
        f"- flag 行：{summary['flagged_rows']}",
        f"- uncertain 行：{summary['uncertain_rows']}",
        f"- flag 格：{summary['flag_cells']}",
        f"- issue 分布：{', '.join(f'{k}: {v}' for k, v in _issue_breakdown(issue_counts).items()) or '无'}",
        f"- 设计级 flag：{summary['designs_flagged']}", "",
        "## 按 GSE", "",
    ]
    for gse, counts in sorted(per_gse.items()):
        lines.append(f"- {gse}：{counts['rows']} 行，flag 格 {counts.get('flag_cells', 0)}")
    lines.extend(["", "## 设计级 flag 格", ""])
    if flagged_design_cells:
        for item in flagged_design_cells:
            lines.append(
                f"- {item['source_dataset']}/{item['experiment_design_id']} "
                f"{item['cell']}：{item['reason']}"
            )
    else:
        lines.append("无")
    lines.extend(["", "## 确定性兜底命中的 flag 格", ""])
    deterministic_flags = [item for item in flagged_cells if item["deterministic"]]
    if deterministic_flags:
        for item in deterministic_flags:
            lines.append(
                f"- {item['source_dataset']}/{item['experiment_design_id']}/{item['sample_id']} "
                f"{item['cell']}：{item['reason']}"
            )
    else:
        lines.append("无")
    (base / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    return report_path


def _verdict_mark(cell: AuditedCell | None) -> str:
    """把单格 verdict 渲染成不含 emoji 的质量标记，并保留 flag 原因和证据来源。"""
    if cell is None:
        return "UNCERTAIN 评测结果缺失"
    if cell.verdict.verdict == "pass":
        return "PASS"
    issue = cell.verdict.issue.value if cell.verdict.issue else "flag"
    reason = cell.verdict.reason or "未提供原因"
    evidence_source = getattr(cell.verdict, "evidence_source", None) or "unknown"
    return f"FLAG[{issue}] {reason}（证据来源：{evidence_source}）"


def write_quality_table(rows: Sequence[dict[str, str]], row_audits: Sequence[RowAudit],
                        design_audits: Sequence[DesignAudit], output_dir: Path, *,
                        language: str = "zh") -> Path:
    """把主表数据行与逐格质量行交错落盘成 md 与 csv，便于与数据呼应着看。返回 md 路径。

    每个数据行正下方紧跟一行质量行：评估列显示 PASS、FLAG[issue] 原因及证据来源，
    缺失或失败时显示 UNCERTAIN 及原因；Sample ID 显示 QUALITY，非评估列留空。
    """
    base = Path(output_dir) / CELL_AUDIT_SUBDIR
    base.mkdir(parents=True, exist_ok=True)
    row_by_key = {(a.source_dataset, a.experiment_design_id, a.sample_id): a for a in row_audits}
    design_by_key = {(a.source_dataset, a.experiment_design_id): a for a in design_audits}

    def cell_mark(audit: RowAudit | DesignAudit | None, column: str) -> str:
        if audit is None:
            return "UNCERTAIN 评测结果缺失"
        cell = next((c for c in audit.cells if c.verdict.cell == column), None)
        if cell is None and audit.status == "uncertain" and audit.error:
            return f"UNCERTAIN {audit.error}"
        return _verdict_mark(cell)

    def markdown_cell(value: str) -> str:
        """转义质量行 Markdown 单元格，避免原因中的竖线/换行破坏表格。"""
        return str(value).replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")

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

    md_lines = [
        "# 主表逐格质量（数据行 + 质量行交错）", "",
        "| " + " | ".join(SAMPLE_INFO_COLUMNS) + " |",
        "|" + "---|" * len(SAMPLE_INFO_COLUMNS),
    ]
    for row in rows:
        md_lines.append("| " + " | ".join(str(row.get(c, "")).replace("|", "\\|") for c in SAMPLE_INFO_COLUMNS) + " |")
        q = quality_row(row)
        md_lines.append("| " + " | ".join(markdown_cell(q[c]) for c in SAMPLE_INFO_COLUMNS) + " |")
    md_path = base / "table_with_quality.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    csv_path = base / "table_with_quality.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAMPLE_INFO_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in SAMPLE_INFO_COLUMNS})
            writer.writerow(quality_row(row))
    return md_path


def write_narrow_quality_table(source_csv: Path, output_csv: Path, output_md: Path) -> None:
    """从完整交错质量表裁切临时窄表，并同步生成 Markdown。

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
    output_md = Path(output_md)
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    output_md.parent.mkdir(parents=True, exist_ok=True)
    narrow_rows = [{column: row.get(column, "") or "" for column in SAMPLE_INFO_NARROW_COLUMNS}
                   for row in rows]

    with output_csv.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAMPLE_INFO_NARROW_COLUMNS)
        writer.writeheader()
        writer.writerows(narrow_rows)

    def markdown_cell(value: str) -> str:
        return (str(value).replace("|", "\\|")
                .replace("\r\n", " ").replace("\n", " ").replace("\r", " "))

    md_lines = [
        "# 窄表逐格质量（数据行 + 质量行交错）", "",
        "| " + " | ".join(SAMPLE_INFO_NARROW_COLUMNS) + " |",
        "|" + "---|" * len(SAMPLE_INFO_NARROW_COLUMNS),
    ]
    for row in narrow_rows:
        md_lines.append("| " + " | ".join(markdown_cell(row[column]) for column in SAMPLE_INFO_NARROW_COLUMNS) + " |")
    output_md.write_text("\n".join(md_lines), encoding="utf-8")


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
    """对主表全部行 + 全部 include 设计执行逐格复核并落盘，返回 report.json 路径。"""
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    design_audits = [
        run_design_audit(gse, design_id, group, inputs, llm, language=language)
        for (gse, design_id), group in _group_designs(rows).items()
    ]

    def execute(row: dict[str, str]) -> RowAudit:
        briefs = paper_briefs.get(row["Source dataset"]) if isinstance(paper_briefs, dict) else None
        return run_row_audit(row, inputs, llm, language=language, paper_briefs=briefs)

    if max_concurrency == 1 or len(rows) <= 1:
        row_audits = [execute(row) for row in rows]
    else:
        with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
            row_audits = list(pool.map(execute, rows))
    report_path = write_cell_audit_outputs(
        row_audits, design_audits, output_dir,
        model_name=model_name or getattr(llm, "model_name", None) or "unknown",
        language=language,
    )
    write_quality_table(rows, row_audits, design_audits, output_dir, language=language)
    write_narrow_quality_table(
        output_dir / CELL_AUDIT_SUBDIR / "table_with_quality.csv",
        output_dir / "sample_info_narrow_with_quality.csv",
        output_dir / "sample_info_narrow_with_quality.md",
    )
    return report_path
