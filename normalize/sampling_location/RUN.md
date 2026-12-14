# 独立 Sampling location 抽取运行说明

## 输入

脚本仿照 `normalize/cancer_subtype`，只读取指定项目中的：

```text
<project>/output/mapping.csv
<project>/cache/gsm_cache.json
<project>/cache/gse_cache.json
```

不会读取 `sample_info.csv`，也不会修改主抽取结果。

## 运行

```bash
cd /gpfs/hybrid/zzh/work/GEO/v5/cellcurator

uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name>
```

默认输出到：

```text
data_projects/<name>/normalize/sampling_location/
├── sampling_location_axis.csv
├── sampling_location_axis_summary.txt
├── run_metadata.json
└── .sampling_location_work/       # 有 LLM 调用时生成的任务缓存
```

只运行确定性规则、不调用 LLM：

```bash
uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name> \
  --no-llm
```

只处理指定 GSE：

```bash
uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name> \
  --gse-ids GSE116481 GSE147989
```

也可以用 `--output <dir>` 覆盖默认输出目录。

## 输出字段

`sampling_location_axis.csv` 每行对应一条 `mapping.csv` 记录，包含：

- `Sampling location`
- `Sampling location category`
- `location_status` / `category_status`
- location/category 各自的证据 ID
- `candidate_locations` / `candidate_categories`
- `resolution_tier`、`confidence`
- `unknown_reason`、`conflict_reason`

确定性层无法判断时会写入带原因的 `unknown:`，不会留下空字段。LLM 层只处理确定性层未解决的样本；LLM 不可用、调用失败或返回非法 category 时，该样本仍会保留在输出中并标记为 `unresolved`。

## LLM 配置

不使用 `--no-llm` 时，**只使用** `/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/.env` 中的统一配置，并复用项目已有的 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 等配置，以及 `StructuredTaskRunner` 的缓存和重试机制。配置文件不存在或配置加载失败时脚本直接报错；不会静默降级为另一套配置。需要无 LLM 运行时必须显式使用 `--no-llm`。

未被确定性规则解决的样本会使用线程池并发调用 LLM；线程数读取 `LLM_MAX_CONCURRENCY`，当前项目 `.env` 的值为 `6`。最终 CSV 仍按 `mapping.csv` 的原始顺序写出。单个样本失败不会中断整个批次，而会保留为 `unresolved`。