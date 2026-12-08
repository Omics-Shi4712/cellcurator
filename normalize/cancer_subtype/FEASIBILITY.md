# 癌种轴（Cancer type axis）独立抽取与 DOID 规范化 —— 可行性分析

- 文档版本：v1（2026-11-09）
- 分析对象：`/gpfs/hybrid/zzh/work/GEO/v5/cellcurator` 的 step2 产出，取 `data_projects/v5_1109` 实测
- 参考方案：`/gpfs/hybrid/zzh/work/GEO/normalize/cancer_subtype/docs/`
- 本文所有数字均为在 `data_projects/v5_1109/output/sample_info.csv`（5413 行、247 个 GSE、607 个不同的 `Cancer subtype` 值）与 `code/doid.obo`（release `2026-10-29`，14939 个 Term）上实测所得，非估计值

---

## 1. 结论摘要

**总判断：可行。** 但可行性的关键不在「LLM 能否写对癌种名」，而在**分层设计**：把 LLM 限制在「读证据、拆修饰语、给候选标准名」这一步，把「选 DOID、判疾病类别」交给确定性的本体代码。

四个问题的直接回答：

| 问题 | 结论 | 依据（实测） |
|---|---|---|
| Cancer subtype 规整能否用 LLM + DOID API 完成？ | **能，但 API 不是关键，本地 OBO 才是。** 必须「LLM 出候选名 + 代码查本体」两段式，不能「LLM 直接写 DOID」 | 本地 OBO 精确匹配已覆盖非 unknown 行的 68.7%；DOID API 对本地查不到的 10 个难例全部返回 0 条，因为它查的是同一个本体，**不带来召回增益** |
| 是否能借助 `doid.obo` 使疾病表达可映射？ | **可以，而且这是方案主体。** 本体不仅提供 label/synonym 做映射，还提供 `is_a` 层级做疾病分类 | 用 `DOID:162`（cancer）/`DOID:14566`（disease of cellular proliferation）两个祖先节点即可把映射结果分成 3 类，边界行为在 15 个手工样本上全部符合预期 |
| 还有什么疾病分类工具？ | 按优先级：DOID 层级（首选，零成本）→ MONDO/OLS4 交叉引用（补 DOID 缺失的颗粒度）→ OncoTree（癌种专用细分）→ scispaCy+UMLS / NegEx（非癌症疾病与否定检测） | 均已在本机验证连通（见 §5） |
| 现有代码能否复用？ | **大部分可复用**，`extraction/` 下的 tasks/models/config/llm 四个模块可直接拿来；DOID 部分直接复用 `cancer_subtype/code` | 见 §6 |

**必须先决策的一个契约冲突（见 §3.3）**：`Cancer subtype` 改成 5 个粗标签（癌症/肿瘤/其他疾病/健康/正常/unknown）后，它就**无法再承载 DOID**——所有「癌症」都只能映射到 `DOID:162`，`DOID of cancer subtype` 这一列会退化成几乎没有信息量的常量。文档给出的方案是：新增一个**内部**粒度数（normalized diagnosis term），DOID 与 Disease class 都从它派生，对外仍只输出用户要求的 6 列。

**实测基线（当前 step2 的实际状况）**：

- `DOID of cancer subtype` 列 **5413 行全为空**，即 DOID 映射在本流程中是全新工作，不涉及「修补旧映射」
- `Cancer subtype` 中 1253 行（23.1%）已经是 `unknown: ...`
- 剩下 4160 行里，仅靠精确匹配能吃下 68.7%，加上确定性回退可到 80.6%，剩 19.4% 需要 LLM 或人工

---

## 2. 目标与边界

### 2.1 目标

新增一个**独立于当前信息抽取流程**的癌种轴模块：输入与 step2 相同，输出一张 6 列的窄表，只做癌种，不触碰任何其他字段。

### 2.2 输出契约

