# 临时窄表与第二批 10-GSE 测试集设计

## 1. 背景与目标

当前样本信息抽取流程最终生成包含 35 列的 `sample_info.csv`。本需求不修改抽取任务、字段模型、提示词、数据合并或完整主表契约，仅在最终写出阶段增加一份临时窄表，便于本轮抽样核验。

同时，从 Git 历史中已删除的全量癌症项目缓存中选择第二批 10 个小规模 GSE，作为新的批量测试集。第二批不得与现有 5-GSE 测试集重复，并优先选择实际 GSM 数量较少的数据集，以控制运行时间和模型调用成本。

## 2. 范围

### 2.1 包含

- 保留现有 35 列 `sample_info.csv`。
- 在相同输出目录新增 `sample_info_narrow.csv`。
- 窄表使用与完整表相同的结果行，仅做字段投影和排序。
- 新增第二批 10-GSE 测试集清单，记录 GSE ID、实际 GSM 数量和入选理由。
- 增加窄表输出契约及测试集约束的确定性测试。

### 2.2 不包含

- 不修改 LLM 抽取字段、Prompt、Pydantic 模型或 LangGraph 流程。
- 不删除或重命名完整主表字段。
- 不恢复、提交全量癌症项目缓存或其他大型历史数据。
- 本需求只生成测试集定义，不要求在实现阶段实际运行 10 个 GSE 的联网查询或 LLM 抽取。

## 3. 临时窄表设计

### 3.1 输出方式

`write_outputs` 继续生成现有 `sample_info.csv`，随后从同一批内存结果行生成 `sample_info_narrow.csv`。两份 CSV 均采用固定字段顺序和原子替换方式写入，避免部分文件被下游读取。

CLI 仍将完整表路径作为原有返回值和提示信息，保持现有调用方兼容。窄表使用固定文件名，无需增加 CLI 参数。

### 3.2 窄表字段顺序

窄表严格保留以下 28 列，名称与完整表字段完全一致：

1. `Sample ID`
2. `Patient ID`
3. `Source dataset`
4. `Reference(Pubmed ID)`
5. `Therapeutic regimen recorded in the data source`
6. `Additional information about the therapeutic regimen`
7. `Cancer subtype recorded in the data source`
8. `Primary or Metastatic`
9. `Additional information about the cancer`
10. `Sampling time`
11. `Sampling location`
12. `Number of cells in the sample`
13. `Source`
14. `Technology`
15. `Platform`
16. `Therapeutic regimen`
17. `Therapeutic regimen ID`
18. `Drug type`
19. `Administration dosage`
20. `Cancer subtype`
21. `DOID of cancer subtype`
22. `Pediatric oncology`
23. `Sampling location category`
24. `Sampling cell`
25. `Cell sorting`
26. `Original response status`
27. `Response group`
28. `Response group category`

窄表不包含 `scCT-DB dataset ID`、`Experiment design ID`、`Experiment design`、`Species`、`Age`、`Sequencing method` 和 `EMT relevance`。

### 3.3 失败行为

窄表列定义必须是完整主表列定义的子集。若以后字段契约发生变化导致窄表字段缺失，应立即抛出错误，不静默生成缺列文件。

## 4. 第二批 10-GSE 测试集设计

### 4.1 数据来源与筛选规则

候选来自提交 `e96351d` 删除前的 `data_projects/cancer/cache/gse_cache.json`。使用每条 GSE 元数据中的 `sample_ids` 长度作为实际 GSM 数量，而不是只统计业务映射表中被引用的 GSM 数量。

筛选约束：

- 排除第一批：`GSE116481`、`GSE147989`、`GSE152469`、`GSE155953`、`GSE168668`。
- 每个候选实际包含 2–4 个 GSM。
- 优先覆盖临床治疗前后、获得性耐药、细胞系药物处理和静态/边界场景。
- 测试集清单固定，不在每次测试时重新随机抽样，确保结果可复现。

### 4.2 入选数据集

| GSE | GSM 数 | 入选理由 |
| --- | ---: | --- |
| `GSE124898` | 2 | 治疗后样本内的肿瘤与非肿瘤细胞群，检验静态分群不会被误判为治疗时序。 |
| `GSE139386` | 2 | 亲本细胞与 ceritinib 获得性耐药细胞对比。 |
| `GSE143317` | 2 | 多发性骨髓瘤接受 BCMA CAR-T 后复发场景。 |
| `GSE146590` | 2 | AML 细胞 AraC 化疗处理，覆盖实验模型药物干预。 |
| `GSE153697` | 2 | B-ALL 患者 CAR-T 治疗前后及 CD19 阴性复发。 |
| `GSE195525` | 2 | DLBCL 患者治疗前后骨髓单个核细胞。 |
| `GSE205765` | 2 | 前列腺癌细胞雄激素受体靶向条件对照，检验实验条件边界。 |
| `GSE228279` | 2 | NK/T 细胞淋巴瘤患者 PD-1 抑制剂治疗前后。 |
| `GSE232525` | 2 | 晚期结肠癌患者 FOLFOX-bevacizumab 治疗前后。 |
| `GSE118056` | 4 | Merkel 细胞癌免疫治疗晚期耐药，多材料小规模场景。 |

测试集文件只保存运行和人工复核所需的小型元数据，不复制历史全量缓存内容。

## 5. 测试与验收

### 5.1 自动测试

- 完整表仍严格使用现有 35 列及顺序。
- 窄表严格使用上述 28 列及顺序。
- 完整表与窄表数据行数一致。
- 任一窄表单元格等于同一结果行、同名完整表字段的值。
- 第二批清单恰好包含 10 个唯一 GSE。
- 第二批与第一批 5 个 GSE 的交集为空。
- 清单记录的 GSM 数量均处于 2–4。

### 5.2 回归验证

运行与输出相关的定向 pytest，再运行完整 `uv run pytest -q`。验收时确认现有 CLI 仍生成 `sample_info.csv`，并在同目录额外出现 `sample_info_narrow.csv`。

## 6. 兼容性与清理

此方案通过新增旁路产物实现临时需求，不改变原有主表消费者。临时窄表不再需要时，只需移除窄表列常量、额外写出逻辑及对应测试，不涉及回滚抽取模型或数据契约。
