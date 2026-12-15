# Sampling location / Sampling location category 独立抽取

> 本文档是 `sampling_location` 独立抽取工作的设计与问题记录，后续迭代在此文档中持续更新。
>
> 文档中的 `smapling location` 视为 `sampling location` 的拼写错误，正式字段统一使用 `Sampling location` 和 `Sampling location category`。

## 1. 文档范围与当前结论

本文档根据本目录下的：

- [`unknown原因与GEO案例核查.md`](./unknown原因与GEO案例核查.md)
- [`真值表_展示版.tsv`](./真值表_展示版.tsv)

以及项目当前的抽取实现和 `normalize/cancer_subtype` 独立流程整理。

当前结论如下：

1. `Sampling location` 和 `Sampling location category` 目前仍作为主抽取流程中的 GSM 局部事实字段，与 sampling time、sampling cell、cell sorting 等字段一起由 `GSMFacts` 抽取；项目中尚未有对应的独立 normalize 入口、独立输出契约或独立运行说明。
2. 当前问题不是单一的“模型漏抽取”。主要同时存在字段定义边界不清、证据来源层级没有显式记录、location 与 category 粒度混用、GEO 元数据冲突，以及真值表与抽取表不适合直接按 GSM 比较等问题。
3. 具备独立抽取的条件。推荐仿照 `normalize/cancer_subtype`，从 `mapping.csv`、`gsm_cache.json`、`gse_cache.json` 启动，独立生成 sampling-location 结果；不要读取或覆盖 `sample_info.csv` 中已有的两个字段。
4. 独立流程应保留“具体部位”和“粗粒度材料类别”两个不同结论：具体解剖部位未知时，category 仍可以是 `Tumor`、`Blood`、`Bone marrow` 等；不能因为 location 为 unknown 就把 category 也强制设为 unknown。

## 2. 字段定义建议

### 2.1 Sampling location

记录当前 GSM 实际送测样本的**最具体、被证据支持的来源部位**，例如 `Lung`、`Breast`、`lymph node`、`Left lung tumour`、`Inguinal lymph node`。

以下内容不能直接当作具体解剖部位：

- 癌种或诊断名称：`melanoma`、`basal cell carcinoma tumor`、`NSCLC`；
- 单纯病理/材料类别：`Tumor`、`tumor tissue`；
- 细胞类型或处理方式：`CD45+ cells`、`PBMC`（PBMC 可作为血液来源类别证据，但本身通常不提供更具体的解剖部位）；
- 取样方法：`FNA`、`core needle biopsy`。

如果只能确定肿瘤材料、不能确定器官或解剖部位，`Sampling location` 应为带原因的 `unknown: ...`，而不是把癌种名称写入 location。若来源本身明确给出部位，即使肿瘤属性尚未确定，也不应因“具体肿瘤部位不明”而抹掉已有的器官/组织证据；是否能给出 `Breast`、`Lung` 等值要由证据规则单独定义并记录置信度。

### 2.2 Sampling location category

记录当前送测材料的粗粒度类别。初始建议至少支持真值表中已经出现的类别：

| 标准类别 | 典型证据 | 注意事项 |
|---|---|---|
| `Blood` | blood、peripheral blood、PBMC/PBMCs，且能确认对应当前 GSM | 不能仅凭癌种或患者信息推断为血液 |
| `Bone marrow` | bone marrow、BM，且缩写可由当前样本或关联材料确认 | `BM` 未经证据确认时不能仅按常识展开 |
| `Tumor` | tumor tissue、tumor biopsy、转移灶、明确的肿瘤组织 | 患者患癌、癌种已知或有 Patient ID 都不足以证明当前材料是 Tumor |
| `Ascites/Pleural fluid` | ascites、pleural fluid 等 | 维持真值表的合并类别，后续如拆分需版本化 |
| `Cell/tissue culture` | cell line、organoid、体外培养材料 | 即使来源于患者肿瘤，当前送测材料仍是培养材料 |
| `Other biological material` | 明确是生物材料但不能归入以上类别 | 不能把所有 FNA、笼统 tissue 或 unknown 自动归入此类 |
| `unknown` | 没有足够证据，或证据冲突无法消解 | 必须保留原因和冲突证据 |

