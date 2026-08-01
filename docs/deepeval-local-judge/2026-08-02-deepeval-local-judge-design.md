# DeepEval 本地 LLM Judge 设计

## 1. 状态与范围

- 状态：已确认，待实现
- 日期：2026-08-02
- 目标：移除 Langfuse，使用 DeepEval 在本地完成样本信息抽取的 LLM Judge，并提供无标签批量回归报告。

本设计覆盖以下范围：

1. 保留现有四类 Judge 任务和 `JudgeVerdict` 输出契约。
2. 用 DeepEval 取代旧的 `StructuredTaskRunner` Judge 路径。
3. 完全移除 Langfuse 依赖、callback、trace 和评分发布逻辑。
4. 支持已保存输入回归和端到端回归两种模式。
5. 支持显式保存和比较 baseline，但只生成报告，不自动使命令失败。

本设计不包含：

- Confident AI 或其他云端评测平台集成。
- 自建评测 server、上传协议或远程结果存储。
- 人工标注集、真实准确率或金标准正确率计算。
- 使用 DeepEval 生成正式抽取结果或改变抽取主流程的路由。
- 与本任务无关的通用指标，例如毒性或回答相关性。

## 2. 背景与现状

当前项目的事后 Judge 位于 `extraction/judge.py`，通过既有 `StructuredTaskRunner` 调用结构化模型，输出 `JudgeResult` 和 `JudgeVerdict`。`evaluate_sample_info.py` 负责单条输入校验、运行 Judge、落盘结果，并将三类分数发布到 Langfuse。

Langfuse 还作为可选 LangChain callback 注入 `extract_sample_info.py` 的主抽取流程，并在并发任务中通过 contextvars 关联 trace。替换完成后，主抽取流程只保留现有本地 `execution_report.json`，不再创建或刷新 Langfuse handler。

项目已有 `data_projects/test/sample_info_5gse_testset.json`，覆盖 5 个真实 GSE、18 个 GSM，包含正例、边界例和无时间轴负例。该文件目前是人工检查范围，不是完整标注集，因此只能作为无标签回归语料库，不能计算准确率。

## 3. 目标架构

```text
Judge 输入
  -> 任务 rubric / evaluation_steps
  -> DeepEval LLMTestCase
  -> GEval：任务语义质量
  -> FaithfulnessMetric：证据支撑
  -> 项目确定性检查
  -> 规则映射为 JudgeVerdict
  -> 本地 JudgeResult JSON
```

### 3.1 DeepEval 的职责

- 为四类生产任务运行任务专用 `GEval`。
- 使用 `FaithfulnessMetric` 判断候选输出的事实是否能由提供的证据支持。
- 暴露每个指标的分数、理由和评测模型名称。
- 只在当前进程和本地文件中运行；不调用 `deepeval login`，不启用 Confident AI 结果同步。

### 3.2 项目代码的职责

- 保留现有输入 JSON 的 `task_name`、`entity_id`、`evidence`、`candidate_output` 校验。
- 为结构化 evidence 和 candidate output 生成稳定、带字段名的文本。
- 执行 Pydantic、字段完整性、`unknown` 和项目业务规则检查。
- 将 DeepEval 结果和确定性检查结果映射为现有 `JudgeVerdict`。
- 原子写入单条结果、批量运行结果、baseline 和比较报告。
- 对单条异常标记 `uncertain` 并继续批量处理。

### 3.3 Judge 模型适配

DeepEval 通过 `DeepEvalBaseLLM` 适配现有 OpenAI-compatible LLM 配置，复用：

- `LLM_BASE_URL`，其当前值来自 `YUNWU_BASE_URL`；
- `LLM_API_KEY`，其当前值来自 `YUNWU_API_KEY`；
- `LLM_MODEL`，默认使用 `deepseek-v4-flash`。

不新增 `JUDGE_LLM_*` 配置。抽取模型和 Judge 共用同一个模型与 Key，这会带来模型自评的相关性偏差；因此报告只能用于相对回归和风险排序，不能证明绝对正确。

DeepEval 版本升级后需要通过适配层隔离 API 变化；DeepEval 的调用细节不应扩散到 `pipeline.py` 或正式输出合并逻辑中。

