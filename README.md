# CellCurator scCT

CellCurator scCT 用于整理 GEO/PubMed 单细胞数据，包含元数据查询、scCT-DB 样本信息抽取和表达矩阵转换三部分。当前样本信息流程基于 LangChain/LangGraph，输出与 scCT-DB 对齐的 36 列样本级表格（含 `Experiment design type` 标签列）。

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

NCBI 查询使用的邮箱和 API key 通过环境变量配置，并发参数仍在 `settings.py` 中配置。

### NCBI 配置与敏感信息

`NCBI_API_KEY` 和 `NCBI_EMAIL` 不写入代码、README、提交信息或 GitHub。运行
需要访问 NCBI 的命令前，在当前 shell 或服务器的安全凭据管理器中设置环境变量：

```bash
export NCBI_EMAIL="your-email@example.org"
export NCBI_API_KEY="your-ncbi-api-key"  # 可选；没有 key 时使用较低请求速率
```

其中 `NCBI_EMAIL` 应填写运行者用于 NCBI 请求的联系邮箱；`NCBI_API_KEY` 是可选的，
只用于提高请求速率。`settings.py` 只从环境变量读取这两个值，默认均为空，不包含
个人邮箱或 API key。不要把真实值写入 `.env` 后提交；项目的 `.gitignore` 已忽略
`.env` 和 `.env.*`（保留可提交的 `.env.example`）。

如果某个 API key 曾经进入 Git 提交历史或推送到远程仓库，即使当前文件已经删除，
也不能认为它仍然安全：应先在 NCBI 撤销并重新生成该 key，再使用 Git 历史清理工具
移除历史中的敏感值。历史重写会改变提交哈希，需在确认没有协作者依赖后再强制推送。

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
├── papers/
│   └── <PMID>/                         # 论文原始附件
├── query/
│   └── paper_attachment_scan/          # 附件疾病字段识别结果
└── normalize/
    ├── cancer_subtype/                 # 独立癌症亚型抽取结果
    └── sampling_location/              # 独立采样位置抽取结果
└── logs/
```

`ids.tsv` 使用制表符分隔，支持 `database`、`dataset_id`、`gsm_id`、`pubmed_id` 列。查询流程会根据已有 ID 补全关联关系。

## 论文附件获取与疾病字段识别

论文附件流程使用目标项目自己的 `cache/`、`papers/` 和结果目录，不使用代码目录中的硬编码项目路径。统一入口使用项目内的 `uv run`，依次尝试以下来源：

```text
PMCID/OA 信息查询
→ PMC OA package
→ Europe PMC
→ PMC OA S3
→ PMC 网页浏览器回退
```

### 一条命令完成论文附件获取

推荐使用统一脚本。服务器环境建议先设置 Chromium 路径和无头模式：

```bash
cd /gpfs/hybrid/zzh/work/GEO/v5/cellcurator

export PMC_BROWSER_PATH=/path/to/chrome-linux64/chrome
export PMC_BROWSER_HEADLESS=1

bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name>
```

不设置 `--max-records` 时，fallback 阶段处理项目中的全部符合条件的文献。建议首次先处理一篇进行验证：

```bash
bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name> \
  --max-records 1
```

`--max-records N` 用于限制 Europe PMC、PMC OA S3 和 PMC 浏览器回退阶段最多处理 `N` 篇 PMCID 记录，适合小规模测试。省略该参数即可处理全部 fallback 记录。

下载附件后同时运行确定性附件解析：

```bash
bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name> \
  --parse
```

统一脚本支持以下选项：

```text
--project DIR
--max-records N
--include-images
--include-xml-graphics
--parse
--skip-europepmc
--skip-s3
--skip-browser
```

例如，只运行 PMC 浏览器回退，跳过 Europe PMC 和 PMC OA S3：

```bash
bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name> \
  --skip-europepmc \
  --skip-s3
