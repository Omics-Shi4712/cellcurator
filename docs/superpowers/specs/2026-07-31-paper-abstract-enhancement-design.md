# 论文摘要增强关系字段抽取设计

> 状态：已批准待实施
>
> 更新时间：2026-07-31
>
> 依据：2026-07-31 与用户 brainstorm 逐项确认的设计决策

## 1. 背景与目标

当前样本信息抽取流程只使用 GEO 的 GSE/GSM 元数据。GEO 元数据信息量有限，关系字段（`Therapeutic regimen`、`Cancer subtype`、`Response group`、`Patient ID`）常因证据不足而输出 `unknown`。而每个 GSE 都关联 1~N 篇论文（`Series_pubmed_id`），论文摘要包含队列设计、干预方案、癌种、疗效等关系字段所需信息，当前完全未被抽取流程使用。

本轮目标：

1. 引入已有 `pubmed_cache.json` 中的论文摘要作为补充数据源；
2. 通过新增的论文压缩任务，把摘要压缩为简报；
3. 简报只作为关系字段任务的补充证据，提升关系字段生成质量；
4. 保持其他任务的证据边界不变。

## 2. 范围边界

### 2.1 范围内

- 新增 `compress_paper_evidence` 论文压缩任务（自由文本简报）；
- 改造 `extract_design_relationships` 关系字段任务（Prompt 增加论文简报证据段，上下文增加 `paper_briefs`）；
- `ExtractionInputs` 加载 `pubmed_cache.json`；
- 抽取阶段摘要缺失时的警告与跳过。

### 2.2 范围外（明确不做）

- 不修改 `extract_gsm_facts` 单 GSM 局部事实任务（Age、Sampling time 等保持纯 GSM 证据）；
- 不引入 PMC 全文（二期）；
- 不新增输出字段、不扩展 35 列契约；
- 不修改设计发现与成员分配任务；
- 抽取阶段不发起网络请求。

## 3. 整体架构

```text
                    ┌───────────────────────────────────────────┐
                    │              现有流程（不变）                 │
  gse_cache.json ──►│  discover_experiment_designs  设计发现      │
  gsm_cache.json ──►│  assign_gsms_to_designs       成员分配      │
                    └──────────────┬────────────────────────────┘
                                   │  design + member_gsms
                                   ▼
                    ┌───────────────────────────────┐
                    │ extract_design_relationships  │ ◄── 改造
                    │ (关系字段: 治疗/癌种/疗效)     │     Prompt 拼入简报
                    └───────────────────────────────┘
                                   ▲
                                   │  paper_briefs (新增数据流)
                    ┌───────────────────────────────┐
                    │ compress_paper_evidence       │ ◄── 新增任务
                    │ (论文压缩, 100~300 字简报)     │
                    └───────────────────────────────┘
                                   ▲
                    pubmed_cache.json (已有摘要, 0~N 篇)
```

核心思路：论文摘要信息量大但噪音高，先让独立任务压成干净简报，只作为关系字段任务的补充证据，不改变其它任务的证据边界。

## 4. 新增任务：`compress_paper_evidence`

### 4.1 任务定义

| 项 | 设计 |
|---|---|
| 任务名 | `compress_paper_evidence` |
| 输入 | 单篇论文：title + abstract + journal + year（来自 `pubmed_cache.json`） |
| 输出模型 | `PaperBrief`：`paper_id: str` + `brief: str`（100~300 字自由文本） |
| Token 预算 | 输入 ~8000（摘要超长截断前部），输出 ~600 |
| 粒度 | 逐篇压缩，每篇一次调用，entity_id = `"{gse}/{pmid}"` |
| 中英文 | 跟随 `--language`，zh 出中文简报、en 出英文简报 |

### 4.2 简报内容约束（写入 Prompt）

简报只保留关系字段需要的信息，明确要求包含：

