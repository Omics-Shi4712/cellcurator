# Judge 裁判提示词迁移与中英化实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 `deepeval_judge.py` 中硬编码的自研裁判提示词（criteria/evaluation_steps、角色提示、LLMTestCase input 模板）统一迁入 `prompts.py`，补齐中英两版，语言在 `DeepEvalEvaluator` 构造时绑定。

**Architecture:** `prompts.py` 作为唯一提示词来源新增中英成对的 judge 提示词素材与渲染函数；`deepeval_judge.py` 只保留执行逻辑，通过 `build_task_definitions(language)` 从 prompts 构建 `TaskDefinition`；`judge_prompt` 最终只存在于 `prompts.py`，`judge.py` 从 prompts 直接导入。

**Tech Stack:** Python 3.11+、DeepEval 4.x、pydantic、pytest。

## Global Constraints

- 验收硬标准：`pytest tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_sample_info.py tests/test_regression.py` 迁移后全部通过。
- 默认语言 `zh`：`judge_prompt(context)`、`DeepEvalEvaluator(chat_model)`、`build_deepeval_evaluator(chat_model)` 不带 `language` 时行为与现状一致。
- 对外 API 不变：`TASK_DEFINITIONS`、`JUDGE_TASKS`、`judge_prompt`、`build_deepeval_evaluator` 的既有调用方式保持兼容（`language` 仅作为新增 keyword-only 参数）。
- 不修改 DeepEval 库内部提示词（`FaithfulnessMetric`、`GEval` 默认行为）。
- 不改变评测契约：分数权重（GEVAL_WEIGHT=0.7 / FAITHFULNESS_WEIGHT=0.3）、阈值、verdict 映射、`JudgeResult` 结构。
- 依赖方向：`prompts.py` 自包含（仅新增 `pydantic` 依赖），`deepeval_judge.py` → `prompts.py`，`judge.py` → `prompts.py`，无循环 import。
- 设计文档：`docs/deepeval-local-judge/2026-08-04-judge-prompt-consolidation-design.md`

---

### Task 1: `prompts.py` 新增 Judge 提示词中英素材与渲染函数

**Files:**
- Modify: `extraction/prompts.py`
- Test: `tests/test_judge_prompts.py`（新建）

**Interfaces:**
- Consumes: 无（纯新增）。
- Produces:
  - `JUDGE_RUBRICS: dict[str, dict]` / `JUDGE_RUBRICS_EN: dict[str, dict]` — 每项含 `criteria: str`、`evaluation_steps: tuple[str, ...]`，键为四类任务名。
  - `JUDGE_ROLE: str` / `JUDGE_ROLE_EN: str`
  - `JUDGE_INPUT_TEMPLATE: str` / `JUDGE_INPUT_TEMPLATE_EN: str`（含 `{task_name}` `{criteria}` `{entity_id}` 占位）
  - `judge_input_text(task_name, criteria, entity_id, *, language="zh") -> str`
  - `judge_prompt(context, *, language="zh") -> str`

- [ ] **Step 1: 写失败测试** `tests/test_judge_prompts.py`

```python
"""Judge 提示词素材的中英结构测试。"""

from extraction.prompts import (
    JUDGE_RUBRICS,
    JUDGE_RUBRICS_EN,
    judge_input_text,
    judge_prompt,
)

FOUR_TASKS = {
    "discover_experiment_designs",
    "assign_gsms_to_designs",
    "extract_design_relationships",
    "extract_gsm_facts",
}


def test_judge_rubrics_zh_and_en_have_same_four_tasks():
    assert set(JUDGE_RUBRICS) == FOUR_TASKS
    assert set(JUDGE_RUBRICS_EN) == FOUR_TASKS


def test_each_rubric_has_criteria_and_steps():
    for rubrics in (JUDGE_RUBRICS, JUDGE_RUBRICS_EN):
        for name, rubric in rubrics.items():
            assert rubric["criteria"].strip(), name
            assert len(rubric["evaluation_steps"]) >= 3, name


def test_judge_prompt_zh_keeps_chinese_labels_and_criteria():
    text = judge_prompt(
        {"task_name": "extract_gsm_facts", "evidence": {}, "candidate_output": {}}
    )
    assert "评审标准" in text
    assert "固定评估步骤" in text
    assert "单位换算" in text


def test_judge_prompt_en_uses_english_labels_and_criteria():
    text = judge_prompt(
        {"task_name": "extract_gsm_facts", "evidence": {}, "candidate_output": {}},
        language="en",
    )
    assert "Evaluation criteria" in text
    assert "Fixed evaluation steps" in text
    assert "unit conversion" in text


def test_judge_prompt_rejects_unknown_task():
    import pytest

    with pytest.raises(ValueError, match="no judge rubric"):
        judge_prompt({"task_name": "nope", "evidence": {}, "candidate_output": {}})


def test_judge_input_text_renders_both_languages():
    assert judge_input_text("t1", "crit", "GSM1") == "评测任务：t1\n评测标准：crit\n实体：GSM1"
    assert judge_input_text("t1", "crit", "GSM1", language="en") == (
        "Evaluation task: t1\nEvaluation criteria: crit\nEntity: GSM1"
    )
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_judge_prompts.py -v`
Expected: FAIL — `ImportError: cannot import name 'JUDGE_RUBRICS'`（符号尚未定义）