| # | 列名 | 来源 | 说明 |
|---|---|---|---|
| 1 | `Source dataset` | step2 直通 | 即 GSE 编号，join key |
| 2 | `Sample ID` | step2 直通 | GSM，join key |
| 3 | `Original GSE ID` | step2 直通 | superseries 场景保留入口 GSE，join key |
| 4 | `Cancer subtype recorded in the data source` | step2 原值复制 | **保持原本提取方式，本模块只读不改** |
| 5 | `Cancer subtype` | 本模块产出 | **语义已变更**：只保留疾病大类，见 §3 |
| 6 | `Disease class` | 本模块产出 | 0–5 数字，见 §3.2 |
| 7 | `DOID of cancer subtype` | 本模块产出 | 由内部粒度数映射得到，见 §3.3 |

> 实际是 7 列：用户列的「6 个字段」中 `Source dataset`/`Sample ID`/`Original GSE ID` 是三个 join key；本文按 7 列实现，若要求严格 6 列可去掉 `Original GSE ID`。

### 2.3 明确不做

- 不改 `sample_info.csv`，不写回 step2 任何列
- 不重新抽取治疗、疗效、采样、细胞、技术等字段
- 不重新调用设计发现/GSM 分配（直接读现有产出）
- 不重新判 `Cancer subtype recorded in the data source`（直接读第 4 列）

---

## 3. 字段语义设计

### 3.1 `Cancer subtype`：粗标签词表

| 值 | 含义 | 判据 |
|---|---|---|
| `Cancer` | 恶性肿瘤/癌症 | 证据支持恶性诊断（carcinoma/leukemia/lymphoma/myeloma/sarcoma/glioma/melanoma…） |
| `Neoplasm` | 肿瘤（良性、原位、癌前、未定性） | 证据支持肿瘤性病变但不支持恶性（benign、in situ、adenoma、低级别上皮内瘤变…） |
| `Other disease` | 非肿瘤性疾病 | 炎症、化生、纤维化、自身免疫等 |
| `Healthy` | 明确健康供体/对照 | 证据明确写 healthy donor / normal control |
| `Normal` | 正常组织（常为癌旁） | 证据明确写 normal / adjacent non-tumor / paracancerous |
| `unknown: <具体原因>` | 无记录 | 证据中既无癌症、也无疾病类型或健康状况 |

**关键区分**：`Healthy` 与 `Normal` 在本设计里分列，因为数据源语义不同——`Healthy` 是「这个受试者没有病」，`Normal` 是「这个样本取自正常部位」。二者 `Disease class` 都是 4，但分开能保留信息，避免下游误把癌旁组织当成健康队列。

**必须处理的陷阱（已复现）**：直接用本体匹配会把否定句映射成「癌症」。实测有 **34 行** 的 `Cancer subtype` 含 `no cancer` / `non-cancer` / `benign` 等否定词，但最长子串匹配仍命中了 DOID 癌症节点；`nucleus`（取疾病核心词）回退里 **162 行中有 91 行**、`fuzzy` 回退里 **90 行中有 45 行** 属于含 `+`、`/`、`,`、`normal`、`no`、`unknown` 的复合或否定表达。这些行如果未经否定/复合判定直接映射，会产出**看似正常实则错误的癌症标签**，而且不会报错——这是本方案最大的静默错误来源。

因此 `Cancer subtype` 的产出**只能走「LLM 判定 + 代码校验」**，不能走「字符串匹配 → 标签」的单向管线。

### 3.2 `Disease class`：数字编码

| 值 | 含义 | 与本体的对应 |
|---|---|---|
| `1` | 癌症相关疾病 | DOID 祖先链含 `DOID:162`（cancer） |
| `2` | 肿瘤相关疾病 | DOID 祖先链含 `DOID:14566`（disease of cellular proliferation）但不含 `DOID:162` |
| `3` | 非以上两类的疾病 | 映射到 DOID 但两条祖先链都不含 |
| `4` | 正常/健康 | 无疾病，来自 `Healthy`/`Normal` 证据 |
| `5` | unknown | 无可用证据，或无法映射 |

