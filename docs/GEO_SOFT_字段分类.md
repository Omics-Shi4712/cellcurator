# GEO SOFT 数据源字段分类

> Stage 1 从 NCBI API 拉取的 GEO SOFT 记录，按“字段来源、格式约束和语义可靠性”分类。注意：格式可校验不等于生物学含义正确；`method=copy` 只适合确定性字段，不代表所有值都无需核验。

---

## 一、系统生成或可确定校验（适合正则/直接复制）

这些字段由 GEO 生成，或必须符合 GEO/NCBI 的标识符格式。它们适合正则提取/直接复制，但“可靠”仅指 ID、状态、日期等机器字段本身可靠；`data_row_count=0` 只表示没有可计数的数据表，不表示样本没有细胞。

| 字段 | 说明 | 示例 |
|------|------|------|
| geo_accession | GEO 分配的编号 | GSM7793695 |
| status | 发布状态 | Public on Dec 02 2023 |
| submission_date | 提交时间 | Sep 20 2023 |
| last_update_date | 最后更新时间 | Dec 02 2023 |
| type | 记录类型 | SRA |
| channel_count | 通道数 | 1 |
| platform_id | 合法的 GPL 平台编号（提交者选择/填写，不是 GEO 自动生成） | GPL24676 |
| data_row_count | GEO 导出时计算的处理数据表行数 | 0 |
| taxid | Taxonomy 数字 ID；需结合 organism 检查，不能仅凭该字段判断样本生物学身份 | 9606 |
| series_ids | GEO 记录关联的 GSE 编号列表 | GSE243665 |
| relations | SOFT 中记录的关联关系；链接目标可校验，但关系内容不等同于样本注释 | BioSample / SRA |
| supplementary_files | 提交者提供的文件名，GEO 导出为可下载链接 | matrix.mtx.gz |

---

## 二、格式/枚举受约束（可正则或字典映射，但不能据此保证语义正确）

这些字段通常来自 SRA/GEO 的枚举或命名规范。提交者仍可能填错、留空，且字段只描述技术属性，不能替代样本生物学注释。`method=copy` 可用于保留原值；若要归一化或判断单细胞/疾病类型，仍需规则或 LLM。

| 字段 | 说明 | 示例 |
|------|------|------|
| library_strategy | SRA 文库策略枚举（值可能为空或旧值） | RNA-Seq / WGS / WES |
| library_source | SRA 文库来源枚举 | transcriptomic / genomic |
| library_selection | SRA 文库筛选枚举 | cDNA / PolyA |
| instrument_model | SRA 测序仪型号枚举 | Illumina NovaSeq 6000 |
| molecule | GEO 规定的分子类型枚举或 `other` | total RNA / genomic DNA |
| organism | 要求使用 NCBI Taxonomy 标准名称，但由提交者填写；不是自动鉴定 | Homo sapiens |

---

## 三、联系信息（研究者填写，格式固定）

格式统一（姓名、邮箱、机构等），对数据提取无用，不会作为 `source_file` 的目标。

| 字段 |
|------|
| contact_name / contact_email / contact_phone |
| contact_laboratory / contact_department / contact_institute |
| contact_address / contact_city / contact_state |
| contact_zip_postal_code / contact_country |

---

## 四、自由文本或半结构化文本（需要语义解析）

这些字段**无格式约束、无语义校验**，研究者可能在其中填入：
- 组织名（"Lung"）
- 细胞类型（"PBMC"）
- 实验标签（"CMOs library"）
- 基因型（"mIDH1_scRNASeq"）
- 技术描述（"cell multiplexing library 2"）
- 随手标记（"43542_1" / "S08-81-3-Day29"）

**这些字段不可用 `method=copy`，应走 `method=llm` 或完全不作为 source。**

| 字段 | 风险说明 |
|------|----------|
| **source_name** | 名义上是"来源名称"，实际什么都可以填 — 组织名/细胞类型/基因型/实验标签 |
| **title** | 样本标题，研究者自由命名 |
| **characteristics** | 官方要求 `Tag: Value`，但 Tag 名称和 Value 均由提交者决定，多个生物学维度可混在一起 |
| **description** | 自由描述，经常随手写 |
| **treatment_protocol** | 处理方案，经常为空或被写在其他字段 |
| **extract_protocol** | 实验步骤，真实信息可能藏在大段文字中 |
| **growth_protocol** | 培养条件，偶尔有扰动信息 |
| **data_processing** | 分析流程描述 |
| **label / label_protocol** | 实验标签 |
| **hyb_protocol / scan_protocol** | 杂交/扫描流程 |

---

## 建议的提取规则

```
机器 ID/日期/状态/计数 → 正则或 copy（确定性字段）
枚举/命名规范字段      → copy 保留原值；归一化另做字典/规则
source_name/characteristics/description/各类 protocol → LLM 或规则解析
联系信息              → 不用作生物学 source
```

Stage 2 的 YAML 配置中，只有字段值本身可确定复制时才用 `method=copy`；自由文本字段不能直接 copy 成为 `tissue`、`cancer_type` 等语义字段。建议同时保留原始字段，便于审计。
