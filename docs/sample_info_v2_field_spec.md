# sample_info Prompt 字段规范 v2

> 状态：已同步到当前实现  
> 更新时间：2026-08-06  
> 依据：`sample_info_v2_design.md` 与当前 `extraction/` 实现

## 1. 目标与边界

当前流程在既有分阶段抽取架构上输出一张样本级宽表。正式契约包含 scCT-DB 的 29 个字段和项目新增的 7 个字段，共 36 列。

模型负责需要语义判断的字段，规则集中维护在 `extraction/prompts.py`。外围代码只负责 JSON 结构、必需字段、基础类型、输入输出对应关系、确定性字段和最终合并，不增加业务枚举、术语词典、时间解析器或语义分类器。

## 2. 全局规则

1. 模型只使用当前任务提供的 GEO 元数据，不使用外部知识。
2. 输出必须为合法 JSON，并包含对应任务声明的全部字段。
3. 模型字段证据不足时填写 `unknown: <具体中文原因>`，不能只写 `unknown`、空字符串、`N/A` 或 `null`。
4. 固定兼容列不进入模型任务，当前版本直接保留空字符串。
5. 模型生成的自由文本中，如果当前允许来源同时给出缩写和英文全称，缩写首次出现时写为 `缩写 (英文全称)`。来源没有全称时不得利用外部知识补写。
6. GSM、GSE、PMID、DOID 等数据库 ID，以及 scRNA-seq、snRNA-seq、CITE-seq 等规范技术名不强制展开。
7. `validation.py` 不检查受控词、时间格式、unknown 文本格式或业务语义。

## 3. 最终列顺序

| # | 字段 | 处理方式 |
|---:|---|---|
| 1 | `scCT-DB dataset ID` | 固定空列 |
| 2 | `Experiment design ID` | 根据 GSE、设计定义和完整成员确定性生成 |
| 3 | `Sample ID` | 当前 GSM accession |
| 4 | `Patient ID` | 关系任务；语义覆盖患者、动物、细胞系、克隆和其他实验单位 |
| 5 | `Source dataset` | 当前实际 GSE accession |
| 6 | `Experiment design` | 设计发现任务生成 |
| 7 | `Experiment design type` | 确定性生成；include→`时序`，exclude→`非时序`，uncertain 输出到独立表时写 `uncertain` |
| 8 | `Therapeutic regimen recorded in the data source` | 关系任务保留来源原始表达 |
| 9 | `Therapeutic regimen` | 关系任务按来源证据规范表达 |
| 10 | `Therapeutic regimen ID` | 固定空列 |
| 11 | `Additional information about the therapeutic regimen` | 关系任务 |
| 12 | `Drug type` | 关系任务；保留广义干预类型语义 |
| 13 | `Administration dosage` | 关系任务 |
| 14 | `Cancer subtype recorded in the data source` | 关系任务保留来源原始表达 |
| 15 | `Cancer subtype` | 关系任务按来源证据规范表达 |
| 16 | `DOID of cancer subtype` | 固定空列 |
| 17 | `Primary or Metastatic` | 关系任务 |
| 18 | `Pediatric oncology` | 固定空列，不根据 Age 推断 |
| 19 | `Additional information about the cancer` | 关系任务 |
| 20 | `Sampling time` | 单 GSM 任务 |
| 21 | `Sampling location` | 单 GSM 任务 |
| 22 | `Sampling location category` | 单 GSM 任务 |
| 23 | `Sampling cell` | 单 GSM 任务 |
| 24 | `Cell sorting` | 单 GSM 任务 |
| 25 | `Number of cells in the sample` | 单 GSM 任务 |
| 26 | `Original response status` | 关系任务保留来源标签 |
| 27 | `Response group` | 关系任务按来源标签归纳 |
| 28 | `Response group category` | 关系任务，仅在来源明确支持时归纳 |
| 29 | `Source` | GEO 数据固定为 `GEO` |
| 30 | `Reference(Pubmed ID)` | GEO 官方关联或已有可靠映射中的 PMID |
| 31 | `Technology` | 单 GSM 任务按 Prompt 规范表达 |
| 32 | `Platform` | 当前 GSM 的 platform ID 与 instrument model 确定性生成 |
| 33 | `Species` | 当前 GSM organism 元数据 |
| 34 | `Age` | 单 GSM 任务 |
| 35 | `Sequencing method` | 单 GSM 任务 |
| 36 | `EMT relevance` | 设计发现任务生成 |

