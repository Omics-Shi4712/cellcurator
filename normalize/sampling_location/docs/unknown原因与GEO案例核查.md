# Sampling location 为 unknown 的原因与真值表案例核查

## 核查范围与案例选择

本报告案例均从 `baseline/20261208_baseline/GT/1208/GT_overlap.tsv` 中选择，并按 `Sample ID` 与来源抽取表 `gpt4.1.xlsx` 关联；表中真值类别直接取自真值表 `Sampling location category`。GEO 页面于 2026-12-09 回查。文档只讨论真值表中的样本，不再用真值表之外的 GSM 作为例子。

真值表共 935 行，类别分布为 Blood 462、Tumor 275、Bone marrow 178、Ascites/Pleural fluid 20。能同时匹配到“location 或 category 抽取为 unknown”的唯一 GSM 后，样本数与原先六种 unknown 原因并不均衡：可找到 3 个左右的真值表案例的分类只有部分；缩写/模型标签类没有匹配案例，冲突类只有 1 个，材料/部位完全缺失类只有 1 个。因此下文按实际可用数量展示，不从真值表外补案例，也不把同一条记录重复凑数。

项目抽取规则参考 CellCurator `scct-sample-info-v5`：当前 GSM 的明确证据优先；`Sampling location` 记录最具体实际采样部位，category 记录粗粒度材料类型；不得仅由癌种反推。PBMC/PBMCs 明确出现时可归为 Peripheral blood。GEO 研究级的 GSE 背景不能自动替代 GSM 样本级证据。

**真值类别不等于 GEO 文本是否充分。** 真值表可以记录经整理后确认的粗分类；GEO GSM 页面本身仍可能没有相同粒度的信息。出现抽取与真值差异时，本文并列展示，不将真值回填进抽取列。

## 当前流程如何定义癌种

CellCurator v5 将癌种拆成“来源原文”和“规范癌种”两个字段：`Cancer subtype recorded in the data source` 保留当前实验单位/患者在数据源中明确写出的诊断、病理类型或临床亚型；`Cancer subtype` 在同一证据明确支持时规范表达该诊断，证据不足时写带原因的 unknown。不得由研究标题、药物适应证或外部常识补全。`Primary or Metastatic` 也只记录来源明确说明的状态，不能从 location、分期或 advanced 推断转移。

因此，一个词可以同时提供癌种证据和样本材料线索，但字段含义仍不同。例如 `melanoma` 可支持癌种 `melanoma`，也可说明样本是 melanoma tumor material；它没有说明取自皮肤、淋巴结还是其他位置。`Basal cell carcinoma tumor`、`HNSCC tumor` 同样可支持癌种与肿瘤材料类别，但不自动给出具体器官/解剖取材部位。

本次案例表新增癌种字段后可见：抽取结果能在多例 location unknown 的样本中正确抽出癌种，如 basal cell carcinoma、melanoma、NSCLC、triple-negative breast cancer。此类样本主要是**解剖 location 未定**，并非癌种未知。另一方面，GT 中 `Sampling location` 直接出现 `Melanoma`、`Tumor`，说明当前真值字段也把病理/肿瘤类别当作 location 值使用；这种命名会让“部位”和“癌种/肿瘤材料”边界混在一起。后续比较时应同时看 location、category、Cancer subtype，不能仅凭 location 字符串判定癌种字段抽取失败。

## Sampling location 定义与 unknown 处理建议

**Sampling location 记录当前 GSM 中实际送测样本的来源部位或材料。** 若来源明确写出解剖部位，记录具体部位，如 Breast、Lung 或 lymph node。若只写 Tumor、Melanoma、Basal cell carcinoma tumor 等肿瘤诊断或病理标签，不把它们当作解剖部位；但当这些描述明确指向当前送测材料时，可据此将 `Sampling location category` 标为 `Tumor`。具体解剖部位仍未说明时，`Sampling location` 填 `unknown`。

**注意缩写识别。** 遇到 PBL、BM、PB 等缩写，应先查当前 GSM、关联 GSE 或其样本说明中是否给出明确全称或定义。只有在证据能确认缩写含义及其对应的当前样本时，才按展开后的来源分类；不能仅凭外部常识扩写含义。PBMC/PBMCs 及其明确全称可按项目规则归为 `Peripheral blood`。