**为什么用祖先链而不是关键词**：实测 15 个边界样本，祖先链判定全部正确，关键词判定会错：

| 样本 | DOID | 祖先链判定 | 关键词会怎么错 |
|---|---|---|---|
| myelodysplastic syndrome | `DOID:0050908` | **1**（父节点是 bone marrow cancer） | 名字里没有 "cancer"，会被判成 3 |
| ductal carcinoma in situ | `DOID:0060074` | **2**（父节点 breast carcinoma in situ） | 含 "carcinoma"，会被判成 1 |
| benign meningioma | `DOID:4587` | **2** | 含 "meningioma"，会被判成 1 |
| colorectal adenoma | `DOID:0050860` | **2** | 会被判成 1 或 3 |
| liver cirrhosis / inflammatory bowel disease / gastritis | `DOID:5082` / `DOID:0050589` / `DOID:4029` | **3** | — |

`Disease class` **必须由代码从 DOID 祖先链派生**，不允许模型自填：一旦模型自填，5 个标签与类别的对应就会漂移，且无法复现。

### 3.3 契约冲突与建议：DOID 的载体

用户要求 `Cancer subtype` 只保留粗标签，同时要求 `DOID of cancer subtype` 是「cancer subtype 映射到的 DOID」。这两条在信息上不相容：

- 「癌症」这个值对应 12,419 个 DOID 癌症节点，映射不到唯一 DOID
- 若强行映射，全表 1 类行都会得到 `DOID:162`，该列失去分析价值

**建议方案（推荐 A）**：

| 方案 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| **A（推荐）** | 增加**内部**中间列 `normalized_diagnosis`（粒度术语，如 `diffuse large B-cell lymphoma`），DOID 与 Disease class 由它派生；对外只输出 7 列 | DOID 保留颗粒度；`Disease class` 可复现；内部列可单独交付做审计 | 需向用户确认「内部列不入正式输出」 |
| B | `DOID of cancer subtype` 直接取自 `normalized_diagnosis` 的映射，粗标签只做聚合 | 与 A 等价，只是不落盘中间列 | 中间结果不可审计，出错难追 |
| C | 按用户字面执行，粗标签映射 DOID | 完全符合字面需求 | DOID 列退化为 `DOID:162`/`DOID:14566`/空，实际无用 |

**建议采用 A，并在正式输出中同时保留 B 的效果**：审核时看 `normalized_diagnosis`，交付只看 7 列。

---

## 4. 分层映射方案与实测效果

### 4.1 五层管线

```
输入：Cancer subtype recorded in the data source（step2 原值，只读）
  │
  ├─ L0  否定/健康检测（正则 + NegEx 规则）──────► Healthy / Normal
  │     命中 "no cancer|non-tumor|healthy|adjacent normal|benign"
  │     且无 "with cancer|harboring tumor" 反例
  │
  ├─ L1  确定性规范化 → 本地 doid.obo 精确匹配（name + EXACT synonym）
  │     · 括号互拆："Full name (ABBR)" ↔ "ABBR (Full name)"
  │     · 分隔符拆分：" - " ": " ";" " / " ", "
  │     唯一命中 → 直接取 DOID（tier: exact）
  │
  ├─ L2  确定性回退（仅在 L1 未命中时）
  │     · 缩写表（仅收录已确认的临床通用缩写）
  │     · 前缀修饰语剥离（relapsed/refractory/metastatic/unresectable/primary…）
  │     · 疾病核心词提取（取末尾「器官 + 疾病名词」）
  │     · 模糊匹配（difflib ≥ 0.88 且唯一命中）
  │
  ├─ L3  LLM 归一层（只对 L0–L2 仍无法定论的行）
  │     输入：原始记录值 + GSM 卡片 + GSE 上下文 + 该 GSE 已选候选 DOID 清单
  │     输出：{粗标签, 规范化术语候选, 是否可映射, 原因}
  │     约束：模型只写「术语名」，不得写 DOID
  │
  └─ L4  代码校验与分类（确定性）
        · 模型给的术语必须能在本地 OBO 命中，否则降级为 unknown
        · DOID → 祖先链 → Disease class
        · 与 L0–L2 结果冲突时，LLM 只可「降级」（cancer→neoplasm→other→unknown），
          不可「升级」（unknown→cancer 必须有 GSM/GSE 明文证据）
```