- [ ] **Step 3: 实现**

在 `extraction/prompts.py` 顶部增强 `_json` 以支持 pydantic 模型（新增 `from pydantic import BaseModel`）：

```python
from pydantic import BaseModel


def _json_default(value: Any) -> Any:
    """Convert supported structured values before compact JSON encoding."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=True)
    raise TypeError(f"value of type {type(value).__name__} is not JSON compatible")


def _json(value: Any) -> str:
    """稳定渲染模型上下文，便于缓存 hash 和人工复现。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=_json_default)
```

在 `prompts.py` 末尾追加（保留现有全部函数）：

```python
# ---------------------------------------------------------------------------
# Judge 裁判提示词（DeepEval 本地评测）。与生产抽取提示词一致，中英两版。
# ---------------------------------------------------------------------------

JUDGE_ROLE = "你是一个严格的 GEO 单细胞元数据抽取质量评审员。只依据提供的证据，不使用外部知识。"
JUDGE_ROLE_EN = (
    "You are a strict quality reviewer for GEO single-cell metadata extraction. "
    "Judge only from the supplied evidence and never use outside knowledge."
)

JUDGE_RUBRICS: dict[str, dict[str, Any]] = {
    "discover_experiment_designs": {
        "criteria": (
            "只依据提供的证据判断设计是否真正具有干预时序；检查干预臂拆分、至少两个明确采样阶段、"
            "伪时序排除、EMT 判定和 include/exclude/uncertain 的证据理由。不得使用外部知识补全事实。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中的证据，不用外部知识补全实验事实。",
            "核对干预时序、干预臂、采样阶段和配对关系是否被候选输出正确表达。",
            "检查伪时序、EMT relevance 与 status/status_reason 是否符合证据边界。",
            "对证据未覆盖的结论降低评价，不因 JSON 结构完整而默认正确。",
            "给出候选输出中最具体的语义错误或证据支持理由。",
        ),
    },
    "assign_gsms_to_designs": {
        "criteria": (
            "只依据提供的证据判断每个 GSM 是否被正确分配到实验设计；检查完整覆盖、共享 Baseline、"
            "多设计归属、未分配原因和设计准入边界，禁止凭空添加或遗漏 GSM。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中的证据，不使用外部知识推断 GSM 归属。",
            "核对每个证据中的 GSM 是否被分配、未分配或按规则共享，且没有非法重复。",
            "检查 design_key、unassigned reason 和设计准入边界是否得到证据支持。",
            "把覆盖、重复和遗漏等确定性契约问题与语义问题分别考虑。",
            "证据不足时降低评价，并说明具体缺少的归属依据。",
        ),
    },
    "extract_design_relationships": {
        "criteria": (
            "只依据提供的证据判断关系字段是否严格归属于当前 GSM 和当前实验设计；检查 Patient ID 的"
            "广义实验单位语义、Therapeutic regimen recorded in the data source 与 Therapeutic regimen、"
            "Cancer subtype recorded in the data source 与 Cancer subtype 的原始/规范表达，以及剂量、"
            "Original response status、Response group 和 Response group category；禁止把组级信息无条件下推。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中的证据，不用外部知识补足关系字段。",
            "逐条核对当前设计成员的 Patient ID、治疗、剂量、癌种和疗效字段来源。",
            "检查 recorded 与规范字段是否区分，并拒绝没有逐样本依据的组级下推。",
            "核对 records 是否与证据中的 GSM 一一对应且没有额外样本。",
            "证据不支持时要求 unknown 及具体原因，而不是猜测具体值。",
        ),
    },
    "extract_gsm_facts": {
        "criteria": (
            "只依据提供的当前 GSM 证据判断 GSM-only 事实；检查 Sampling time 是否规范表达但未执行单位换算"
            "或日期计算、Sampling location 是否为最具体实际采样部位、Sampling cell 与 Cell sorting 是否区分、"
            "Technology 是否为建库技术且未混入 Platform，以及细胞数、年龄、测序方法和 unknown 回填；"
            "禁止借用其他样本或论文信息。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中当前 GSM 的证据，不使用其他 GSM、论文或外部知识。",
            "核对九个事实字段是否来自当前 GSM，并区分采样细胞、最终入库细胞和分选信息。",
            "检查 Sampling time、Sampling location 和 Technology 是否按项目定义表达且未越界换算。",
            "未知字段必须写出非空的证据原因，不能通过猜测填充或删除样本。",
            "指出最具体的字段错误、证据支撑或证据缺口。",
        ),
    },
}

JUDGE_RUBRICS_EN: dict[str, dict[str, Any]] = {
    "discover_experiment_designs": {
        "criteria": (
            "Judge, using only the supplied evidence, whether the design genuinely has an intervention "
            "timeline; check intervention-arm splitting, at least two explicit sampling stages, exclusion "
            "of pseudo-timelines, EMT determination, and the evidence basis for include/exclude/uncertain. "
            "Do not supplement facts with outside knowledge."
        ),
        "evaluation_steps": (
            "Use only the evidence in retrieval_context; do not supplement experimental facts with outside knowledge.",
            "Verify that the intervention timeline, intervention arms, sampling stages, and pairing relationships are correctly expressed in the candidate output.",
            "Check that pseudo-timelines, EMT relevance, and status/status_reason stay within the evidence boundary.",
            "Downgrade conclusions not covered by the evidence; do not assume correctness merely because the JSON structure is complete.",
            "Point out the most specific semantic error or evidence-supported reason in the candidate output.",
        ),
    },
    "assign_gsms_to_designs": {
        "criteria": (
            "Judge, using only the supplied evidence, whether each GSM is correctly assigned to experimental "
            "designs; check complete coverage, shared Baselines, multi-design membership, unassigned reasons, "
            "and design admission boundaries; do not invent or omit GSMs."
        ),
        "evaluation_steps": (
            "Use only the evidence in retrieval_context; do not infer GSM membership from outside knowledge.",
            "Verify that each evidenced GSM is assigned, unassigned, or shared per the rules, with no illegal duplication.",
            "Check that design_key, unassigned reasons, and design admission boundaries are supported by evidence.",
            "Consider deterministic contract issues such as coverage, duplication, and omission separately from semantic issues.",
            "Downgrade when evidence is insufficient and state the specific missing membership basis.",
        ),
    },
    "extract_design_relationships": {
        "criteria": (
            "Judge, using only the supplied evidence, whether the relationship fields strictly belong to the "
            "current GSM and current experimental design; check the generalized experimental-unit semantics of "
            "Patient ID, the raw/normalized expressions of Therapeutic regimen recorded in the data source vs "
            "Therapeutic regimen and Cancer subtype recorded in the data source vs Cancer subtype, plus dosage, "
            "Original response status, Response group, and Response group category; do not unconditionally push "
            "group-level information down."
        ),
        "evaluation_steps": (
            "Use only the evidence in retrieval_context; do not supplement relationship fields with outside knowledge.",
            "Check the source of Patient ID, treatment, dosage, cancer type, and response fields for each current design member.",
            "Check that recorded and normalized fields are distinguished, and reject group-level down-pushing without per-sample support.",
            "Verify that records correspond one-to-one with the evidenced GSMs and contain no extra samples.",
            "Require unknown with a specific reason when evidence does not support a value, instead of guessing a concrete value.",
        ),
    },
    "extract_gsm_facts": {
        "criteria": (
            "Judge GSM-only facts using only the supplied current-GSM evidence; check that Sampling time is "
            "normalized without unit conversion or date calculation, Sampling location is the most specific "
            "actual sampling site, Sampling cell is distinguished from Cell sorting, Technology is a "
            "library-construction technology not mixed with Platform, plus cell count, age, sequencing method, "
            "and unknown backfilling; do not borrow from other samples or papers."
        ),
        "evaluation_steps": (
            "Use only the current GSM's evidence in retrieval_context; do not use other GSMs, papers, or outside knowledge.",
            "Verify that the nine fact fields come from the current GSM and distinguish sampled cells, final loaded cells, and sorting information.",
            "Check that Sampling time, Sampling location, and Technology follow project definitions without out-of-scope conversion.",
            "Unknown fields must carry a non-empty evidence reason; do not fill by guessing or drop samples.",
            "Point out the most specific field error, evidence support, or evidence gap.",
        ),
    },
}

JUDGE_INPUT_TEMPLATE = "评测任务：{task_name}\n评测标准：{criteria}\n实体：{entity_id}"
JUDGE_INPUT_TEMPLATE_EN = "Evaluation task: {task_name}\nEvaluation criteria: {criteria}\nEntity: {entity_id}"

# 标签含结尾冒号，保证中英两版输出格式一致。
_JUDGE_LABELS_ZH = ("任务：", "评审标准：", "固定评估步骤：\n", "输入：")
_JUDGE_LABELS_EN = ("Task: ", "Evaluation criteria: ", "Fixed evaluation steps:\n", "Input: ")


def _check_judge_language(language: str) -> None:
    if language not in {"zh", "en"}:
        raise ValueError("language must be 'zh' or 'en'")


def judge_input_text(
    task_name: str, criteria: str, entity_id: str, *, language: str = "zh"
) -> str:
    """渲染 DeepEval LLMTestCase 的 input：评测任务、评测标准与实体。"""
    _check_judge_language(language)
    template = JUDGE_INPUT_TEMPLATE_EN if language == "en" else JUDGE_INPUT_TEMPLATE
    return template.format(task_name=task_name, criteria=criteria, entity_id=entity_id)


def judge_prompt(context: dict[str, Any], *, language: str = "zh") -> str:
    """返回任务的评审标准与固定评估步骤（兼容调用者使用的完整文本）。"""
    _check_judge_language(language)
    task_name = context["task_name"]
    rubrics = JUDGE_RUBRICS_EN if language == "en" else JUDGE_RUBRICS
    rubric = rubrics.get(task_name)
    if rubric is None:
        raise ValueError(f"no judge rubric for task: {task_name}")
    steps = "\n".join(
        f"{index}. {step}" for index, step in enumerate(rubric["evaluation_steps"], 1)
    )
    role = JUDGE_ROLE_EN if language == "en" else JUDGE_ROLE
    task_label, criteria_label, steps_label, input_label = (
        _JUDGE_LABELS_EN if language == "en" else _JUDGE_LABELS_ZH
    )
    return (
        f"{role}\n"
        f"{task_label}{task_name}\n"
        f"{criteria_label}{rubric['criteria']}\n"
        f"{steps_label}{steps}\n"
        f"{input_label}{_json(context)}"
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_judge_prompts.py -v`
Expected: PASS（6 个测试全绿）