**GSE 信息可作为补充来源。** 当前 GSM 未写清来源时，可以查关联 GSE 的样本表、整体设计、系列说明及其链接的论文或补充材料。只有当补充信息能明确对应到当前 GSM、患者或实验设计时，才用于补充判定；记录所用证据来自 GSM 还是 GSE/论文。GSE 中只描述研究总体或其他样本的信息，不能直接下推到当前 GSM。

类别依据当前实际送测材料判断：明确为肿瘤组织、肿瘤活检或转移灶的归为 `Tumor`；血液、骨髓、腹水/胸腔积液及体外培养材料按各自类别归类。患者患癌、`Cancer subtype` 已知或存在 `Patient ID`，本身都不能证明当前样本是肿瘤组织。细胞系、类器官等体外培养材料仍归 `Cell/tissue culture`，即使它们来自患者肿瘤。

如果来源描述之间存在冲突，先核实哪条描述对应当前 GSM 的实际送测材料；无法消解时，对不能确定的字段保留 `unknown`。`Sampling location` 与 `Sampling location category` 分开判断：解剖部位未知时，category 仍可根据明确的材料证据填写。

## 按原问题类型核查

### 1. 缩写或笼统模型标签，无法定位样本来源

在当前真值表与抽取表交集中，没有找到可确认属于原报告此类、且 location/category 为 unknown 的 GSM。原报告中的 PBL、GEMM 示例不在此次选用的真值表案例集合内，因此不在此列真值。旧报告把这些样本作为全量抽取表例子是本次发现的选例错误。

### 2. 仅有疾病或细胞类型，缺少采样材料

以下 3 个真值表样本在 GEO 的 GSM 记录中只给出基底细胞癌肿瘤或其细胞群，未明确身体部位。真值表 category 均为 `Tumor`，表明粗粒度肿瘤类别可确定；具体解剖 location 仍缺失。

| GSM / GSE | GEO GSM 信息与部位证据 | 抽取 `Sampling location` | 抽取 `Sampling location category` | 真值 category | 抽取癌种原文 | 抽取 Cancer subtype | 真值 Cancer subtype |
|---|---|---|---|---|---|---|---|
| [GSM3511743](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM3511743) / GSE123813 | `source_name` 为 “Basal cell carinoma tumor”；未写解剖部位。 | `unknown: this GSM specifies a basal cell carcinoma tumor but no anatomical sampling site` | `Tumor tissue` | `Tumor` | Basal cell carinoma tumor | Basal cell carcinoma (BCC) | Basal cell carcinoma |
| [GSM3511754](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM3511754) / GSE123813 | `source_name` 同为基底细胞癌肿瘤；标题标注 post、细胞类型 CD45+ CD3+，这些是时间/处理后细胞信息，不是部位。 | `unknown: source_name states only 'Basal cell carinoma tumor' with no anatomical sampling site specified` | `Tumor tissue` | `Tumor` | Basal cell carinoma tumor | Basal cell carcinoma | Basal cell carcinoma |
| [GSM3511758](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM3511758) / GSE123813 | `source_name` 为基底细胞癌肿瘤，characteristics 给出细胞群；没有解剖位置。 | `unknown: no anatomical sampling site is provided; source_name only states Basal cell carinoma tumor` | `Tumor tissue` | `Tumor` | Basal cell carinoma tumor | Basal cell carcinoma | Basal cell carcinoma |

**原因判断：** location 的 unknown 是合理的，因为疾病/肿瘤名称没有说明取自哪个器官或皮肤部位。category 已抽为 `Tumor tissue`，且与真值 category `Tumor` 一致；这组样本不是 category 抽取失败。

### 3. 未提供采样部位或材料

在交集中仅找到 1 个符合此类的案例，不能凑成 3 个。GSM7180338 的 GEO characteristics 写 tissue melanoma，实验流程写 FNA（细针穿刺），因此实际材料并非完全没有描述；缺的是明确的解剖取样部位。

| GSM / GSE | GEO GSM 信息与部位证据 | 抽取 `Sampling location` | 抽取 `Sampling location category` | 真值 category | 抽取癌种原文 | 抽取 Cancer subtype | 真值 Cancer subtype |
|---|---|---|---|---|---|---|---|
| [GSM7180338](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7180338) / GSE229908 | `source_name`、`tissue` 均为 melanoma，流程提到 FNA，但未标明穿刺部位。 | `unknown: only 'FNA' (fine needle aspirate) is mentioned, but the anatomical site is not specified` | `Other biological material` | `Tumor` | melanoma | melanoma | Melanoma |