类别判断应优先看当前 GSM 的实际送测材料，再看可与当前 GSM、患者或实验设计明确对应的 GSE/论文补充信息。GSE 研究总体背景、癌种名称和外部常识不能直接替代 GSM 样本级证据。

## 3. 当前项目存在的问题

### 3.1 抽取边界与字段语义问题

1. **没有独立抽取模块。** `extraction/models.py` 中 `GSMFacts` 同时定义了 sampling location、category 及其他局部事实；`extraction/pipeline.py` 在构造主表时直接合并 `fact.model_dump(by_alias=True)`。因此 location 不能独立重跑、独立调整提示词或独立比较版本。
2. **具体部位与材料类别混在一起。** 真值表中既有 `Blood`、`Lung lesion`、`Inguinal lymph node` 这样的来源/部位，也有 `Tumor`、`Melanoma` 这样的材料或诊断标签。文档核查已经指出，`Melanoma`、`Tumor` 被写入 location 会使解剖部位、癌种和材料类别边界混淆。
3. **器官、部位、材料和取样方式没有统一层级。** `Breast` 可能是器官标签，`tumor biopsy` 是材料/病理描述，`FNA` 是取样方法；当前结果中这些证据经常被作为同一层级判断，造成“有器官但仍 unknown”或“有取样方式却错误归为 Other biological material”。
4. **unknown 的粒度不一致。** location unknown 有时表示没有解剖部位，有时表示来源冲突，有时表示模型无法从输入中确认；category unknown 又可能表示材料类别缺失。若不拆分 unknown reason，后续无法区分证据缺失、抽取失败和真正冲突。

### 3.2 证据与流程问题

1. **输入字段和证据优先级不可审计。** 当前结果不能仅从最终工作簿判断模型当时是否看到了 GSM 的 `title`、`source_name`、`characteristics`、`description`、extract protocol 或 GSE 信息。文档明确指出，文件名/description 与实验流程可能冲突；出现“GEO 有证据但结果为 unknown”时，需要回看真实请求上下文。
2. **GSE 补充信息容易被误用于 GSM。** GSE 级信息可以补充，但只有在能对应到当前 GSM、患者或明确实验设计时才可使用。研究总体描述不能下推到每一个样本。
3. **缩写处理不稳定。** `PBL`、`BM`、`PB`、`GEMM` 等缩写可能有多种含义。只有当前 GSM 或关联 GSE/论文明确给出定义时才应展开；不能因外部常识直接改写为某一类别。`PBMC/PBMCs` 在项目规则中可作为 `Peripheral blood` 的证据，但也应保留证据来源。
4. **冲突处理缺少结构化输出。** 例如 GSM5444629 的文件名暗示 blood T cell，而 protocol 指向 fresh tumour biopsy。当前以 unknown 结束是合理的保守行为，但结果没有标准化记录“冲突字段、候选类别、采用/未采用的证据”，无法支持后续人工复核。
5. **已有映射阶段不能修复上游抽取。** 核查文档记录：`sampling_location_mapper.py` 对以 `unknown` 开头的 category 会直接跳过 API 并原样写回 unknown。映射阶段不读取 GEO，也不会修复事实抽取阶段的 unknown；因此应先重做独立事实抽取，再做标准类别映射。

### 3.3 数据和评估问题