1. **队列设计**——患者群 / 动物模型 / 细胞系，研究类型（如「转移性非小细胞肺癌队列」）；
2. **干预方案**——治疗药物、剂量、途径、周期（对应 `Therapeutic regimen`、`Administration dosage`）；
3. **癌种**——规范癌种名（对应 `Cancer subtype`）；
4. **疗效**——响应率、PFS/OS 等（对应 `Response group`）；
5. **可识别的对象编号**——如 Patient 1/2/3 的映射（对应 `Patient ID`）；
6. **明确排除**——不写测序技术、平台、批次等 GSM 级细节。

Prompt 明确：简报只描述论文级别的事实；凡摘要未明确提到的字段不补全、不推测。

## 5. 改造：`extract_design_relationships`

### 5.1 上下文增加 `paper_briefs`

关系字段任务上下文增加：

```python
relation_base_context = {
    "gse": context,
    "design": {...},
    "paper_briefs": paper_briefs,      # ← 新增, 0~N 份
}
```

### 5.2 Prompt 增加「论文简报」证据段（zh/en 各一段）

在 `relationship_prompt` 的「任务」段后插入：

> **论文简报**：本任务附带当前数据集关联论文的压缩简报。简报仅提供队列级背景，用于帮助理解治疗方案、癌种、疗效的规范写法，以及识别患者编号规律。
> 使用边界：
> 1. 简报信息必须与当前 GSM 或设计证据一致才能使用；冲突时以当前 GSM 为准；
> 2. 简报说「队列接受某治疗」不等于当前批次每个 GSM 都接受，仍须按各 GSM 自身证据逐条判断；
> 3. 简报不得用于推断具体 GSM 的 Patient ID（除非简报或设计明确给出编号映射）；
> 4. 无简报（0 篇论文）时，忽略本节，按原有规则处理。

### 5.3 现有约束全部保留

横向比较、一致性边界、Baseline 写 Control、不得按编号推断、不得无条件写给每个 GSM、数据源原始表达保留等现有约束一律不动，只在上面追加简报使用边界。

## 6. 数据流与 `pubmed_cache` 加载

### 6.1 输入加载

- `ExtractionInputs` 新增 `pubmed_cache: dict[str, dict]` 字段；
- `load_extraction_inputs` 加载 `cache/pubmed_cache.json`；文件缺失 → 空 dict，不报错（老项目不更新 query 阶段也能跑抽取）；
- 现有 `gse_cache`/`gsm_cache` 加载逻辑不动。

### 6.2 论文收集（per GSE，在 Stage 1A 之前）

```python
pmids = gse_cache[gse].pubmed_ids                 # 0~N
papers = [pubmed_cache[p] for p in pmids
          if p in pubmed_cache and pubmed_cache[p].get("abstract")]
```

- 无 PMID / PMID 无摘要 → 该 GSE 的 `paper_briefs = []`，关系字段任务走现状。

### 6.3 压缩任务执行

- 调用粒度：逐篇，entity_id = `"{gse}/{pmid}"`；
- 缓存复用：现有 runner 内容寻址缓存——摘要不变重跑不重复调用；
- 失败降级：单篇压缩失败 → 跳过该篇、记录 warning，不阻断整个 GSE；
- 摘要长度：压缩任务输入预算 ~8000 token；超出截断前部。

### 6.4 注入关系字段任务

- `relation_base_context` 增加 `paper_briefs`；
- 0 篇 → 空列表 → Prompt 的「论文简报」段显示无简报，行为与现状完全一致。

### 6.5 两个压缩任务并存

| 任务 | 输入 | 用途 |
|---|---|---|
| `compress_gsm_design_evidence`（现有） | GSM 设计证据 | 超长 GSE 的设计发现降载 |
| `compress_paper_evidence`（新增） | 论文摘要 | 关系字段的队列级背景 |

## 7. 论文简报缓存机制

### 7.1 缓存位置与文件

```text
<project>/output/.sample_info_work/v2/task_results/
└── compress_paper_evidence/
    └── {gse:pmid}/                          ← entity_id
        └── {sha256}.json                    ← 内容寻址
```

文件内容（沿用现有 runner 格式）：

```json
{
  "schema_version": "1",
  "task_name": "compress_paper_evidence",
  "source_metadata_hash": "<sha256>",
  "model_config": {},
  "raw_result": {"paper_id": "...", "brief": "100~300字简报"},
  "created_at": "..."
}
```

