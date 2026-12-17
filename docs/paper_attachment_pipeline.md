# GSE 关联论文表格附件获取与证据提取方案

## 1. 目标与边界

本方案针对由 GSE `Series_pubmed_id` 关联的论文，自动发现并下载公开可访问的论文附件，优先提取临床信息、患者信息、样本注释和癌症亚型相关表格内容，为后续癌症亚型抽取提供可追溯证据。

当前项目路径：

```text
/gpfs/hybrid/zzh/work/GEO/v5/cellcurator
```

第一版只处理公开可访问的 PMC OA package，不绕过登录、付费墙或出版商访问控制。没有 PMCID、没有 OA package 或附件受限的论文保留失败/缺失状态，不静默丢弃。

## 2. 处理链路

```text
cache/gse_cache.json
        ↓
cache/pubmed_cache.json
        ↓
PMID → PMCID / DOI
        ↓
PMC OA package
        ↓
下载并安全解压
        ↓
筛选 xlsx/xls/csv/tsv/xml/pdf
        ↓
解析结构化表格
        ↓
生成 cache/paper_evidence.jsonl
```

实现脚本：

```text
/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/query/paper_access/pmc_query.py
/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/query/paper_access/paper_attachment_downloader.py
/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/query/paper_access/paper_attachment_parser.py
```

## 3. 数据布局

```text
/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109/
├── cache/
│   ├── gse_cache.json
│   ├── gsm_cache.json
│   ├── pubmed_cache.json
│   ├── paper_accessions.json
│   ├── paper_attachments.json
│   └── paper_evidence.jsonl
├── papers/
    └── <PMID>/
        ├── oa_package.tar.gz
        ├── package/
        └── extracted/
├── query/
│   └── paper_attachment_scan/
│       ├── matched_tables.csv
│       ├── all_judgements.jsonl
│       └── run_report.json
└── normalize/
    └── cancer_subtype/
        ├── cancer_axis.csv
        └── cancer_axis_summary.txt
```

`pubmed_cache.json`继续保存论文元数据；PMCID、DOI、OA 状态保存到 `paper_accessions.json`；附件清单、下载状态、文件大小和 SHA-256 保存到 `paper_attachments.json`。原始附件不嵌入 JSON。

## 4. 使用方式

### 4.0 一条命令完成附件获取

推荐使用统一脚本，按以下顺序执行所有论文附件来源：

```text
PMC OA package → Europe PMC → PMC OA S3 → PMC 网页浏览器
```

```bash
cd /gpfs/hybrid/zzh/work/GEO/v5/cellcurator
export PMC_BROWSER_PATH=/gpfs/hybrid/zzh/tools/playwright-browsers/chromium-1259/chrome-linux64/chrome
export PMC_BROWSER_HEADLESS=1

bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name>
```

先处理一篇论文测试：

```bash
bash query/paper_access/download_paper_attachments.sh \
  --project data_projects/<name> \
  --max-records 1
```

可选参数：

```text
--include-images
--include-xml-graphics
--parse
--skip-europepmc
--skip-s3
--skip-browser
```

`--parse` 会在附件获取完成后运行 `paper_attachment_parser.py`；默认不运行，
这样可以只获取原始附件。详细帮助：

```bash
bash query/paper_access/download_paper_attachments.sh --help
```

### 4.1 发现 PMCID、DOI 和 OA package

```bash
cd /gpfs/hybrid/zzh/work/GEO/v5/cellcurator
uv run python query/paper_access/pmc_query.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109
```

### 4.2 下载并筛选附件

```bash
uv run python query/paper_access/paper_attachment_downloader.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109
```

### 4.3 提取表格中的癌症亚型相关证据

```bash
uv run python query/paper_access/paper_attachment_parser.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109
```

### 4.4 PMC OA package 不可用时使用 Europe PMC fallback

当 `paper_accessions.json` 中存在 PMCID 但 `package_url` 为空时，可尝试：

```bash
uv run python query/paper_access/europepmc_attachment_downloader.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109
```

该脚本依次尝试 Europe PMC `supplementaryFiles`、Europe PMC `fullTextXML`、NCBI BioC 和 PMC 文章 HTML。补充文件 ZIP 会安全解压到 `papers/<PMID>/europepmc/`；全文 XML 或 BioC 成功时会保存原始响应；PMC HTML 成功时还会提取 supplementary/additional/mmc/download 链接。网络超时会记录失败来源，不会伪装成没有公开附件。可先用 `--max-records 1` 测试网络路径。

### 4.5 使用 PMC OA Open Data S3

PMC OA Open Data 公共桶：

```text
https://pmc-oa-opendata.s3.amazonaws.com/
```

文章版本目录按 `<PMCID>.<version>` 组织。例如 `PMC4951197` 的 JSON 元数据为：

```text
https://pmc-oa-opendata.s3.amazonaws.com/PMC4951197.1/PMC4951197.1.json
```

JSON 元数据中的 `media_urls` 直接提供文章图片和 Supplementary Materials 的 S3 地址。使用 S3 fallback：

```bash
uv run python query/paper_access/pmc_s3_attachment_downloader.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109 \
  --max-records 1
```

默认只下载 Supplementary Materials 和可能包含表格的文件，跳过图片，避免单篇论文因图片过多长时间不结束。确认单篇成功后，去掉 `--max-records 1` 执行全部记录。S3 文件和 JSON 元数据保存在 `papers/<PMID>/pmc_s3/`，并写入 `paper_attachments.json`；ZIP/TAR 附件会安全解压，媒体文件会记录来源、大小和 SHA-256。如确实需要图片，可追加 `--include-images`。