1. **真值表存在重复 GSM。** 展示版真值表按 scCT-DB dataset ID 展示，同一个 GSM 可能属于多个 dataset，例如 `GSM3020398`、`GSM3733098` 等。不能直接以 `(Sample ID)` 作为唯一键合并；至少需要 `(Dataset ID, Source dataset, Sample ID)`，并明确同一 GSM 在不同数据集中的标签是否允许不同。
2. **真值类别分布不均衡。** 核查文档统计真值表共 935 行：`Blood` 462、`Tumor` 275、`Bone marrow` 178、`Ascites/Pleural fluid` 20。只看总体 accuracy 会被 Blood 主导，应同时报告按类别、按 GSE、按 evidence status 的结果。
3. **真值与 GEO 页面粒度可能不同。** 真值表中的 `Left lung tumour`、`LN metastasis` 等更细位置可能来自论文或人工整理，而 GSM 页面只显示 `fresh tumour biopsy`。这类差异不能简单判定为模型漏抽取，必须标记真值来源和输入是否包含该来源。
4. **location 与 category 应分开评估。** `GSM3511743` 等案例显示 location 可以合理 unknown，而 category 已正确为 Tumor；`GSM7180338` 和 `GSM7872824` 则显示 category 可能漏掉明确的肿瘤材料证据。应分别统计 location exact/partial/unknown 与 category accuracy，禁止用 location 的结果替代 category 的结果。
5. **当前案例暴露了过度依赖单一线索的问题。** 对 FNA 过度强调取样方式，可能把同时明确写出 melanoma tissue 的样本错误归为 `Other biological material`；对 `Breast` 只要求“更具体部位”，又可能丢失已有的器官信息。需要将“材料类别证据”和“解剖部位证据”并行抽取。

## 4. 推荐的独立抽取方案

### 4.1 目标和兼容性原则

仿照 `normalize/cancer_subtype` 建立 `normalize/sampling_location/` 独立分支，目标是：

- 输入与 cancer_subtype 一致，直接读取 `mapping.csv`、`gsm_cache.json`、`gse_cache.json`；
- 不读取 `sample_info.csv`，避免把旧结果当作证据；
- location 与 category 在同一次独立任务中并行判断，但输出为两个独立字段；
- 保留原始证据、证据来源、unknown reason、冲突候选和规则/LLM 判定层级；
- 结果可独立重跑、缓存、抽样复核，并在后续合并阶段显式覆盖主表对应字段，而不是隐式修改原始抽取结果。

### 4.2 建议目录和模块

建议逐步实现以下结构：

```text
normalize/sampling_location/
├── run_sampling_location.py       # CLI 入口
├── pipeline.py                    # 证据整理、确定性判断、LLM 编排、输出
├── models.py                      # LLM 响应和 CSV 输出模型
├── prompts.py                     # location/category 任务提示词
├── ontology.py                    # 类别词表、缩写和规范化规则
├── evidence.py                    # GSM/GSE/论文证据抽取及来源标记
├── README.md                      # 运行说明（可与本 docs README 分开）
└── docs/
    ├── README.md                  # 本设计与迭代记录
    └── 真值表_展示版.tsv
```

可复用 `cancer_subtype` 已使用的公共组件：`extraction.inputs.resolve_gse_ids`、`extraction.tasks.StructuredTaskRunner`、`extraction.llm`、配置加载、哈希缓存和统一日志方式。不要直接复用 cancer subtype 的疾病 ontology 判断，因为 sampling location 不是 DOID 解析任务。

### 4.3 输入与证据构造

每个样本至少构造以下证据层：

1. **GSM 证据（最高优先级）**：`title`、`source_name`、`characteristics`、`description`，以及缓存中明确属于当前 GSM 的 protocol/处理信息。
2. **GSE 证据（条件补充）**：`title`、`summary`、`overall_design`、样本表或 cohort 说明；必须标记为 GSE 级，不能伪装成 GSM 原文。
3. **论文/附件证据（可选增强）**：只有通过 GSM title、Sample ID、Patient ID、Study ID 或明确 cohort 关系匹配成功时才使用；记录文件名、sheet、行号或其他定位信息。

证据对象建议至少包含：

```text
evidence_id
source_level: gsm | gse | paper
source_field
source_text
matched_sample_ids
confidence
```

这样才能解释“模型为什么输出 unknown”以及“真值比 GSM 页面更细”的原因。

### 4.4 两阶段判定

**第一阶段：确定性规则。**

- 规范化大小写、空白、连字符和常见复数；
- 识别明确的血液、骨髓、腹水/胸腔积液、肿瘤组织和培养材料词；
- 对 `PBMC/PBMCs` 等项目已确认的缩写执行有限规则；
- 识别显式否定词和冲突信号，例如 `not tumor`、`blood` 与 `fresh tumour biopsy` 同时出现；
- 只在唯一候选且没有冲突时直接确定；否则进入 LLM 或人工复核。

