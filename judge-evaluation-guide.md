# DeepEval Judge 评估功能入门

面向新接触本项目的人：这份文档说明怎么配置、怎么跑评估、怎么看结果。样例文件：[`judge_input.example.json`](judge_input.example.json)。

## 1. 评估是什么

本项目用「本地 DeepEval Judge」对样本信息抽取的四类 LLM 任务做**事后评估**：抽取流程完成后，把「当时的证据」和「模型抽取结果」一起喂给裁判模型（复用同一个 LLM 端点），逐项打分并给出理由。它**不修改**正式 `sample_info.csv`，结果只写到独立的评测目录。

四类被评测的抽取任务：

| `task_name` | 做什么 | `entity_id` 格式 |
|---|---|---|
| `discover_experiment_designs` | 实验设计发现（时序/非时序、干预臂、EMT） | `GSE编号`，如 `GSE232525` |
| `assign_gsms_to_designs` | GSM 分配进设计、未分配说明 | `GSE编号` |
| `extract_design_relationships` | 关系字段（Patient ID、治疗、癌种、疗效） | `GSE编号/设计ID`，如 `GSE143317/GSE143317_D_6085f3bc` |
| `extract_gsm_facts` | 单 GSM 事实（采样、细胞、Technology、Age 等 9 字段） | `GSM编号`，如 `GSM3558026` |

## 2. 配置（LLM 端点）

评估复用抽取流程同一套 `LLM_*` 环境变量，没有独立配置。三种配置方式：

```dotenv
# 方式一：仓库根目录 .env 直接写
LLM_BASE_URL=https://api.example/v1
LLM_API_KEY=sk-xxxx
LLM_MODEL=deepseek-v4-flash
```

```dotenv
# 方式二：.env 引用本机环境变量（真实 Key 不落盘）
LLM_BASE_URL=${YUNWU_BASE_URL}
LLM_API_KEY=${YUNWU_API_KEY}
LLM_MODEL=deepseek-v4-flash
```

```bash
# 方式三：shell 环境变量（优先级最高，覆盖 .env）
export YUNWU_BASE_URL="https://api.example/v1"
export YUNWU_API_KEY="实际 API Key"
export LLM_MODEL="deepseek-v4-flash"
```

可选变量及默认值：`LLM_MAX_OUTPUT_TOKENS=20000`、`LLM_REQUEST_TIMEOUT=180`（秒）、`LLM_MAX_CONCURRENCY=12`（评测量大或网关抖动时调低，如 4）、`LLM_MAX_ATTEMPTS=2`、`LLM_RETRY_DELAY_SECONDS=2`。

缺失必填变量（`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`）或 `${引用}` 无法解析时，程序在配置加载阶段即报 `Missing required environment variable: ...`。

DeepEval 只在本地运行：适配层强制 `DEEPEVAL_TELEMETRY_OPT_OUT=true`、`ERROR_REPORTING=false`，不上传任何评测数据。

## 3. 输入：一条评测用例长什么样

`--input` 接收一个 JSON 文件，必须有 4 个字段：

- `task_name`：上表四类之一。
- `entity_id`：被评测的实体标识。
- `evidence`：裁判对照的证据切片。`extract_gsm_facts` 是当前 GSM 的元数据白名单字段（来自 `cache/gsm_cache.json`，`extraction/pipeline.py` 的 `card()` 裁剪）；设计类任务用 GSE 上下文（title/summary/overall_design）+ 设计 + 成员 GSM 卡片，关系任务还可加 `paper_briefs` 论文简报。
- `candidate_output`：模型当时的抽取结果（即 `task_results/<task_name>/<entity>/<hash>.json` 里的 `raw_result`）。

完整可运行示例见 [`judge_input.example.json`](judge_input.example.json)（`extract_gsm_facts`，GSM3558026）。可选字段：`rubric_version`、`source_prompt_version`、`tags`。

## 4. 运行

```bash
# 单条用例（输入文件路径 + 输出目录，--output-dir 必填）
uv run python evaluate_sample_info.py \
  --input docs/deepeval-local-judge/judge_input.example.json \
  --output-dir data_projects/<name>/output

# 指定评审提示词与输出语言（默认 en）
uv run python evaluate_sample_info.py --input ... --language zh --output-dir ...
```

输出打印 `Saved Judge result to .../judge_results/<task_name>/<entity>.json`。

### 回归与基线

```bash
# 批量用例（JSON 数组）：先保存基线，再对比
uv run python evaluate_sample_info.py --batch cases.json --save-baseline initial --output-dir ...
uv run python evaluate_sample_info.py --batch cases.json --baseline initial --output-dir ...

# 端到端：从项目缓存自动重新抽取并构造全部四类可重放用例（最省事，不用手写输入）
uv run python evaluate_sample_info.py --project data_projects/<name> --e2e \
  [--gse-ids GSE1 GSE2] --output-dir data_projects/<name>/output
```

### 主表逐格人工复核（cell audit）

对已生成的 `sample_info.csv` 逐格复核（同样复用 `LLM_*` 配置），产出人工复核清单：

```bash
uv run python evaluate_sample_info.py \
  --audit-table data_projects/<name>/output/sample_info.csv \
  --project data_projects/<name> \
  --output-dir data_projects/<name>/output
```

## 5. 结果怎么看

- `verdict`：`pass` / `partial` / `fail` / `uncertain`（评测缺失或失败）。
- `score`：0–1 归一化分（GEval 0.7 + Faithfulness 0.3 加权，阈值：pass ≥ 0.80，faithfulness ≥ 0.70）。
- `reasons`：裁判给出的判定理由。
- `details`：两个指标的原始分与理由、确定性检查发现、`input_hash`（可重放）。
- `input_snapshot`：本次评测的完整输入快照，供事后复核。

结果路径：`<output-dir>/.sample_info_work/v2/judge_results/<task_name>/<entity>.json`；批量的回归报告在 `.sample_info_work/v2/regression_runs/` 与 `baselines/`。没有人工标签时，报告表示相对漂移和风险，不代表准确率。

## 6. 最快上手路径

1. `uv sync --extra test`，配好 `LLM_*`。
2. 运行端到端回归（第 4 节），自动生成全部用例并评测。
3. 打开 `judge_results/` 看 verdict 与 reasons。
4. 想单测某条：从 `task_results/` 复制某条 `raw_result` 为 `candidate_output`，按第 3 节补 `evidence`，存成 JSON 跑 `--input`。
