"""LangGraph 主流程：并行执行 GSE 设计关系抽取和单 GSM 事实抽取，再确定性合并。"""

from __future__ import annotations

import csv
import os
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TypeVar
from typing_extensions import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import TypeAdapter

from .inputs import ExtractionInputs
from .models import (
    AssignmentResult, DesignDiscoveryResult, DesignSummaryBatch,
    ExperimentDesign, GSMFacts, PaperBrief, RelationshipResult,
    NONTIMECOURSE_BLANKED_COLUMNS, NONTIMECOURSE_MARKER,
    SAMPLE_INFO_COLUMNS, SAMPLE_INFO_NARROW_COLUMNS,
)
from .prompts import (
    assignment_prompt, assignment_prompt_en, compression_prompt, compression_prompt_en,
    discovery_prompt, discovery_prompt_en, gsm_facts_prompt, gsm_facts_prompt_en,
    paper_compression_prompt, paper_compression_prompt_en,
    relationship_prompt, relationship_prompt_en,
)
from .tasks import StructuredTaskRunner, TaskRegistry, TaskSpec, TokenPolicy
from .validation import (
    make_design_id, validate_assignment_coverage, validate_relationships,
    validate_summary_coverage,
)

# GSM 输入字段白名单：设计任务使用 DESIGN_FIELDS，单样本事实任务使用 FACT_FIELDS。
DESIGN_FIELDS = ("title", "source_name", "characteristics", "description", "treatment_protocol", "growth_protocol", "organism")
FACT_FIELDS = DESIGN_FIELDS + ("extract_protocol", "data_processing", "molecule", "library_source", "library_selection", "library_strategy")

ItemT = TypeVar("ItemT")
ResultT = TypeVar("ResultT")
DESIGN_ADAPTER = TypeAdapter(ExperimentDesign)


def card(gsm_id: str, metadata: dict[str, Any], fields: tuple[str, ...] = DESIGN_FIELDS) -> dict[str, Any]:
    """按字段白名单从 GSM 元数据中构造模型输入。

    Args:
        gsm_id: 当前样本的 GSM 编号。
        metadata: 当前 GSM 的完整缓存元数据。
        fields: 允许传给模型的元数据字段名。

    Returns:
        包含 ``gsm_id`` 和白名单字段的模型输入字典。
    """
    values = {key: metadata.get(key) for key in fields}
    if "organism" in values and not values["organism"]:
        values["organism"] = metadata.get("organism_ch1")
    return {"gsm_id": gsm_id, **values}


def _collect_papers(gse_id: str, inputs: ExtractionInputs) -> tuple[list[dict[str, Any]], list[str]]:
    """收集当前 GSE 关联且摘要已缓存的论文，同时报告摘要缺失。

    Args:
        gse_id: 当前数据集的 GSE 编号。
        inputs: 已加载的 GSE/GSM/PubMed 缓存及官方成员关系。

    Returns:
        (论文记录列表, 摘要缺失警告列表)。缺失摘要的 PMID 只进警告，
        不进入论文记录，抽取阶段不联网补救。
    """
    pmids = inputs.gse_cache[gse_id].get("pubmed_ids") or []
    papers: list[dict[str, Any]] = []
    warnings: list[str] = []
    for pmid in pmids:
        pmid_str = str(pmid)
        record = inputs.pubmed_cache.get(pmid_str)
        if not record or not record.get("abstract"):
            warnings.append(f"论文 {pmid_str} 摘要缺失，已跳过（请先运行 query 阶段补全）")
            continue
        papers.append({
            "pmid": pmid_str,
            "title": record.get("title", ""),
            "abstract": record.get("abstract", ""),
            "journal": record.get("journal", ""),
            "year": record.get("year", ""),
        })
    return papers, warnings


def _validate_paper_id(result: PaperBrief, pmid: str) -> None:
    """简报必须归属输入 PMID，防止模型幻觉的 paper_id 串到其他论文。"""
    if result.paper_id != pmid:
        raise ValueError(f"paper_id {result.paper_id} does not match PMID {pmid}")