**L3 的输出禁止包含 DOID，是本方案最重要的安全约束。** 让模型直接产出 DOID 会带来无法校验的幻觉编号（形如 `DOID:9119` 但指向别的病）；而「模型给名字 → 代码查本体」的写法，任何越界名字都会在 L4 被拦住，最坏退化成 `unknown`，不会产生错误映射。

### 4.2 实测覆盖率（当前 607 个不同取值 / 5413 行）

| 层 | 行数 | 占全部行 | 占「非 unknown」行 | 不同取值数 | 可靠性 |
|---|---:|---:|---:|---:|---|
| L1 exact | 2858 | 52.8% | 68.7% | 189 | 高（精确 name/synonym） |
| L1 modifier_strip | 182 | 3.4% | 4.4% | 26 | 高（仅剥状态修饰语） |
| L1 abbrev_table | 49 | 0.9% | 1.2% | 3 | 高（白名单缩写） |
| L2 nucleus | 147 | 2.7% | 3.5% | 28 | **中**——30 个取值里 91 行含复合/否定，须复核 |
| L2 fuzzy | 90 | 1.7% | 2.2% | 15 | **中**——15 个取值里 45 行含复合/否定 |
| L0 healthy/normal | 25 | 0.5% | 0.6% | 4 | 高 |
| **小计（确定性可解）** | **3351** | **61.9%** | **80.6%** | **265** | |
| 未解 → 交 L3/L4 | 809 | 14.9% | 19.4% | 105 | 需 LLM |
| 输入已是 `unknown:` | 1253 | 23.1% | — | 237 | 见 §4.3 |

**解读**：确定性层能免费解决 80.6% 的非 unknown 行，且这 80.6% 完全不消耗 LLM 调用。剩下 19.4%（809 行 / 105 个取值）才是 LLM 的目标。**若跳过确定性层直接全量上 LLM，会浪费 3351 行的高置信匹配，并把精确匹配的确定性换成模型抖动。**

### 4.3 未解部分的构成（105 个取值，809 行）

前 10 个未解取值本身就是「本体粒度不足」而非「抽取错误」：

| 行数 | 值 | 性质 | 建议处理 |
|---:|---|---|---|
| 80 | `MMRd (mismatch repair-deficient) endometrial cancer` | 分子分型 + 器官 | 去修饰 → `endometrial cancer`（`DOID:1380`），分型信息另存 |
| 59+26+22+22+10 | `high-grade serous ovarian cancer (HGSOC)` 等 5 种写法 | **DOID 无此术语**（只有 `ovarian serous carcinoma` `DOID:0050933`） | 映射到 `ovarian serous carcinoma`，或经 MONDO 交叉引用 |
| 48 | `t(11;14) multiple myeloma` | 细胞遗传学亚型 | 去修饰 → `multiple myeloma`（`DOID:9538`） |
| 36+… | `BPDCN` | 罕见解缩写 | LLM 补全称后映射 |
| 22+18 | `Favorable Wilms Tumor` / `Anaplastic Wilms Tumor` | DOID 只有 `renal Wilms' tumor`（`DOID:5176`） | 映射到父术语，分级信息另存 |
| 17 | `CRPC (castration-resistant prostate cancer)` | 去修饰 → `prostate cancer` | 同 MMRd |
| 13 | `Lung brain metastasis` | 转移部位 + 原发 | 取原发 `lung cancer`；转移另存 |
| 10 | `gastric intestinal metaplasia` | **癌前病变，非癌症** | 判 `Neoplasm`（class 2）或 `Other disease` |
| 10 | `Relapsed myeloid disease after haploidentical HSCT` | 句子式描述 | LLM 归一 |
| 10 | `esophageal/gastroesophageal junction cancer` | 复合部位 | LLM 拆分或取主 |

