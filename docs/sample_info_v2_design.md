# scCT-DB 字段对齐与抽取规则调整设计 v2

> 状态：已实施
>
> 更新时间：2026-07-30
>
> 依据：现有 v1 实现、scCT-DB 29 列字段调研及 2026-07-29 至 2026-07-30 的用户反馈

## 1. 背景与目标

当前项目已经按「实验设计发现与关系抽取 + 单 GSM 局部事实抽取」生成一张样本级宽表。现有字段大多来自 scCT-DB，但部分字段曾为适配更广泛的患者、动物和细胞模型而改名，也删除了当时认为无法稳定获取的 scCT-DB 字段。

本轮调整不改变现有抽取流程的主要结构，目标是：

1. 恢复 scCT-DB 官方 29 个表头，缺失字段也保留列；
2. 保留当前项目确有用途的 6 个扩展字段；
3. 将 ID 类字段前置；
4. 更新 Prompt 中的字段名、证据边界、规范表达和缺失值要求；
5. 更新 Pydantic 输出字段和最终 CSV 契约；
6. 继续采用宽松校验，不在外围代码中增加业务枚举或语义分类器。

## 2. 已确认的整体方案

采用「现有分阶段流水线上的契约迁移」方案：

```text
GSE/GSM 缓存
  -> 实验设计发现与 GSM 分配
  -> 跨样本关系字段抽取（注入 compress_paper_evidence 论文摘要简报）
  -> 单 GSM 局部事实抽取
  -> 确定性字段补充
  -> 合并为 36 列最终表
```

不采用一次抽取全部字段的大 Prompt，也不新增独立的 LLM 标准化阶段。业务字段的分类和规范表达由 Prompt 约束；代码只承担结构解析、必要的对应关系检查、确定性字段生成和表格合并。

## 2.1 论文摘要补充数据源

关系字段任务额外接受论文摘要压缩简报（`compress_paper_evidence`，100~300 字）
作为队列级背景，仅用于提升治疗/癌种/疗效/Patient ID 的规范表达质量。
简报必须与当前 GSM 或设计证据一致才能使用，冲突时以当前 GSM 为准；
0 篇论文时不注入，行为与旧版一致。单 GSM 局部事实任务不借用论文摘要。

## 3. 最终字段契约

最终表共 36 列，其中 scCT-DB 官方字段 29 个，当前项目扩展字段 7 个。