def _compress_papers(
    gse_id: str,
    papers: list[dict[str, Any]],
    runner: StructuredTaskRunner,
    registry: TaskRegistry,
) -> tuple[list[dict[str, str]], list[str]]:
    """逐篇压缩论文摘要为简报；单篇失败降级跳过并报告。

    Args:
        gse_id: 当前数据集的 GSE 编号，用于构造缓存身份。
        papers: ``_collect_papers`` 返回的论文记录。
        runner: 负责模型调用、结构解析和缓存的任务执行器。
        registry: 生产任务配置注册表。

    Returns:
        (简报列表, 压缩失败警告列表)。简报元素含 ``paper_id`` 与 ``brief``。
    """
    spec = registry.get("compress_paper_evidence")
    briefs: list[dict[str, str]] = []
    warnings: list[str] = []
    for paper in papers:
        try:
            result = runner.run(
                spec, paper, f"{gse_id}/{paper['pmid']}", paper,
                lambda r, pmid=paper["pmid"]: _validate_paper_id(r, pmid),
            )
            briefs.append({"paper_id": result.paper_id, "brief": result.brief})
        except Exception as exc:
            warnings.append(f"论文 {paper['pmid']} 压缩失败：{exc}")
    return briefs, warnings


def gse_context(gse_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    """从 GSE 元数据中构造设计任务所需的上下文输入。

    Args:
        gse_id: 当前数据集的 GSE 编号。
        metadata: 当前 GSE 的完整缓存元数据。

    Returns:
        仅包含编号、标题、摘要和总体设计的 GSE 上下文。
    """
    return {"gse_id": gse_id, "title": metadata.get("title"), "summary": metadata.get("summary"), "overall_design": metadata.get("overall_design")}


def _bounded_parallel_map(items: list[ItemT], worker: Callable[[ItemT], ResultT],
                          max_concurrency: int,
                          limiter: threading.BoundedSemaphore) -> dict[ItemT, ResultT]:
    """按输入顺序并发执行独立任务，并共享全局并发上限。

    Args:
        items: 需要处理的输入项。
        worker: 处理单个输入项的函数。
        max_concurrency: 当前线程池允许创建的最大并发数。
        limiter: 不同流水线阶段共享的并发信号量。

    Returns:
        输入项到对应执行结果的映射，顺序与 ``items`` 一致。

    Raises:
        Exception: 任一 ``worker`` 调用失败时向上抛出原异常。
    """
    if not items:
        return {}

    def guarded(item: ItemT) -> ResultT:
        """在共享并发额度内处理单个输入项。

        Args:
            item: 当前待处理项。

        Returns:
            ``worker`` 对当前项的处理结果。
        """
        with limiter:
            return worker(item)

    # 每个阶段独立管理线程生命周期；共享 limiter 防止两阶段并发数相加。
    with ThreadPoolExecutor(max_workers=min(max_concurrency, len(items))) as executor:
        futures = [executor.submit(guarded, item) for item in items]
        return {item: future.result() for item, future in zip(items, futures, strict=True)}


def _prompt_chunks(records: list[dict[str, Any]], spec: TaskSpec[Any],
                   context_builder: Callable[[list[dict[str, Any]]], dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """按照记录数上限和完整 Prompt 输入预算顺序分块。

    Args:
        records: 待放入 Prompt 的 GSM 卡片或摘要记录。
        spec: 提供 Prompt 构造函数和分块预算的任务配置。
        context_builder: 根据当前候选分块构造完整任务上下文的函数。

    Returns:
        保持原始记录顺序的分块列表。
    """
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    # 使用完整 Prompt 估算，而不是只计算 records，避免固定说明和设计上下文被漏算。
    for record in records:
        proposed = [*current, record]
        prompt = spec.prompt_builder(context_builder(proposed))
        estimated_tokens = (len(prompt.encode("utf-8")) + 3) // 4
        if current and (len(proposed) > spec.token_policy.max_records
                        or estimated_tokens > spec.token_policy.max_input_tokens):
            chunks.append(current)
            current = [record]
        else:
            current = proposed
    if current:
        chunks.append(current)
    return chunks


def build_registry(language: str = "zh") -> TaskRegistry:
    """注册生产流程使用的全部结构化模型任务。

    Returns:
        包含压缩、设计发现、成员分配、关系抽取和事实抽取任务的注册表。
    """
    if language not in {"zh", "en"}:
        raise ValueError("language must be 'zh' or 'en'")
    registry = TaskRegistry(language)
    prompt = language == "en"
    registry.register(TaskSpec("compress_gsm_design_evidence", DesignSummaryBatch, compression_prompt_en if prompt else compression_prompt, TokenPolicy(18000, 8000, 100)))
    registry.register(TaskSpec("discover_experiment_designs", DesignDiscoveryResult, discovery_prompt_en if prompt else discovery_prompt, TokenPolicy(24000, 12000, 500)))
    registry.register(TaskSpec("assign_gsms_to_designs", AssignmentResult, assignment_prompt_en if prompt else assignment_prompt, TokenPolicy(18000, 10000, 100)))
    registry.register(TaskSpec("extract_design_relationships", RelationshipResult, relationship_prompt_en if prompt else relationship_prompt, TokenPolicy(18000, 12000, 10)))
    registry.register(TaskSpec("extract_gsm_facts", GSMFacts, gsm_facts_prompt_en if prompt else gsm_facts_prompt, TokenPolicy(16000, 4000, 1)))
    registry.register(TaskSpec("compress_paper_evidence", PaperBrief, paper_compression_prompt_en if prompt else paper_compression_prompt, TokenPolicy(8000, 600, 1)))
    return registry


@dataclass
class DesignResult:
    """单个设计的运行结果，保存完整成员、成功关系字段和局部错误。"""

    design: dict[str, Any]
    members: list[str]
    relations: dict[str, dict[str, str]] = field(default_factory=dict)
    error: str | None = None


@dataclass
class GSEResult:
    """Stage 1 的 GSE 级结果；fatal 只表示该 GSE 核心链无法完成。"""

    gse_id: str
    gse_summary: str = "unknown: 设计识别失败"
    designs: list[DesignResult] = field(default_factory=list)
    unassigned: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    paper_warnings: list[str] = field(default_factory=list)
    paper_briefs: list[dict[str, str]] = field(default_factory=list)
    fatal: bool = False


def _model_input(gse: str, inputs: ExtractionInputs) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """构造一个 GSE 的上下文及其全部官方 GSM 设计卡片。

    Args:
        gse: 当前数据集的 GSE 编号。
        inputs: 已加载的 GSE/GSM 缓存及官方成员关系。

    Returns:
        GSE 上下文与官方 GSM 设计卡片列表组成的二元组。
    """
    return gse_context(gse, inputs.gse_cache[gse]), [card(gsm, inputs.gsm_cache[gsm]) for gsm in inputs.official_gsms[gse]]


def _extract_relation_chunk(
    cards: list[dict[str, Any]],
    entity_id: str,
    base_context: dict[str, Any],
    runner: StructuredTaskRunner,
    relation_spec: TaskSpec[RelationshipResult],
) -> dict[str, dict[str, str]]:
    """提取当前 GSM 分块的设计关系字段。

    Args:
        cards: 当前设计成员的 GSM 卡片分块。
        entity_id: 本次模型任务的缓存和追踪标识。
        base_context: 当前 GSE 和实验设计组成的公共任务上下文。
        runner: 负责模型调用、结构解析和缓存的任务执行器。
        relation_spec: 设计关系抽取任务配置。

    Returns:
        当前分块中 Sample ID 到其全部设计关系字段的映射。

    Raises:
        Exception: 模型调用或结果解析失败，或者返回记录没有完整、唯一地
        覆盖当前分块 GSM 时抛出。
    """
    relation_context = {**base_context, "member_gsms": cards}
    related = runner.run(
        relation_spec,
        relation_context,
        entity_id,
        relation_context,
        lambda result: validate_relationships(
            result, [card["gsm_id"] for card in cards],
        ),
    )
    return {
        record.sample_id: record.model_dump(by_alias=True)
        for record in related.records
    }


def run_gse(gse_id: str, inputs: ExtractionInputs, runner: StructuredTaskRunner, registry: TaskRegistry) -> GSEResult:
    """执行单个 GSE 的设计发现、成员分配和关系抽取。

    Args:
        gse_id: 当前数据集的 GSE 编号。
        inputs: 已加载的 GSE/GSM 缓存及官方成员关系。
        runner: 负责模型调用、结构解析和缓存的任务执行器。
        registry: 生产任务配置注册表。

    Returns:
        当前 GSE 的设计、成员、关系字段、未分配记录和错误信息；核心任务
        失败时返回 ``fatal=True`` 的结果，不向外抛出异常。
    """
    out = GSEResult(gse_id)
    try:
        # 论文压缩不依赖设计结果，先于 Stage 1A 执行；缺失与失败都只降级。
        papers, paper_warnings = _collect_papers(gse_id, inputs)
        out.paper_warnings.extend(paper_warnings)
        paper_briefs, compress_warnings = _compress_papers(gse_id, papers, runner, registry)
        out.paper_briefs = paper_briefs
        out.paper_warnings.extend(compress_warnings)
        context, cards = _model_input(gse_id, inputs)
        # Stage 1A：先尝试直接识别设计；超预算时压缩每个 GSM 的设计证据。
        discovery_context: dict[str, Any] = {"gse": context, "gsms": cards}
        assignment_cards = cards
        discovery_spec = registry.get("discover_experiment_designs")
        if (len(discovery_spec.prompt_builder(discovery_context).encode("utf-8")) + 3) // 4 > discovery_spec.token_policy.max_input_tokens:
            # 摘要只替换长元数据，原始 title 由代码重新挂载，避免模型改写样本标识线索。
            summaries = []
            summary_spec = registry.get("compress_gsm_design_evidence")
            summary_chunks = _prompt_chunks(cards, summary_spec, lambda chunk: {"gsms": chunk})
            for index, chunk in enumerate(summary_chunks):
                result = runner.run(summary_spec, {"gsms": chunk}, f"{gse_id}/{index}", chunk, lambda x, ids={c['gsm_id'] for c in chunk}: validate_summary_coverage(x, ids))
                summaries.extend({"gsm_id": item.gsm_id, "title": next(c["title"] for c in chunk if c["gsm_id"] == item.gsm_id), "design_summary": item.design_summary} for item in result.summaries)
            assignment_cards = summaries
            discovery_context = {"gse": context, "gsms": summaries}
        # 无论是否经过压缩，最终都只做一次全局设计发现，并由代码分配临时 D1/D2 键。
        discovered = runner.run(registry.get("discover_experiment_designs"), discovery_context, gse_id, discovery_context)
        out.gse_summary = discovered.gse_summary
        designs = [{**d.model_dump(), "design_key": f"D{i}"} for i, d in enumerate(discovered.designs, 1)]
        members = {d["design_key"]: set() for d in designs}
        # Stage 1B：为 include/exclude/uncertain 三类设计分配成员；exclude 成员用于审计简报。
        assignment_spec = registry.get("assign_gsms_to_designs")
        assignment_chunks = _prompt_chunks(
            assignment_cards, assignment_spec,
            lambda chunk: {"gse": context, "designs": designs, "gsms": chunk},
        )
        unassigned: dict[str, str] = {}

        def consume_assignment(chunk: list[dict[str, Any]], entity_id: str) -> None:
            """判断一批 GSM 分别属于哪些实验设计，并汇总分配结果。

            Args:
                chunk: 本次需要判断设计归属的 GSM 输入卡片。
                entity_id: 本次模型任务的缓存和追踪标识。

            Returns:
                无返回值。已分配的 GSM 直接加入外层 ``members``，无法确定
                归属的 GSM 及原因直接写入外层 ``unassigned``。

            Raises:
                Exception: 模型调用或结果解析失败，或者当前分块存在 GSM
                遗漏、非法设计引用等覆盖问题时抛出。
            """
            assignment_context = {"gse": context, "designs": designs, "gsms": chunk}
            assigned = runner.run(
                assignment_spec, assignment_context, entity_id, assignment_context,
                lambda x, ids=[c["gsm_id"] for c in chunk]: validate_assignment_coverage(x, ids, members),
            )
            for group in assigned.design_assignments:
                members[group.design_key].update(group.gsm_ids)
            for item in assigned.unassigned_gsms:
                unassigned[item.gsm_id] = item.reason

        # 分块失败后直接记录，不在管线中改变任务粒度或发起额外重试。
        for index, chunk in enumerate(assignment_chunks):
            try:
                consume_assignment(chunk, f"{gse_id}/{index}")
            except Exception as exc:
                for gsm_card in chunk:
                    unassigned[gsm_card["gsm_id"]] = f"GSM分配批次失败：{exc}"
                out.errors.append(f"GSM分配批次 {index} 失败：{exc}")
        out.unassigned = [{"gsm_id": gsm, "reason": reason} for gsm, reason in sorted(unassigned.items())]
        # Stage 1C：为 include 与 exclude 且拥有成员的设计抽取跨样本关系字段。
        seen_design_ids: dict[str, str] = {}
        for design in designs:
            ids = sorted(members[design["design_key"]])
            design_model = DESIGN_ADAPTER.validate_python({
                key: value for key, value in design.items() if key != "design_key"
            })
            # 设计 ID 在完整成员确定后生成，后续 Stage 2 成败不得改变它。
            design_id = make_design_id(gse_id, design_model, ids)
            if design_id in seen_design_ids:
                error = f"重复设计ID {design_id}，与 {seen_design_ids[design_id]} 拥有相同GSM成员，已跳过"
                out.errors.append(f"{design['design_key']} {error}")
                out.designs.append(DesignResult({**design, "design_id": design_id}, ids, error=error))
                continue
            seen_design_ids[design_id] = design["design_key"]
            if design["status"] == "uncertain":
                out.designs.append(DesignResult({**design, "design_id": design_id}, ids))
                continue
            if not ids:
                error = "合格设计没有分配到GSM"
                out.errors.append(f"{design['design_key']} {error}")
                out.designs.append(DesignResult({**design, "design_id": design_id}, ids, error=error))
                continue
            relation_spec = registry.get("extract_design_relationships")
            member_cards = [card(gsm, inputs.gsm_cache[gsm]) for gsm in ids]
            relation_base_context = {
                "gse": context,
                "design": {**design, "design_id": design_id},
                "paper_briefs": paper_briefs,
            }
            # 关系任务每批最多处理 10 个 GSM，并继续受输入 token 预算限制。
            relation_chunks = _prompt_chunks(
                member_cards, relation_spec,
                lambda chunk: {**relation_base_context, "member_gsms": chunk},
            )
            relations: dict[str, dict[str, str]] = {}
            relation_errors: list[str] = []
            for index, chunk in enumerate(relation_chunks):
                try:
                    relations.update(_extract_relation_chunk(
                        chunk,
                        f"{gse_id}__{design_id}/{index}",
                        relation_base_context,
                        runner,
                        relation_spec,
                    ))
                except Exception as exc:
                    for gsm_card in chunk:
                        error = f"关系字段 {gsm_card['gsm_id']} 请求失败：{exc}"
                        relation_errors.append(error)
                        out.errors.append(f"{design['design_key']} {error}")
            out.designs.append(DesignResult(
                {**design, "design_id": design_id}, ids, relations,
                error="；".join(relation_errors) or None,
            ))
        return out
    except Exception as exc:
        out.fatal = True
        out.errors.append(f"GSE核心任务失败：{exc}")
        return out


def _unknown_facts(reason: str, language: str = "zh") -> dict[str, str]:
    """为失败的单 GSM 事实任务生成完整占位字段。

    Args:
        reason: 无法获得事实字段的具体原因。

    Returns:
        九个 GSM 局部事实字段到 ``unknown: 原因`` 的映射。
    """
    return {key: f"unknown: {reason}" for key in ("Sampling time", "Sampling location", "Sampling location category", "Sampling cell", "Cell sorting", "Number of cells in the sample", "Technology", "Age", "Sequencing method")}


def _unknown_relationship(sample_id: str, reason: str, language: str = "zh") -> dict[str, str]:
    """为关系抽取失败的样本生成完整占位字段。

    Args:
        sample_id: 需要保留在最终表中的 GSM 编号。
        reason: 无法获得关系字段的具体原因。

    Returns:
        包含 Sample ID 和全部未知关系字段的字典。
    """
    value = f"unknown: {reason}"
    return {
        "Sample ID": sample_id,
        "Patient ID": value,
        "Therapeutic regimen recorded in the data source": value,
        "Therapeutic regimen": value,
        "Additional information about the therapeutic regimen": value,
        "Drug type": value,
        "Administration dosage": value,
        "Cancer subtype recorded in the data source": value,
        "Cancer subtype": value,
        "Primary or Metastatic": value,
        "Additional information about the cancer": value,
        "Original response status": value,
        "Response group": value,
        "Response group category": value,
    }


def _metadata_text(value: Any) -> str:
    """将单值或列表元数据整理为去重后的稳定文本。"""
    values = value if isinstance(value, list) else [value]
    rendered = sorted({str(item).strip() for item in values if item is not None and str(item).strip()})
    return "; ".join(rendered)


def _joined_metadata(value: Any, reason: str) -> str:
    """将确定性元数据规范化为单个字符串，并为空值补充原因。

    Args:
        value: 单值、列表或空值形式的原始元数据。
        reason: 没有有效值时使用的 unknown 原因。

    Returns:
        去重、排序并以分号连接的字符串；无有效值时返回 unknown 占位。
    """
    rendered = _metadata_text(value)
    return rendered if rendered else f"unknown: {reason}"


def _platform(metadata: dict[str, Any]) -> str:
    """根据当前 GSM 缓存中的平台编号和仪器型号生成 Platform。"""
    platform_id = _metadata_text(metadata.get("platform_id"))
    instrument_model = _metadata_text(metadata.get("instrument_model"))
    parts = [value for value in (platform_id, instrument_model) if value]
    return ": ".join(parts) if parts else "unknown: 当前GSM未提供测序平台信息"


def merge_rows(inputs: ExtractionInputs, gse_results: dict[str, GSEResult], facts: dict[str, GSMFacts | Exception], language: str = "zh") -> list[dict[str, str]]:
    """将 include 设计和单 GSM 事实合并为最终表格行。

    Args:
        inputs: 已加载的 GSE/GSM 缓存及官方成员关系。
        gse_results: GSE 编号到 Stage 1 设计抽取结果的映射。
        facts: GSM 编号到 Stage 2 事实结果或异常的映射。

    Returns:
        按数据集、实验设计和样本编号排序的最终表格行。

    Raises:
        ValueError: 最终结果中出现重复的复合主键时抛出。
    """
    rows = []
    for gse_id, result in gse_results.items():
        for item in result.designs:
            status = item.design.get("status")
            # include 时序设计与 exclude 非时序设计进入主表；uncertain 只进 GSE 简报。
            if status not in ("include", "exclude"):
                continue
            if item.error and "重复设计ID" in item.error:
                continue
            design_type = "时序" if status == "include" else "非时序"
            for gsm_id in item.members:
                # Stage 1 已纳入设计的 GSM 必须保留；单个任务失败或字段未知时使用 unknown 占位。
                fact_value = facts.get(gsm_id)
                fact = fact_value if isinstance(fact_value, GSMFacts) else GSMFacts.model_validate(_unknown_facts("GSM fact extraction failed" if language == "en" else "GSM事实抽取失败", language))
                relation = item.relations.get(gsm_id) or _unknown_relationship(gsm_id, "relationship task request failed" if language == "en" else "关系字段任务请求失败", language)
                metadata = inputs.gsm_cache[gsm_id]
                pubmed = _joined_metadata(inputs.gse_cache[gse_id].get("pubmed_ids"), "GEO did not provide a PubMed ID" if language == "en" else "GEO未提供PubMed ID")
                species = _joined_metadata(metadata.get("organism") or metadata.get("organism_ch1"), "current GSM has no species" if language == "en" else "当前GSM未提供物种")
                # 模型字段与确定性字段在此唯一汇合；固定空列只用于兼容 scCT-DB 契约。
                row = {
                    "scCT-DB dataset ID": "",
                    "Experiment design ID": item.design["design_id"],
                    **relation,
                    "Source dataset": gse_id,
                    "Experiment design": item.design["experiment_design"],
                    "Experiment design type": design_type,
                    "Therapeutic regimen ID": "",
                    "DOID of cancer subtype": "",
                    "Pediatric oncology": "",
                    **fact.model_dump(by_alias=True),
                    "Source": "GEO",
                    "Reference(Pubmed ID)": pubmed,
                    "Platform": _platform(metadata),
                    "Species": species,
                    "EMT relevance": item.design["emt_relevance"],
                }
                # 非时序设计下时序强相关字段标记为不适用，其余列照常抽取。
                if status == "exclude":
                    for column in NONTIMECOURSE_BLANKED_COLUMNS:
                        row[column] = NONTIMECOURSE_MARKER
                rows.append({key: str(row[key]).strip() for key in SAMPLE_INFO_COLUMNS})
    # 同一 GSM 可属于多个共享 Baseline 设计，因此唯一键必须包含 Experiment design ID。
    keys = [(r["Source dataset"], r["Experiment design ID"], r["Sample ID"]) for r in rows]
    if len(keys) != len(set(keys)):
        duplicates = [
            f"{gse}/{design_id}/{gsm}"
            for (gse, design_id, gsm), count in Counter(keys).items()
            if count > 1
        ]
        preview = ", ".join(sorted(duplicates)[:20])
        suffix = f"; first duplicate keys: {preview}" if preview else ""
        raise ValueError(f"duplicate final sample_info key{suffix}")
    return sorted(rows, key=lambda r: (r["Source dataset"], r["Experiment design ID"], r["Sample ID"]))


def build_graph(inputs: ExtractionInputs, runner: StructuredTaskRunner, registry: TaskRegistry,
                *, max_concurrency: int = 12):
    """构建并编译完整的 LangGraph 抽取流程。

    Args:
        inputs: 已加载的 GSE/GSM 缓存及官方成员关系。
        runner: 负责模型调用、结构解析和缓存的任务执行器。
        registry: 生产任务配置注册表。
        max_concurrency: Stage 1 和 Stage 2 共享的最大模型调用并发数。

    Returns:
        可通过 ``invoke`` 执行的已编译 LangGraph。

    Raises:
        ValueError: ``max_concurrency`` 小于 1 时抛出。
    """
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    # Stage 1 和 Stage 2 会同时启动，因此必须共享同一个上限，避免总并发翻倍。
    limiter = threading.BoundedSemaphore(max_concurrency)

    class PipelineState(TypedDict, total=False):
        """节点之间传递的轻量状态；原始缓存通过闭包 inputs 只读访问。"""

        all_gsms: list[str]
        gse_results: dict[str, GSEResult]
        facts: dict[str, GSMFacts | Exception]
        rows: list[dict[str, str]]

    def prepare(state: dict[str, Any]) -> dict[str, Any]:
        """汇总 Stage 2 需要处理的全部唯一 GSM。

        Args:
            state: 当前 LangGraph 状态；此节点不读取已有字段。

        Returns:
            包含排序后唯一 GSM 编号列表的状态增量。
        """
        # 汇总所有叶子 GSE 的官方 GSM，供 Stage 2 去重抽取。
        return {"all_gsms": sorted({gsm for ids in inputs.official_gsms.values() for gsm in ids})}

    def stage1(state: dict[str, Any]) -> dict[str, Any]:
        """以 GSE 为单位并发执行设计和关系抽取。

        Args:
            state: 当前 LangGraph 状态；输入数据通过外层 ``inputs`` 获取。

        Returns:
            包含每个 GSE Stage 1 结果的状态增量。
        """
        # Stage 1 以 GSE 为并发单元；单个 GSE 内部任务仍按数据依赖顺序执行。
        gse_ids = list(inputs.gse_ids)
        results = _bounded_parallel_map(
            gse_ids,
            lambda gse: run_gse(gse, inputs, runner, registry),
            max_concurrency,
            limiter,
        )
        return {"gse_results": results}

    def stage2(state: dict[str, Any]) -> dict[str, Any]:
        """以 GSM 为单位并发执行单样本事实抽取。

        Args:
            state: 包含 ``all_gsms`` 的当前 LangGraph 状态。

        Returns:
            包含每个 GSM 事实结果或异常的状态增量。
        """
        # Stage 2 以 GSM 为边界，负责单个样本的测序、细胞和采样事实。
        def extract_one(gsm: str) -> GSMFacts | Exception:
            """提取一个 GSM 的局部事实并隔离单样本失败。

            Args:
                gsm: 当前样本的 GSM 编号。

            Returns:
                成功时返回结构化 GSM 事实，失败时返回捕获的异常。
            """
            try:
                context = card(gsm, inputs.gsm_cache[gsm], FACT_FIELDS)
                return runner.run(registry.get("extract_gsm_facts"), context, gsm, context)
            except Exception as exc:
                # GSM 失败只影响自身，合并时将使用 unknown 占位。
                return exc

        facts = _bounded_parallel_map(
            list(state["all_gsms"]), extract_one, max_concurrency, limiter,
        )
        return {"facts": facts}

    def merge(state: dict[str, Any]) -> dict[str, Any]:
        """合并两个抽取阶段的结果。

        Args:
            state: 包含 ``gse_results`` 和 ``facts`` 的当前 LangGraph 状态。

        Returns:
            包含最终 ``rows`` 的状态增量。
        """
        # 两个阶段都完成后，按 GSM 和设计关系拼接最终行。
        return {"rows": merge_rows(inputs, state["gse_results"], state["facts"], registry.language)}

    # prepare 完成后两分支并行；LangGraph 只在二者都完成时触发确定性合并。
    graph = StateGraph(PipelineState)
    graph.add_node("prepare_input", prepare)
    graph.add_node("stage1_gses", stage1)
    graph.add_node("stage2_gsm_facts", stage2)
    graph.add_node("merge_and_report", merge)
    graph.add_edge(START, "prepare_input")
    graph.add_edge("prepare_input", "stage1_gses")
    graph.add_edge("prepare_input", "stage2_gsm_facts")
    graph.add_edge(["stage1_gses", "stage2_gsm_facts"], "merge_and_report")
    graph.add_edge("merge_and_report", END)
    return graph.compile()


def _write_csv_atomic(
    rows: list[dict[str, str]], path: Path, fieldnames: list[str],
) -> None:
    fd, raw = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(raw, path)
    finally:
        Path(raw).unlink(missing_ok=True)


def write_outputs(rows: list[dict[str, str]], output_dir: Path) -> Path:
    """将完整主表及其临时窄表原子写入固定列顺序的 CSV。

    Args:
        rows: 已按照 ``SAMPLE_INFO_COLUMNS`` 组织的最终表格行。
        output_dir: ``sample_info.csv`` 和 ``sample_info_narrow.csv`` 的输出目录。

    Returns:
        已写入的 ``sample_info.csv`` 路径。

    Raises:
        OSError: 创建目录、写入、同步或替换文件失败时抛出。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "sample_info.csv"
    _write_csv_atomic(rows, path, SAMPLE_INFO_COLUMNS)
    narrow_rows = [
        {column: row[column] for column in SAMPLE_INFO_NARROW_COLUMNS}
        for row in rows
    ]
    _write_csv_atomic(
        narrow_rows,
        output_dir / "sample_info_narrow.csv",
        SAMPLE_INFO_NARROW_COLUMNS,
    )
    return path