**第二阶段：结构化 LLM 判断。**

LLM 输入应明确要求：

- 只根据提供的证据，不从癌种、患者身份或研究标题反推部位；
- `Sampling location` 填最具体的解剖部位，不能用癌种代替；
- `Sampling location category` 独立判断，location unknown 不得自动导致 category unknown；
- 对无法确认的缩写、冲突和仅有方法描述的样本输出 unknown 及原因；
- 返回证据引用，而不是只返回结论。

建议的结构化响应字段：

```text
sample_id
sampling_location
sampling_location_category
location_status: resolved | unknown | conflicting
category_status: resolved | unknown | conflicting
location_evidence_ids
category_evidence_ids
candidate_locations
candidate_categories
unknown_reason
conflict_reason
resolution_tier: deterministic | llm | manual_review | unresolved
confidence: high | medium | low | none
```

LLM 返回的 category 必须经过本地允许值校验；不在允许集合中的值降级为 `unknown: unrecognised category value ...`，不能静默写入 CSV。LLM 返回的 location 可保留原文规范化结果，但不能借助外部 ontology 擅自补全未出现的解剖部位。

### 4.5 建议输出契约

建议主结果文件为：

```text
{project}/normalize/sampling_location/sampling_location_axis.csv
```

每行对应一条 `mapping.csv` 样本记录，至少包含：

| 列 | 说明 |
|---|---|
| `Source dataset` | 当前 GSE |
| `Sample ID` | GSM |
| `Original GSE ID` | 超系列修正前的 GSE |
| `Dataset ID` | mapping.csv 中的数据集 ID |
| `Sampling location` | 具体来源部位，或带原因的 unknown |
| `Sampling location category` | 标准粗类别，或带原因的 unknown |
| `location_status` / `category_status` | 两个字段分别的 resolved/unknown/conflicting 状态 |
| `location_evidence` / `category_evidence` | 可审计的证据引用摘要 |
| `evidence_source` | GSM/GSE/paper 的来源组合 |
| `resolution_tier` | deterministic/llm/manual_review/unresolved |
| `confidence` | high/medium/low/none |
| `candidate_locations` / `candidate_categories` | 冲突时保留候选 |
| `unknown_reason` / `conflict_reason` | 机器可检索的原因 |

同时输出：

- `sampling_location_axis_summary.txt`：总数、location/category 分布、unknown 原因、冲突数和各层级命中数；
- `logs/`：与 cancer_subtype 一致的项目级日志；
- `.sampling_location_work/`：结构化任务缓存和失败请求；
- 可选的 `sampling_location_review.csv`：仅列出冲突、低置信度和真值不一致样本。

### 4.6 CLI 和运行方式

建议入口与 cancer_subtype 对齐：

```bash
cd /gpfs/hybrid/zzh/work/GEO/v5/cellcurator

uv run python normalize/sampling_location/run_sampling_location.py \
  --project data_projects/<name>
```

建议支持以下参数：

```text
--output <dir>       默认 <project>/normalize/sampling_location
--no-llm             只运行确定性层，无法确定的记录为 unknown
--gse-ids GSE...     只处理指定 GSE
--language en|zh     提示词语言
--paper-evidence     可选的论文/附件证据清单
```

独立流程完成后，再由一个明确的合并步骤把两个字段写入窄表或主表。合并时以 `Dataset ID + Source dataset + Sample ID` 为优先键，保留旧主表字段为 `*_legacy` 或在合并报告中记录覆盖来源；不能仅以 GSM ID 无条件覆盖重复数据集中的记录。

## 5. 验证与迭代路线

### Phase 0：定义和基线

- 固化字段定义、标准 category 枚举、unknown reason 枚举和证据优先级。
- 清理真值表键：统计重复 GSM，并确认同一 GSM 在不同 Dataset ID 下是否应视为不同样本记录。
- 建立至少四类评估集：location 明确、category 明确但 location 不明确、证据冲突、真正缺失。
- 保存当前主流程结果作为 legacy baseline，不覆盖原文件。