| # | 字段 | 来源或处理方式 |
|---:|---|---|
| 1 | `scCT-DB dataset ID` | 当前项目没有对应策展数据源，固定留空 |
| 2 | `Experiment design ID` | 由 GSE 与完整成员集哈希确定性生成，长期固定，不依赖模型文本 |
| 3 | `Sample ID` | 直接复制当前 GSM accession |
| 4 | `Patient ID` | 模型抽取；语义覆盖患者、动物、细胞系、克隆或其他实验单位 |
| 5 | `Source dataset` | 直接复制实际包含当前 GSM 和设计的 GSE accession |
| 6 | `Experiment design` | 设计发现任务生成的中文设计说明 |
| 7 | `Experiment design type` | **新增**；include→`时序`，exclude→`非时序`，合并阶段确定性生成 |
| 8 | `Therapeutic regimen recorded in the data source` | 模型抽取数据源原始干预表达 |
| 9 | `Therapeutic regimen` | 模型按 Prompt 给出规范表达 |
| 10 | `Therapeutic regimen ID` | 当前不执行 DrugBank 等 ID 映射，固定留空 |
| 11 | `Additional information about the therapeutic regimen` | 模型抽取治疗补充信息 |
| 12 | `Drug type` | 模型抽取；沿用广义 Intervention type 语义 |
| 13 | `Administration dosage` | 模型抽取剂量、频率、途径或周期等原始信息 |
| 14 | `Cancer subtype recorded in the data source` | 模型抽取数据源原始癌种表达 |
| 15 | `Cancer subtype` | 模型按 Prompt 给出规范癌种表达 |
| 16 | `DOID of cancer subtype` | 当前不执行疾病本体映射，固定留空 |
| 17 | `Primary or Metastatic` | 模型抽取来源明确说明的原发或转移状态 |
| 18 | `Pediatric oncology` | 当前不抽取，固定留空 |
| 19 | `Additional information about the cancer` | 模型抽取分期、复发、难治等补充信息 |
| 20 | `Sampling time` | 单 GSM 模型任务抽取并规范表述；非时序设计也正常抽取并保留 |
| 21 | `Sampling location` | 单 GSM 模型任务抽取最具体实际采样部位 |
| 22 | `Sampling location category` | 单 GSM 模型任务按 Prompt 分类 |
| 23 | `Sampling cell` | 单 GSM 模型任务抽取初始取得的细胞或细胞群 |
| 24 | `Cell sorting` | 单 GSM 模型任务抽取分选方式和最终入库细胞群 |
| 25 | `Number of cells in the sample` | 单 GSM 模型任务抽取样本级细胞数及口径 |
| 26 | `Original response status` | 模型抽取来源原始疗效标签；非时序设计填 `不适用-非时序` |
| 27 | `Response group` | 模型按 Prompt 归纳响应组；非时序设计填 `不适用-非时序` |
| 28 | `Response group category` | 模型按 Prompt 归纳总体响应类别；非时序设计填 `不适用-非时序` |
| 29 | `Source` | GEO 数据固定为 `GEO` |
| 30 | `Reference(Pubmed ID)` | 复制 GEO 官方关联或已有可靠映射中的 PMID |
| 31 | `Technology` | 单 GSM 模型任务按 Prompt 输出规范技术名称 |
| 32 | `Platform` | 根据当前 GSM 的 `platform_id` 和 `instrument_model` 确定性生成 |
| 33 | `Species` | 复制当前 GSM 的 organism 元数据 |
| 34 | `Age` | 单 GSM 模型任务抽取供体或动物年龄 |
| 35 | `Sequencing method` | 单 GSM 模型任务抽取数据模态或检测方法 |
| 36 | `EMT relevance` | 设计发现任务生成；非时序设计填 `不适用-非时序`；uncertain 设计写入独立 uncertain 表 |

`Experiment design ID` 的稳定化：ID 仅由 GSE accession 与设计内完整 GSM 成员集哈希生成（`GSE<acc>_D_<sha256 前 8 位>`），不依赖任何模型生成的文本字段；同一 GSE 内两个设计成员集完全一致时得到相同 ID，由最终合并的重复复合主键校验显式报错。

### 3.1 现有字段改名

| v1 字段 | v2 字段 | 语义处理 |
|---|---|---|
| `Subject/Model ID` | `Patient ID` | 只恢复官方表头，继续使用广义实验单位定义 |
| `Intervention` | `Therapeutic regimen recorded in the data source` | 继续表达当前样本采样前实际接受的干预 |
| `Additional intervention information` | `Additional information about the therapeutic regimen` | 继续表达联合、序贯、周期、停药或既往治疗等信息 |
| `Intervention type` | `Drug type` | 继续允许 Gene perturbation、Radiotherapy、Cell therapy 等非药物类型 |
| `Reference (PubMed ID)` | `Reference(Pubmed ID)` | 恢复 scCT-DB 表头拼写 |

`Subject/Model ID` 不再作为扩展列重复输出。

## 4. 模型任务与证据边界

### 4.1 跨样本关系任务

关系任务负责 `Patient ID`、治疗字段、癌症字段和疗效字段。当前 GSM 是首选证据；只有设计阶段已经证明患者级或组级信息适用于当前样本时，才允许使用设计上下文。

禁止行为：

- 把 GSE 中提到的全部治疗写给每个 GSM；
- 把队列级癌种、疗效或剂量无条件下推给全部样本；
- 依据药物适应证或外部常识补全癌种；
- 依据单个 `PD` 推断获得性耐药；
- 按 GSM 顺序、相邻编号或相同尾号恢复 Patient ID。

### 4.2 单 GSM 局部事实任务

局部事实任务只读取当前 GSM，负责采样、细胞、Technology、Age 和 Sequencing method。不得使用 GSE、论文摘要或其他 GSM 补全这些字段。