**原因判断：** location unknown 可由缺少具体解剖位置解释；但 category 抽成 `Other biological material` 与真值 `Tumor` 不一致。GEO 的 melanoma tissue 已足以支持粗粒度肿瘤类别，抽取时可能过度强调 FNA 取材方式，未保留肿瘤组织属性。

### 4. 有器官/组织名，但肿瘤属性或具体材料不明

以下 3 个 GSM 都写 `Breast`，GEO disease state 为三阴性乳腺癌，实验流程说明核心针活检并进行肿瘤组织解离。真值表的 category 均为 `Tumor`。这说明粗分类有真值支持，但 GEO 的 `Breast` 字段本身更像器官/组织标签，具体样本状态需结合流程判断。

| GSM / GSE | GEO GSM 信息与部位证据 | 抽取 `Sampling location` | 抽取 `Sampling location category` | 真值 category | 抽取癌种原文 | 抽取 Cancer subtype | 真值 Cancer subtype |
|---|---|---|---|---|---|---|---|
| [GSM7872833](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7872833) / GSE246613 | `tissue: Breast`；TNBC core needle biopsies，后续富集 CD45+ 细胞并保留 CD45− 部分。 | `unknown: the tissue is given as 'Breast', but the most specific sampling site (e.g., tumor site) is not explicitly stated` | `Tumor tissue` | `Tumor` | Triple-receptor negative breast cancer | Triple-receptor negative breast cancer | Triple-receptor negative breast cancer |
| [GSM7872824](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7872824) / GSE246613 | `tissue: Breast`，TNBC；方法写核心针肿瘤活检、解离及 CD45 富集。 | `unknown: the tissue is specified only as 'Breast' without a more specific anatomical sampling site (e.g., tumor, lymph node)` | `unknown: the tissue is 'Breast' but material category (tumor vs. non-tumor) is not specified` | `Tumor` | Triple-receptor negative breast cancer | Triple-receptor negative breast cancer | Triple-receptor negative breast cancer |
| [GSM7872890](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7872890) / GSE246613 | `tissue: Breast`、TNBC；处理方案同为核心针肿瘤活检。 | `unknown: Only 'Breast' is given; no specific site such as tumor is provided` | `Tumor tissue` | `Tumor` | Triple-receptor negative breast cancer | Triple-receptor negative breast cancer | Triple-receptor negative breast cancer |

**原因判断：** location 抽取把“器官/组织”与“具体取材部位”要求混在一起，导致 `Breast` 被置 unknown。category 方面 GSM7872824 仍为 unknown；结合 GSM 自身方法中明确的 tumor biopsy，类别可判为 Tumor tissue，说明字段证据未充分整合。其余两例 category 与真值一致。

### 5. 信息冲突或混合来源

真值表交集中只有 1 条此类记录。GSM5444629 的 GEO 文件名/描述暗示 blood T cell，但 GEO 提取流程写 fresh tumour biopsies；真值表将其 location 记录为 `LN metastasis`、category 为 `Tumor`。

| GSM / GSE | GEO GSM 信息与冲突 | 抽取 `Sampling location` | 抽取 `Sampling location category` | 真值 category | 抽取癌种原文 | 抽取 Cancer subtype | 真值 Cancer subtype |
|---|---|---|---|---|---|---|---|
| [GSM5444629](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM5444629) / GSE179994 | `description` 文件名为 `P019.blood.post.Tcell...`；protocol 描述新鲜肿瘤活检和单细胞建库，指向不一致。 | `unknown: description filename says 'blood', but the extract protocol describes fresh tumour biopsy, so the actual sampling site is ambiguous` | `unknown: same conflicting metadata prevents unambiguous assignment between Peripheral blood and Tumor tissue` | `Tumor` | non-small-cell lung cancer | non-small-cell lung cancer | Lung non-small cell carcinoma |

**原因判断：** 只看 GSM 页面时，文件名与实验流程冲突，unknown 是避免强行择一的保守输出。GT 进一步给出的 `LN metastasis` 可以确定 category 为 Tumor，但这不能证明模型当时获得了真值表中的额外定位信息。对该记录应追踪真值来源/论文样本表，解释 GT 如何确定淋巴结转移灶。

### 6. 材料描述笼统，无法确定单一类别

下列 3 个 GSM 在 GEO 页面中都未给具体器官位置，只描述 melanoma 或 fresh tumour biopsy。真值表 location 分别记为 `Melanoma`（前两例）和 `Left lung tumour`（第三例），category 均为 `Tumor`；GT location 的具体程度并不相同。