**共同模式**：绝大多数未解不需要「更强的匹配器」，而需要「**把一个复合诊断拆成 主诊断 + 修饰语**」。这正是 LLM 擅长、规则不擅长的部分——也是 §1 中「LLM 职责定位」的依据。

### 4.4 输入已是 `unknown:` 的 1253 行怎么办

这 1253 行是本模块唯一需要**回到证据层**的部分。实测其 GSM 文本的可解性：

| 情形 | 行数 | 占比 | 处理建议 |
|---|---:|---:|---|
| GSM 文本明确写 healthy/normal/adjacent 等 | 219 | 17.5% | **可直接定量判为 `Healthy`/`Normal`**，无需 LLM |
| GSM 文本含可解析的 DOID 癌种 label | 222 | 17.7% | LLM 确认后映射（如 `patient with bladder cancer` → `bladder cancer`） |
| 仅 GSE 级上下文可解析 | 349 | 27.9% | **高风险，见下** |
| GSM 与 GSE 文本均无可解析 label | 435 | 34.7% | 维持 `unknown: <原因>` |

**重要反例：GSE 级回填会主动制造错误。** 实测 1253 个 unknown 行中，**296 行**的 GSM 文本明确写了**非癌病变**（`metaplasia`/`gastritis`/`adjacent`/`paracancerous`/`normal`）。典型是 `GSE3954949…` 这一组：GSE 标题含 `early gastric cancer`，但单个 GSM 是 `Chronic atrophic gastritis` 或 `Intestinal metaplasia`。若用 GSE 标题回填，会把这批癌前/炎症样本全部错标成胃癌。

**结论：GSE 级信息只能用于「缩小候选集」，不能用于「赋值」。** 每个 GSM 必须先过 L0 否定/非癌病变检测；一旦 GSM 自身文本指向非癌病变，GSE 上下文一律不得覆盖。

---

## 5. 工具评估：DOID API 与其他疾病分类资源

### 5.1 DOID REST API（`api.disease-ontology.org/v1`）实测

| 端点 | 状态 | 可用性 |
|---|---|---|
| `POST /terms/search?page=1&page_size=N`，body `{"data":{"names":[...]}}` | **200** | 可用，返回 `id/label/definition`，适合做候选召回 |
| `GET /terms/{DOID}` | **200** | 可用，返回 `parents`、`subsets`、`synonyms`、`alternate_ids`、`xrefs` |
| `GET /terms/label/{name}` | **200** | 可用，精确 label 查询 |
| `GET /terms/{DOID}/parents` | **502**（代理错误） | 不可靠，父节点须走 `/terms/{DOID}` 的 `parents` 字段 |
| `GET /ontology/search?q=...` | **404** | 不存在该端点 |
| 速率 | 连续约 10 次后 **429** | 必须限速 + 本地缓存 |

**关键判断：API 对本任务几乎没有召回增益。** 对本地精确匹配失败的 10 个难例做 API 精确搜索，返回全部为 `result_count: 0`：

```
high-grade serous ovarian cancer        n=0
MMRd endometrial cancer                 n=0
B/T-cell acute lymphoblastic leukemia   n=0
t(11;14) multiple myeloma               n=0
BPDCN                                   n=0
HPV-positive head and neck SCC          n=0
KIT-mutant acute myeloid leukemia       n=0
WHO grade II low-grade glioma           n=0
Favorable Wilms Tumor                   n=0
Anaplastic Wilms Tumor                  n=0
```

原因是结构性的：API 查的是同一份 DOID，本地 `doid.obo` 已经是 `2026-10-29` 版本。**API 不解决问题，只是把同一个本体放到网络上。** 其真正价值只有三点：