## 4. 设计关系字段任务

每次请求输入当前 GSE 基础上下文、当前实验设计和当前批次最多 10 个 GSM，并为每个 GSM 输出一条关系字段记录。模型先分别判断每个 GSM 在采样前已经发生的事实，再横向比较对象编号、组别、治疗状态、时间点、癌种和疗效标签。同一患者或实验单位的明确 `Patient ID` 以及相同概念的规范字段使用一致表达；来源没有可恢复的对象编号时使用一致的带原因 unknown，不得创造 `Patient_1` 等编号。原始表达字段保留各 GSM 的实际来源表述，Baseline 不得继承同批次治疗组方案，也不能为了统一而覆盖不同患者、剂量、时间点或治疗状态等真实差异。

| 字段 | Prompt 要求 |
|---|---|
| `Patient ID` | 字段名与 scCT-DB 对齐，语义仍覆盖患者、动物、细胞系、克隆或生物学重复；技术重复编号不进入该字段 |
| `Therapeutic regimen recorded in the data source` | 保留当前样本采样前实际接受干预的来源原始表达；明确的干预前 Baseline 写 `Control` |
| `Therapeutic regimen` | 只按当前来源证据给出一致的规范表达；证据不足时写带原因的 unknown，不复制原始字段充数 |
| `Additional information about the therapeutic regimen` | 记录联合、序贯、周期、停药、既往治疗或相对给药时间等补充信息 |
| `Drug type` | 可记录 Drug、Antibody、Radiotherapy、Cell therapy、Gene perturbation、Control 等来源支持的广义类型；不强制枚举 |
| `Administration dosage` | 保留剂量、单位、途径、频率、持续时间或输注量，不把其他组剂量下推给当前样本 |
| `Cancer subtype recorded in the data source` | 保留当前实验单位的原始诊断、病理类型或临床亚型 |
| `Cancer subtype` | 只按当前证据给出一致的癌种规范表达，不依据药物适应证或外部常识补全 |
| `Primary or Metastatic` | 只记录来源明确说明的状态，不根据采样部位、分期或 `advanced` 推断转移 |
| `Additional information about the cancer` | 记录分期、复发、难治、病理或分子亚型等补充信息 |
| `Original response status` | 保留 CR、PR、SD、PD、Responder 等来源标签 |
| `Response group` | CR/PR 可归为 `Response`，SD/PD 可归为 `Non-response`；其他标签含义不明确时写带原因的 unknown |
| `Response group category` | 只有来源明确支持原发响应、原发不响应或获得性耐药时填写；单个 PD 不足以判断获得性耐药 |

## 5. 单 GSM 局部事实任务

以下九个字段只读取当前 GSM，不读取 GSE、论文摘要或其他 GSM。任何字段缺少证据时保留该行，并为该字段填写带具体原因的 unknown。

### 5.1 Sampling time

规范拼写、大小写和表达结构，不执行数值或单位换算，不计算日期差。常用表达包括：

- `Baseline`、`Screening`
- `Pre-treatment`、`Pre-dose`、`Pre-infusion`
- `On-treatment`
- `Post-treatment`、`Post-dose`、`Post-infusion`
- `Follow-up`、`Relapse`、`Progression`、`Acquired resistance`
- `Cycle N Day N`

例如 `post treatment day 7` 可规范为 `Post-treatment: Day 7`。`7 days` 不改成 `1 week`，`24 hours` 不改成 `1 day`。只有 `D7`、`T2` 等标签且参照事件不明确时保留原标签。