### Phase 1：最小可运行独立流程

- 实现 `models.py`、`evidence.py`、`prompts.py`、`pipeline.py`、`run_sampling_location.py`。
- 先实现确定性规则和 `--no-llm`，确保没有 LLM 配置时仍能产出完整 CSV。
- 输出所有样本，不留空字段；无法判断时写标准化 unknown reason。
- 为每个样本保留证据引用和判定层级。

### Phase 2：LLM 与冲突复核

- 引入结构化 LLM 任务和本地 schema 校验。
- 针对 `Breast`、`melanoma/FNA`、`blood vs tumour biopsy`、`PB/BM/PBL` 等案例增加回归测试。
- 低置信度或冲突记录进入 review 文件，不通过 LLM 强行择一。

### Phase 3：真值评估与主流程合并

- 分别报告 location exact/normalized match、category accuracy、unknown precision/recall、冲突识别率。
- 按 category、GSE、数据集和证据来源分层统计，避免 462 条 Blood 样本掩盖其他类别问题。
- 与真值对比时同时报告“GSM 可见证据评估”和“加入论文/GSE 补充证据后的评估”。
- 验证通过后再将独立结果以版本化方式合并到 sample_info；主流程的旧字段不能被无审计覆盖。

## 6. 待确认事项

以下事项在编码前需要形成明确决策，并在本 README 的后续迭代中记录：

1. `Sampling location` 是否允许保留 `Breast`、`Lung` 这类器官级结果，还是只接受更具体的病灶/取材部位；若只接受更具体部位，器官级证据应放在哪个辅助字段。
2. `Tumor tissue`、`Tumor`、`Other biological material` 的正式枚举和别名映射；是否保持与当前真值表完全一致。
3. `Cell/tissue culture` 是否纳入正式真值 category，还是先作为扩展类别并单独评估。
4. 论文附件和 GSE 样本表的纳入范围、匹配规则及证据优先级。
5. 重复 GSM 在多个 Dataset ID 中的合并键和结果继承规则。
6. 独立结果合并回 `sample_info.csv` 的时机、字段覆盖策略和版本号。

## 7. 第一版全量抽取审核反馈（v1，2026-12-10）

审核文件：

`/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/data_projects/v5_1109/normalize/sampling_location/v1_20261210_采样位置全量抽取结果_审核结果.xlsx`

该文件包含 `审核结果` 和 `审核原文` 两个 sheet。`审核结果` 共 66 条审核记录。下面的数量是审核记录数，不等同于全量样本数，也不应直接当作总体准确率。

### 7.1 审核问题分布

| 审核问题类型 | 数量 | 主要表现 |
|---|---:|---|
| 未充分整合肿瘤活检上下文 | 32 | 器官位置通常已抽对，但 category 被写成 `Other biological material` 或 unknown；主要集中在肿瘤活检、乳腺/淋巴结/肝脏等组织样本 |
| 明确取材字段遗漏或未利用 | 18 | `growth_protocol_ch1` 等字段明确写出骨髓抽吸物，但位置和 category 未抽出或被判错；`Bone marrow` 被错成 `Other biological material` 或 `Tumor` |
| GEO 支持预测，GT 或映射待复核 | 7 | GEO 证据支持当前预测，但与 GT/数据集映射不一致；不能直接判定模型错误 |
| GEO 来源字段冲突 | 4 | `source_name`、`characteristics`、`description`、extract protocol 或附件名互相矛盾；应保留候选并进入复核 |
| 执行失败被记为信息未知 | 4 | API 403、额度不足等调用失败被写成材料类别 unknown，混淆了“抽取失败”和“原文没有证据” |
| 分类维度交叉，口径待明确 | 1 | 腹水肿瘤样本同时具有 `Ascites/Pleural fluid` 来源属性和 `Tumor` 肿瘤属性，单一 category 无法表达两个维度 |

审核建议中，建议 category 为 `Tumor` 的有 36 条，`Bone marrow` 有 22 条，`Blood` 有 3 条，`Ascites/Pleural fluid` 有 1 条，另有 4 条建议保持 unknown。原预测 category 中 `Other biological material` 有 42 条，说明该类别在 v1 中承担了过多兜底作用，不能继续作为缺少证据时的默认类别。