- [ ] **Step 5: 提交**

```bash
git add extraction/prompts.py tests/test_judge_prompts.py
git commit -m "feat(prompts): 新增 Judge 裁判提示词中英两版素材

将四类任务的评审标准与评估步骤、角色提示词和 LLMTestCase input 模板
迁移进 prompts.py，中英成对，并新增 judge_input_text/judge_prompt
渲染函数。"
```

---

### Task 2: `deepeval_judge.py` 接入 prompts，按语言构建评审定义

**Files:**
- Modify: `extraction/deepeval_judge.py`

**Interfaces:**
- Consumes:
  - `from .prompts import JUDGE_RUBRICS, JUDGE_RUBRICS_EN, judge_input_text`（Task 1）
- Produces:
  - `build_task_definitions(language="zh") -> Mapping[str, TaskDefinition]`
  - `TASK_DEFINITIONS`（默认中文视图，语义与现状一致，供 `regression.py`）
  - `JUDGE_TASKS`（不变，基于 `TASK_DEFINITIONS`）
  - `DeepEvalEvaluator.__init__(..., *, language="zh")`、`self.language`
  - `build_deepeval_evaluator(chat_model, model_name=None, *, language="zh")`

- [ ] **Step 1: 确认现状测试通过（迁移基线）**

Run: `pytest tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_sample_info.py tests/test_regression.py -q`
Expected: PASS

