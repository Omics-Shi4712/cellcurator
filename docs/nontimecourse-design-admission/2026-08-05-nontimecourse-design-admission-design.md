# 非时序设计纳入主表 + 设计类型标签 + 稳定设计 ID 设计

> 状态：已确认，待实施
>
> 更新时间：2026-08-05
>
> 依据：`sec6_nontimecourse.xml` 逐字段分析、2026-08-05 用户反馈与 brainstorming 决策

## 1. 背景与目标

当前样本信息抽取流水线的「实验设计发现（Step 1）」把每个设计判为三类 status：

- `include`：同一干预轴上能被 GSM 证明的采样阶段 ≥ 2，满足时序主表准入条件；
- `exclude`：所有组在同一阶段采样，即非时序/横断面设计，明确不满足时序准入；
- `uncertain`：证据不足，无法确认阶段或把 GSM 定位到阶段。

目前只有 `include` 设计进入主表，`exclude` 与 `uncertain` 只进 GSE 简报。`sec6_nontimecourse.xml` 已逐字段核查：35 列中 26 列在非时序设计下仍能存放合理信息，只有 5 列「时间/疗效编码」字段（Sampling time、Original response status、Response group、Response group category、EMT relevance）语义退化，无法存放合理值。

本轮目标：

1. 让 `exclude`（非时序）设计进入后续流程并入主表，其余可存字段照常抽取，仅将 5 个时序强相关字段标记为「不适用」；
2. 新增一列设计类型标签，区分时序/非时序设计；
3. 将 `Experiment design ID` 改为长期固定，不再依赖模型生成的自由文本。

## 2. 已确认的决策

| 维度 | 决策 |
|---|---|
| 纳入范围 | 仅 `exclude`（明确非时序/横断面）纳入主表；`uncertain` 仍排除 |
| 留空字段 | `sec6` 分析的 5 列：Sampling time、Original response status、Response group、Response group category、EMT relevance |
| 留空写法 | 统一专用标记常量 `不适用-非时序`，5 列全部填它 |
| 关系任务 | exclude 设计也跑现有关系字段任务，正常抽取 Patient ID/治疗/癌种等 26 列；5 列在合并阶段统一覆盖 |
| 影响范围 | 全链路：抽取管线 + cell_audit 评测 + master-doc + 测试 + 文档 |
| 新列 | `Experiment design type`，第 7 列（紧接 Experiment design），include→`时序`、exclude→`非时序`，代码确定性生成；主表 35→36 列，评测窄表同步加 |
| 设计 ID | `GSE<acc>_D_<hash(gse_id + 排序成员集)>`，剔除 7 个模型文本字段；撞 ID（同 GSE 两设计成员一致）由现有重复主键校验显式报错 |

## 3. 最终字段契约

主表由 35 列扩为 36 列，新增第 7 列 `Experiment design type`：

