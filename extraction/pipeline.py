from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from tqdm import tqdm

from .inputs import ExtractionInputs
from .models import (
    AssignmentResponse, DesignDiscoveryResponse, DesignPatternResponse, DesignSummaryResponse, GSMFacts,
    RelationResponse, SAMPLE_INFO_COLUMNS,
)
from .prompts import (
    assignment_prompt, compression_prompt, discovery_prompt, gsm_facts_prompt, pattern_prompt, relation_prompt,
)
from .task_models import (
    AssignmentInput, CompressionInput, DiscoveryInput, GSMFactsInput, PatternInput, RelationInput,
)
from .tasks import ContextScope, LLMTaskSpec, StructuredTaskRunner, TokenPolicy, stable_hash


DESIGN_GSM_FIELDS = (
    "title", "source_name", "characteristics", "description", "treatment_protocol", "growth_protocol",
)
FACT_GSM_FIELDS = (
    "title", "source_name", "characteristics", "description", "treatment_protocol", "growth_protocol",
    "extract_protocol", "data_processing", "molecule", "library_source", "library_selection", "library_strategy",
)


@dataclass
class Stage1Result:
    gse_id: str
    gse_summary: str = "unknown: GSE设计识别失败"
    designs: list[dict[str, Any]] = field(default_factory=list)
    unassigned: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    fatal: bool = False


@dataclass
class FactResult:
    facts: GSMFacts | None
    error: str | None = None


@dataclass
class PipelineResult:
    rows: list[dict[str, str]]
    reports: dict[str, str]
    stage1: dict[str, Stage1Result]
    facts: dict[str, FactResult]


SUMMARY_SPEC = LLMTaskSpec(
    "compress_gsm_design_evidence", "1", ContextScope.GSE_WITH_GSMS, CompressionInput,
    DesignSummaryResponse, compression_prompt, TokenPolicy(18000, 8000, 100),
)
DISCOVERY_SPEC = LLMTaskSpec(
    "discover_experiment_designs", "1", ContextScope.GSE_WITH_GSMS, DiscoveryInput,
    DesignDiscoveryResponse, discovery_prompt, TokenPolicy(24000, 12000, 500),
)
PATTERN_SPEC = LLMTaskSpec(
    "compress_design_patterns", "1", ContextScope.GSE_WITH_GSMS, PatternInput,
    DesignPatternResponse, pattern_prompt, TokenPolicy(16000, 8000, 100),
)
ASSIGNMENT_SPEC = LLMTaskSpec(
    "assign_gsms_to_designs", "1", ContextScope.DESIGN_ASSIGNMENT, AssignmentInput,
    AssignmentResponse, assignment_prompt, TokenPolicy(18000, 10000, 100),
)
RELATION_SPEC = LLMTaskSpec(
    "extract_design_relationships", "1", ContextScope.DESIGN_ASSIGNMENT, RelationInput,
    RelationResponse, relation_prompt, TokenPolicy(18000, 12000, 40),
)
FACT_SPEC = LLMTaskSpec(
    "extract_gsm_facts", "1", ContextScope.GSM_ONLY, GSMFactsInput,
    GSMFacts, gsm_facts_prompt, TokenPolicy(16000, 4000, 1),
)


def _compact(gsm_id: str, metadata: dict[str, Any], fields: Sequence[str]) -> dict[str, Any]:
    """按字段白名单构造单个 GSM 的最小模型输入。"""
    result: dict[str, Any] = {"gsm_id": gsm_id}
    for name in fields:
        value = metadata.get(name, "")
        if value is None:
            value = ""
        result[name] = value
    return result