| GSM / GSE | GEO GSM 信息与部位证据 | 抽取 `Sampling location` | 抽取 `Sampling location category` | 真值 category | 抽取癌种原文 | 抽取 Cancer subtype | 真值 Cancer subtype |
|---|---|---|---|---|---|---|---|
| [GSM7180337](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7180337) / GSE229908 | GSM 写 `tissue: melanoma`、FNA samples，未写身体部位；真值表 location 为 `Melanoma`。 | `unknown: The metadata specifies tissue as melanoma but does not provide an explicit anatomical site.` | `Tumor tissue` | `Tumor` | melanoma | melanoma | Melanoma |
| [GSM7180340](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7180340) / GSE229908 | GSM 写 melanoma 与 FNA samples，未写身体部位；真值表 location 为 `Melanoma`。 | `unknown: the tissue is described as 'melanoma' without a specific anatomical site` | `Tumor tissue` | `Tumor` | melanoma | melanoma | Melanoma |
| [GSM5444640](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM5444640) / GSE179994 | GSM protocol 写 fresh tumour biopsies，但该记录未标注部位；真值表 location 为 `Left lung tumour`。 | `unknown: no anatomic sampling site is specified; only fresh tumour biopsy is supplied` | `Tumor tissue` | `Tumor` | non-small-cell lung cancer | NSCLC (non-small-cell lung cancer) | Lung non-small cell carcinoma |

**原因判断：** 若按 GEO GSM 页面作为唯一抽取上下文，具体 location 的 unknown 有证据边界上的合理性；category `Tumor tissue` 已正确。真值表里的 location 比 GEO GSM 页面更细，可能来自额外的论文/样本注释资料，不能据此直接判定模型漏读了 GSM 字段。若希望比较此类抽取，应把真值来源中可用的样本级注释也纳入输入并标明来源。

## 代码层面的 unknown 机制

1. 事实抽取 prompt 要求单 GSM 证据、最具体实际采样部位和不按癌种推断；证据不足时输出 unknown。location 与 category 是不同字段：部位可未知而 category 已知，反之亦然。
2. 本地 `sampling_location_mapper.py` 对 `Sampling location category` 以 `unknown` 开头的值直接跳过 API，原样写成 unknown；映射阶段不读取 GEO，也不会修复上游 unknown。
3. 因此，表中的抽取 location/category 是事实抽取阶段的结果；`Sampling location category mapped` 只是将 category 粗分类。真值 category 应独立展示，不能用 mapped 值替代。
4. GEO 页面的文件名、GSM characteristics、description 和 extract protocol 可能互有冲突；仅凭最终工作簿无法确定当时模型输入包含了哪些字段。对“GEO 明明有证据但抽取为 unknown”的案例，须再检查实际请求上下文，才能判定是字段未传入还是模型漏读。

## 结论与复核建议

- 本版所有示例均来自真值表；没有在真值表交集内的原报告案例已删除。
- 处理 unknown 时先判断是 location 缺失、category 缺失，还是两者都缺；癌种能支持肿瘤诊断或肿瘤材料类别，但不自动给出解剖部位。
- 对明确的肿瘤组织/活检/转移灶，category 可归 `Tumor`；患者癌种本身不足以把血液、正常组织或体外培养材料改为 Tumor。
- 有 Patient ID 的细胞系/类器官仍依据当前培养材料映射为 `Cell/tissue culture`；Patient ID 不能作为体内组织来源证据。
- GEO 证据冲突时先核实哪条信息对应当前 GSM 建库材料；冲突未解保留 unknown。GSM 证据不足时不从癌种或 GSE 总体背景反推。
- category 值需要重映射时，应保留原 category 和证据，另产出标准类别；不能让映射器把不确定值伪装成 `else` 或擅自修复。
- GSM7180338、GSM7872824 的 category 与 GT 不一致，适合按上述证据顺序复核；GSM5444629 还需追查 GT 中 `LN metastasis` 的样本级来源。

## 来源

- 真值表：`baseline/20261208_baseline/GT/1208/GT_overlap.tsv`。
- 抽取表：`baseline/20261201_baseline/data/sampling_location/方案三：openai大语言模型api调用/gpt4.1.xlsx`。
- GEO GSM 链接见各案例；CellCurator v5 规则：[extraction/prompts.py](https://github.com/Omics-Shi4712/cellcurator/blob/scct-sample-info-v5/extraction/prompts.py)、[field spec](https://github.com/Omics-Shi4712/cellcurator/blob/scct-sample-info-v5/docs/sample_info_v2_field_spec.md)。