### 7.2 缓存身份

```text
identity = sha256( task + input + prompt + schema + model_config )
```

`input` 含摘要全文，因此：

- 摘要没变 → hash 不变 → 命中缓存，不再调 LLM；
- 摘要变了（上游重抓）→ hash 变 → 自动重算简报；
- 改了压缩 Prompt → hash 变 → 自动重算；
- 换了模型/温度 → hash 变 → 自动重算。

### 7.3 命中/失效路径

| 场景 | 行为 |
|---|---|
| 重跑同一 GSE，摘要未变 | 简报缓存命中，0 token 成本 |
| 新增 GSE / 新增 PMID | 新 entity_id，首次压缩 |
| 摘要内容更新 | hash 变，该篇重压 |
| 关系字段 Prompt 改动 | 简报缓存仍有效，但关系字段任务自身缓存失效 |

### 7.4 两层缓存分工

| 层 | 缓存 | 省什么 | 位置 |
|---|---|---|---|
| 原始摘要 | `pubmed_cache.json` | 省 NCBI 请求 | `cache/` |
| 压缩简报 | `task_results/compress_paper_evidence/` | 省 LLM token | `output/.sample_info_work/` |

### 7.5 一致性保障

- 只有通过 Schema 校验的结果才写缓存，异常响应不污染缓存；
- 缓存文件原子写入（临时文件 + `os.replace`），进程中断不留半份 JSON。

## 8. 摘要缺失处理

抽取阶段不联网。遇到「有 PMID 但摘要缺失」时：

1. 跳过该篇论文（不注入简报）；
2. 在执行报告 `execution_report.json` 中记录警告：`该 GSE 有 N 篇论文摘要缺失，请先运行 query 阶段补全`；
3. 不阻断整个 GSE 的抽取。

摘要缓存的生成由 query 阶段 `pubmed_downloader` 负责：从 GSE 缓存的 `pubmed_ids` 收集 PMID，只抓取未缓存的（增量更新）。

## 9. 验收计划

用 5 个 GSE 核验集做前后对比：

1. **基线**：先跑一遍当前版本（无摘要），记录关系字段输出；
2. **实现**：完成论文简报方案；
3. **重跑**：同一批 5 个 GSE，加摘要重跑；
4. **对比**：逐字段对比关系字段的 unknown 比例与正确率。

重点字段：`Therapeutic regimen`、`Cancer subtype`、`Response group`、`Patient ID`。

验收标准：

- 关系字段 unknown 比例下降；
- 正确率不下降（简报未引入错误信息）；
- 若某字段提升不明显，记录原因（如摘要本身信息不足）。

## 10. 风险与对策

| 风险 | 说明 | 对策 |
|---|---|---|
| 摘要信息不足 | 部分论文摘要不含治疗细节/疗效 | 验收时单独记录，不勉强提升 |
| 队列级 → GSM 映射难 | 简报讲整个队列，逐 GSM 仍要判断 | Prompt 边界已约束，验收观察正确率 |
| token 成本上升 | 压缩任务 + 关系字段输入变大 | 简报限 300 字；压缩任务 8000 token 预算 |
| 现有缓存失效 | 关系字段 Prompt 改变 → 旧缓存作废重跑 | 预期行为，验收时就是全量重跑 |

## 11. 影响文件（预计）

| 文件 | 改动 |
|---|---|
| `extraction/inputs.py` | `ExtractionInputs` 增加 `pubmed_cache`；加载 `pubmed_cache.json` |
| `extraction/models.py` | 新增 `PaperBrief` 输出模型 |
| `extraction/prompts.py` | 新增 `paper_compression_prompt`；`relationship_prompt` 增加简报证据段（zh/en） |
| `extraction/tasks.py` | 注册 `compress_paper_evidence` 任务 |
| `extraction/pipeline.py` | 论文收集、压缩执行、`relation_base_context` 注入简报 |
| `extraction/validation.py` | 新增简报结构校验（如需） |
| `docs/sample_info_v2_design.md` | 补充数据源说明 |