## 4. Judge 任务与指标

现有四类任务继续作为稳定任务名和 rubric 边界：

| 任务 | 评测重点 |
|---|---|
| `discover_experiment_designs` | 干预时序、干预臂、采样阶段、伪时序排除、EMT 判定和准入证据 |
| `assign_gsms_to_designs` | GSM 完整覆盖、共享 Baseline、多设计归属、未分配原因和准入边界 |
| `extract_design_relationships` | Patient ID、治疗/癌种/剂量/疗效的证据归属，禁止组级信息无条件下推 |
| `extract_gsm_facts` | 当前 GSM 的采样、细胞、Technology、细胞数、年龄、测序方法和 unknown 处理 |

每个任务配置独立的 `evaluation_steps`，明确要求只使用输入证据、检查候选输出而不是格式、指出具体错误，并在证据不足时降低置信度。固定 evaluation steps，避免每次由 GEval 重新生成评测步骤造成额外漂移。

### 4.1 LLMTestCase 输入映射

- `actual_output`：candidate output 的稳定文本表示。
- `retrieval_context`：evidence 的稳定文本表示，至少包含证据来源、实体 ID 和字段名。
- `input`：包含任务名和评测指令的简短输入描述。
- `metadata`：任务名、实体 ID、rubric 版本、source prompt 版本和输入 hash。
- `expected_output`：不设置。项目没有人工金标准，不伪造参考输出。

结构化对象使用 JSON 序列化，字典按键排序，列表保持输入顺序；输出中明确保留字段名，避免把 Python `repr` 当作评测语料。Evidence 和 candidate output 的完整快照继续写入本地结果，供人工复核。

### 4.2 指标与组合分

每个用例运行：

- `GEval`：任务专用语义质量，权重 `0.7`。
- `FaithfulnessMetric`：证据支撑，权重 `0.3`。
- 确定性规则：独立产生风险，不参与综合分。

```text
combined_score = 0.7 * geval_score + 0.3 * faithfulness_score
```

指标异常时不生成伪造分数；该用例进入 `uncertain`，并在批量报告中记录异常类型。两个指标的原始分数和理由必须独立保存，不能只保存综合分。

### 4.3 判定映射

- `pass`：`combined_score >= 0.80`、Faithfulness `>= 0.70`，且无确定性违规。
- `partial`：`combined_score >= 0.50`，但未达到 pass，或只有轻微规则风险。
- `fail`：`combined_score < 0.50`，或存在明确证据幻觉/严重契约违规。
- `uncertain`：DeepEval 异常、两个指标分差大于 `0.35`、理由无法解析，或证据不足到无法可靠评审。

`needs_human_review` 在以下任一情况下为 `true`：

- verdict 为 `uncertain`、`partial` 或 `fail`；
- 两指标分差大于 `0.35`；
- 确定性检查发现风险；
- DeepEval 调用发生重试或降级。

`error_tags` 使用稳定标签，不把完整模型理由当作标签。至少覆盖 `faithfulness`、`schema`、`business_rule`、`metric_disagreement`、`insufficient_evidence`、`model_error` 和 `parse_error` 等类别；同一结果内去重并保持稳定顺序。

## 5. 本地-only 与隐私边界

本项目不登录 Confident AI，不上传测试用例或指标结果。实现必须在导入/初始化 DeepEval 前显式设置：

- `DEEPEVAL_TELEMETRY_OPT_OUT=true`，关闭 DeepEval telemetry；
- `ERROR_REPORTING=false`，关闭错误上报；
- 调用 `GEval.measure()` 和 `FaithfulnessMetric.measure()` 时传入 `_log_metric_to_confident=False`，关闭指标结果记录。

适配层不得读取或创建 `CONFIDENT_API_KEY`，也不得调用 `deepeval login`。通过测试确认这些设置生效；若 DeepEval 版本升级导致开关名称变化，适配层必须在启动时显式适配新入口，而不是依赖用户机器的默认设置。

本地-only 的验收条件：