### 7.2 问题一：没有纳入关键 GSM 证据字段

审核反复使用以下证据：

- `extract_protocol`：肿瘤活检、组织切碎/消化、患者血液分离等实际建库材料信息；
- `growth_protocol_ch1`：骨髓抽吸物、培养或其他材料来源；
- `description`、附件名和 GSE `overall_design`：用于区分血液分支、组织分支和样本对应关系。

但当前独立脚本 `evidence.py` 的 `GSM_FIELDS` 实际只有：

```python
("title", "source_name", "characteristics", "description")
```

因此，v1 中很多“模型没有利用证据”的案例，首先是证据没有进入 prompt，而不是模型单纯漏读。解决方法：

1. 将缓存中实际存在的 `extract_protocol`、`growth_protocol_ch1`、`treatment_protocol`、`relation`、`supplementary_file` 等字段纳入证据适配层；字段不存在时不造值。
2. 为每条证据保留 `evidence_id`、原始字段名、原文和 GSM/GSE 来源，不能只拼成无字段名的大段文本。
3. 在 prompt 中明确证据优先级：当前 GSM 的实际取材/建库 protocol 优先于研究级癌种背景；GSE `overall_design` 只能在能对应当前样本分支时补充。
4. 增加输入审计列或 sidecar：记录本次样本实际传入了哪些字段，避免后续无法判断是“未传入”还是“模型未利用”。

### 7.3 问题二：肿瘤活检上下文没有转换为 Tumor category

32 条记录的共同模式是：`tissue` 给出了具体器官或位置，例如 `lymph_node`、`liver`、`breast`，但 category 被判为 `Other biological material`。审核结论要求保留具体 location，并结合 `tumor biopsy`、GSE 设计和当前样本分支将 category 判为 `Tumor`。

解决方法：

1. 将 location 和 category 分为两个证据聚合器：`tissue: breast` 主要支持 location，`Tumor biopsy samples...` 主要支持 category，二者可以共同作用但不能互相替代。
2. 建立“肿瘤材料证据”的优先规则：当前 GSM 明确出现 `tumor biopsy`、`tumour biopsy`、`fresh tumour`、`tumor tissue`、`metastatic lesion`、组织切碎/消化且上下文明确为肿瘤活检时，category 候选加入 `Tumor`。
3. 对同一 GSE 中同时存在 blood 和 tumor tissue 分支的研究，必须根据当前 GSM 的 title、sample ID、患者/时间点、tissue 和 protocol 匹配分支，不能把 GSE 的总体癌种或总体设计直接赋给所有 GSM。
4. 增加回归样本：GSM5188370、GSM5188375、GSM5188377、GSM5188379、GSM5188384、GSM5188386、GSM5188388、GSM5188390、GSM5188393、GSM5188397、GSM5188399、GSM5188404、GSM5188407、GSM5188409、GSM5188411、GSM5188413、GSM5188417、GSM5188419、GSM5188421、GSM5188423、GSM5188426、GSM5188429、GSM5188431、GSM5188436，以及 GSM7872702、GSM7872708、GSM7872720、GSM7872811、GSM7872862、GSM7872880、GSM7872881、GSM7872939。

### 7.4 问题三：骨髓来源字段遗漏，且 category 被错误覆盖

18 条记录中，审核依据 `growth_protocol_ch1` 或其他取材字段明确指出骨髓抽吸物，但 v1 没有利用该字段。部分样本原 category 为 `Other biological material`，部分为 `Tumor`。

解决方法：

1. 将 `growth_protocol_ch1` 纳入 GSM 证据；对 `bone marrow aspirate`、`bone marrow`、明确的 marrow aspiration 统一形成 `Bone marrow` 候选。
2. 对 `Bone marrow` 建立高优先级的直接来源规则，但仍需处理否定词和冲突，例如同一 GSM 同时出现 blood 与 bone marrow。
3. category 判定不能只看 `source_name`，也不能只看 `cell type`；应综合 `source_name`、`characteristics`、`growth_protocol_ch1`、`extract_protocol`，并在冲突时输出候选集合。
4. 对 GSM7073474、GSM7073475、GSM5971019、GSM5971020、GSM5971021、GSM5971023、GSM5971024、GSM5971025、GSM7040844、GSM7040845、GSM7040846、GSM7040847、GSM7040852、GSM7040853、GSM7040854、GSM7040855、GSM7040856、GSM7040857 增加回归测试。

