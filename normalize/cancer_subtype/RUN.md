# 独立癌症类型抽取 — 运行说明

此分支从 cellcurator 的 mapping.csv 和 cache 启动，**不读** step2 的 sample_info.csv。`Cancer subtype recorded in the data source` 字段由本分支独立抽取。

## 输入

- `{project}/output/mapping.csv` — 样本清单（GSM、GSE、Original GSE ID、Dataset ID）
- `{project}/cache/gsm_cache.json` — GEO 元数据缓存
- `{project}/cache/gse_cache.json` — GSE 级元数据缓存

## 输出

`{output_dir}/cancer_axis.csv` 包含以下列：

| 列名                                        | 说明                                                    |
|---------------------------------------------|--------------------------------------------------------|
| Source dataset                              | GSE ID                                                 |
| Sample ID                                   | GSM ID                                                 |
| Original GSE ID                             | 超系列修正后的原始 GSE ID                               |
| Dataset ID                                  | 数据集内部 ID（来自 mapping.csv）                       |
| Cancer subtype recorded in the data source  | 来自 GSM 元数据的癌症/疾病原文，逐字保留                 |
| Cancer subtype from paper attachment       | 从 PMID 对应的 XLSX 附件中按 GSM 标题/Study ID 匹配得到 |
| Final cancer subtype                       | 综合附件、GSM 和 GSE 后的最终具体疾病标准名             |
| Cancer subtype                              | **具体疾病标准名**（如 `colon cancer`），是 DOID 映射的主体 |
| Disease category                            | **五类粗标签**：Cancer / Neoplasm / Other disease / Healthy / Normal / unknown:... |
| Disease class                               | 1–5 数字编码，由 DOID 祖先链派生                        |
| DOID of cancer subtype                      | `Cancer subtype` 映射到的 DOID 编号                     |
| doid_verified_name                          | DOID 本体里的标准名称                                   |
| resolve_tier                                | 解析层级（exact / broad_alias / organ_site_to_cancer / det_unresolved / llm_* …） |
| doid_confidence                             | high / medium / low / none                             |

**证据优先级**：先使用论文 XLSX 中能与 GSM 标题/Study ID 匹配的明确疾病字段；附件没有可用匹配时，优先使用 GSM 的 `disease`、`cancer type`、`diagnosis` 等明确字段，再结合 GSM 与 GSE 判断。`tissue`、`pathology`、`tumor` 等字段不会单独作为 GSM 疾病结论。`Final cancer subtype` 承载最终具体疾病标准名并直接对应 DOID；`Cancer subtype` 保留兼容旧消费者的同值列，`Disease category` 是可聚合的粗分类。

### Disease class 编码

| 值 | 含义 | 判据 |
|---|---|---|
| 1 | 癌症相关疾病 | DOID 祖先链含 `DOID:162` (cancer) |
| 2 | 肿瘤相关疾病（非恶性） | 含 `DOID:14566` 但不含 `DOID:162` |
| 3 | 非肿瘤疾病 | 映射到 DOID 但两条祖先链都不含 |
| 4 | 正常/健康 | 无疾病实体 |
| 5 | unknown | 无可用证据或无法映射 |

### 输出示例

```csv
Source dataset,Sample ID,Original GSE ID,Dataset ID,Cancer subtype recorded in the data source,Cancer subtype,Disease category,Disease class,DOID of cancer subtype,doid_verified_name,resolve_tier,doid_confidence
GSE130157,GSM3733098,GSE130157,scCT_dataset_10-I,Colon,colon cancer,Cancer,1,DOID:219,colon cancer,organ_site_to_cancer,medium
GSE134520,GSM3954949,GSE134520,scCT_dataset_55-I,"unknown: ... 'pathological lesions: Chronic atrophic gastritis'",atrophic gastritis,Other disease,3,DOID:8929,atrophic gastritis,det_non_cancer_lesion__non_cancer_strip,high
GSE160269,GSM4870321,GSE160269,scCT_dataset_77-I,esophageal squamous-cell carcinoma (ESCC),normal tissue,Normal,4,,,det_normal,high
```

## 运行

### 前置条件