1. 未配置 DeepEval 登录信息时，单条和批量评测仍可运行。
2. 评测过程不访问 Confident AI、PostHog 或 Sentry 等非 LLM 评测服务。
3. 评测请求仅发送到现有 `LLM_BASE_URL`。
4. 本地结果包含评测所需证据和候选输出，不产生远程平台 ID。

## 6. 结果契约与文件布局

### 6.1 单条结果

保留现有 `JudgeResult` 顶层结构和 `JudgeVerdict` 字段：

- `task_name`
- `entity_id`
- `verdict`
- `score`
- `reasons`
- `error_tags`
- `needs_human_review`
- `rubric_version`
- `model`
- `judge_prompt_version`

在不破坏现有消费者的前提下增加 DeepEval 评测详情，推荐作为 `JudgeResult` 的扩展字段或同目录旁车 JSON。详情至少包括：

- `geval_score`、`geval_reason`；
- `faithfulness_score`、`faithfulness_reason`；
- `combined_score`；
- 确定性检查项和违规详情；
- DeepEval 版本、运行模式、输入 hash；
- evidence 和 candidate output 快照。

`JudgeVerdict.reasons` 是面向人工的摘要；DeepEval 原始理由不能被摘要覆盖或丢弃。

### 6.2 目录

```text
output/.sample_info_work/v2/
├── judge_results/<task>/<entity>.json
├── regression_runs/<run_id>/
│   ├── cases.json
│   ├── results.json
│   ├── report.json
│   └── summary.md
└── baselines/<name>/
    ├── manifest.json
    ├── results.json
    └── summary.md
```

单条 Judge 继续写入 `judge_results/<task>/<entity>.json`，不覆盖生产抽取缓存和正式 CSV。

## 7. 批量回归

### 7.1 输入回归模式

读取一个 JSON 清单或目录内的输入文件。每条用例必须包含：

- `task_name`
- `entity_id`
- `evidence`
- `candidate_output`

可选 `source_prompt_version` 和用例标签。该模式不重新运行抽取，适合稳定比较 Judge、rubric 或 DeepEval 版本。

### 7.2 端到端模式

端到端模式先调用现有抽取流程，再从任务缓存、最终表和 GSE 报告构造四类 Judge 输入。构造器必须明确记录每条输入的来源和边界：

- 设计发现使用 GSE/设计证据和设计候选输出；
- GSM 分配使用设计证据、官方 GSM 关系和分配候选输出；
- 关系字段使用当前设计批次证据和关系候选输出；
- GSM facts 使用当前 GSM 证据和 facts 候选输出，不借用其他 GSM。

端到端模式必须复用正式抽取流程的模型、缓存和并发配置，不修改正式 CSV；评测输入快照写入当前 regression run，保证之后能切换到输入回归模式重放。

### 7.3 CLI 约定

单条模式继续支持：

```bash
uv run python evaluate_sample_info.py \
  --input path/to/judge_input.json \
  --output-dir data_projects/test/output
```

批量保存 baseline：

```bash
uv run python evaluate_sample_info.py \
  --batch path/to/regression_cases.json \
  --output-dir data_projects/test/output \
  --save-baseline initial
```

比较 baseline：

```bash
uv run python evaluate_sample_info.py \
  --batch path/to/regression_cases.json \
  --output-dir data_projects/test/output \
  --baseline initial
```

端到端模式：

```bash
uv run python evaluate_sample_info.py \
  --project data_projects/test \
  --gse-ids GSE116481 GSE147989 \
  --e2e \
  --output-dir data_projects/test/output \
  --save-baseline after-prompt-change
```

`--save-baseline NAME` 和 `--baseline NAME` 必须互斥；普通运行不会覆盖已有 baseline。输入回归和端到端模式的参数组合必须互斥且在启动时校验，避免产生无法解释的混合运行。

### 7.4 报告与比较

每次批量运行生成：

- 总体平均分和 GEval/Faithfulness 分项平均分；
- 各任务、各 GSE/GSM 的分数和 verdict；
- 新增、消失和输入 hash 变化的用例；
- 单项综合分下降超过 `0.10` 的用例；
- 确定性违规数量和人工复核数量变化；
- 每条异常的错误类型和可定位路径。