| # | 字段 | 处理方式 |
|---:|---|---|
| 1 | `scCT-DB dataset ID` | 固定空列 |
| 2 | `Experiment design ID` | 按 GSE + 排序成员集确定性生成（长期固定） |
| 3 | `Sample ID` | 当前 GSM accession |
| 4 | `Patient ID` | 关系任务 |
| 5 | `Source dataset` | 当前实际 GSE accession |
| 6 | `Experiment design` | 设计发现任务生成 |
| 7 | `Experiment design type` | **新增**；include→`时序`，exclude→`非时序`，代码生成 |
| 8 | `Therapeutic regimen recorded in the data source` | 关系任务 |
| 9 | `Therapeutic regimen` | 关系任务 |
| 10 | `Therapeutic regimen ID` | 固定空列 |
| 11 | `Additional information about the therapeutic regimen` | 关系任务 |
| 12 | `Drug type` | 关系任务 |
| 13 | `Administration dosage` | 关系任务 |
| 14 | `Cancer subtype recorded in the data source` | 关系任务 |
| 15 | `Cancer subtype` | 关系任务 |
| 16 | `DOID of cancer subtype` | 固定空列 |
| 17 | `Primary or Metastatic` | 关系任务 |
| 18 | `Pediatric oncology` | 固定空列 |
| 19 | `Additional information about the cancer` | 关系任务 |
| 20 | `Sampling time` | 单 GSM 任务；非时序设计填 `不适用-非时序` |
| 21 | `Sampling location` | 单 GSM 任务 |
| 22 | `Sampling location category` | 单 GSM 任务 |
| 23 | `Sampling cell` | 单 GSM 任务 |
| 24 | `Cell sorting` | 单 GSM 任务 |
| 25 | `Number of cells in the sample` | 单 GSM 任务 |
| 26 | `Original response status` | 关系任务；非时序设计填 `不适用-非时序` |
| 27 | `Response group` | 关系任务；非时序设计填 `不适用-非时序` |
| 28 | `Response group category` | 关系任务；非时序设计填 `不适用-非时序` |
| 29 | `Source` | GEO 固定为 `GEO` |
| 30 | `Reference(Pubmed ID)` | 确定性生成 |
| 31 | `Technology` | 单 GSM 任务 |
| 32 | `Platform` | 确定性生成 |
| 33 | `Species` | GSM 元数据 |
| 34 | `Age` | 单 GSM 任务 |
| 35 | `Sequencing method` | 单 GSM 任务 |
| 36 | `EMT relevance` | 设计发现任务生成；非时序设计填 `不适用-非时序` |

评测窄表 `SAMPLE_INFO_NARROW_COLUMNS` 由 28 列扩为 29 列，同样加入 `Experiment design type`。

## 4. 设计类型标签列

- 列名：`Experiment design type`，位于 `Experiment design`（第 6 列）之后。
- 取值：`include` 设计 → `时序`；`exclude` 设计 → `非时序`。
- 生成：合并阶段由 design 的 `status` 确定性推导，不进模型 Prompt，不参与 LLM 判定。
- 作用：区分设计类型的稳定信号；下游 cell_audit 据此识别非时序行（替代「看 Sampling time 是否等于标记」的启发式）。

## 5. 长期固定的 Experiment design ID

现状：`make_design_id` 对 gse_id + 7 个模型生成的设计文本字段 + 成员集做 SHA-256。任何 Prompt/模型输出变化都会改变全部设计 ID，导致主表、评测基线、master-doc 与下游数据库的跨版本引用失效。

调整：ID 只由 GEO 不可变标识构成，与模型输出完全解耦：

```text
ID = f"{gse_id}_D_{sha256(json(gse_id, sorted(members)))[:8]}"
```

- 剔除 `subject_model_scope`、`intervention_arm`、`time_relationship`、`pairing_description`、`experiment_design`、`assignment_criteria`、`shared_baseline_criteria` 全部模型文本字段。
- 成员 GSM 与 GSE 均为 GEO 官方不可变 accession，因此 ID 在 Prompt/模型/管线版本变化下保持稳定。
- 退化情况：同一 GSE 内两个设计成员集完全一致（模型把同一批样本拆成两份）会得到相同 ID，由 `merge_rows` 现有「重复复合主键」校验显式抛错，不会静默产出重复行。

## 6. 抽取管线改动

按 `docs/sample_info_v2_design.md` 的分阶段流水线，改动集中在以下位置：

### 6.1 discovery prompt（`extraction/prompts.py`）

小幅更新 `status` 语义与 judge 描述，明确：

- `exclude` = 非时序/横断面设计，仍进入主表，但时序/疗效字段（Sampling time、疗效三列、EMT relevance）标记为「不适用」；
- `include` = 时序设计，进入主表，字段完整；
- `uncertain` = 证据不足，不进入主表。

分类判据（同一干预轴上采样阶段 ≥ 2 才 include；单阶段横断面 exclude）保持不变。

### 6.2 Stage 1C 关系抽取（`extraction/pipeline.py` `run_gse`）