1. **Python 环境**：uv（推荐）或 venv，依赖由 cellcurator 的 pyproject.toml 管理
2. **LLM 配置**：在 `/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/.env` 里定义以下变量

   ```bash
   # 在 .env 或进程环境变量中定义
   YUNWU_BASE_URL=https://...   # 你的 LLM 网关 URL
   YUNWU_API_KEY=sk-...         # API key
   
   LLM_BASE_URL=${YUNWU_BASE_URL}
   LLM_API_KEY=${YUNWU_API_KEY}
   LLM_MODEL=deepseek-v4.1-flash
   LLM_MAX_OUTPUT_TOKENS=20000
   LLM_REQUEST_TIMEOUT=180
   LLM_MAX_CONCURRENCY=6
   LLM_MAX_ATTEMPTS=2
   LLM_RETRY_DELAY_SECONDS=2
   ```

   或者直接在 .env 里把 `LLM_BASE_URL` 和 `LLM_API_KEY` 写成具体值。

### 用 uv 运行（推荐）

```bash
cd /gpfs/hybrid/zzh/work/GEO/v5/cellcurator

uv run python normalize/cancer_subtype/run_cancer_axis.py \
  --project data_projects/<name>
```

默认输出到 `data_projects/<name>/normalize/cancer_subtype/`；论文附件候选默认读取
`data_projects/<name>/query/paper_attachment_scan/matched_tables.csv`。如需覆盖路径，
可使用 `--output`、`--paper-attachments`、`--paper-project-root` 和 `--paper-candidates`。

### 可选参数

```bash
# 只跑确定性层（关闭 LLM，unresolved 样本标为 unknown）
--no-llm

# 只处理指定 GSE
--gse-ids GSE122703 GSE130001

# 指定语言（当前仅支持 en，预留接口）
--language en
```

## 运行结果示例

```
INFO     Loading mapping.csv …
INFO       8784 samples loaded
INFO       8784 samples after super-series resolution
INFO     Loading caches …
INFO     Loading Disease Ontology from .../doid.obo …
INFO       Loaded 5499 cancer terms (release releases/2026-10-29/doid.obo) in 0.4s
INFO     Setting up LLM runner for recorded extraction …
INFO     recorded: 2145 from characteristic keys, 5324 need LLM, 0 no metadata
INFO     Extracted recorded field for 7469 samples
INFO     Running deterministic judgment on 8784 samples …
INFO     Deterministic: 7098 resolved, 1686 need LLM
INFO     Running LLM judgment on 1686 samples …
INFO     LLM pass done in 42.3s
INFO     Wrote 8784 rows to /path/to/output_dir/cancer_axis.csv
INFO     Summary: /path/to/output_dir/cancer_axis_summary.txt

=== Quick stats ===
Total rows:   8784
DOID filled:  5324 (60.6%)
Class 1 (cancer):      3418
Class 2 (neoplasm):    227
Class 3 (other):       47
Class 4 (normal):      128
Class 5 (unknown):     4964
```

## 与 step2 的关系

- **不读取** step2 的 `sample_info.csv`
- **输入相同**：都来自 mapping.csv + cache
- **recorded 字段独立抽取**：从 GSM 元数据的 `title, source_name, characteristics, description` 抽取，不借助 step2 的结果
- **Cancer subtype 是新方案**：五类标签 + DOID 映射
- **可复用的模块**：`extraction/tasks.py`（StructuredTaskRunner、哈希缓存）、`extraction/llm.py`、`extraction/config.py`、`extraction/inputs.resolve_gse_ids`（超系列修正）、`doid_local.py`（疾病本体索引）
- **不复用**：step2 的 relationship 任务、特定提示词、输出格式

## 故障排查

### `Missing referenced environment variable: YUNWU_BASE_URL`

.env 里定义了 `LLM_BASE_URL=${YUNWU_BASE_URL}`，但 `YUNWU_BASE_URL` 本身不存在。

**解决**：在 .env 里补上 `YUNWU_BASE_URL=<真实 URL>` 和 `YUNWU_API_KEY=<真实 key>`，或者把 `LLM_BASE_URL` 改成具体值。

### `ModuleNotFoundError: No module named 'pydantic'`

没有进入 cellcurator 的虚拟环境。

**解决**：用 `uv run python ...` 而不是裸 `python`，或者手动激活 `.venv`。

### `recorded extraction failed: Connection error`

LLM 网关不可达或密钥无效。

**解决**：检查 `LLM_BASE_URL` 和 `LLM_API_KEY`，或者用 `--no-llm` 跳过 LLM 只跑确定性层。
