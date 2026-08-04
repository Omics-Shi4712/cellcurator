# Judge 裁判提示词迁移与中英化设计

## 1. 状态与范围

- 状态：已确认，待实现
- 日期：2026-08-04
- 目标：把 `extraction/deepeval_judge.py` 中硬编码的**自研裁判提示词**规范迁入 `extraction/prompts.py`，并补齐中文、英文两版。DeepEval 库自带提示词（如 `FaithfulnessMetric` 内部 prompt）属于调库行为，不在本次迁移范围。
- 验收标准：**迁移后评估功能一切正常**——现有评估与回归测试全部保持通过，默认 `zh` 行为不变量，对外 API 不变。

本设计覆盖：

1. 迁移四类任务的 `criteria`（评审标准）与 `evaluation_steps`（评估步骤）。
2. 迁移 `judge_prompt()` 的角色提示词与兼容文本拼接逻辑。
3. 迁移 `DeepEvalEvaluator.evaluate()` 构造 `LLMTestCase` 时内嵌的 `input` 模板。
4. 为以上内容提供中文、英文两版，语言在 `DeepEvalEvaluator` 构造时绑定。

本设计不包含：

- 修改 DeepEval 库内部提示词、`FaithfulnessMetric` 或 `GEval` 的默认行为。
- 改变 `JudgeVerdict`、`JudgeResult`、评分权重、阈值等评测契约。
- 改变 `judge_prompt`、`TASK_DEFINITIONS`、`JUDGE_TASKS` 的既有 API 签名（仅新增可选 `language` 参数）。

## 2. 背景与现状

`extraction/prompts.py` 是生产 Prompt 的唯一来源，已具备中英成对约定：公共前缀 `COMMON`/`COMMON_EN`，每个任务函数成对（`xxx_prompt` / `xxx_prompt_en`），生产侧由 `pipeline.build_registry(language="zh"|"en")` 按 `language` 选择版本。

而 `extraction/deepeval_judge.py` 把裁判提示词硬编码在模块内，共三处：

1. `TASK_DEFINITIONS`：四类任务的 `criteria` + `evaluation_steps`，仅中文。
2. `judge_prompt()`：角色提示词「你是一个严格的 GEO 单细胞元数据抽取质量评审员…」及文本拼接，仅中文。
3. `evaluate()` 构造 `LLMTestCase` 的 `input` 模板「评测任务：…\n评测标准：…\n实体：…」，仅中文。

现有依赖方：

- `extraction/regression.py`：直接 import `TASK_DEFINITIONS`，做任务名校验与 `evaluation_steps` hash 计算。
- `extraction/judge.py`：中转导出 `judge_prompt`、`JUDGE_TASKS`、`DeepEvalEvaluator`、`evaluate_judge_input`。
- `tests/test_deepeval_judge.py`：核心评估测试，`fake_evaluator` 由 `build_deepeval_evaluator(fake_chat_model)` 构建（默认 zh）。
- `tests/test_single_judge.py` / `tests/test_sample_info.py`：依赖 `JUDGE_TASKS`、`judge_prompt`（断言中文 terms 如「单位换算」）。
- `tests/test_regression.py`：回归报告断言。

## 3. 目标架构

```text
prompts.py（提示词唯一来源，中英成对）
  |- JUDGE_ROLE / JUDGE_ROLE_EN            角色提示词
  |- JUDGE_RUBRICS / JUDGE_RUBRICS_EN      4 任务 criteria + evaluation_steps 数据
  |- JUDGE_INPUT_TEMPLATE / _EN            LLMTestCase input 模板
  |- judge_input_text(...)                 渲染 input 模板
  |- judge_prompt(context, language="zh")  兼容文本拼接（自 deepeval_judge 迁入）

deepeval_judge.py（仅保留执行逻辑）
  |- TaskDefinition dataclass（保留）
  |- build_task_definitions(language)      从 prompts 按语言构建
  |- TASK_DEFINITIONS = build_task_definitions("zh")  默认中文常量视图
  |- DeepEvalEvaluator(..., language="zh") 构造时绑定语言
```