当前 GSM 缺少证据时保留该行，并为相应模型字段填写 `unknown: <具体原因>`。

### 4.3 确定性字段

以下字段不交给模型：

- `Sample ID`
- `Source dataset`
- `Source`
- `Reference(Pubmed ID)`
- `Platform`
- `Species`
- `Experiment design ID`
- `Experiment design type`（由设计 status 推导的标签列）

`Experiment design` 和 `EMT relevance` 继续来自设计发现结果，不在最终合并阶段重新生成。

## 5. Prompt 规则调整

### 5.1 统一原则

所有需要语义判断或规范表达的业务字段通过 Prompt 约束。Prompt 应包含字段定义、证据边界、常用规范写法、正反例和禁止项。外围代码不新增 Technology 词典、采样类别枚举、时间解析器、疗效分类器或癌种本体映射器。

模型输出仍必须是合法 JSON，并包含任务声明的全部字段。除固定留空列外，模型无法可靠填写时使用：

```text
unknown: <具体中文原因>
```

### 5.2 缩写展开

对模型生成的自由文本，若当前允许使用的来源中同时给出缩写和全称，则该缩写在单元格首次出现时写成：

```text
缩写 (英文全称)
```

例如 `PBMC (peripheral blood mononuclear cells)`。GSM、GSE、PMID、DOID、数据库 ID 以及 scRNA-seq、snRNA-seq、CITE-seq 等规范技术名不强制展开。来源没有全称时不得使用外部知识补写。

### 5.3 Technology 与 Platform

`Technology` 表示单细胞数据生产或建库技术。Prompt 提供常用规范写法，例如：

- `10x Genomics Chromium`
- `Smart-seq2`
- `Microwell-seq`
- `Drop-seq`
- `inDrop`
- `CEL-seq2`
- `Seq-Well`
- `BD Rhapsody`

来源明确提供 assay、端类型或化学版本时保留，例如 `10x Genomics Chromium 3' Gene Expression v3`；没有版本证据时只写技术家族。不得把 Illumina 测序仪或 GPL 编号写入 `Technology`。

`Platform` 不进入模型 Prompt。当前缓存已经保存 `platform_id` 和 `instrument_model`，输出规则为：

```text
platform_id + ": " + instrument_model
```

两者均存在时示例为 `GPL18573: Illumina NextSeq 500`；仅有 `platform_id` 时只输出 GPL 编号；两者均缺失时写 `unknown: 当前GSM未提供测序平台信息`。

### 5.4 Sampling time

`Sampling time` 只规范拼写、大小写和表达结构，不执行数值或单位换算，不计算日期差。Prompt 加入以下常见领域表达：

- `Baseline`
- `Screening`
- `Pre-treatment`
- `Pre-dose`
- `Pre-infusion`
- `On-treatment`
- `Post-treatment`
- `Post-dose`
- `Post-infusion`
- `Follow-up`
- `Relapse`
- `Progression`
- `Acquired resistance`
- `Cycle N Day N`

例如 `post treatment day 7` 可规范为 `Post-treatment: Day 7`。`7 days` 不换为 `1 week`，`24 hours` 不换为 `1 day`。只有 `D7` 或 `T2` 而参照事件不明确时，保留原始标签，不自行解释。

### 5.5 Sampling location 与 category

`Sampling location` 只记录当前 GSM 明确提供的最具体实际采样部位，如 `Lung tumor`、`Axillary lymph node`、`Peripheral blood` 或 `Bone marrow aspirate`。不得根据癌种反推部位，也不得把 PBMC、CD45+ cells 等处理后的细胞群写入该字段。

`Sampling location category` 按当前样本实际来自哪里分类，不按患者癌种分类。Prompt 中给出以下常用类别，但 validation 不强制枚举：

- `Tumor tissue`
- `Non-tumor tissue`
- `Peripheral blood`
- `Bone marrow`
- `Lymph node`
- `Ascites`
- `Pleural effusion`
- `Other body fluid`
- `Cell culture`
- `Organoid/tissue culture`
- `Other biological material`

### 5.6 Sampling cell 与 Cell sorting

`Sampling cell` 表示从采样材料中初始取得、作为后续处理输入的细胞或细胞群，例如 PBMC、BMMC 或 tumor cell suspension。

