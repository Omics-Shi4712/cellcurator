# 主表逐格人工复核评估设计（cell audit）

> 状态：已确认，待实现
>
> 日期：2026-08-05
>
> 前置：`docs/deepeval-local-judge/2026-08-02-deepeval-local-judge-design.md`（现有 4 任务评估）、`docs/sample_info_v2_design.md`（35 列主表契约）

## 1. 背景与目标

现有 DeepEval LLM Judge 按任务评估，一个 case 覆盖整个任务的输出：

| 任务 | 评估粒度 | 覆盖的最终主表内容 |
|---|---|---|
| `discover_experiment_designs` | 1 case/GSE，评整个 `designs[]` | `Experiment design`、`EMT relevance`（设计级） |
| `assign_gsms_to_designs` | 1 case/GSE | 无主表单元格（只影响成员归属） |
| `extract_design_relationships` | 1 case/(GSE,设计)，评整批 `records[]` | 关系 14 列（GSM 级） |
| `extract_gsm_facts` | 1 case/GSM，9 字段打包一个分 | facts 9 列（GSM 级） |

问题：一个关系批次最多 10 GSM × 14 列 = 140 个单元格，只有一个分数；一个 facts case 的 9 个字段也只有一个分数。某个单元格出错会被同批其他单元格的平均淹没，**最终主表（35 列 × N 行）这个交付物的逐格质量没有被直接评估**。

本设计新增一套**逐格（cell-level）人工复核评估**：

- **核心用途**：生成人工复核清单，挑出主表中可疑的格子给人看。不追求绝对打分准确，容忍误报（人反正还要看一遍）。
- **只抓两类毛病**：证据不支持/幻觉、unknown 滥用。不做跨 GSM 一致性检查和规范换写检查。
- **与现有评估并存**：现有 4 任务评估保留，服务于版本回归对比；逐格评估服务于人工复核。两种用途不同，不互相替代。

## 2. 评估对象与粒度

评估范围 = 主表 23 个模型抽取列 + 2 个设计级列。确定性列（`Sample ID`、`Source dataset`、`Source`、`Reference(Pubmed ID)`、`Platform`、`Species`、`Experiment design ID`）和固定空列（`scCT-DB dataset ID`、`Therapeutic regimen ID`、`DOID of cancer subtype`、`Pediatric oncology`）不评。

| 块 | 列 | 粒度 | 调用方式 |
|---|---|---|---|
| 关系 14 列 | `Patient ID` ~ `Response group category` | GSM 级 | 每行一次调用，14 格出 verdict |
| facts 9 列 | `Sampling time` ~ `Sequencing method` | GSM 级 | 同一行调用里 9 格出 verdict |
| 设计 2 列 | `Experiment design`、`EMT relevance` | 设计级 | 每 include 设计一次小调用，2 格出 verdict |

约定：

1. 「一行」= (Source dataset, Experiment design ID, Sample ID)。一个 GSM 属于多个共享 Baseline 设计时在主表有多个行，每个都各评一次（证据含各自设计上下文）。
2. 设计级 2 列的 verdict 记在设计实体上，人工复核按设计折叠展示，不逐行重复。
3. 调用总数 ≈ 主表行数 + include 设计数。5-GSE 测试集 ≈ 14 行 + 若干设计。

## 3. 证据切片（修复「评估输入不够」）

逐格 judge 的输入按**证据边界显式分片**，而不是整坨证据塞入：

```text
输入 = 行身份 (Source dataset + Experiment design ID + Sample ID)
       ├─ 设计级上下文: 该设计的 experiment_design / intervention_arm /
       │                time_relationship / status    ← 供关系格对照
       ├─ facts 证据切片: 该 GSM card 的 FACT_FIELDS 白名单字段
       │                (source/description/extract_protocol/data_processing/
       │                 molecule/library_source/library_selection/library_strategy)
       ├─ 关系证据切片: 同 GSM card + 设计上下文 + 论文简报(若有)
       └─ 候选值: 23 格的值, 每格标列名
```

关键点：**每格知道自己的证据是哪一片**（facts 格只看 facts 切片，关系格看关系切片）。这是对现有「证据 + 候选整坨丢给评委」的根本修复——不是加料，而是把料精确分到格。

## 4. 每格 verdict 判据与 schema

每格只认三类问题，其余一律 pass：