### 7.5 问题四：GEO 证据支持预测，但 GT 或映射可能有问题

7 条记录中，审核认为 GEO 证据支持当前预测，但 GT 或 Dataset ID 到 GSM 的连接仍需复核，包括 GSM5970498、GSM5970509、GSM5970510、GSM6284912、GSM7823514、GSM7823524、GSM7823526。此类样本不能直接计入模型错误。

解决方法：

1. 评估键必须使用 `Dataset ID + Source dataset + Sample ID`，不能只用 Sample ID；同一个 GSM 出现在多个 scCT-DB dataset 时必须保留多条记录。
2. 输出中增加 `evidence_source`、`evidence_scope` 和 `gt_match_status`，区分 GSM 直接证据、GSE 补充证据、论文证据和 GT 映射证据。
3. 评估分为两层：`GEO-visible evidence`（只用本次输入可见证据）和 `augmented evidence`（加入论文/样本表/人工核对）；两者不能混为一个准确率。
4. 对 GEO 与 GT 不一致的记录，默认进入 review，不自动用 GT 覆盖抽取结果，也不自动把 GEO 预测改成 unknown。

### 7.6 问题五：来源字段冲突时必须保守，并保留候选

审核记录中的冲突包括：

- GSM5668382：`source_name` 为 bone marrow，而 `characteristics` 为 blood；
- GSM5444629：来源/附件名支持 blood，但 extract protocol 支持 fresh tumour biopsy；
- GSM6284913、GSM6284914：不同来源字段不能在当前证据范围内消解。

解决方法：

1. 冲突检测按字段和证据层级进行，不能因为某一个字段更符合 GT 就强制选择。
2. 输出 `location_status=conflicting` 或 `category_status=conflicting`，并保留 `candidate_locations`、`candidate_categories`、`conflict_reason` 和所有相关 evidence ID。
3. prompt 明确要求：证据无法消解时不输出确定位置或类别；LLM 不得用外部常识、癌种或 GT 反推结论。
4. 增加“冲突类型”：`blood_vs_bone_marrow`、`blood_vs_tumor`、`source_vs_protocol`、`GSM_vs_GSE`，便于人工复核和统计。

### 7.7 问题六：执行失败被错误写成 biological unknown

GSM7349819、GSM7349821、GSM5068844、GSM5068845 的审核意见指出，原结果的 `unknown_reason` 实际是接口 403/额度不足等执行失败，但输出被写成材料类别未知。这个问题不能参与生物学语义准确率评价。

解决方法：

1. 将执行状态与生物学判断分开，至少增加：`execution_status`（success/failed/skipped）、`execution_error_type`、`attempt_count`、`retryable`。
2. 执行失败时不要写 `unknown: material category not explicit`；应写 `sampling_location_extraction_failed: ...`，并保留原始错误摘要和缓存/请求 ID。
3. 失败样本输出到单独的 `sampling_location_failures.csv`，恢复额度或修复配置后支持只重跑失败样本。
4. summary 中分别统计 `biological_unknown`、`conflicting`、`execution_failed`，不能把三者合并成 unknown。
5. API 403、quota exhausted、timeout、schema validation failure 应分别统计，避免把服务问题误诊为 prompt 或生物学问题。

### 7.8 问题七：category 只有单标签，无法表达来源属性与肿瘤属性

GSM5743309 的审核指出：样本明确来自腹水，且是肿瘤样本。`Ascites/Pleural fluid` 描述来源材料，`Tumor` 描述肿瘤属性，两者并不完全处于同一分类维度。当前单一 `Sampling location category` 不能无损表达该事实。

解决方法：