`Cell sorting` 表示建库前是否进一步分选、富集或去除，以及最终选中的细胞群，例如 `FACS-sorted live CD45+ cells` 或 `MACS-enriched CD8+ T cells`。只有来源明确说明使用全部细胞且未分选时，才可写 `No sorting; whole-cell suspension`。来源未说明分选时写 `unknown: 当前GSM未说明建库前的细胞分选或富集过程`。

### 5.7 治疗、癌种与疗效

`Therapeutic regimen recorded in the data source` 和 `Cancer subtype recorded in the data source` 保留来源原始表达。对应的 `Therapeutic regimen` 和 `Cancer subtype` 由模型按 Prompt 给出规范表达；证据不足时写带原因的 unknown，不复制原始字段充数。

`Original response status` 保留 CR、PR、SD、PD、Responder 等来源标签。Prompt 可将 CR/PR 归为 `Response`，将 SD/PD 归为 `Non-response`。`Response group category` 只有在来源明确支持原发响应、原发不响应或获得性耐药时填写；单个 PD 不足以判断 `Acquired`。

## 6. 缺失值与固定空列

缺失值分为三类：

1. 当前任务已经尝试抽取或确定性生成，但证据不足：使用 `unknown: <具体原因>`；
2. 只为兼容 scCT-DB 保留、当前版本明确不实施抽取或映射：使用空字符串；
3. 非时序（exclude）设计下，5 个时序强相关字段（`Sampling time`、`Original response status`、`Response group`、`Response group category`、`EMT relevance`）统一填专用标记 `不适用-非时序`，其余列照常抽取。

当前固定空列为：

- `scCT-DB dataset ID`
- `Therapeutic regimen ID`
- `DOID of cancer subtype`
- `Pediatric oncology`

固定空列不进入模型 Prompt。`Pediatric oncology` 不根据 Age 推断。

## 7. Schema 与校验边界

Pydantic 模型负责：

- 声明新版 JSON 字段名；
- 要求模型返回任务所需全部字段；
- 检查字符串、数组和对象等基础结构；
- 忽略模型额外返回但未声明的字段。

`validation.py` 继续负责：

- GSM 分配完整覆盖；
- 设计引用合法且不重复；
- 关系任务输入 GSM 与输出记录一一对应；
- 最终复合主键不重复。

不增加以下校验：

- Technology 受控词表；
- Sampling time 格式或单位；
- Sampling location category 枚举；
- 疗效分类枚举；
- `unknown: <原因>` 文本格式；
- 癌种、治疗方案或缩写的语义正确性。

Prompt、输出 Schema 和模型配置已经参与任务缓存 hash。字段名和 Prompt 更新后，新结果会使用新的缓存身份，测试负责验证不会复用旧 JSON 契约。

## 8. 代码影响范围

实现涉及以下文件：

- `extraction/models.py`：更新正式列顺序、关系模型和局部事实模型字段；
- `extraction/prompts.py`：更新字段名、任务输出示例和全部已确认边界；
- `extraction/pipeline.py`：更新 unknown 回填、合并字段、固定空列和 Platform 生成；
- `extraction/judge.py`：更新 Judge 对新版字段及边界的描述；
- `docs/sample_info_v2_field_spec.md`：同步新版字段规范；
- `tests/test_sample_info.py`：更新测试 fixture、字段断言、列顺序和边界测试；
- `README.md`：说明当前入口、数据流与最终输出。

不调整 GEO 下载、GSE/GSM 缓存结构、LangGraph 阶段关系、并发控制和正式文件写出方式。

## 9. 验收标准

1. 最终 CSV 严格输出本设计确定的 36 列名称和顺序；
2. v1 改名字段的值进入对应 scCT-DB 官方字段，不静默丢失；
3. 固定空列存在且为空，模型不负责生成这些字段；
4. Platform 从 GSM 缓存确定性生成，缺少 instrument model 时仍保留 GPL；
5. Prompt 包含 Technology、Sampling time、Sampling location、Sampling cell、Cell sorting、缩写和疗效规则；
6. Pydantic 继续接受自由字符串、忽略额外字段，并拒绝缺失声明字段的响应；
7. validation 不新增业务枚举或细粒度语义校验；
8. 现有 5 个 GSE 测试集可以完成流程并生成结果；
9. 最终记录不丢 GSM，不产生重复复合主键；
10. 人工抽查关键字段，确认 GSM-only 边界和 `unknown: <原因>` 行为符合本设计。

