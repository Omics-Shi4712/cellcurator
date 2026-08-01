"""事后 LLM Judge：独立评估候选结果，不参与主流程路由或修改正式 CSV。"""

from __future__ import annotations

import json
import hashlib
from pathlib import Path
from typing import Any

from .models import JudgeInput, JudgeMetricResult, JudgeResult, JudgeVerdict
from .tasks import StructuredTaskRunner, TaskRegistry, TaskSpec, TokenPolicy

# 每种生产任务使用独立 rubric，避免用同一套标准混评设计、关系和单 GSM 事实。
JUDGE_TASKS = {
    "discover_experiment_designs": "判断设计是否真正具有干预时序。检查干预臂拆分、至少两个明确采样阶段、伪时序排除、EMT 判定和 include/exclude/uncertain 证据。",
    "assign_gsms_to_designs": "判断每个 GSM 是否被正确分配。检查完整覆盖、共享 Baseline、多设计归属、未分配原因和设计准入边界。",
    "extract_design_relationships": "判断关系字段是否越界推断。检查 Patient ID 的广义实验单位语义，Therapeutic regimen recorded in the data source 与 Therapeutic regimen 的原始/规范表达，剂量，Cancer subtype recorded in the data source 与 Cancer subtype 的原始/规范表达，以及 Original response status、Response group、Response group category 的证据归属；不得把组级信息无条件下推到每个 GSM。",
    "extract_gsm_facts": "判断 GSM-only 字段是否严格来自当前 GSM。检查 Sampling time 是否规范表达但未执行单位换算或日期计算，Sampling location 是否为最具体实际采样部位，Sampling cell 与 Cell sorting 是否区分初始取得细胞和最终入库细胞群，Technology 是否为建库技术且未混入由代码生成的 Platform，以及细胞数、年龄、测序方法和 unknown 回填；字段未知时不得据此删除已经属于 include 设计的 GSM。",
}


def judge_prompt(context: dict[str, Any]) -> str:
    """根据生产任务类型选择 rubric，并构造证据受限的 Judge Prompt。"""
    task = context["task_name"]
    rubric = JUDGE_TASKS.get(task)
    if rubric is None:
        raise ValueError(f"no judge rubric for task: {task}")
    return f"""你是一个严格的 GEO 单细胞元数据抽取质量评审员。只依据提供的证据，不使用外部知识。\n任务：{task}\n评审标准：{rubric}\n输出 verdict（pass/partial/fail/uncertain）、0到1分数、至少一个具体原因、错误标签列表和是否需要人工复核。不能因为候选输出格式正确就判定语义正确。仅返回 JSON。\n输入：{json.dumps(context, ensure_ascii=False, sort_keys=True)}"""


def build_judge_registry() -> TaskRegistry:
    """注册独立 Judge 任务；其缓存与生产抽取缓存分开保存。"""
    registry = TaskRegistry()
    registry.register(TaskSpec("judge_semantic_quality", JudgeVerdict, judge_prompt,
                               TokenPolicy(18000, 1500, 1)))
    return registry


def run_judge(task_name: str, entity_id: str, evidence: Any, candidate_output: Any,
              runner: StructuredTaskRunner, registry: TaskRegistry, model_name: str,
              source_prompt_version: str = "unknown") -> JudgeResult:
    """评估一个已存在的候选结果，并补充模型与版本审计信息。"""
    payload = JudgeInput(task_name=task_name, entity_id=entity_id, evidence=evidence,
                         candidate_output=candidate_output, source_prompt_version=source_prompt_version)
    verdict = runner.run(registry.get("judge_semantic_quality"), payload.model_dump(mode="json"),
                         f"{task_name}/{entity_id}", payload.model_dump(mode="json"))
    # Keep the pre-DeepEval runner usable while callers migrate to the richer result.
    input_hash = hashlib.sha256(
        json.dumps(payload.model_dump(mode="json"), ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    details = JudgeMetricResult(
        deepeval_version="legacy-runner",
        run_mode="legacy",
        input_hash=input_hash,
    )
    return JudgeResult(task_name=task_name, entity_id=entity_id, verdict=verdict,
                       rubric_version=payload.rubric_version, model=model_name,
                       judge_prompt_version="1", details=details,
                       input_snapshot=payload)


def write_judge_result(result: JudgeResult, output_dir: Path) -> Path:
    """把 Judge 结果写入独立目录，不覆盖生产任务缓存或正式 CSV。"""
    path = output_dir / ".sample_info_work" / "v2" / "judge_results" / result.task_name / f"{result.entity_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return path


def publish_langfuse_scores(result: JudgeResult) -> bool:
    """发布 Judge 的数值、分类和人工复核分数；Langfuse 不可用时返回 False。"""
    try:
        from langfuse import Langfuse
        client = Langfuse()
        # 原因和错误标签放入 metadata，便于在 Langfuse 中筛选 badcase。
        metadata = {
            "task_name": result.task_name,
            "entity_id": result.entity_id,
            "rubric_version": result.rubric_version,
            "judge_prompt_version": result.judge_prompt_version,
            "model": result.model,
            "error_tags": result.verdict.error_tags,
            "reasons": result.verdict.reasons,
        }
        client.create_score(name="judge_score", value=result.verdict.score,
                            data_type="NUMERIC", comment="; ".join(result.verdict.reasons),
                            metadata=metadata)
        client.create_score(name="judge_verdict", value=result.verdict.verdict,
                            data_type="CATEGORICAL", metadata=metadata)
        client.create_score(name="judge_human_review", value=result.verdict.needs_human_review,
                            data_type="BOOLEAN", metadata=metadata)
        client.flush()
        return True
    except Exception:
        # 观测发布失败不得反向影响已完成的 Judge 本地结果。
        return False