- [ ] **Step 2: 增加 import 并替换硬编码文本**

把 `extraction/deepeval_judge.py` 顶部 import 块（第 26 行 `from .models import ...` 之前）追加：

```python
from .prompts import JUDGE_RUBRICS, JUDGE_RUBRICS_EN, judge_input_text
```

删除第 55-116 行的整块 `TASK_DEFINITIONS: Mapping[str, TaskDefinition] = {...}` 硬编码，替换为（放在 `TaskDefinition` dataclass 定义之后、`JUDGE_TASKS` 之前）：

```python
def build_task_definitions(language: str = "zh") -> Mapping[str, TaskDefinition]:
    """从 prompts 模块按语言构建四类任务的评审定义。"""
    if language not in {"zh", "en"}:
        raise ValueError("language must be 'zh' or 'en'")
    rubrics = JUDGE_RUBRICS_EN if language == "en" else JUDGE_RUBRICS
    return {
        name: TaskDefinition(
            name=name,
            criteria=rubric["criteria"],
            evaluation_steps=tuple(rubric["evaluation_steps"]),
        )
        for name, rubric in rubrics.items()
    }


# Kept as the default Chinese view for callers that use the rubric directly.
TASK_DEFINITIONS: Mapping[str, TaskDefinition] = build_task_definitions("zh")
```