## 10. 不在本轮范围内

- 导入或直接复用 scCT-DB 人工策展数据；
- DrugBank ID 和 Disease Ontology ID 映射；
- Pediatric oncology 分类；
- 增加外围业务标准化代码或严格分类 validator；
- 使用 GSE、论文或其他 GSM 补全 GSM-only 字段；
- 将 Sampling time 拆成数值、单位和参照事件等结构化子字段；
- 修改实验设计准入条件或当前支持的数据模态范围。

## 11. 五个 GSE 试跑后的字段补充

五个 GSE 验收集共生成 14 行，设计准入与预期一致。`GSE116481` 的当前 GSM 使用 `PBMC` 或 `PBMCs` 描述样本材料时，模型仍将 `Sampling location` 和 `Sampling location category` 输出为 unknown。为避免丢失缩写本身已经明确表达的来源信息，补充以下 Prompt 规则：

- 仅当当前 GSM 明确出现 `PBMC`、`PBMCs`、`peripheral blood mononuclear cell` 或 `peripheral blood mononuclear cells` 时，允许将 `Sampling location` 和 `Sampling location category` 写为 `Peripheral blood`；
- 不将该规则扩展到 `whole blood`、`buffy coat` 或其他血液相关表达；
- 不读取 GSE、论文或其他 GSM 来触发该规则；
- 该映射写入 Prompt，不增加外围 Python 规则。

## 12. 文档职责

仓库最终保留两份 sample info 文档：

1. `docs/sample_info_v2_design.md`：记录背景、整体架构、36 列契约、证据边界和验收标准；
2. `docs/sample_info_v2_field_spec.md`：记录逐字段 Prompt 要求，供后续模型调试和人工核验。

已被 v2 替代的 v1 方案文档和已经执行完成的 implementation plan 从当前文档目录删除，历史内容仍可通过 Git 查询。

## 13. 仓库跟踪范围

`.gitignore` 按以下边界整理：

- 忽略 Python 字节码、测试与静态检查缓存、虚拟环境、编辑器文件和本地环境变量；
- 忽略真实 `data_projects` 下的输入、GEO 缓存、日志、模型任务缓存和输出；
- 保留 `data_projects/test/` 下的测试输入，包括 `all_databases.ndjson`、`test_ids.tsv` 和 `sample_info_5gse_testset.json`；
- 忽略 `data_projects/test/` 下的 `cache/`、`logs/`、`output/`、`output_v2/` 及 `.sample_info_work/` 等运行产物；
- 跟踪 `.env.example`、`pyproject.toml`、`uv.lock`、源码、测试和两份 v2 文档。

## 14. 提交历史整理

从 `origin/main` 创建独立集成分支，不改写或删除当前 worktree 的已有提交。最终提交使用「中文标题 + 空行 + 简洁编号步骤」格式，按以下顺序组织：

1. 清理旧版信息抽取流程；
2. 规范本地数据和生成产物的跟踪范围；
3. 补充项目运行和模型配置；
4. 实现 scCT-DB 样本信息抽取流程；
5. 补充抽取测试和五个 GSE 验收集；
6. 整理 sample info v2 技术文档；
7. 修正 PBMC 的采样位置判定。

新分支完成后运行完整测试、36 列契约检查和五个 GSE 结果结构检查。验证通过前不合并到 `main`，不删除当前 worktree。

## 15. README 重写范围

README 以当前可运行系统为准重写，不保留旧版入口、v1 方案或「正在重构」等历史说明。内容按以下顺序组织：