1. **版本校验**——确认本地 OBO 是否过期（本任务中本地版本已很新）
2. **`alternate_ids`/`xrefs` 对齐**——把旧 ID、合并 ID 归一到现行 ID
3. **人工兜底查询**——少量疑难值在线确认，避免维护脚本

因此：**本地 OBO 做主索引，API 做可选校验层，默认关闭。** 参考实现里 `ENABLE_REMOTE_SEARCH = False` 正是这个取舍，本模块沿用。

### 5.2 其他疾病分类与映射资源

| 资源 | 定位 | 能否补 DOID 的缺口 | 接入方式 | 建议 |
|---|---|---|---|---|
| **DOID 祖先层级**（`is_a`） | 疾病分类 | 不补词表，但**直接给出类别** | 解析本地 OBO | **首选**，零成本、零误判 |
| **MONDO / OLS4**（`ebi.ac.uk/ols4`，实测 200） | 跨本体统一，带 `obo_xref` 指向 DOID | **能**——MONDO 收 HGSOC 等 DOID 缺失的细分 | REST 或 `mondo.obo` 本地解析 | **次选**，用于「DOID 无此术语但确实需要细化」的约 145 行 |
| **OncoTree** | 癌种专用树（MSK） | 能，癌种颗粒度最细 | CSV/JSON | 若下游要「临床亚型」维度，比 DOID 更贴 |
| **NCIt** | NCI 词表，DOID 有 `NCIthesaurus` subset（4758 项） | 部分 | 本地 OBO 已含 subset 标记 | 不必单独接 |
| **MeSH** | 文献标引 | 部分，可用于 PMID 侧证据 | 本地 desc 文件 | 仅当需要论文级证据 |
| **scispaCy + UMLS linker** | 从自由文本抽疾病实体 | **能，且能补「非癌症疾病」** | `en_core_sci_sm` + `scispacy_linker` | 建议用于 `Other disease` 判定（cirrhosis/gastritis/IBD 等 DOID 癌症索引外内容） |
| **NegEx / negspacy** | 否定与不确定检测 | 不映射，但**能拦下 §3.1 的 34 行陷阱** | Python 包 | **建议引入**，规则版即可 |
| **oaklib / pronto / obonet** | 本体读写与祖先推理 | 不补词表 | Python 包 | 可选；纯 `re` 解析 OBO 已够（本方案即如此，无额外依赖） |
| **BioPortal Annotator** | 多本体实体识别 | 能 | REST，需 API key | 不推荐：需密钥、限速严、结果难复现 |

**推荐组合**：`DOID 本地 OBO（映射+分类）` + `MONDO 交叉引用（补缺）` + `NegEx 规则（防否定）`；DOID API 仅作校验，scispaCy 视 `Other disease` 的准确率是否达标再决定。

**为什么不用 LLM 直接做疾病分类**：分类只有 5 类，规则能 100% 复现，LLM 会带来不可复现的抖动。LLM 的价值在 §4.3 的「拆复合诊断」，不在「数 1–5」。

---

## 6. 可复用模块

### 6.1 从 `cellcurator/extraction/` 复用（可直接 import）

| 模块 | 复用内容 | 价值 |
|---|---|---|
| `extraction/config.py` | `load_config()`、`LLMSettings`、`ExecutionSettings` | LLM 连接与并发/重试参数统一，避免重复读 env |
| `extraction/llm.py` | `create_chat_model()` | LangChain 封装，关闭 SDK 内部重试 |
| `extraction/tasks.py` | `TaskSpec` / `TaskRegistry` / `StructuredTaskRunner` | **最有价值**：自带按 `(task, input, prompt, schema, model)` 哈希的磁盘缓存、原子写入、尝试记录，断点续跑免费获得 |
| `extraction/models.py` | `JsonModel`（`extra="ignore"`） | 与本项目一致的 Pydantic 风格 |
| `extraction/pipeline.py` | `card()`、`_metadata_text()`、`_joined_metadata()` | GSM 字段白名单与确定性文本拼接 |