| issue | 触发条件 | 例子 |
|---|---|---|
| `unsupported`（幻觉） | 格子写了具体值，但该格证据切片里找不到支撑；或值与证据冲突 | GSM 只说 blood，`Sampling location` 写 `Lung tumor` |
| `should_be_unknown` | 证据不足/该 GSM 未记录，却写了具体值（而非 `unknown: 原因`） | 未记录分选，`Cell sorting` 写 `No sorting` |
| `should_have_value` | 证据明确支撑某个值，却写了 `unknown: 原因` | GSM 描述明确写 `10x Genomics`，`Technology` 却 unknown |

判定原则（与现有 rubric 一致）：只依据切片证据、不用外部知识；证据不足时格子应当 `unknown: 具体原因`，不能靠猜填值。

一个格最多标一个主 issue：既无证据又是具体值时归 `unsupported`（更严重），保证复核清单每格一个标记。

每格 verdict schema：

```json
{
  "cell": "Sampling time",
  "verdict": "pass" | "flag",
  "issue": "unsupported" | "should_be_unknown" | "should_have_value" | null,
  "evidence_source": "gsm_facts" | "design_relationship" | "design_level",
  "reason": "该 GSM 的 source 字段仅描述...未提及采样时间点，值 'Day 7' 无证据支撑"
}
```

行级汇总：一行 23 格判完后，任一格 flag 则该行 flag；`needs_human_review` 直接看是否有 flag 格。

## 5. 调用结构与确定性兜底

- **行级调用**：每行一次结构化 judge 调用，LLM 返回 23 格 verdict 数组。校验 verdict 数组必须覆盖全部 23 格；缺失或解析失败 → 该行标 `uncertain`（整行需人工看）。
- **设计级调用**：每 include 设计一次小调用，2 格 verdict。
- **确定性兜底（不走 LLM）**：某格值本身是空串 → 直接 flag；某格值以 `unknown` 开头但没有非空原因 → 直接 flag（现有 `_unknown_without_reason` 逻辑可复用）。兜底命中的格子不进入 LLM 判据，省成本且更稳。

复用 `DeepEvalEvaluator` 的 LLM 适配层（`OpenAICompatibleDeepEvalLLM`、`serialize_evaluation_value`），但**不采用 GEval/Faithfulness 综合分**——直接走结构化 verdict + 确定性兜底。

## 6. 落盘布局

沿用 `.sample_info_work/v2/`：

```text
output/.sample_info_work/v2/cell_audit/
├── rows/<gse>/<design_id>/<gsm>.json     # 每行逐格 verdict + 证据切片快照
├── designs/<gse>/<design_id>.json        # 设计级 2 格 verdict
├── report.json                           # flag 格清单, 按 GSE/设计/行分组, 带 reason 与证据切片路径
└── summary.md                            # GSE 维度统计 (flag 格数/行数/每格类型分布)
```

`report.json` 即人工复核清单主体。

## 7. 实现方案

不硬改现有 4 任务路径，新增 `extraction/cell_audit.py` 模块：

1. 新增逐格 judge 的 prompt（中英双语）与 verdict schema（Pydantic 模型）。
2. 新增证据切片构造器：从主表行 + GSE/GSM 缓存还原 facts 切片、关系切片、设计上下文。
3. 新增行级/设计级 judge 调用与 verdict 校验（必须全覆盖 23 格）。
4. 复用 `serialize_evaluation_value`、`DeepEvalEvaluator` 的 LLM 适配与 `_unknown_without_reason`。
5. 新增报告生成：`report.json` + `summary.md`。

CLI：在 `evaluate_sample_info.py` 增加 `--audit-table` 模式，吃主表 CSV + GSE/GSM 缓存 → 产出 `cell_audit` 清单。

## 8. 测试与验收

1. 5-GSE 测试集能生成行级/设计级 verdict 且逐格全覆盖（23 格 + 2 格）。
2. 确定性兜底：空串直接 flag；`unknown` 无原因直接 flag。
3. verdict 数组缺失字段 → 该行 `uncertain`，不静默降级为 pass。
4. 人工抽查：已知错误的格子（如未记录分选却写 `No sorting`）被标 `should_be_unknown`。
5. 现有 4 任务评估和主表生成流程不受影响，现有测试全部通过。
6. `--audit-table` 不写正式 CSV、不改主表。

## 9. 不在本轮范围

- 跨 GSM 一致性检查（同一患者 Patient ID 写法一致、治疗方案规范写法统一等）。
- 规范换写检查（缩写展开、时间表达结构规范化）。
- 用逐格 verdict 做自动化质量门禁或阻断发布。
- 人工标注集、准确率/召回率计算。
- 修改现有 4 任务评估的判级或 rubric。