1. 项目目标：说明 GEO/PubMed 元数据获取、sample info 抽取和矩阵转换三部分能力；
2. 当前数据流：说明查询缓存、实验设计识别、GSM 抽取、36 列 CSV 和 GSE 简报之间的关系；
3. 环境安装：使用 `uv sync`，通过 `.env` 配置模型连接、并发和重试参数；
4. Metadata 查询：提供当前 `query.py` 命令及主要产物；
5. Sample info 抽取：提供 `extract_sample_info.py` 命令、36 列契约链接和输出目录；
6. 五个 GSE 验收集：提供测试集位置和运行命令；
7. Matrix conversion：保留当前 `conversion.py` 用法和支持格式；
8. 项目目录：只展示仍在使用的入口、模块和文档；
9. 测试与检查：提供 pytest、列契约检查和必要的结果检查命令。

README 不增加 Git 跟踪边界章节；相关约定只保留在设计文档和 `.gitignore` 中。

## 16. 关系字段按小批次联合抽取

### 16.1 背景与目标

原实现会把同一实验设计下最多 40 个 GSM 放入一次模型请求。为控制 token 和单次等待时间，曾试验改为每次只处理一个 GSM。五个 GSE 的真实试跑表明，单 GSM 请求可以稳定生成结构化结果，但模型无法横向比较同一设计内的样本，导致 `Patient ID`、治疗状态等关系字段出现不一致表达。

本次采用小批次折中方案：每批最多处理 10 个 GSM，在控制请求规模的同时恢复同一设计内的横向比较。实验设计识别、GSM 归属、单 GSM 局部事实抽取、最终 36 列契约和合并方式保持不变。

### 16.2 请求与输出边界

每次关系字段请求处理同一实验设计下最多 10 个 GSM：

```text
当前 GSE 基础上下文 + 当前实验设计 + 当前批次 GSM
  -> 当前批次每个 GSM 的一条关系字段记录
```

同一设计不超过 10 个 GSM 时一次处理全部成员；超过 10 个时继续使用现有 `_prompt_chunks()` 分批。实验设计上下文用于解释设计阶段已经确认的对象、组别和时间关系，当前批次 GSM 则用于比较样本命名、对象编号、治疗状态、时间点、癌种和疗效标签。

关系字段范围保持不变，包括 `Patient ID`、治疗方案、癌症信息和疗效信息。模型应让同一患者或实验单位的 `Patient ID` 使用一致表达，并统一相同治疗、癌种和疗效概念的规范写法；原始表达字段仍保留当前样本的数据源表述。横向比较不能覆盖真实差异，也不能把不同患者、剂量、时间点或治疗状态强行统一。只有当前批次和设计上下文明确定义了共享关系时，才允许在 GSM 之间共享信息；不得根据 GSM 编号顺序、相邻编号或无证据的相似命名推断。

`RelationshipResult` 继续使用 `records` 数组承载结果，响应必须与当前批次输入 GSM 一一对应，不迁移输出 Schema 和合并接口。

### 16.3 最小代码调整

1. 将 `extract_design_relationships` 的 `TokenPolicy.max_records` 从 1 调整为 10；
2. 继续使用现有 `_prompt_chunks()`，由它按记录数和输入 token 预算拆分设计成员；
3. 将 `relationship_prompt()` 改为当前批次表述，增加横向比较、一致表达和禁止强行统一的边界；
4. 保留现有任务执行器、重试、缓存、覆盖校验、结果汇总和最终合并逻辑；
5. 不增加嵌套线程池、全局关系任务队列或批量失败后的单 GSM 降级重跑。

### 16.4 失败处理

一个关系字段批次最终失败时，该批次内最多 10 个 GSM 的全部关系字段统一回填：

```text
unknown: 关系字段任务请求失败
```

异常类型、重试信息和原始错误不写入最终表格，仍保留在执行报告和 GSE 简报中。其他批次继续独立请求和合并。

### 16.5 验收标准

1. 关系字段任务每批最多处理 10 个 GSM，并保留当前实验设计上下文；
2. Prompt 明确要求横向比较、一致表达，同时禁止覆盖 GSM 之间的真实差异；
3. 最终 36 列契约和现有主要流程不发生变化，现有完整测试继续通过；
4. 重新运行五个真实 GSE，重点人工检查 `GSE116481` 和 `GSE155953` 的关系字段一致性。