### 6.2 从 `normalize/cancer_subtype/code/` 复用

| 文件 | 复用内容 | 注意 |
|---|---|---|
| `doid_local.py` | `DiseaseIndex`：解析 OBO、构建 cancer 子集索引、`lookup()` 精确匹配 | 直接用，但需扩展：暴露 `parents` 以支持祖先链分类（当前只保留 `terms`，`parents` 是局部变量，需小改） |
| `cancer_doid_mapping.py` | `normalize_text()`（NFKC 归一）、`extract_parentheses()`、`extract_modifiers()`、`preprocess_cancer_name()`、`split_composite_name()` | 文件 50 KB，**只取函数，不要整文件 import**——它带 Excel/SQLite/requests 依赖，会在无网环境失败 |
| `doid.obo` | 本体源文件 | 建议建 `release` 字段并把版本写进输出，便于复现 |

### 6.3 新增（不复用）

- `prompts_cancer.py`：癌种页归一提示词（中英双版，与 step2 的 `--language` 对齐）
- `negation.py`：否定/非癌病变检测规则
- `classify.py`：DOID → `Disease class` 祖先链分类
- `write_axis.py`：7 列窄表输出与 join key 校验

### 6.4 独立性保证

模块**只依赖**以下只读输入，不触发任何 step2 逻辑：

```
data_projects/<name>/
├── cache/gse_cache.json          # GSE 级上下文（title/summary/overall_design）
├── cache/gsm_cache.json          # GSM 级证据（title/source_name/characteristics）
└── output/sample_info.csv        # 取 4 个列：Source dataset / Sample ID /
                                  #   Original GSE ID / Cancer subtype recorded in the data source
```

输出写到**独立目录**（如 `output/cancer_axis/`），工作缓存写 `.cancer_axis_work/`，与 `.sample_info_work/` 完全隔离。可安全地与 step2 并行、重复运行。

---

## 7. LLM 调用规模与成本

### 7.1 调用单元设计

| 方案 | 调用数 | 说明 |
|---|---:|---|
| 逐行调用 | 5413 | 最贵，且同一 GSE 内高度重复 |
| **按 (GSE, 记录值) 分组** | **729** | **推荐**：实测 729 个不同的 (GSE, recorded) 组合，平均 7.4 行/组 |
| 按全局记录值分组 | 370 | 最省，但丢失 GSE 上下文，对歧义值不利 |

实测：step2 中 **134/247 个 GSE** 内部存在多个不同的 `Cancer subtype recorded in the data source`，说明组内不能强行统一——按 (GSE, 记录值) 分组是必要的最小单元。

进一步优化：L0–L2 已解的行**不进 LLM**（3351 行 / 265 个取值），真正需要 LLM 的是 809 行 / 105 个取值；加上 441 个「unknown 但 GSM 文本有标签」的行，合计约 **1250 行 / 300 组以内**。

### 7.2 成本量级

单次调用输入约 1.5–3 K tokens（记录值 + GSM 卡片 + GSE 摘要 + ≤20 个候选 DOID 的 label/definition/父节点），输出 < 500 tokens。300 次调用约 0.5–1 M tokens，相对于 step2 本身的调用量可忽略。

---

## 8. 风险与对策

