# CellCurator

CellCurator 用于获取 GEO 元数据、识别干预时序实验，并生成样本级单表结果。项目也保留 GEO 补充文件到标准化 `.h5ad` 的矩阵转换能力。

## 环境

```bash
conda env create -f environment.yml
conda activate cellcurator
```

模型调用使用以下任一环境变量：

```bash
export YUNWU_API_KEY="..."
# 或
export OPENAI_API_KEY="..."
```

NCBI API key 和联系邮箱可在 `settings.py` 中配置。

## 主要流程

### 1. 获取 GEO 元数据

```bash
conda run -n cellcurator python query.py \
  --project data_projects/<name> \
  --input data_projects/<name>/ids.tsv
```

主要产物：

```text
data_projects/<name>/cache/gse_cache.json
data_projects/<name>/cache/gsm_cache.json
data_projects/<name>/cache/pubmed_cache.json
data_projects/<name>/output/mapping.csv
```

### 2. 抽取样本信息单表

处理指定 GSE：

```bash
conda run -n cellcurator python extract_sample_info.py \
  --project data_projects/<name> \
  --gse-ids GSE116481 GSE147989 \
  --output-dir data_projects/<name>/output/sample_info
```

不传 `--gse-ids` 时，程序从项目的 `output/mapping.csv` 读取目标 GSE。

常用参数：

```text
--cache-dir DIR          指定 GEO JSON 缓存目录
--llm-mode MODE         模型服务配置，默认 chatgpt
--model MODEL           模型名称，默认 deepseek-v4-pro
--gse-workers N         GSE 设计任务并发数，默认 4
--gsm-workers N         GSM 局部事实任务并发数，默认 8
--request-timeout SEC   单次模型请求超时，默认 180 秒
--no-progress           不显示进度条
```

输出目录包含：

```text
sample_info.csv          固定 25 列样本主表
gse_reports/GSE*.md      每个 GSE 的设计、成员和错误简报
.sample_info_work/       分阶段模型结果缓存
```

主表准入规则：

```text
Stage 1 设计状态为 include
+ GSM 已分配到该设计
+ 关系字段抽取完成
= 输出一行
```

GSM 局部字段缺失或无法确认时使用 `unknown: <原因>`，不会因此删除已经分配到合格设计的样本。

### 3. 转换表达矩阵

```bash
conda run -n cellcurator python conversion.py \
  --project data_projects/<name> \
  --input <download_root> \
  --output <h5ad_root> \
  --workers 10
```

转换结果按 `<h5ad_root>/<GSE>/<GSM>.h5ad` 保存。支持 10x MTX、稠密 CSV/TSV、H5/H5AD、Loom 和常见归档格式。

## 代码结构

```text
query/                         GEO、PubMed 和 SRA 元数据查询
extraction/                    样本信息单表核心实现
  inputs.py                    缓存读取和目标 GSE 解析
  llm.py                       模型调用和响应缓存
  models.py                    结构化输出模型与最终列定义
  prompts.py                   各阶段业务提示词
  task_models.py               各阶段输入模型
  tasks.py                     结构化任务执行与阶段缓存
  pipeline.py                  设计识别、GSM 抽取、合并和简报
conversion/                    表达矩阵识别、加载和 h5ad 转换
tests/                         自动化测试
```

入口文件：

```text
query.py
extract_sample_info.py
conversion.py
```

## 测试

```bash
conda run -n cellcurator python -m pytest -q
```