### 5.2 Sampling location

`Sampling location` 记录最具体实际采样部位，例如 `Lung tumor`、`Axillary lymph node`、`Peripheral blood`、`Bone marrow aspirate`。不得根据癌种反推部位，也不得把处理后的细胞群写入该字段。

`Sampling location category` 按当前样本实际来源分类。常用写法为 `Tumor tissue`、`Non-tumor tissue`、`Peripheral blood`、`Bone marrow`、`Lymph node`、`Ascites`、`Pleural effusion`、`Other body fluid`、`Cell culture`、`Organoid/tissue culture`、`Other biological material`。这些写法只用于 Prompt 引导，validation 不强制枚举。

### 5.3 Sampling cell 与 Cell sorting

`Sampling cell` 记录从采样材料中初始取得、作为后续处理输入的细胞或细胞群，例如 PBMC、BMMC、tumor cell suspension 或 nuclei。

`Cell sorting` 记录建库前进一步执行的分选、富集或去除，以及最终入库细胞群。只有来源明确说明使用全部细胞且未分选时才写 `No sorting; whole-cell suspension`；来源未说明时写 `unknown: 当前GSM未说明建库前的细胞分选或富集过程`。

### 5.4 Technology

先识别当前 GSM 的原始技术描述，再按来源证据输出规范技术名。常用写法包括 `10x Genomics Chromium`、`Smart-seq2`、`Microwell-seq`、`Drop-seq`、`inDrop`、`CEL-seq2`、`Seq-Well`、`BD Rhapsody`。

来源明确给出 assay、端类型或化学版本时保留，例如 `10x Genomics Chromium 3' Gene Expression v3`；没有版本证据时只写技术家族。Illumina 测序仪、仪器型号和 GPL 编号不属于 `Technology`。

### 5.5 其他局部字段

- `Number of cells in the sample`：优先记录 after QC 数量，其次 loaded 数量，保留原始口径；不分摊 GSE 总数，也不自行计算。
- `Age`：保留当前 GSM 的原始数值、单位和表达，不使用队列范围或其他 GSM 补全。
- `Sequencing method`：从当前 GSM 的 library、source、description 等字段判断数据模态或检测方法，不强制枚举。

## 6. 确定性字段与固定空列

`Platform` 的生成规则为：

```text
platform_id + ": " + instrument_model
```

两部分都有时例如 `GPL18573: Illumina NextSeq 500`；仅有一部分时保留该部分；两部分都缺失时写 `unknown: 当前GSM未提供测序平台信息`。

当前固定空列为 `scCT-DB dataset ID`、`Therapeutic regimen ID`、`DOID of cancer subtype`、`Pediatric oncology`。这些字段当前不尝试模型抽取或本体映射。

`Experiment design type`（第 7 列）为确定性标签列：由合并阶段根据设计 status 推导，include→`时序`、exclude→`非时序`，不进模型任务。

## 7. 校验范围

保留以下检查：

- JSON 结构、声明字段存在和基础类型；
- GSM 分配完整覆盖、设计引用合法且不重复；
- 关系任务输入 GSM 与输出记录一一对应；
- 最终复合主键不重复；
- 模型多返回的未声明字段被忽略。

不增加 Technology 受控词表、Sampling time 格式校验、Sampling location category 枚举、疗效枚举、unknown 文本正则、癌种或治疗方案语义校验。Prompt、输出 Schema 和模型配置会参与任务缓存 hash；v2 运行产物写入 `.sample_info_work/v2/`，不会复用 v1 JSON 契约。

非时序（exclude）设计：`Original response status`、`Response group`、`Response group category`、`EMT relevance` 4 列统一填 `不适用-非时序`；`Sampling time` 仍按单 GSM 事实字段正常抽取并保留。`uncertain` 设计不进入主表，但会输出到 `sample_info_uncertain.csv`，列结构与主表一致。