`JUDGE_TASKS`（第 119-121 行）保持原样——它基于 `TASK_DEFINITIONS`，自动继承新来源。

- [ ] **Step 3: `DeepEvalEvaluator` 构造时绑定语言**

把 `DeepEvalEvaluator.__init__`（第 887-904 行）改为：

```python
    def __init__(
        self,
        chat_model: Any,
        model_name: str | None = None,
        task_definitions: Mapping[str, TaskDefinition] | None = None,
        *,
        language: str = "zh",
    ) -> None:
        self.model_name = model_name or _model_name(chat_model)
        self.language = language
        self.llm = (
            chat_model
            if isinstance(chat_model, OpenAICompatibleDeepEvalLLM)
            else OpenAICompatibleDeepEvalLLM(chat_model, self.model_name)
        )
        self.task_definitions = dict(task_definitions or build_task_definitions(language))
        self.evaluation_params = [
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
            SingleTurnParams.RETRIEVAL_CONTEXT,
        ]
```

- [ ] **Step 4: `evaluate()` 使用 `judge_input_text` 渲染 input**

把 `evaluate()` 内构造 `LLMTestCase` 的 `input=`（第 946-950 行）替换为：

```python
            test_case = LLMTestCase(
                input=judge_input_text(
                    definition.name,
                    definition.criteria,
                    payload.entity_id,
                    language=self.language,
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
```

- [ ] **Step 5: `build_deepeval_evaluator` 透传语言**

把第 1099-1103 行改为：

```python
def build_deepeval_evaluator(
    chat_model: Any, model_name: str | None = None, *, language: str = "zh"
) -> DeepEvalEvaluator:
    """Build a local evaluator around an existing ChatOpenAI-compatible runnable."""
    return DeepEvalEvaluator(chat_model, model_name=model_name, language=language)
```

- [ ] **Step 6: 运行测试确认迁移未破坏评估功能**

Run: `pytest tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_sample_info.py tests/test_regression.py -q`
Expected: PASS（迁移前基线全套通过，证明评估功能正常）

- [ ] **Step 7: 提交**

```bash
git add extraction/deepeval_judge.py
git commit -m "refactor(eval): Judge 评审标准改为从 prompts 按语言构建

移除 deepeval_judge 中硬编码的 TASK_DEFINITIONS，新增
build_task_definitions(language)；DeepEvalEvaluator 构造时绑定语言，
LLMTestCase input 改用 prompts 的 judge_input_text 渲染。默认中文，
现有评估功能不受影响。"
```

---

### Task 3: `judge_prompt` 收口到 prompts，补齐英文评测行为测试

**Files:**
- Modify: `extraction/deepeval_judge.py`（删除 `judge_prompt` 定义）
- Modify: `extraction/judge.py`（改 import 来源）
- Test: `tests/test_deepeval_judge.py`（追加英文语言绑定测试）

**Interfaces:**
- Consumes: `judge_prompt`（Task 1，现仅存在于 `prompts.py`）、`build_deepeval_evaluator(..., language=...)`（Task 2）
- Produces: 无新的对外符号。