def _estimated_tokens(value: Any) -> int:
    """用 UTF-8 字节数粗略估算模型输入 token 数。"""
    return (len(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")) + 3) // 4


def _chunks(records: Sequence[dict[str, Any]], max_tokens: int, max_records: int) -> list[list[dict[str, Any]]]:
    """按输入大小和记录数上限顺序切分记录。"""
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for record in records:
        proposed = [*current, record]
        if current and (len(proposed) > max_records or _estimated_tokens(proposed) > max_tokens):
            chunks.append(current)
            current = [record]
        else:
            current = proposed
    if current:
        chunks.append(current)
    return chunks


def _task_chunks(
    records: Sequence[dict[str, Any]], spec: LLMTaskSpec[Any], input_tokens: int, output_tokens_per_record: int,
) -> list[list[dict[str, Any]]]:
    """结合任务输入、输出预算计算安全的分块大小。"""
    output_limited_records = max(1, spec.token_policy.expected_output_tokens // output_tokens_per_record)
    cap = min(spec.token_policy.max_records, output_limited_records)
    return _chunks(records, input_tokens, cap)


def _validate_summary(result: DesignSummaryResponse, allowed: set[str]) -> None:
    """确保设计摘要完整且每个 GSM 只出现一次。"""
    ids = [item.gsm_id for item in result.summaries]
    if len(ids) != len(set(ids)) or set(ids) != allowed:
        raise ValueError("summary response must cover every input GSM exactly once")
    if any("\n" in item.design_summary.strip() for item in result.summaries):
        raise ValueError("design_summary must be one sentence/line")


def _validate_assignment(result: AssignmentResponse, allowed_gsms: set[str], allowed_designs: set[str]) -> None:
    """确保 GSM 分配引用合法并完整覆盖当前分块。"""
    assigned: set[str] = set()
    design_keys = [item.design_key for item in result.design_assignments]
    if len(design_keys) != len(set(design_keys)):
        raise ValueError("each design_key may appear only once per assignment response")
    for item in result.design_assignments:
        if item.design_key not in allowed_designs:
            raise ValueError(f"illegal design_key: {item.design_key}")
        if not item.gsm_ids:
            raise ValueError("empty design assignment must be omitted")
        if len(item.gsm_ids) != len(set(item.gsm_ids)) or not set(item.gsm_ids) <= allowed_gsms:
            raise ValueError("assignment has duplicate or illegal GSM")
        assigned.update(item.gsm_ids)
    unassigned_ids = [item.gsm_id for item in result.unassigned_gsms]
    if len(unassigned_ids) != len(set(unassigned_ids)) or not set(unassigned_ids) <= allowed_gsms:
        raise ValueError("unassigned list has duplicate or illegal GSM")
    if assigned & set(unassigned_ids):
        raise ValueError("GSM cannot be both assigned and unassigned")
    if assigned | set(unassigned_ids) != allowed_gsms:
        raise ValueError("assignment must cover every input GSM")


def _validate_relations(result: RelationResponse, allowed_gsms: set[str]) -> None:
    """确保关系字段结果完整覆盖设计成员。"""
    ids = [record.sample_id for record in result.records]
    if len(ids) != len(set(ids)) or set(ids) != allowed_gsms:
        raise ValueError("relation response must cover every input GSM exactly once")


def _design_id(gse_id: str, design: dict[str, Any], members: Iterable[str]) -> str:
    """根据设计定义和完整成员生成稳定的设计 ID。"""
    definition = {key: design[key] for key in (
        "subject_model_scope", "intervention_arm", "time_relationship", "pairing_description",
        "experiment_design", "assignment_criteria", "shared_baseline_criteria", "status", "emt_relevance",
    )}
    digest = stable_hash({"gse_id": gse_id, "definition": definition, "members": sorted(members)})[:8]
    return f"{gse_id}_D_{digest}"


def _public_design(design: dict[str, Any]) -> dict[str, Any]:
    """移除运行时状态，只保留允许传给模型的设计字段。"""
    return {key: design[key] for key in (
        "design_key", "subject_model_scope", "intervention_arm", "time_relationship",
        "pairing_description", "experiment_design", "assignment_criteria",
        "shared_baseline_criteria", "status", "status_reason", "emt_relevance",
    )}


def _gse_context(gse_id: str, metadata: dict[str, Any]) -> dict[str, str]:
    """构造设计任务使用的精简 GSE 上下文。"""
    return {
        "gse_id": gse_id,
        "title": str(metadata.get("title") or "").strip(),
        "summary": str(metadata.get("summary") or "").strip(),
        "overall_design": str(metadata.get("overall_design") or "").strip(),
    }


def run_stage1(gse_id: str, inputs: ExtractionInputs, runner: StructuredTaskRunner, work_dir: Path) -> Stage1Result:
    """完成单个 GSE 的设计发现、成员分配和关系字段抽取。"""
    output = Stage1Result(gse_id=gse_id)
    metadata = inputs.gse_cache[gse_id]
    gsm_ids = inputs.official_gsms[gse_id]
    cards = [_compact(gsm, inputs.gsm_cache[gsm], DESIGN_GSM_FIELDS) for gsm in gsm_ids]
    context = _gse_context(gse_id, metadata)
    try:
        direct_context = {"gse": context, "gsms": cards}
        assignment_cards = cards
        if _estimated_tokens(discovery_prompt(direct_context)) <= DISCOVERY_SPEC.token_policy.max_input_tokens:
            discovery_input = direct_context
        else:
            summaries: list[dict[str, str]] = []
            for chunk in _task_chunks(cards, SUMMARY_SPEC, 12000, 150):
                chunk_hash = stable_hash(chunk)[:16]
                response = runner.run(
                    SUMMARY_SPEC, {"gsms": chunk},
                    work_dir / "gse_summaries" / gse_id / f"{chunk_hash}.json", chunk,
                    lambda result, allowed={item["gsm_id"] for item in chunk}: _validate_summary(result, allowed),
                )
                summaries.extend(item.model_dump() for item in response.summaries)
            titles = {gsm: str(inputs.gsm_cache[gsm].get("title") or "") for gsm in gsm_ids}
            assignment_cards = [
                {"gsm_id": item["gsm_id"], "title": titles[item["gsm_id"]], "design_summary": item["design_summary"]}
                for item in summaries
            ]
            discovery_input = {"gse": context, "gsms": assignment_cards}
            if _estimated_tokens(discovery_prompt(discovery_input)) > DISCOVERY_SPEC.token_policy.max_input_tokens:
                patterns: list[str] = []
                for index, chunk in enumerate(_task_chunks(assignment_cards, PATTERN_SPEC, 10000, 100)):
                    pattern_input = {"gse": context, "gsm_summaries": chunk}
                    response = runner.run(
                        PATTERN_SPEC, pattern_input,
                        work_dir / "gse_patterns" / gse_id / f"{index:04d}_{stable_hash(chunk)[:12]}.json",
                        pattern_input,
                    )
                    patterns.extend(response.patterns)
                discovery_input = {"gse": context, "design_patterns": patterns}
        discovered = runner.run(
            DISCOVERY_SPEC, discovery_input, work_dir / "gse_designs" / f"{gse_id}.json", discovery_input,
        )
        output.gse_summary = discovered.gse_summary
        designs = []
        for index, model in enumerate(discovered.designs, 1):
            designs.append({"design_key": f"D{index}", **model.model_dump()})
        output.designs = designs

        members = {item["design_key"]: set() for item in designs}
        unassigned: dict[str, str] = {}
        for chunk in _task_chunks(assignment_cards, ASSIGNMENT_SPEC, 10000, 40):
            assignment_input = {"gse": context, "designs": [_public_design(item) for item in designs], "gsms": chunk}
            chunk_hash = stable_hash(chunk)[:16]
            assigned = runner.run(
                ASSIGNMENT_SPEC, assignment_input,
                work_dir / "gse_assignments" / gse_id / f"{chunk_hash}.json", assignment_input,
                lambda result, allowed={item["gsm_id"] for item in chunk}: _validate_assignment(
                    result, allowed, set(members)
                ),
            )
            for item in assigned.design_assignments:
                members[item.design_key].update(item.gsm_ids)
            for item in assigned.unassigned_gsms:
                unassigned[item.gsm_id] = item.reason
        output.unassigned = [{"gsm_id": gsm, "reason": reason} for gsm, reason in sorted(unassigned.items())]

        for design in designs:
            design["members"] = sorted(members[design["design_key"]])
            design["design_id"] = _design_id(gse_id, design, design["members"])
            design["relations"] = {}
            design["error"] = None
            if design["status"] != "include" or not design["members"]:
                if design["status"] == "include" and not design["members"]:
                    design["error"] = "合格设计没有分配到GSM"
                continue
            try:
                member_cards = [_compact(gsm, inputs.gsm_cache[gsm], DESIGN_GSM_FIELDS) for gsm in design["members"]]
                for chunk in _task_chunks(member_cards, RELATION_SPEC, 9000, 300):
                    relation_input = {"gse": context, "design": _public_design(design), "member_gsms": chunk}
                    chunk_hash = stable_hash(chunk)[:16]
                    related = runner.run(
                        RELATION_SPEC, relation_input,
                        work_dir / "design_relations" / design["design_id"] / f"{chunk_hash}.json",
                        relation_input,
                        lambda result, allowed={item["gsm_id"] for item in chunk}: _validate_relations(result, allowed),
                    )
                    for record in related.records:
                        design["relations"][record.sample_id] = record.model_dump(by_alias=True)
                if set(design["relations"]) != set(design["members"]):
                    raise ValueError("relation chunks did not cover complete design membership")
            except Exception as exc:
                design["relations"] = {}
                design["error"] = f"关系字段提取失败：{str(exc).strip() or type(exc).__name__}"
                output.errors.append(f"{design['design_key']} {design['error']}")
        return output
    except Exception as exc:
        output.fatal = True
        output.designs = []
        output.errors.append(f"GSE核心任务失败：{str(exc).strip() or type(exc).__name__}")
        return output


def run_gsm_facts(gsm_id: str, metadata: dict[str, Any], runner: StructuredTaskRunner, work_dir: Path) -> FactResult:
    """独立抽取单个 GSM 的九个样本级事实。"""
    context = _compact(gsm_id, metadata, FACT_GSM_FIELDS)
    try:
        facts = runner.run(FACT_SPEC, context, work_dir / "gsm_facts" / f"{gsm_id}.json", context)
        return FactResult(facts=facts)
    except Exception as exc:
        return FactResult(facts=None, error=f"GSM事实抽取失败：{str(exc).strip() or type(exc).__name__}")


def _pubmed(metadata: dict[str, Any]) -> str:
    """规范化 GSE 官方关联的 PubMed ID。"""
    values = metadata.get("pubmed_ids") or []
    if isinstance(values, str):
        values = [values]
    rendered = sorted({str(value).strip() for value in values if str(value).strip()})
    return "; ".join(rendered) if rendered else "unknown: GEO未提供PubMed ID"


def _species(metadata: dict[str, Any]) -> str:
    """直接读取并规范化当前 GSM 的物种字段。"""
    value = metadata.get("organism") or metadata.get("organism_ch1")
    if isinstance(value, list):
        value = "; ".join(str(item).strip() for item in value if str(item).strip())
    return str(value).strip() if value else "unknown: 当前GSM未提供物种"


def _failed_facts(reason: str) -> GSMFacts:
    """在 GSM 事实任务失败时生成完整 unknown 回填。"""
    unknown = f"unknown: {reason}"
    return GSMFacts.model_validate({
        "Sampling time": unknown,
        "Sampling location": unknown,
        "Sampling location category": unknown,
        "Sampling cell": unknown,
        "Cell sorting": unknown,
        "Number of cells in the sample": unknown,
        "Technology": unknown,
        "Age": unknown,
        "Sequencing method": unknown,
    })


def _merge(inputs: ExtractionInputs, stage1: dict[str, Stage1Result], facts: dict[str, FactResult]) -> list[dict[str, str]]:
    """确定性合并合格设计、关系字段和 GSM 局部事实。"""
    rows: list[dict[str, str]] = []
    for gse_id in inputs.gse_ids:
        result = stage1[gse_id]
        if result.fatal:
            continue
        for design in result.designs:
            if design["status"] != "include" or design["error"]:
                continue
            for gsm_id in design["members"]:
                fact_result = facts[gsm_id]
                fact = fact_result.facts or _failed_facts(fact_result.error or "GSM事实抽取失败")
                relation = design["relations"][gsm_id]
                row = {
                    "Experiment design": design["experiment_design"],
                    **relation,
                    **fact.model_dump(by_alias=True),
                    "Source": "GEO",
                    "Source dataset": gse_id,
                    "Reference (PubMed ID)": _pubmed(inputs.gse_cache[gse_id]),
                    "Species": _species(inputs.gsm_cache[gsm_id]),
                    "EMT relevance": design["emt_relevance"],
                    "Experiment design ID": design["design_id"],
                }
                row = {column: str(row[column]).strip() for column in SAMPLE_INFO_COLUMNS}
                if any(not value for value in row.values()):
                    raise ValueError(f"final row has empty field: {gse_id}, {design['design_id']}, {gsm_id}")
                rows.append(row)
    rows.sort(key=lambda row: (row["Source dataset"], row["Experiment design ID"], row["Sample ID"]))
    keys = [(row["Source dataset"], row["Experiment design ID"], row["Sample ID"]) for row in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate final sample_info key")
    return rows


def _gsm_details(gsms: Sequence[str]) -> str:
    """为简报生成紧凑或可折叠的 GSM 成员列表。"""
    if not gsms:
        return "无"
    joined = ", ".join(gsms)
    if len(gsms) <= 20:
        return joined
    return f"共 {len(gsms)} 个\n\n<details><summary>完整 GSM 列表</summary>\n\n{joined}\n\n</details>"


def _report(gse_id: str, inputs: ExtractionInputs, result: Stage1Result, facts: dict[str, FactResult], rows: list[dict[str, str]]) -> str:
    """生成单个 GSE 的设计、成员、字段提示和错误简报。"""
    metadata = inputs.gse_cache[gse_id]
    path = inputs.entry_paths[gse_id]
    lines = [f"# {gse_id} 抽取简报", "", "## GSE 概况", "", f"- 入口数据集：{path[0]}", f"- 实际所属数据集：{gse_id}", f"- 层级关系：{' -> '.join(path)}", f"- 标题：{metadata.get('title') or 'unknown'}", f"- 摘要：{result.gse_summary}", f"- 官方 GSM 数：{len(inputs.official_gsms[gse_id])}", "", "## 识别出的实验设计", ""]
    if not result.designs:
        lines.append("无可用设计结果。")
    for design in result.designs:
        label = "进入主表" if design["status"] == "include" and not design["error"] else "未进入主表"
        count = sum(row["Experiment design ID"] == design["design_id"] for row in rows)
        lines.extend([
            "", f"### {design['design_key']}：{label}", "",
            f"- Experiment design ID：{design['design_id']}",
            f"- 设计说明：{design['experiment_design']}",
            f"- 干预臂：{design['intervention_arm']}",
            f"- 时间关系：{design['time_relationship']}",
            f"- 配对情况：{design['pairing_description']}",
            f"- EMT：{design['emt_relevance']}",
            f"- Stage 1 成员：{len(design['members'])}",
            f"- 最终输出行数：{count}",
            f"- 相关 GSM：{_gsm_details(design['members'])}",
        ])
        reason = design["error"] or design["status_reason"]
        if reason:
            lines.append(f"- 原因：{reason}")
    lines.extend(["", "## 未分配 GSM", ""])
    lines.extend([f"- {item['gsm_id']}：{item['reason']}" for item in result.unassigned] or ["无"])
    lines.extend(["", "## Stage 2 字段提示（不影响主表）", ""])
    warnings: dict[str, list[str]] = {
        "GSM 抽取失败，局部字段已回填 unknown": [],
        "测序方法无法确认": [],
        "采样时间无法确认": [],
    }
    relevant = {gsm for design in result.designs if design.get("status") == "include" for gsm in design.get("members", [])}
    for gsm in sorted(relevant):
        fact_result = facts[gsm]
        if fact_result.error:
            warnings["GSM 抽取失败，局部字段已回填 unknown"].append(f"- {gsm}：{fact_result.error}")
        elif fact_result.facts and fact_result.facts.sequencing_method.startswith("unknown:"):
            warnings["测序方法无法确认"].append(f"- {gsm}：{fact_result.facts.sequencing_method}")
        elif fact_result.facts and fact_result.facts.sampling_time.startswith("unknown:"):
            warnings["采样时间无法确认"].append(f"- {gsm}：{fact_result.facts.sampling_time}")
    if any(warnings.values()):
        for reason, items in warnings.items():
            if items:
                lines.extend([f"### {reason}", "", *items, ""])
    else:
        lines.append("无")
    lines.extend(["", "## 执行错误", ""])
    lines.extend([f"- {error}" for error in result.errors] or ["无"])
    return "\n".join(lines).rstrip() + "\n"


def run_pipeline(
    inputs: ExtractionInputs,
    caller: Any,
    output_dir: Path,
    gse_workers: int = 4,
    gsm_workers: int = 8,
    progress: bool = True,
    provider: str = "unknown",
    model: str = "unknown",
) -> PipelineResult:
    """并发执行设计识别和 GSM 事实抽取，再生成主表与审计简报。"""
    if gse_workers <= 0 or gsm_workers <= 0:
        raise ValueError("worker counts must be positive")

    # 1. 准备共享任务运行器和去重后的全部官方 GSM。
    work_dir = output_dir / ".sample_info_work" / "v1"
    runner = StructuredTaskRunner(caller, work_dir, provider, model)
    all_gsms = sorted({gsm for ids in inputs.official_gsms.values() for gsm in ids})
    stage1: dict[str, Stage1Result] = {}
    facts: dict[str, FactResult] = {}
    show_progress = progress and sys.stderr.isatty()

    # 2. 两个线程池并发执行 GSE Stage 1 与 GSM-only Stage 2。
    with ThreadPoolExecutor(max_workers=gse_workers) as gse_pool, ThreadPoolExecutor(max_workers=gsm_workers) as gsm_pool:
        gse_futures: dict[Future[Stage1Result], str] = {
            gse_pool.submit(run_stage1, gse, inputs, runner, work_dir): gse for gse in inputs.gse_ids
        }
        gsm_futures: dict[Future[FactResult], str] = {
            gsm_pool.submit(run_gsm_facts, gsm, inputs.gsm_cache[gsm], runner, work_dir): gsm for gsm in all_gsms
        }
        with tqdm(total=len(gse_futures), desc="GSE Stage 1", disable=not show_progress, position=0) as gse_bar, tqdm(
            total=len(gsm_futures), desc="GSM facts", disable=not show_progress, position=1
        ) as gsm_bar:
            pending: dict[Future[Any], tuple[str, str]] = {
                **{future: ("gse", key) for future, key in gse_futures.items()},
                **{future: ("gsm", key) for future, key in gsm_futures.items()},
            }
            for future in as_completed(pending):
                kind, key = pending[future]
                if kind == "gse":
                    stage1[key] = future.result()
                    gse_bar.update()
                else:
                    facts[key] = future.result()
                    gsm_bar.update()
                stats = runner.stats()
                gse_bar.set_postfix(stats, refresh=False)
                gsm_bar.set_postfix(stats, refresh=False)

    # 3. 确定性合并固定 25 列，并为每个 GSE 生成审计简报。
    rows = _merge(inputs, stage1, facts)
    reports = {gse: _report(gse, inputs, stage1[gse], facts, rows) for gse in inputs.gse_ids}
    return PipelineResult(rows, reports, stage1, facts)


def _atomic_text(path: Path, content: str) -> None:
    """通过临时文件和原子替换安全写入文本。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_outputs(result: PipelineResult, output_dir: Path) -> tuple[Path, Path]:
    """原子写入主 CSV，并逐个写入 GSE Markdown 简报。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "sample_info.csv"
    fd, raw = tempfile.mkstemp(prefix=".sample_info.csv.", suffix=".tmp", dir=output_dir)
    temporary = Path(raw)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=SAMPLE_INFO_COLUMNS, extrasaction="raise")
            writer.writeheader()
            writer.writerows(result.rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, csv_path)
    finally:
        temporary.unlink(missing_ok=True)
    report_dir = output_dir / "gse_reports"
    for gse_id, content in result.reports.items():
        _atomic_text(report_dir / f"{gse_id}.md", content)
    return csv_path, report_dir