| # | 风险 | 实测证据 | 对策 | 残余风险 |
|---|---|---|---|---|
| 1 | **否定/健康行被误标为癌症**（静默错误） | 34 行含否定词仍被最长子串匹配命中癌症节点 | L0 否定检测先行；且否定标记不可被 LLM 升级覆盖 | 低（规则可枚举） |
| 2 | **复合诊断只取到一部分** | `Lung adenocarcinoma + large cell neuroendocrine carcinoma` 被 nucleus 层映射为后者的 DOID | 复合模式（`+ / and ;`）不自动映射，强制走 LLM | 中 |
| 3 | **粗标签承载不了 DOID** | 同 §3.3 | 内部 `normalized_diagnosis` 中间列（方案 A） | 需用户确认 |
| 4 | **GSE 级回填出错** | 296/1253 unknown 行的 GSM 文本是非癌病变，而 GSE 标题是癌症 | GSM 证据优先；GSM 指向非癌病变时禁止 GSE 覆盖 | 低 |
| 5 | **DOID 粒度不足**（HGSOC、Wilms 分级等） | 约 145 行卡在本体缺术语 | 映射到父术语 + 修饰信息另存；或用 MONDO xref | 中 |
| 6 | **模型幻觉 DOID** | —（设计上防范） | 模型只出术语名，DOID 由代码查表得出 | 极低 |
| 7 | **API 限速/不可用** | 连续 10 次触发 429；`/parents` 端点 502 | 默认关闭远程；本地 OBO 为主 | 低 |
| 8 | **本体版本漂移** | 本地为 `2026-10-29` | 输出版本号；升级后重跑差异对比 | 低 |
| 9 | **`Cancer subtype recorded` 本身脏** | 1046 行该列以 `unknown:` 开头；70 行长度 >160 字符 | 只读不改；超长值截断进 prompt 但保留原文供审计 | 中 |

---

## 9. 建议实施路线

### Phase 0：契约确认（0.5 天，**阻塞项**）
1. 确认 §3.3 的 DOID 载体方案（A/B/C）
2. 确认 `Cancer subtype` 词表用中文（癌症/肿瘤/其他疾病/健康/正常）还是跟随 `--language en` 用英文
3. 确认 `Healthy` 与 `Normal` 是否合并（本方案建议分开，class 同为 4）

### Phase 1：确定性映射层（1–2 天，无 LLM）
- 落地 L0–L2 + DOID 祖先链分类
- 产出全表基线（预期：61.9% 行拿到 DOID，类别分布见 §4.2）
- **验收**：34 行否定样本零误标；`Cancer subtype` 与 `Disease class` 100% 自洽

### Phase 2：LLM 归一层（2 天）
- 提示词 + `StructuredTaskRunner` 缓存，只处理未解与 unknown 行
- **验收**：L3 输出的术语 100% 能在本地 OBO 命中（否则降级 unknown）；人工抽检 100 行准确率 ≥ 90%

### Phase 3：复核与交付（1 天）
- 输出 7 列窄表 + 内部 `normalized_diagnosis` + 决策轨迹（命中了哪一层、哪个 label）
- 输出类别分布与映射失败率报告

### 验收指标（建议）

| 指标 | 当前 | 目标 |
|---|---:|---:|
| `Cancer subtype` 非 unknown 比例 | 76.9% | ≥ 85% |
| 其中 `Disease class` ∈ {1,2,3,4} 可复现比例 | 0%（无该列） | 100% |
| `DOID of cancer subtype` 填充率 | 0% | ≥ 70%（不含合理空值） |
| 否定/健康行误标率 | — | 0 |
| 一个 GSE 内癌种自相矛盾的行数 | 未评估 | 0（同 GSE 同 recorded 值必须同结论） |

---

## 10. 待确认问题

1. **DOID 载体**：是否接受新增内部 `normalized_diagnosis` 中间列（§3.3 方案 A）？
2. **词表语言**：`Cancer subtype` 用中文标签，还是随 `--language` 切换？
3. **`Healthy`/`Normal`**：是否合并为一个值？
4. **映射粒度策略**：HGSOC 这类 DOID 缺失的细分，是映射到父术语（`ovarian serous carcinoma`）并保留修饰，还是留空 + 记原因？影响 ≥145 行。
5. **是否复用 `sample_info.csv` 之外的缓存**：本方案只用 4 列 + 两个 cache；若希望利用 step2 已缓存的 `compress_paper_evidence` 论文简报增强证据，需要额外读取 `.sample_info_work/v2/task_results/`（只读，可行，但增加耦合）。
6. **是否需要人工复核队列**：预估 ~200–300 行落在「确定性低置信」与「LLM 低置信」区间，是否输出复核清单。