如果 S3 metadata 的 `media_urls` 没有下载到文件，脚本会自动使用 metadata 中的 `xml_url` 作为 fallback：保存 XML，解析 `supplementary-material`、`media` 和 `inline-supplementary-material` 的 `xlink:href`，再下载这些附件。此时状态为 `pmc_s3_xml_ok`；XML 成功但没有附件时为 `pmc_s3_xml_no_attachments`，XML 请求或解析失败时为 `pmc_s3_xml_failed`。默认不下载 XML 中的 `graphic` 正文图片，如需下载可追加 `--include-xml-graphics`。

### 4.6 PMC 网页浏览器回退

当 `paper_attachments.json` 中某篇记录的 `files` 为空、但
`paper_accessions.json` 中存在 PMCID 时，可以使用 PMC 文章页回退下载精确标题为
`Supplementary Material` / `Supplementary Materials` 下的全部附件：

```bash
export PMC_BROWSER_PATH=/gpfs/hybrid/zzh/tools/playwright-browsers/chromium-1259/chrome-linux64/chrome
export PMC_BROWSER_HEADLESS=1

uv run python query/paper_access/pmc_browser_attachment_downloader.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/<name> \
  --max-records 1
```

适配后的记录仍写回 `cache/paper_attachments.json`，附件保存到
`papers/<PMID>/pmc_browser/`；原始浏览器清单和 Range 证据保存在
`papers/<PMID>/pmc_browser_raw/`。已有成功附件不会被覆盖。可配置：

```text
PMC_BROWSER_PATH
PMC_BROWSER_HEADLESS=1
PMC_BROWSER_DOWNLOAD_MODE=range
PMC_BROWSER_RETRIES=3
PMC_BROWSER_VERIFICATION_TIMEOUT=300
PMC_BROWSER_DOWNLOAD_TIMEOUT=21600
PMC_BROWSER_PROXY（可选）
```

浏览器回退只处理有 PMCID 且当前 `files` 为空的记录；浏览器启动失败、验证超时
和服务器拒绝会记录为 `pmc_browser_failed`，不会伪装成没有附件。

第一版解析 `.csv`、`.tsv`、`.txt`、`.xlsx` 和 `.xls`。Excel 解析需要环境中存在 `openpyxl`（xlsx）或相应的 `xlrd`（xls）；缺少解析器时会记录 `parse_failed`，不会删除原始文件。

### 4.7 识别附件中的疾病字段

附件获取完成后，使用 LLM 检查每个表格 sheet 的候选表头和样例值，识别同时包含样本/患者 ID 与癌症/疾病类型字段的表格：

```bash
uv run python query/find_patient_cancer_tables.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/<name>
```

结果写入 `<project>/query/paper_attachment_scan/`。`matched_tables.csv` 是供下游定位附件字段的结果，`all_judgements.jsonl`、`errors.json` 和 `run_report.json` 用于审计；原始 `papers/` 附件不会被修改。可用 `--pmid`、`--max-files` 和 `--workers` 缩小范围或控制并发。

### 4.8 单独抽取并标准化 cancer subtype

该步骤读取项目的 `output/mapping.csv` 和 GEO cache，并使用上一步的 `matched_tables.csv` 作为论文附件候选定位信息：

```bash
uv run python normalize/cancer_subtype/run_cancer_axis.py \
  --project /gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/<name>
```

结果固定写入 `<project>/normalize/cancer_subtype/`。该流程不读取 step2 的 `sample_info.csv`；`--no-llm` 可用于只运行确定性规则。

## 5. 断点续跑与状态

- 已下载的 OA package 不重复下载；
- 已解压的 package 不重复解压；
- `paper_attachments.json` 保留每个 PMID 的状态；
- 网络错误、无 PMCID、无 OA package、无候选表格分别记录；
- PMC OA 服务返回网关 HTML/HTTP 错误时记录为请求失败，不伪装成无 OA package；
- 文件保存 SHA-256，便于审计。
- PMC OA S3 JSON 元数据和 `media_urls` 来源保存在附件记录中。

常见状态：

```text
no_pmc
no_oa_package
request_failed
ok
no_table_candidates
failed
parse_failed
pmc_s3_ok
pmc_s3_no_media
pmc_s3_failed
```

## 6. 证据使用边界

`paper_evidence.jsonl` 是候选证据，不是最终癌症亚型结论。建议后续抽取时按以下优先级使用：

```text
当前 GSM 的明确 GEO 字段
    > 附件中明确映射到 GSM 的记录
    > 附件中明确映射到 Patient 且 GSM 可对应的记录
    > 论文队列级描述
    > GSE title/summary
```

论文只说明整个队列属于某癌种、但没有 GSM/Patient 映射时，只能作为设计级或队列级证据，不能直接下推到每一个 GSM。每条最终结论应保留 PMID、文件名、sheet/行号或页码等来源定位。

## 7. 后续扩展

1. 增加 PMC XML 的 `table-wrap`、表题和脚注解析；
2. 增加 Europe PMC 作为 PMC 查询的补充来源；
3. 增加 PDF 文本表格解析，扫描 PDF 再考虑 OCR；
4. 建立 Patient、GSM、样本编号映射；
5. 将可映射证据接入癌症亚型抽取 Prompt；
6. 对冲突证据输出人工复核状态，而不是强行选择一个亚型。

## 8. 版权和运行注意事项

只下载公开可访问且允许使用的附件。应控制请求速率，使用 NCBI 配置中的邮箱和 API key，并保留请求失败日志。不要将 `papers/` 原始附件提交到代码版本库。