- [ ] **Step 1: 写失败测试（英文语言绑定）**

在 `tests/test_deepeval_judge.py` 末尾追加（复用现有 `make_judge_input`、`fake_chat_model` fixture）：

```python
def test_evaluate_default_language_uses_chinese_input(monkeypatch, fake_evaluator):
    captured = {}

    def fake_geval(metric, test_case):
        captured["input"] = test_case.input
        return MetricResult(0.9, "semantically sound")

    monkeypatch.setattr("extraction.deepeval_judge.run_geval", fake_geval)
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"),
    )
    evaluate_judge_input(make_judge_input(), fake_evaluator)
    assert "评测任务" in captured["input"]
    assert "评测标准" in captured["input"]


def test_evaluate_language_en_uses_english_input_and_rubric(monkeypatch, fake_chat_model):
    captured = {}

    def fake_geval(metric, test_case):
        captured["input"] = test_case.input
        return MetricResult(0.9, "semantically sound")

    monkeypatch.setattr("extraction.deepeval_judge.run_geval", fake_geval)
    monkeypatch.setattr(
        "extraction.deepeval_judge.run_faithfulness",
        lambda *args, **kwargs: MetricResult(0.8, "supported by evidence"),
    )
    evaluator = build_deepeval_evaluator(fake_chat_model, language="en")
    result = evaluate_judge_input(make_judge_input(), evaluator)
    assert "Evaluation task" in captured["input"]
    assert "Evaluation criteria" in captured["input"]
    assert "unit conversion" in evaluator.task_definitions["extract_gsm_facts"].criteria
    assert result.verdict.verdict == "pass"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_deepeval_judge.py::test_evaluate_language_en_uses_english_input_and_rubric -v`
Expected: FAIL — `TypeError: build_deepeval_evaluator() got an unexpected keyword argument 'language'`

- [ ] **Step 3: 删除 `deepeval_judge.py` 的 `judge_prompt` 定义**

删除 `extraction/deepeval_judge.py` 第 143-156 行的 `def judge_prompt(context: dict[str, Any]) -> str:` 整个函数（及其 `TASK_DEFINITIONS` 引用）。确认该文件中已无其它对已删除 `judge_prompt` 的引用。

- [ ] **Step 4: `judge.py` 改为从 prompts 导入 `judge_prompt`**

把 `extraction/judge.py` 第 8-13 行的 import 块改为：

```python
from .deepeval_judge import (
    DeepEvalEvaluator,
    JUDGE_TASKS,
    evaluate_judge_input,
)
from .models import JudgeInput, JudgeResult
from .prompts import judge_prompt
```

（`extraction/judge.py` 其余逻辑不变，`tests/test_sample_info.py` 的 `from extraction.judge import ... judge_prompt` 路径不变。）

- [ ] **Step 5: 运行全部相关测试确认通过**

Run: `pytest tests/test_judge_prompts.py tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_sample_info.py tests/test_regression.py -q`
Expected: PASS（含 Task 3 新增的英文绑定测试，与 Task 1 的素材测试）

- [ ] **Step 6: 提交**

```bash
git add extraction/deepeval_judge.py extraction/judge.py tests/test_deepeval_judge.py
git commit -m "refactor(eval): judge_prompt 收口到 prompts 并补齐英文评测测试

deepeval_judge 不再定义 judge_prompt，改为从 prompts 导入；新增
language=en 构造与评测行为的测试，覆盖英文 input 与英文 rubric。"
```

---

### Task 4: 全量回归验收

**Files:**
- 无代码改动。

- [ ] **Step 1: 运行完整测试套件**

Run: `pytest tests/ -q`
Expected: PASS（迁移前全套通过，证明「评估功能正常」的验收标准）

- [ ] **Step 2: 核对验收项**

- `tests/test_deepeval_judge.py` 全部通过 → 评估核心功能正常。
- `tests/test_single_judge.py`、`tests/test_sample_info.py` 通过 → `judge_prompt`/`JUDGE_TASKS` 兼容链路正常。
- `tests/test_regression.py` 通过 → 回归报告依赖的 `TASK_DEFINITIONS`、`judge_prompt_version` 正常。
- `tests/test_judge_prompts.py` 通过 → 中英素材结构完整。

- [ ] **Step 3: 报告结果**

向用户汇报：迁移完成，评估功能正常，中英两版可用（构造时 `language="zh"|"en"`），全部测试通过。