依赖方向：`prompts.py` 自包含（仅依赖 `pydantic`），`deepeval_judge.py` → `prompts.py`，`judge.py` → `prompts.py`，无循环依赖。

## 4. 改动设计

### 4.1 `extraction/prompts.py` 新增

1. 常量 `JUDGE_ROLE` / `JUDGE_ROLE_EN`：角色提示词中英文版。
2. 常量 `JUDGE_RUBRICS` / `JUDGE_RUBRICS_EN`：`Mapping[str, dict]`，每项含 `criteria: str` 与 `evaluation_steps: tuple[str, ...]`，内容由现有 `TASK_DEFINITIONS` 中文语义忠实翻译而来，字段名（Patient ID、Therapeutic regimen 等）与 `COMMON_EN` 惯例一致保留英文。
3. 常量 `JUDGE_INPUT_TEMPLATE` / `JUDGE_INPUT_TEMPLATE_EN`：LLMTestCase `input` 模板中英文版。
4. 函数 `judge_input_text(task_name, criteria, entity_id, *, language="zh") -> str`：按语言渲染 input 模板。
5. 函数 `judge_prompt(context, *, language="zh") -> str`：自 `deepeval_judge.py` 迁入，角色、任务名、评审标准、固定评估步骤、输入各段标签（任务/评审标准/固定评估步骤/输入 ↔ Task/Evaluation criteria/Fixed evaluation steps/Input）随语言切换；渲染 context 用 `prompts.py` 自有的 `_json`（增强为支持 `pydantic.BaseModel`，保证与原 `serialize_evaluation_value` 兼容）。

### 4.2 `extraction/deepeval_judge.py` 改动

1. 删除 `judge_prompt` 定义及 `TASK_DEFINITIONS` 硬编码文本。
2. 新增 `build_task_definitions(language="zh") -> Mapping[str, TaskDefinition]`：从 `prompts` 取对应语言 rubric 转成 `TaskDefinition`。
3. 保留 `TASK_DEFINITIONS = build_task_definitions("zh")` 与 `JUDGE_TASKS`（默认中文视图）——`regression.py`、`test_single_judge.py` 的 import 不变。
4. `DeepEvalEvaluator.__init__` 新增 `language="zh"` 参数，`self.task_definitions` 默认用 `build_task_definitions(language)`；`evaluate()` 内 `input=` 改用 `judge_input_text(..., language=self.language)`，删除内嵌模板。
5. `build_deepeval_evaluator(chat_model, model_name=None, *, language="zh")` 新增 `language` 透传。

### 4.3 `extraction/judge.py` 改动

- `judge_prompt` 的 import 从 `deepeval_judge` 改为 `prompts`；对外 API（`tests/test_sample_info.py` 的 import 路径）不变。

## 5. 兼容性

- 默认 `language="zh"`：现有测试断言（中文「单位换算」、字段名 terms）全部不破。
- `judge_prompt(context)` 不带 `language` 时行为与现状一致。
- `TASK_DEFINITIONS`、`JUDGE_TASKS` 保持默认中文视图常量，`regression.py` hash 逻辑不受影响。
- 不改变任何评测契约（分数权重、阈值、verdict 映射、结果结构）。

## 6. 测试与验收

迁移后运行以下测试必须全部通过（这是验收的硬性标准）：

```bash
pytest tests/test_deepeval_judge.py tests/test_single_judge.py tests/test_sample_info.py tests/test_regression.py
```

补充新增测试：

1. `judge_prompt(context, language="en")` 输出英文标签，且包含对应英文 criteria 内容。
2. `JUDGE_RUBRICS_EN` 四类任务齐全，键与 `JUDGE_RUBRICS` 一致。
3. `DeepEvalEvaluator(chat_model, language="en").task_definitions` 使用英文 criteria；默认（不传 language）仍为中文。
4. `judge_input_text` 中英两版模板渲染正确。
