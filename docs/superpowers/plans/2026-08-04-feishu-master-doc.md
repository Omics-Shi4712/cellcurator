# 飞书主文档（样本信息抽取 · 版本迭代与数据管理）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在飞书原文件夹 `Ls4Cftf1UlamZ5dXoDlczRPgnfg` 中新建一篇自包含主文档，把散落的 3 篇旧文档（规则层 / v1 数据 / v2 数据）按「当前状态 + 版本时间线 + 版本详情内嵌数据表 + 现行规范 + 开放问题」结构化整合。

**Architecture:** 先准备数据素材（v1 CSV 导出、v2 表格转录、字段清单），用 Python 脚本把两张宽表生成 XML，再通过 `lark-cli docs +create` 建文档、`docs +update --command append` 逐节追加，每节用 `docs +fetch` 验证。流程图用 `<whiteboard type="mermaid">`，旧文档用 `<cite type="doc">` 引用。

**Tech Stack:** `lark-cli`（@larksuite/cli 1.0.78）、Python 3（标准库 csv）、飞书 Docx XML 语法。

## Global Constraints

- 正文中文；数据表保持原样（v1 中文 25 列、v2 英文 35 列）。
- 旧 3 篇文档**只读不改、不移动、不重命名**，由用户自行删除。
- 现行规范内容**不重复**，指向仓库 `docs/sample_info_v2_field_spec.md`（权威，已同步实现）。
- 待办统一聚合在「当前状态」卡片与「开放问题」节，不埋进历史版本。
- 目标文件夹 token：`Ls4Cftf1UlamZ5dXoDlczRPgnfg`。
- 旧文档 token：`JYgFduoQdoHcWCxffdNcJSDbnmg`（v2 评审）、`LHm4dZL1KokQuRx7jJhc4EzIntr`（v1 结果）、`K9P0dZIlXosSbmxnRUJcHbhQnEd`（字段定义与 Prompt）。
- v1 sheet：spreadsheet_token `P5TZsUUNAhyCNGtFeeXc53Ponze`，sheet-id `aDmcNr`，范围 `A1:Y12`。
- 所有 `docs` 写操作前需先读 `lark-cli skills read lark-doc`（及其中 xml / create / update / style 参考），遵循最新格式规则。

---

### Task 1: 准备数据素材

**Files:**
- Create: `master-doc-build/v1_table.csv`（v1 25 列数据，11 行样本）
- Create: `master-doc-build/v2_table.csv`（v2 35 列数据，14 行样本）
- Create: `master-doc-build/field_relation.csv`（35 列字段清单，来自仓库 `docs/sample_info_v2_field_spec.md` 第 3 节）

**Interfaces:**
- Produces: 三份 CSV 供 Task 2 的生成脚本读取。
  - v1 CSV 列序（25）：`Experiment design, Sample ID, Subject/Model ID, Intervention, Additional intervention information, Intervention type, Administration dosage, Cancer subtype recorded in the data source, Primary or Metastatic, Additional information about the cancer, Sampling time, Sampling location, Sampling location category, Sampling cell, Cell sorting, Number of cells in the sample, Source, Source dataset, Reference (PubMed ID), Technology, Species, Age, Sequencing method, EMT relevance, Experiment design ID`
  - v2 CSV 列序（35）：`scCT-DB dataset ID, Experiment design ID, Sample ID, Patient ID, Source dataset, Experiment design, Reference(Pubmed ID), Therapeutic regimen recorded in the data source, Therapeutic regimen, Therapeutic regimen ID, Additional information about the therapeutic regimen, Drug type, Administration dosage, Cancer subtype recorded in the data source, Cancer subtype, DOID of cancer subtype, Primary or Metastatic, Pediatric oncology, Additional information about the cancer, Sampling time, Sampling location, Sampling location category, Sampling cell, Cell sorting, Number of cells in the sample, Original response status, Response group, Response group category, Source, Technology, Platform, Species, Age, Sequencing method, EMT relevance`

- [ ] **Step 1: 创建工作目录并导出 v1 表**

```bash
mkdir -p master-doc-build
lark-cli sheets +csv-get --spreadsheet-token P5TZsUUNAhyCNGtFeeXc53Ponze --sheet-id aDmcNr --range A1:Y12 \
  --jq '.data.annotated_csv' > master-doc-build/v1_raw.txt
```