```

浏览器相关配置也可以通过环境变量设置：

```text
PMC_BROWSER_PATH           Chrome/Chromium 可执行文件路径
PMC_BROWSER_HEADLESS=1     无头模式
PMC_BROWSER_PROXY          可选 HTTP 代理
PMC_BROWSER_RETRIES        浏览器下载重试次数
PMC_BROWSER_DOWNLOAD_MODE  下载模式，默认 range
```

完整参数说明：

```bash
bash query/paper_access/download_paper_attachments.sh --help
```

### 附件目录和统一清单

统一附件清单写入：

```text
data_projects/<name>/cache/paper_attachments.json
```

附件通常保存在：

```text
data_projects/<name>/papers/<PMID>/
├── oa_package.tar.gz                         # PMC OA package 原始压缩包（如果可用）
├── package/                                  # OA package 解压目录
├── europepmc/                                # Europe PMC fallback 文件
├── pmc_s3/                                   # PMC OA S3 fallback 文件
├── pmc_browser_raw/                          # 浏览器下载器原始输出
└── pmc_browser/                              # 浏览器附件及解压后的文件
```

PMC 浏览器下载的 ZIP 文件会保留，并自动解压到同名目录。例如：

```text
papers/36523593/pmc_browser/DataSheet_1.zip
papers/36523593/pmc_browser/DataSheet_1/DataSheet_1.xlsx
```

解压出的 `.xlsx` 文件会加入 `paper_attachments.json` 的 `files` 列表，可以被后续附件解析流程直接读取。ZIP 原文件不会删除。

如果 ZIP 是旧版本代码已经下载的，重新运行浏览器回退阶段也会扫描已有的 `pmc_browser/*.zip` 并补充解压，不需要重新下载：

```bash
bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name> \
  --skip-europepmc \
  --skip-s3
```

已有附件不会被覆盖，流程支持断点续跑。ZIP 解压包含路径安全检查，会拒绝 `../` 和绝对路径等不安全的压缩包成员。

### 1. 查询 PMID 的 PMC/OA 信息

```bash
uv run python query/paper_access/pmc_query.py \
  --project data_projects/<name>
```

该步骤读取 `cache/pubmed_cache.json`，生成或更新 `cache/paper_accessions.json`。

### 2. 获取论文附件

```bash
uv run python query/paper_access/paper_attachment_downloader.py \
  --project data_projects/<name>
```

附件保存到 `data_projects/<name>/papers/<PMID>/`，清单和下载状态保存到 `cache/paper_attachments.json`。当 PMC OA package 不可用时，可以依次尝试 Europe PMC 或 PMC OA S3：

```bash
uv run python query/paper_access/europepmc_attachment_downloader.py \
  --project data_projects/<name>

uv run python query/paper_access/pmc_s3_attachment_downloader.py \
  --project data_projects/<name>
```

### 3. 识别附件中的患者/样本 ID 与疾病字段

下载完成后，用 LLM 对 `papers/<PMID>/` 中的表格附件进行逐文件、逐 sheet 字段识别：

```bash
uv run python query/find_patient_cancer_tables.py \
  --project data_projects/<name>
```

结果默认保存到：

```text
data_projects/<name>/query/paper_attachment_scan/
├── matched_tables.csv       # 同时包含样本/患者 ID 与疾病/癌症字段的表格
├── all_judgements.jsonl     # 审计记录
├── errors.json
├── run_report.json
└── llm_cache/
```

可用 `--pmid 34671548,35590033` 限定 PMID，`--max-files 20` 限定附件数，`--workers 4` 控制并发；需要关闭本地关键词预筛选时使用 `--no-prefilter`。该步骤只读原始附件，不修改 `papers/`。

## 独立抽取 cancer subtype 字段

癌症亚型流程独立读取 `output/mapping.csv`、`cache/gsm_cache.json` 和 `cache/gse_cache.json`，不读取 step2 的 `sample_info.csv`。它会结合 GEO 元数据及上一步生成的论文附件候选表，抽取并标准化：

- `Cancer subtype recorded in the data source`
- `Cancer subtype from paper attachment`
- `Final cancer subtype`
- `Disease category`、`Disease class`
- DOID 及解析层级/置信度

默认输出目录固定为项目目录下的 `normalize/cancer_subtype/`：

```bash
uv run python normalize/cancer_subtype/run_cancer_axis.py \
  --project data_projects/<name>
```

主要结果为：

```text
data_projects/<name>/normalize/cancer_subtype/
├── cancer_axis.csv
├── cancer_axis_summary.txt
├── logs/
└── .cancer_axis_work/
```

只运行确定性规则、不调用 LLM：

```bash
uv run python normalize/cancer_subtype/run_cancer_axis.py \
  --project data_projects/<name> \
  --no-llm
```

只处理指定 GSE：

```bash
uv run python normalize/cancer_subtype/run_cancer_axis.py \
  --project data_projects/<name> \
  --gse-ids GSE116481 GSE147989
```

如需覆盖默认路径，可显式指定 `--output`、`--paper-attachments`、`--paper-project-root` 或 `--paper-candidates`。

## 独立抽取 sampling location 字段

Sampling location 流程独立读取项目中的：

- `output/mapping.csv`
- `cache/gsm_cache.json`
- `cache/gse_cache.json`

该流程不读取 `sample_info.csv`，不会覆盖原始样本信息抽取结果。它独立抽取并分别输出：

- `Sampling location`：当前样本最具体、被证据支持的解剖来源部位；
- `Sampling location category`：当前送测材料的粗粒度类别，例如 `Blood`、`Bone marrow`、`Tumor`、`Ascites/Pleural fluid`；
- location/category 各自的状态、证据 ID、候选值、unknown 原因、冲突原因和置信度。

### 运行全量 sampling location 抽取

```bash
uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name>
```

默认输出到：

```text
data_projects/<name>/normalize/sampling_location/
├── sampling_location_axis.csv
├── sampling_location_axis_summary.txt
├── run_metadata.json
└── .sampling_location_work/       # 结构化 LLM 任务缓存
```

### 配置和并行执行

Sampling location 与 cancer subtype 使用同一套项目配置，统一读取：

```text
/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/.env
```

包括：

- `LLM_BASE_URL`
- `LLM_API_KEY`
- `LLM_MODEL`
- `LLM_MAX_OUTPUT_TOKENS`
- `LLM_REQUEST_TIMEOUT`
- `LLM_MAX_CONCURRENCY`
- `LLM_MAX_ATTEMPTS`
- `LLM_RETRY_DELAY_SECONDS`

确定性规则先处理所有样本，只有 location 或 category 未解决的样本才调用 LLM。未解决样本使用线程池并行处理，并发数由 `.env` 中的 `LLM_MAX_CONCURRENCY` 控制。最终 CSV 按 `mapping.csv` 的原始顺序写出；单个样本失败不会中断全量任务。

配置文件不存在或配置加载失败时，脚本会直接报错。只有显式使用 `--no-llm` 时才运行确定性规则，不会静默切换到另一套配置。

### 只运行确定性规则

```bash
uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name> \
  --no-llm
```

### 只处理指定 GSE

```bash
uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name> \
  --gse-ids GSE116481 GSE147989
```

也可以使用 `--output <dir>` 覆盖默认输出目录。

### 审核和设计文档

独立抽取的设计、字段定义、第一版审核反馈和后续迭代方案见：

```text
normalize/sampling_location/docs/README.md
```

运行参数和输出契约见：

```text
normalize/sampling_location/RUN.md
```

### 完整执行顺序

```bash
PROJECT=data_projects/<name>

uv run python query/paper_access/pmc_query.py --project "$PROJECT"
uv run python query/paper_access/paper_attachment_downloader.py --project "$PROJECT"
uv run python query/find_patient_cancer_tables.py --project "$PROJECT"
uv run python normalize/cancer_subtype/run_cancer_axis.py --project "$PROJECT"
```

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
├── sample_info_uncertain.csv
├── sample_info_narrow.csv
├── execution_report.json
├── gse_reports/
└── .sample_info_work/v2/task_results/
```

其中：

- `sample_info.csv`：正式主表，包含进入主流程输出的样本。
- `sample_info_uncertain.csv`：设计状态为 `uncertain` 的样本单独输出，不并入正式主表。
- `sample_info_narrow.csv`：主表的窄表视图，便于人工复核与下游整理。
- `.sample_info_work/v2/task_results/`：各类结构化任务缓存，可用于断点续跑与阶段结果复用。

抽取流程分为：

1. 按实际叶子 GSE 识别实验设计，并分配官方 GSM。
2. 结合实验设计，按最多 10 个 GSM 的小批次联合抽取 Patient ID、治疗、癌种和疗效等关系字段。
3. 只基于当前 GSM 抽取采样、细胞、Technology、Age 和 Sequencing method。
4. 补充 Platform、Species、PMID、Original GSE ID 等确定性字段并合并为主表，同时把 `uncertain` 设计样本写入独立的 `sample_info_uncertain.csv`。

模型字段证据不足时使用 `unknown: <具体原因>`。仅用于兼容 scCT-DB、当前版本明确不抽取或映射的字段保留空字符串。非时序（exclude）设计同样进入主表，其 `Original response status`、`Response group`、`Response group category`、`EMT relevance` 4 列统一填 `不适用-非时序`，`Sampling time` 仍按事实字段抽取并保留；`uncertain` 设计不进入主表，但会输出到 `sample_info_uncertain.csv`。`Experiment design type` 为确定性标签列（时序 / 非时序 / uncertain），不进入模型任务；`Original GSE ID` 用于在 superseries / subseries 场景下保留原始入口 GSE 来源。详细契约见 [sample_info_v2_design.md](docs/sample_info_v2_design.md) 和 [sample_info_v2_field_spec.md](docs/sample_info_v2_field_spec.md)。

### 断点续跑与补跑清单

v4 的抽取流程支持复用 `.sample_info_work/v2/task_results/` 下的已有任务结果，用于减少重复 LLM 调用并支持断点续跑。对于设计识别、GSM 分配、关系抽取或 GSM facts 抽取过程中未完成的实体，流程会基于已有缓存判断哪些阶段需要重新执行。

在需要时，流程还可以生成 rerun manifest，用于记录待补跑对象的：

- `gse_id`
- `gsm_id`
- `design_id`
- `task_name`
- `stage`
- `scope`
- `reason`
- `source`
- `entity_id`

该机制主要用于大批量项目的恢复执行与精确补跑。

## 3. 运行本地 DeepEval Judge 与回归

Judge 不修改正式 CSV，只对单个已保存任务结果进行事后评估。输入 JSON 需要包含 `task_name`、`entity_id`、`evidence` 和 `candidate_output`：

```bash
uv run python evaluate_sample_info.py \
  --input path/to/judge_input.json \
  --output-dir data_projects/<name>/output
```

DeepEval 仅在本地运行，使用现有 YUNWU-backed `LLM_*` 环境变量，不依赖任何远程评测服务，也不会上传评测结果或遥测数据。Judge 不修改正式 `sample_info.csv`；结果和执行报告保存在 `output/.sample_info_work/v2/`。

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

### 主表逐格人工复核（cell audit）

对已生成的 `sample_info.csv` 主表做逐格复核评估：把每个可疑单元格与背后的证据切片对照，产出人工复核清单。它只标记三类问题，不追求绝对准确，容忍误报——人反正还要看一遍：

- `unsupported`（幻觉）：格子写了具体值，但证据切片里找不到支撑，或值与证据冲突。
- `should_be_unknown`：证据不足或该 GSM 未记录，却写了具体值（应写 `unknown: <具体原因>`）。
- `should_have_value`：证据明确支撑某值，却写了 `unknown: <具体原因>`。

空串、裸 `unknown`（无原因）的格子由确定性规则直接标记，不经过 LLM。证据切片按边界分片：facts 格只对照当前 GSM 卡片，关系格对照 GSM 卡片 + 设计上下文 + 论文简报，设计级 2 格（`Experiment design`、`EMT relevance`）按设计评审、flag 汇总进报告。

```bash
uv run python evaluate_sample_info.py \
  --audit-table data_projects/<name>/output/sample_info.csv \
  --project data_projects/<name> \
  --output-dir data_projects/<name>/output
```

可选参数：`--language zh|en`（评审提示词语言，默认 `zh`）；`--paper-briefs path.json`（`{"<GSE>": [{"paper_id": ..., "brief": ...}]}`，为关系字段复核补充论文简报）。

复核清单与质量表输出如下：

```text
output/
├── sample_info_narrow_with_quality.csv       # 29 列窄表数据行 + 质量行交错
└── .sample_info_work/v2/cell_audit/
    ├── report.json                           # 行级、设计级 flag 格与 uncertain 行
    ├── table_with_quality.csv                # 36 列主表数据行 + 质量行交错
    ├── rows/<GSE>/<设计ID>/<GSM>.json
    └── designs/<GSE>/<设计ID>.json
```

cell audit 只读主表与缓存，不写正式 `sample_info.csv`、不改主表。每行 22 个模型抽取列逐格判定；某格证据缺失或 LLM 失败时整行标记 `uncertain` 待人工看，绝不静默当作通过。行级审计并发受 `LLM_MAX_CONCURRENCY` 控制，网关抖动时建议调低（如 4）。

两个质量 CSV 都把每个数据行与其 `QUALITY` 行交错排列，按列对齐查看。评估列使用 `PASS` 表示通过，`FLAG[issue] <原因>（证据来源：<source>）` 表示问题及依据，`UNCERTAIN <原因>` 表示评测缺失或失败；非评估列留空，设计级 2 列显示所属设计的判定。窄表质量 CSV 由完整 36 列质量表裁切得到。

v4 的 cell audit 还会在 flag 单元格中输出建议修正值 `corrected_value`，并区分“真实证据不足导致的 unknown”与“上游抽取任务失败产生的占位 unknown”，便于人工复核时快速决定是直接修正单元格还是回到抽取流程补跑。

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
evaluate_sample_info.py   Judge 与主表逐格复核（cell audit）入口
docs/                     v2 设计与字段规范
tests/                    自动化测试
```