- 现逻辑 `if design["status"] != "include": 跳过` 改为仅 `uncertain` 跳过。
- 对 `include` 与 `exclude` 设计都执行关系字段任务（同一任务、同一 TokenPolicy），exclude 设计正常抽取 Patient ID/治疗/癌种等可存字段。

### 6.3 合并（`extraction/pipeline.py` `merge_rows`）

- 准入条件由 `status == "include"` 改为 `status in {"include", "exclude"}`。
- 新增列 `Experiment design type`：include→`时序`，exclude→`非时序`。
- exclude 设计行在合并完成后，将 5 列（Sampling time、Original response status、Response group、Response group category、EMT relevance）统一覆盖为 `不适用-非时序`。

### 6.4 常量定义

在 `extraction/models.py`（或 pipeline 共享位置）新增：

```python
NONTIMECOURSE_MARKER = "不适用-非时序"
NONTIMECOURSE_BLANKED_COLUMNS = (
    "Sampling time",
    "Original response status",
    "Response group",
    "Response group category",
    "EMT relevance",
)
```

## 7. 评测（cell_audit）改动

现状：`row_audit_context` 与 `design_audit_context` 把设计上下文写死为 `"status": "include"`。

改动：

- 用行内 `Experiment design type` 列代替硬编码：非时序行识别为 `Experiment design type == "非时序"`。
- 非时序行的 5 个标记列（Sampling time、疗效三列、EMT relevance）**自动 pass**，不进 LLM、不判 flag；其余 26 列照常逐格评审。
- 设计级评审中，非时序设计的 `EMT relevance` 列同样自动 pass；`Experiment design` 列照常评审。
- `deterministic_cell_verdict` 需识别 `不适用-非时序` 标记路径，避免把标记当作「应填具体值」而 flag。

## 8. 文档与 master-doc 改动

- `docs/nontimecourse-design-admission/` 本设计文档。
- `docs/sample_info_v2_field_spec.md`：列顺序扩为 36 列，新增 `Experiment design type` 说明，5 个时序字段补充非时序设计下的标记规则。
- `docs/sample_info_v2_design.md`：同步 36 列契约与设计 ID 稳定化说明。
- master-doc：`sec6_nontimecourse.xml` 由「未纳入」分析改为「已实施」状态；sec1–5 字段说明补充 `Experiment design type` 列与 5 列标记规则。
- `README.md`：35 列契约改为 36 列。

## 9. 测试改动

- 修改 `test_merge_never_writes_excluded_or_uncertain_designs`：exclude 现在会出表且 5 列带 `不适用-非时序` 标记、`Experiment design type` 为 `非时序`；uncertain 仍不出表。
- 新增用例：
  - exclude 设计出表后 5 列 == 标记、其余列来自关系/事实任务；
  - `Experiment design type` 列值（include→时序、exclude→非时序）；
  - `make_design_id` 仅由 GSE + 成员集决定，同成员不受模型文本字段变化影响；
  - cell_audit 对非时序行不 flag 标记列；
  - include 行为回归不变。

## 10. 验收标准

1. 36 列契约严格输出，`Experiment design type` 位于第 7 列；
2. exclude 设计出表，5 列填 `不适用-非时序`，其余 26 列照常抽取；
3. uncertain 设计仍不出表；
4. `Experiment design ID` 仅依赖 GSE + 成员集，跨模型/Prompt 版本稳定；
5. cell_audit 对非时序行的标记列不误 flag；
6. 评测窄表含 `Experiment design type` 列；
7. 现有 5/10 GSE 测试集可完成流程并生成结果；
8. 完整测试套件通过。

## 11. 不在本轮范围内

- 修改 `uncertain` 设计的准入行为；
- 调整 `include` 设计的字段抽取逻辑；
- 引入人类策展或手工固定设计 ID；
- 将 `不适用-非时序` 标记改为空字符串或 `unknown: <原因>` 写法；
- 改变时序设计的分类判据（同一干预轴采样阶段 ≥ 2）。