- [ ] **Step 2: 人工核对 v1_raw.txt 表头与 11 行数据，整理为干净 CSV**

v1_raw.txt 每行带 `[row=N]` 前缀，需去掉前缀、去掉转义引号，得到 `v1_table.csv`。核对：共 11 个样本行（GSM3239868/69/70、GSM4451499/1500/1501/1502、GSM4616298/99/300、GSM4716876/77/78/79），列数 25。

- [ ] **Step 3: 转录 v2 表为 CSV**

从 v2 评审文档（token `JYgFduoQdoHcWCxffdNcJSDbnmg`）已抓取的 35 列主表转录为 `v2_table.csv`。核对：14 行样本（GSM3239868/69/70、GSM4451499/1500/1501/1502、GSM4616298/99/300、GSM4716876/77/78/79），列数 35。注意 `scCT-DB dataset ID` 列全为空。

- [ ] **Step 4: 从仓库生成 35 列字段清单**

```bash
grep -E '^\| [0-9]+ \|' docs/sample_info_v2_field_spec.md \
  | sed -E 's/^\| ([0-9]+) \| `([^`]+)` \|.*/\1,\2/' > master-doc-build/field_relation.csv
```

- [ ] **Step 5: 校验三份 CSV 行数/列数**

```bash
python3 - <<'PY'
import csv
for f, er, ec in [("master-doc-build/v1_table.csv",11,25),
                  ("master-doc-build/v2_table.csv",14,35),
                  ("master-doc-build/field_relation.csv",35,2)]:
    rows=list(csv.reader(open(f)))
    assert len(rows)==er, (f, len(rows), er)
    assert len(rows[0])==ec, (f, len(rows[0]), ec)
    print("OK", f, len(rows), "rows", len(rows[0]), "cols")
PY
```

Expected: 三行 `OK`，行列数与预期一致。

- [ ] **Step 6: Commit**

```bash
git add master-doc-build/v1_table.csv master-doc-build/v2_table.csv master-doc-build/field_relation.csv
git commit -m "chore(sample-info): 准备飞书主文档数据素材"
```

> 注：`master-doc-build/` 为临时构建目录，主文档建成后按需删除或加入 `.gitignore`。

---

### Task 2: 编写 XML 生成脚本

**Files:**
- Create: `master-doc-build/gen_xml.py`

**Interfaces:**
- Consumes: Task 1 的 `v1_table.csv`、`v2_table.csv`、`field_relation.csv`。
- Produces: `master-doc-build/sections/{sec1..sec5}.xml`，每个文件是 `docs +update --command append` 可直接喂入的完整 XML 片段。

- [ ] **Step 1: 写脚本生成每节 XML**

脚本职责：
- `csv_to_table(csv_path, header_bg)` → 生成 `<table><thead><tr><th>…</th></tr></thead><tbody><tr><td>…</td></tr>…</tbody></table>`，单元格文本做 XML 转义（`&`→`&amp;`、`<`→`&lt;`、`>`→`&gt;`）。
- `sec1()`：流程图 + 定位 + 状态卡片（内容见 Task 3）。
- `sec2()`：版本时间线表（内容见 Task 4）。
- `sec3_v1()`：v1 详情（变更说明 + `csv_to_table(v1)` + 7.29 评审清单，见 Task 5）。
- `sec3_v2()`：v2 详情（本版提高 + `csv_to_table(v2)` + 评审 + 新增需求，见 Task 6）。
- `sec4()`：现行规范（35 列字段摘要表 `csv_to_table(field_relation)` + 仓库路径，见 Task 7）。
- `sec5()`：开放问题聚合（见 Task 7）。
- `main()`：把各节 XML 写入 `sections/sec{1..5}.xml`。

- [ ] **Step 2: 运行脚本并校验 XML 合法**

```bash
python3 master-doc-build/gen_xml.py
ls -la master-doc-build/sections/
# 抽查：sec3_v2.xml 应含 <table> 且 <tr> 数为 15（1 表头 + 14 行）
grep -c '<tr>' master-doc-build/sections/sec3_v2.xml
```

Expected: `sec3_v2.xml` 的 `<tr>` 计数为 15。

- [ ] **Step 3: Commit**

```bash
git add master-doc-build/gen_xml.py
git commit -m "chore(sample-info): 编写主文档 XML 生成脚本"
```

---

### Task 3: 创建主文档（标题 + ① 项目与当前状态）

**Files:**
- N/A（飞书 docx）

**Interfaces:**
- Produces: 新文档 token `DOC_TOKEN`（后续任务全部依赖它）。

- [ ] **Step 1: 读取创建/格式参考**

```bash
lark-cli skills read lark-doc references/lark-doc-create.md
lark-cli skills read lark-doc references/lark-doc-xml.md
```

- [ ] **Step 2: 创建文档并写入 ① 节（流程图 + 定位 + 状态卡片）**

`master-doc-build/sections/sec1.xml` 内容（含 `<title>` 放标题，mermaid 用白板块）：

```xml
<title>样本信息抽取 · 版本迭代与数据管理</title>
<h1>一、项目与当前状态</h1>
<h2>抽取流水线</h2>
<whiteboard type="mermaid">
flowchart LR
    A[GEO/PubMed 元数据] --> B[Stage 1 识别实验设计]
    B --> C[设计内 GSM 归组 抽取干预与疾病关系]
    C --> D[Stage 2 抽取单 GSM 样本字段]
    D --> E[确定性合并]
    E --> F[35 列 scCT-DB 对齐样本表]
</whiteboard>
<h2>当前状态</h2>
<callout emoji="📌">
<p><b>当前版本：</b>v2（35 列）　<b>最近评审：</b>2026-07-30　<b>数据规模：</b>5 GSE / 主表 14 行</p>
<p><b>待办：</b>4 条新增需求（Experiment design ID 长期固定 / Sampling location category 定义待定 / Sampling location 以原文为准 / 第二阶段抽取改通用性）</p>
<p><b>规范权威来源：</b>仓库 <code>docs/sample_info_v2_field_spec.md</code>（已同步实现）</p>
</callout>
```

```bash
lark-cli docs +create --parent-token Ls4Cftf1UlamZ5dXoDlczRPgnfg \
  --content @master-doc-build/sections/sec1.xml
```

- [ ] **Step 3: 记录返回的 token 并验证**

从返回 JSON 的 `data.document.document_id` 取 `DOC_TOKEN`，写入 `master-doc-build/doc_token.txt`。然后：

```bash
lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --scope outline --max-depth 2
```

Expected: 标题存在，含「一、项目与当前状态」「抽取流水线」「当前状态」三个标题。

- [ ] **Step 4: Commit（仅记录 token 文件，不提交飞书内容）**

```bash
git add master-doc-build/doc_token.txt
git commit -m "chore(sample-info): 创建飞书主文档并写入当前状态节"
```

---

### Task 4: 追加 ② 版本时间线

- [ ] **Step 1: 追加时间线表**

`sec2.xml` 内容：

```xml
<h1>二、版本时间线</h1>
<table>
<thead><tr><th>版本</th><th>日期</th><th>关键变更</th><th>列数</th><th>数据范围</th><th>状态</th></tr></thead>
<tbody>
<tr><td>v1</td><td>~07-29</td><td>首版小批量抽取</td><td>25</td><td>4 GSE / 11 行</td><td>已评审，多数意见 v2 吸收</td></tr>
<tr><td>v2</td><td>07-30</td><td>35 列字段对齐、批次抽取、降低误判、支持中英文</td><td>35</td><td>5 GSE / 14 行</td><td>已评审，4 条新增需求待定</td></tr>
<tr><td>v3</td><td>—</td><td>预留</td><td>—</td><td>—</td><td>—</td></tr>
</tbody>
</table>
```

```bash
lark-cli docs +update --doc "$(cat master-doc-build/doc_token.txt)" --command append --content @master-doc-build/sections/sec2.xml
```

- [ ] **Step 2: 验证**

```bash
lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --scope keyword --keyword "版本时间线"
```

Expected: 命中「二、版本时间线」，含 3 行版本。

---

### Task 5: 追加 ③ v1 版本详情

- [ ] **Step 1: 追加 v1 详情（变更说明 + 25 列数据表 + 7.29 评审）**

`sec3_v1.xml` 内容要点：

```xml
<h1>三、版本详情</h1>
<h2>v1（2026-07-29 前）</h2>
<h3>变更说明</h3>
<p>首版小批量抽取，输出 25 列中文样本表，覆盖 GSE116481、GSE147989、GSE155953，共 4 个实验设计 / 11 行。</p>
<h3>数据表（25 列 · 中文）</h3>
{ csv_to_table(v1_table.csv) }
<h3>7.29 评审意见</h3>
<ul>
<li>Technology 字段需标准化统一（相同 GSM 结果语义一致但写法不统一）</li>
<li>表头顺序调整；表述用英文</li>
<li>关注缺少的表头，与 scCT-DB 对齐；缺少 Platform</li>
<li>GSE155953 采样时间可能对不上，需确认治疗前/后配对方式</li>
<li>年龄：GSM 表格可能有，也可能在 PubMed 中</li>
<li>额外信息字段：缩写词后应带全称</li>
<li>Administration dosage 可能需要从 PubMed 提取</li>
<li>Sampling time 规范分类（治疗前/治疗后/Baseline）</li>
<li>Sampling location category 按癌症类型分类；Sampling location 取 GSM 最具体采样部位</li>
<li>Sampling cell 与 Cell sorting 概念需区分明确</li>
<li>Number of cells 可能需从测序文件获取（缺失较多）</li>
</ul>
<h3>结论</h3>
<p>上述意见大部分在 v2 中吸收（见 v2 详情），遗留问题见「五、开放问题」。</p>
```

`{ csv_to_table(...) }` 处由脚本 `gen_xml.py` 生成实际 `<table>` 插入。

```bash
lark-cli docs +update --doc "$(cat master-doc-build/doc_token.txt)" --command append --content @master-doc-build/sections/sec3_v1.xml
```

- [ ] **Step 2: 验证**

```bash
lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --scope keyword --keyword "v1（2026-07-29"
```

Expected: 命中 v1 详情，含 25 列数据表与评审清单。

---

### Task 6: 追加 ③ v2 版本详情

- [ ] **Step 1: 追加 v2 详情（变更说明 + 35 列数据表 + 评审 + 新增需求）**

`sec3_v2.xml` 内容要点：

```xml
<h2>v2（2026-07-30）</h2>
<h3>本版提高</h3>
<ul>
<li>字段对齐：表头统一 35 列，GSE/GSM ID 前置，名称对齐 scCT-DB，补充 Platform 表头</li>
<li>输出规范与校验：规范部分字段输出格式</li>
<li>批次抽取：同一实验设计内最多 10 个 GSM 联合抽取</li>
<li>降低误判：禁止无依据推断患者关系、治疗状态和时间点；证据不足输出 unknown: 具体原因</li>
<li>状态清晰：区分未分配 GSM 与已分配但未进入主表的 GSM</li>
<li>英文表述：支持中英文输出总表（下表为英文版）</li>
</ul>
<h3>数据表（35 列 · 英文）</h3>
{ csv_to_table(v2_table.csv) }
<p><b>注：</b>测试范围含 GSE168668，但主表未含其行（测试但未纳入主表）。</p>
<h3>7.30 评审</h3>
<blockquote>
<p><b>Technology 字段幻觉根因：</b>Technology 提示词把 10x Genomics Chromium 3' Gene Expression v3 这类含品牌名的完整写法列成「常用示例」，与「只依据提供元数据、不得用外部知识补全」总规则自相矛盾；模型见源文本与示例开头吻合，便用预训练知识补出品牌名（18 个 GSM 中 7 个受影响）。</p>
</blockquote>
<h3>新增需求</h3>
<ul>
<li>第二阶段的提取改成通用性</li>
<li>Experiment design ID 要长期固定</li>
<li>Sampling location category 定义可能要改（待定）</li>
<li>Sampling location 尽量以原文为准，先不做统一标准化</li>
</ul>
```

```bash
lark-cli docs +update --doc "$(cat master-doc-build/doc_token.txt)" --command append --content @master-doc-build/sections/sec3_v2.xml
```

- [ ] **Step 2: 验证**

```bash
lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --scope keyword --keyword "v2（2026-07-30"
```

Expected: 命中 v2 详情，含 35 列数据表、评审 blockquote、新增需求 4 条。

---

### Task 7: 追加 ④ 现行规范 + ⑤ 开放问题

- [ ] **Step 1: 追加 ④ 现行规范**

`sec4.xml` 内容要点：

```xml
<h1>四、现行规范（v2）</h1>
<p>权威来源：仓库 <code>docs/sample_info_v2_field_spec.md</code>（已同步到当前实现，2026-07-30 更新）。主文档不重复维护规范，以仓库为准。</p>
<h2>35 列字段顺序</h2>
{ csv_to_table(field_relation.csv) }
<h2>全局规则要点</h2>
<ul>
<li>模型只使用当前任务提供的 GEO 元数据，不使用外部知识</li>
<li>证据不足时填写 <code>unknown: 具体中文原因</code>，不写空/unknown/N/A</li>
<li>固定空列：scCT-DB dataset ID、Therapeutic regimen ID、DOID of cancer subtype、Pediatric oncology</li>
<li>Platform 确定性生成：platform_id + ": " + instrument_model</li>
</ul>
```

- [ ] **Step 2: 追加 ⑤ 开放问题与下一步**

```xml
<h1>五、开放问题与下一步</h1>
<h2>新增需求（待定）</h2>
<ul>
<li>第二阶段的提取改成通用性</li>
<li>Experiment design ID 长期固定</li>
<li>Sampling location category 定义待定</li>
<li>Sampling location 以原文为准，先不做统一标准化</li>
</ul>
<h2>评审遗留</h2>
<ul>
<li>Technology 字段幻觉修复（提示词与「禁外部知识」自相矛盾，需改写常用示例）</li>
<li>Sampling time 分类规范（Baseline 统一）</li>
<li>Number of cells 缺失较多，探索从测序文件获取</li>
</ul>
```

```bash
lark-cli docs +update --doc "$(cat master-doc-build/doc_token.txt)" --command append --content @master-doc-build/sections/sec4.xml
lark-cli docs +update --doc "$(cat master-doc-build/doc_token.txt)" --command append --content @master-doc-build/sections/sec5.xml
```

- [ ] **Step 3: 验证**

```bash
lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --scope outline --max-depth 3
```

Expected: 五个一级标题齐全（一至五），无重复。

- [ ] **Step 4: Commit**

```bash
git add master-doc-build/sections/
git commit -m "docs(sample-info): 生成飞书主文档各节内容"
```

---

### Task 8: 最终验证与交付

- [ ] **Step 1: 全文抓取核对**

```bash
lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --doc-format markdown > master-doc-build/final_check.md
```

人工核对要点：
- 标题「样本信息抽取 · 版本迭代与数据管理」正确；
- 流程图（mermaid）已渲染为图形而非代码；
- v1 表 25 列、v2 表 35 列，行数与 CSV 一致；
- 三张旧文档引用（`<cite type="doc">`）编辑器内核对链接可点；
- 五个章节编号连贯、无重复内容。

- [ ] **Step 2: 旧文档引用核对**

如执行时采用 `<cite type="doc">` 引用旧文档，需凭 token 核对可见性：
```bash
lark-cli drive meta batch_query 2>/dev/null || true
```
（或直接打开文档确认旧文档无权限问题。）

- [ ] **Step 3: 交付给用户**

```bash
echo "DOC_URL=$(lark-cli docs +fetch --doc "$(cat master-doc-build/doc_token.txt)" --jq '.data.document.url' 2>/dev/null)"
```

给用户主文档 URL，请其在飞书打开核对：表格宽度、流程图、链接、语言。确认后清理临时目录 `master-doc-build/`（或加 `.gitignore`）。

- [ ] **Step 4: Commit 收尾**

```bash
git add .gitignore 2>/dev/null || true
git commit -m "chore(sample-info): 主文档交付，归档构建产物" 2>/dev/null || echo "无变更可提交"
```

---

## Self-Review 记录

- **Spec 覆盖**：①状态卡片（Task 3）、流程图（Task 3）、②时间线（Task 4）、③v1/v2 详情+内嵌数据表（Task 5/6）、④现行规范（Task 7）、⑤开放问题（Task 7）、旧文档保留（Global Constraints）、待办聚合（Task 7）——全部覆盖。
- **占位符扫描**：无 TBD/TODO；`{ csv_to_table(...) }` 为脚本生成的明确占位，由 Task 2 脚本替换为实际 XML。
- **类型一致性**：`DOC_TOKEN` 在 Task 3 定义、Task 4-8 复用；三份 CSV 列序在 Task 1 与 Task 2 脚本一致。