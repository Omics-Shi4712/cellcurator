# CellCurator scCT

CellCurator scCT 用于整理 GEO/PubMed 单细胞数据，包含元数据查询、scCT-DB 样本信息抽取和表达矩阵转换三部分。当前样本信息流程基于 LangChain/LangGraph，输出与 scCT-DB 对齐的 35 列样本级表格。

## 环境准备

项目要求 Python 3.11 至 3.14，并使用 `uv` 管理依赖。

```bash
uv sync --extra test
```

LLM 配置支持进程环境变量，也支持在项目 `.env` 中引用外部环境变量。推荐把真实连接信息配置在机器或部署环境中，项目 `.env` 只保存引用名：

```dotenv
LLM_BASE_URL=${YUNWU_BASE_URL}
LLM_API_KEY=${YUNWU_API_KEY}
LLM_MODEL=deepseek-v4-flash
LLM_MAX_OUTPUT_TOKENS=20000
LLM_REQUEST_TIMEOUT=180
LLM_MAX_CONCURRENCY=12
LLM_MAX_ATTEMPTS=2
LLM_RETRY_DELAY_SECONDS=2
```

例如在 macOS shell 中统一配置一次：

```bash
export YUNWU_BASE_URL="https://api.example/v1"
export YUNWU_API_KEY="实际 API Key"
```

程序会把 `.env` 中的 `${YUNWU_API_KEY}` 展开为对应环境变量的真实值。也可以直接在进程环境变量中设置 `LLM_API_KEY` 等字段；进程环境变量优先于 `.env`。

DeepEval Judge 仅使用本地结果和现有 `LLM_*` 配置，不需要额外的观测服务配置。

NCBI 查询使用的邮箱、API key 和并发参数仍在 `settings.py` 中配置。

## 项目数据结构

每个数据项目使用独立目录：

```text
data_projects/<name>/
├── ids.tsv
├── cache/
│   ├── gse_cache.json
│   ├── gsm_cache.json
│   ├── pubmed_cache.json
│   └── srx_srr_cache.json
├── output/
│   └── mapping.csv
└── logs/
```

`ids.tsv` 使用制表符分隔，支持 `database`、`dataset_id`、`gsm_id`、`pubmed_id` 列。查询流程会根据已有 ID 补全关联关系。

## 1. 查询 GEO/PubMed 元数据

```bash
uv run python query.py \
  --project data_projects/<name> \
  --input data_projects/<name>/ids.tsv
```

该命令生成 GEO/PubMed 缓存和 `output/mapping.csv`。缓存默认复用，可通过 `--no-cache` 强制重新查询，也可用 `--stages` 选择 `gse`、`gsm`、`pubmed`、`srx_srr` 阶段。

## 2. 抽取 scCT-DB 样本信息

先确保项目中已有以下输入：

- `cache/gse_cache.json`
- `cache/gsm_cache.json`
- `output/mapping.csv`，或在命令中显式指定 GSE

抽取全部 `mapping.csv` 中的 GSE：

```bash
uv run python extract_sample_info.py \
  --project data_projects/<name>
```

只抽取指定 GSE：

```bash
uv run python extract_sample_info.py \
  --project data_projects/<name> \
  --gse-ids GSE116481 GSE147989
```

使用英文提示词并输出英文自然语言字段：

```bash
uv run python extract_sample_info.py \
  --project data_projects/<name> \
  --language en
```

`--language` 可选 `zh` 或 `en`，默认使用中文提示词和中文输出；英文模式要求模型生成的自然语言字段和 unknown 原因使用英文，数据库 ID 与标准技术名保持规范写法。

可用 `--cache-dir` 和 `--output-dir` 覆盖默认目录。主要产物为：

```text
output/
├── sample_info.csv
├── execution_report.json
├── gse_reports/
└── .sample_info_work/v2/task_results/
```

抽取流程分为：

1. 按实际叶子 GSE 识别实验设计，并分配官方 GSM。
2. 结合实验设计，按最多 10 个 GSM 的小批次联合抽取 Patient ID、治疗、癌种和疗效等关系字段。
3. 只基于当前 GSM 抽取采样、细胞、Technology、Age 和 Sequencing method。
4. 补充 Platform、Species、PMID 等确定性字段并合并为 35 列主表。

模型字段证据不足时使用 `unknown: <具体原因>`。仅用于兼容 scCT-DB、当前版本明确不抽取或映射的字段保留空字符串。详细契约见 [sample_info_v2_design.md](docs/sample_info_v2_design.md) 和 [sample_info_v2_field_spec.md](docs/sample_info_v2_field_spec.md)。

## 3. 运行本地 DeepEval Judge 与回归

Judge 不修改正式 CSV，只对单个已保存任务结果进行事后评估。输入 JSON 需要包含 `task_name`、`entity_id`、`evidence` 和 `candidate_output`：

```bash
uv run python evaluate_sample_info.py \
  --input path/to/judge_input.json \
  --output-dir data_projects/<name>/output
```

DeepEval 仅在本地运行，使用现有 YUNWU-backed `LLM_*` 环境变量，不需要 Langfuse、Confident AI 或其他远程服务。Judge 不修改正式 `sample_info.csv`；结果和执行报告保存在 `output/.sample_info_work/v2/`。

批量输入回归：

```bash
uv run python evaluate_sample_info.py --batch path/to/cases.json \
  --save-baseline initial --output-dir data_projects/<name>/output
uv run python evaluate_sample_info.py --batch path/to/cases.json \
  --baseline initial --output-dir data_projects/<name>/output
```

端到端回归会从项目缓存重新运行抽取并构造可重放用例：

```bash
uv run python evaluate_sample_info.py --project data_projects/<name> --e2e \
  [--gse-ids GSE1 GSE2] --output-dir data_projects/<name>/output
```

回归用例、结果、摘要和 baseline 比较报告位于 `.sample_info_work/v2/regression_runs/` 与 `.sample_info_work/v2/baselines/`。没有人工标签时，报告表示相对漂移和风险，不代表准确率。

## 4. 转换表达矩阵

```bash
uv run python conversion.py \
  --project data_projects/<name> \
  --input /path/to/downloads \
  --output /path/to/h5ad
```

输入目录按 GSE 组织补充文件，输出为 `<output>/<GSE>/<GSM>.h5ad`。可使用 `--suppl-links` 限定样本，使用 `--overwrite` 覆盖已有结果，使用 `--keep-gse-level` 保留 GSE 级文件组。

转换阶段会按文件类型选择 loader，保留原始 counts，执行基因 ID 到 symbol 的映射，并仅对原始整数矩阵执行 QC。

## 测试

```bash
uv run pytest -q
```

`data_projects/test/sample_info_5gse_testset.json` 保存第一批 5 个真实 GSE 的人工验收范围和检查重点。

## 代码结构

```text
query/                    GEO/PubMed 元数据查询
conversion/               表达矩阵识别、加载与转换
extraction/               v2 样本信息抽取流水线
extract_sample_info.py    样本信息抽取入口
evaluate_sample_info.py   单任务事后 Judge 入口
docs/                     v2 设计与字段规范
tests/                    自动化测试
```