比较报告状态只表达风险，不是准确率结论：

- `no_material_regression`：未发现超过报告阈值的明显退化；
- `review_required`：存在明显分数下降、规则风险、输入不一致或评测异常。

命令不因 `review_required` 或单条 DeepEval 异常返回失败。单条异常记录为 `uncertain` 后继续批量执行；只有参数错误、baseline 不存在或输出目录不可写等运行基础错误才允许命令本身失败。

### 7.5 Baseline manifest

manifest 至少记录：

- baseline 名称、创建时间和运行 ID；
- Python、项目和 DeepEval 版本；
- Judge 模型名称及非敏感模型配置摘要；
- rubric/evaluation_steps 版本；
- 输入清单 hash 和每条用例的输入 hash；
- 指标权重、阈值和比较阈值；
- 结果文件相对路径。

不写入 API Key、完整请求 header 或其他秘密。baseline 是显式快照，不是人工真值。

## 8. 异常与降级

- DeepEval 指标调用失败：记录 `model_error`，该用例为 `uncertain`，批量继续。
- DeepEval 返回无法解析的分数/理由：记录 `parse_error`，该用例为 `uncertain`，不填充伪造分数。
- Faithfulness 或 GEval 单项失败：保留另一项原始结果，综合分置空并要求人工复核。
- 输入证据为空或不满足任务最低要求：记录 `insufficient_evidence`，不把低分误解释为候选输出错误。
- 确定性规则失败：保留 DeepEval 原始结果，但 verdict 至少降为 `partial`；严重契约违规直接为 `fail`。
- 文件写入失败：停止当前运行并返回基础设施错误，避免生成不完整 baseline。

所有异常都写入 `results.json` 和 `report.json`，并在 `summary.md` 中按任务汇总。

## 9. 测试与验收

### 9.1 单元测试

覆盖：

1. 四类任务生成各自稳定的 GEval 配置和 evaluation steps。
2. JSON evidence/candidate output 的稳定文本序列化和 hash。
3. DeepEval 分数组合、阈值映射、指标分歧和人工复核映射。
4. 确定性规则标签去重和严重程度处理。
5. DeepEval 模型异常、解析异常和单项指标异常的 `uncertain` 降级。
6. 现有 `JudgeResult/JudgeVerdict` 文件兼容性。
7. baseline manifest、保存、查找和比较报告。
8. CLI 参数互斥、输入校验和单条异常继续批量执行。
9. Langfuse 相关符号、依赖和环境变量全部移除。

### 9.2 集成测试

- 使用 fake `DeepEvalBaseLLM`，不访问网络，验证 GEval 和 Faithfulness 适配器的调用参数。
- 使用现有 5 GSE 清单构造无标签输入回归样例，验证 5 个 GSE/18 个 GSM 能生成报告；不断言真实正确率。
- 验证输入回归快照可以被 baseline 比较。
- 验证端到端模式不覆盖正式 CSV，并生成可重放的 `cases.json`。
- 在显式设置 DeepEval telemetry/error reporting 关闭后，验证本地-only 配置生效。

### 9.3 验收标准

1. 项目依赖和源码中不再包含 Langfuse。
2. 主抽取和 Judge 均不需要 Langfuse 环境变量。
3. 单条 Judge 使用 DeepEval 产生本地 `JudgeResult`，并保留现有 verdict 字段。
4. 四类任务均能输出独立指标结果和理由。
5. 输入回归、端到端回归和显式 baseline 比较均可运行。
6. 回归只生成本地报告，不上传数据，不因质量状态自动失败。
7. DeepEval/模型异常不会污染已写入的生产 CSV 或生成伪造分数。
8. 全部现有自动化测试和新增评测测试通过。

## 10. 后续增强，不纳入本期

- 使用 `DAGMetric` 做“证据充分性 -> 字段正确性 -> 人工复核”的显式决策树。
- 引入第二个独立 Judge 模型，降低同模型自评偏差。
- 建立人工标注集并计算准确率、召回率或标注者一致性。
- 增加自建评测 server 或团队协作平台。
- 将回归报告接入 CI 的非阻断质量提示。