1. 短期保持与现有真值表兼容：`Sampling location category` 输出主要送测材料来源类别 `Ascites/Pleural fluid`，同时新增审计字段 `sample_material_attributes` 或 `tumor_material_status= tumor|non_tumor|unknown`。
2. 不把 `Tumor` 强行覆盖 `Ascites/Pleural fluid`，也不把 `Ascites/Pleural fluid` 自动改成 `Tumor`；两个维度分别记录。
3. 在下一版 schema 中考虑拆分为：`anatomical_sampling_location`、`material_category`、`disease/material_attribute`，并保留旧列作为兼容输出。
4. 将 GSM5743309 加入口径决策和回归测试，直到真值表明确单标签优先级前，不将其作为简单 accuracy 错误。

### 7.9 第一版之后的实现优先级

按对结果影响和实现依赖，建议按以下顺序迭代：

1. **P0：扩展证据输入**：加入 `extract_protocol`、`growth_protocol_ch1` 等实际缓存字段，并输出证据字段审计。
2. **P0：分离执行失败与 biological unknown**：补充执行状态、失败文件和失败重跑入口。
3. **P0：修正肿瘤活检和骨髓规则**：加入分支匹配、否定词、直接来源证据和回归样本。
4. **P1：完善冲突处理**：候选集合、冲突类型和人工 review 输出，不强行择一。
5. **P1：修正评估键和 GT 对比**：使用 Dataset ID 复合键，区分 GEO 支持、GT 映射差异和真实抽取错误。
6. **P2：扩展多维输出**：增加 tumor/material attribute，解决腹水肿瘤等交叉维度问题。

完成 P0 后，应重新对 v1 审核涉及的 66 条记录回放，并报告：location、category、执行状态三者分别的结果；不能只比较一个合并后的 category accuracy。

### 7.10 v2 已落地的代码改进

针对上述审核反馈，当前 `normalize/sampling_location` 已完成以下实现：

- `evidence.py` 已将 `extract_protocol`、`growth_protocol`、兼容字段 `growth_protocol_ch1` 和 `supplementary_files` 纳入 GSM 证据；
- location 优先使用当前 GSM 的 title、source_name、characteristics、description，避免共享 protocol 中的其他样本分支覆盖当前样本位置；
- 对下划线/连字符进行了匹配规范化，例如 `lymph_node` 可识别为 `lymph node`；
- 肿瘤活检、fresh tumour、tumor tissue 等 protocol 证据可支持 `Tumor` category；
- bone marrow / marrow / BM 及 bone marrow aspirate 可支持 `Bone marrow` category；
- 血液、骨髓和肿瘤证据冲突时保留候选类别并标记 `category_status=conflicting`；
- 增加 `tumor_material_status`，为腹水肿瘤等多维材料提供额外属性，不覆盖主 category；
- 增加 `execution_status`、`execution_error_type`、`attempt_count`、`retryable`，将 API/配额/超时/schema 失败与 biological unknown 分开；
- 增加 `sampling_location_failures.csv`，仅保存执行失败样本，支持后续恢复服务后定向重跑；
- summary 中增加 execution status 统计。

当前仍未自动解决的事项：

- GEO 预测与 GT 不一致的 7 条记录仍需核对 Dataset ID/GSM 映射；
- GSM5743309 等同时具有液体来源和肿瘤属性的记录仍需要人工确定单标签兼容口径；
- 论文附件、GSE 样本表的样本级匹配尚未接入独立流程；
- 完成 v2 后仍需重新回放审核表中的 66 条记录，分别评估 location、category 和 execution status。

## 8. 参考文件

- 当前 unknown 案例和规则：[`unknown原因与GEO案例核查.md`](./unknown原因与GEO案例核查.md)
- 当前抽样真值表：[`真值表_展示版.tsv`](./真值表_展示版.tsv)
- 主流程字段与 `GSMFacts`：`/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/extraction/models.py`
- 主流程行构造：`/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/extraction/pipeline.py`
- 独立癌症亚型运行说明：`/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/normalize/cancer_subtype/RUN.md`
- 独立癌症亚型入口：`/gpfs/hybrid/zzh/work/GEO/v5/cellcurator/normalize/cancer_subtype/run_cancer_axis.py`