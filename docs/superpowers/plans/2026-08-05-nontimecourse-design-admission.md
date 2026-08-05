# 非时序设计纳入主表 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让非时序（exclude）实验设计进入主表（5 个时序强相关字段填 `不适用-非时序`），新增 `Experiment design type` 标签列区分时序/非时序，并把 `Experiment design ID` 改为仅依赖 GSE + 成员集的长期固定值。

**Architecture:** 复用现有「设计发现 → GSM 分配 → 关系任务 → 单 GSM 事实 → merge」分阶段流水线。merge_rows 放宽准入（include + exclude），把 status 推导为标签列，并在合并后把 5 个时序字段统一覆盖为专用标记常量；`make_design_id` 去掉全部模型文本字段，只哈希 GSE 与成员集；cell_audit 通过标签列识别非时序行，把标记列确定性判为 pass。

**Tech Stack:** Python 3.11+ / pydantic v2 / LangGraph（现有流水线）/ pytest

## Global Constraints

- 主表 35 列 → 36 列，`Experiment design type` 位于第 7 列（紧接 `Experiment design`）。
- 专用标记常量：`NONTIMECOURSE_MARKER = "不适用-非时序"`。
- 5 个留空字段常量：`NONTIMECOURSE_BLANKED_COLUMNS = ("Sampling time", "Original response status", "Response group", "Response group category", "EMT relevance")`。
- `uncertain` 设计仍不进主表；`include` 设计行为不变（时序标签 + 全字段）。
- 稳定 ID 公式：`f"{gse_id}_D_{sha256(json({"gse_id", "members": sorted})[:8]}"`，格式与现状一致。
- 评测窄表也加 `Experiment design type`（28 → 29 列）。
- 提交信息用 Conventional Commits，description/body 中文。

---

### Task 1: 36 列契约 + 常量 + merge_rows 纳入 exclude

**Files:**
- Modify: `extraction/models.py:11-56`（SAMPLE_INFO_COLUMNS、SAMPLE_INFO_NARROW_COLUMNS、常量、DesignStatus 注释）
- Modify: `extraction/pipeline.py:20-32`（import 常量）与 `extraction/pipeline.py:514-564`（merge_rows）
- Modify: `tests/test_sample_info.py:35-62`（EXPECTED 列表）与 `:283-291`（原 merge 测试）

**Interfaces:**
- Consumes: 无（首个任务）。
- Produces: `NONTIMECOURSE_MARKER: str`、`NONTIMECOURSE_BLANKED_COLUMNS: tuple[str, ...]`（在 `extraction/models.py`）；`merge_rows` 输出 36 列行，exclude 设计 5 列为标记、标签列为 `非时序`。

- [ ] **Step 1: 写失败测试**

更新 `tests/test_sample_info.py` 的 EXPECTED 列表（插入第 7 列 / 追加窄表列）：

```python
EXPECTED_SAMPLE_INFO_COLUMNS = [
    "scCT-DB dataset ID", "Experiment design ID", "Sample ID", "Patient ID",
    "Source dataset", "Experiment design", "Experiment design type",
    "Therapeutic regimen recorded in the data source", "Therapeutic regimen",
    "Therapeutic regimen ID", "Additional information about the therapeutic regimen",
    "Drug type", "Administration dosage",
    "Cancer subtype recorded in the data source", "Cancer subtype",
    "DOID of cancer subtype", "Primary or Metastatic", "Pediatric oncology",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Number of cells in the sample", "Original response status", "Response group",
    "Response group category", "Source", "Reference(Pubmed ID)", "Technology",
    "Platform", "Species", "Age", "Sequencing method", "EMT relevance",
]

EXPECTED_SAMPLE_INFO_NARROW_COLUMNS = [
    "Sample ID", "Patient ID", "Source dataset", "Reference(Pubmed ID)",
    "Therapeutic regimen recorded in the data source",
    "Additional information about the therapeutic regimen",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Number of cells in the sample", "Source", "Technology", "Platform",
    "Therapeutic regimen", "Therapeutic regimen ID", "Drug type",
    "Administration dosage", "Cancer subtype", "DOID of cancer subtype",
    "Pediatric oncology", "Sampling location category", "Sampling cell",
    "Cell sorting", "Original response status", "Response group",
    "Response group category", "Experiment design type",
]
```

替换 `test_merge_never_writes_excluded_or_uncertain_designs`（第 283 行）为：

```python
def test_merge_admits_exclude_but_never_uncertain_designs(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    designs = [
        DesignResult({"status": "exclude", "experiment_design": "横断面设计",
                      "design_id": "GSE1_D_aaa11111", "emt_relevance": "No"}, ["GSM1"]),
        DesignResult({"status": "uncertain"}, ["GSM2"]),
    ]
    rows = merge_rows(inputs, {"GSE1": GSEResult("GSE1", designs=designs)}, {})
    assert [r["Sample ID"] for r in rows] == ["GSM1"]
    assert rows[0]["Experiment design type"] == "非时序"
    for column in (
        "Sampling time", "Original response status",
        "Response group", "Response group category", "EMT relevance",
    ):
        assert rows[0][column] == "不适用-非时序"
```

新增两个测试（追加到该文件）：

```python
def test_merge_include_design_gets_timecourse_tag(tmp_path):
    inputs = load_extraction_inputs(write_cache(tmp_path), ["GSE1"])
    design = DesignResult({"status": "include", "experiment_design": "时序设计",
                           "design_id": "GSE1_D_bbb22222", "emt_relevance": "No"}, ["GSM1"])
    rows = merge_rows(inputs, {"GSE1": GSEResult("GSE1", designs=[design])}, {})
    assert rows[0]["Experiment design type"] == "时序"
    assert rows[0]["Sampling time"].startswith("unknown:")  # include 设计不覆盖


def test_nontimecourse_constants_are_reserved():
    from extraction.models import NONTIMECOURSE_BLANKED_COLUMNS, NONTIMECOURSE_MARKER
    assert NONTIMECOURSE_MARKER == "不适用-非时序"
    assert set(NONTIMECOURSE_BLANKED_COLUMNS) == {
        "Sampling time", "Original response status",
        "Response group", "Response group category", "EMT relevance",
    }
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_sample_info.py -q -k "merge_admits or timecourse_tag or nontimecourse_constants or graph_writes" 2>&1 | tail -20`
Expected: FAIL —— `SAMPLE_INFO_COLUMNS == EXPECTED_SAMPLE_INFO_COLUMNS` 失败，且 merge 测试因 `rows == []` / 缺 `Experiment design type` 键失败。

- [ ] **Step 3: 实现契约与常量**

`extraction/models.py`：

```python
SAMPLE_INFO_COLUMNS = [
    "scCT-DB dataset ID", "Experiment design ID", "Sample ID", "Patient ID",
    "Source dataset", "Experiment design", "Experiment design type",
    "Therapeutic regimen recorded in the data source", "Therapeutic regimen",
    "Therapeutic regimen ID", "Additional information about the therapeutic regimen",
    "Drug type", "Administration dosage",
    "Cancer subtype recorded in the data source", "Cancer subtype",
    "DOID of cancer subtype", "Primary or Metastatic", "Pediatric oncology",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Sampling location category", "Sampling cell", "Cell sorting",
    "Number of cells in the sample", "Original response status", "Response group",
    "Response group category", "Source", "Reference(Pubmed ID)", "Technology",
    "Platform", "Species", "Age", "Sequencing method", "EMT relevance",
]

# 非时序（exclude）设计下时序强相关字段的统一标记与覆盖列。
NONTIMECOURSE_MARKER = "不适用-非时序"

NONTIMECOURSE_BLANKED_COLUMNS = (
    "Sampling time",
    "Original response status",
    "Response group",
    "Response group category",
    "EMT relevance",
)

SAMPLE_INFO_NARROW_COLUMNS = [
    "Sample ID", "Patient ID", "Source dataset", "Reference(Pubmed ID)",
    "Therapeutic regimen recorded in the data source",
    "Additional information about the therapeutic regimen",
    "Cancer subtype recorded in the data source", "Primary or Metastatic",
    "Additional information about the cancer", "Sampling time", "Sampling location",
    "Number of cells in the sample", "Source", "Technology", "Platform",
    "Therapeutic regimen", "Therapeutic regimen ID", "Drug type",
    "Administration dosage", "Cancer subtype", "DOID of cancer subtype",
    "Pediatric oncology", "Sampling location category", "Sampling cell",
    "Cell sorting", "Original response status", "Response group",
    "Response group category", "Experiment design type",
]
```

同时更新 `DesignStatus` 类 docstring（`extraction/models.py:50-55`）：

```python
class DesignStatus(StrEnum):
    """设计准入状态：include 时序、exclude 非时序进入主表；uncertain 不进入。"""

    INCLUDE = "include"
    EXCLUDE = "exclude"
    UNCERTAIN = "uncertain"
```

`extraction/pipeline.py` 顶部 import 追加：

```python
from extraction.models import (
    NONTIMECOURSE_BLANKED_COLUMNS,
    NONTIMECOURSE_MARKER,
)
```

- [ ] **Step 4: 实现 merge_rows**

把 `extraction/pipeline.py` 的 merge_rows（`def merge_rows` 至 return 之间）整体替换为：

```python
    rows = []
    for gse_id, result in gse_results.items():
        for item in result.designs:
            status = item.design.get("status")
            # include 时序设计与 exclude 非时序设计进入主表；uncertain 只进 GSE 简报。
            if status not in ("include", "exclude"):
                continue
            design_type = "时序" if status == "include" else "非时序"
            for gsm_id in item.members:
                # Stage 1 已纳入设计的 GSM 必须保留；单个任务失败或字段未知时使用 unknown 占位。
                fact_value = facts.get(gsm_id)
                fact = fact_value if isinstance(fact_value, GSMFacts) else GSMFacts.model_validate(_unknown_facts("GSM fact extraction failed" if language == "en" else "GSM事实抽取失败", language))
                relation = item.relations.get(gsm_id) or _unknown_relationship(gsm_id, "relationship task request failed" if language == "en" else "关系字段任务请求失败", language)
                metadata = inputs.gsm_cache[gsm_id]
                pubmed = _joined_metadata(inputs.gse_cache[gse_id].get("pubmed_ids"), "GEO did not provide a PubMed ID" if language == "en" else "GEO未提供PubMed ID")
                species = _joined_metadata(metadata.get("organism") or metadata.get("organism_ch1"), "current GSM has no species" if language == "en" else "当前GSM未提供物种")
                # 模型字段与确定性字段在此唯一汇合；固定空列只用于兼容 scCT-DB 契约。
                row = {
                    "scCT-DB dataset ID": "",
                    "Experiment design ID": item.design["design_id"],
                    **relation,
                    "Source dataset": gse_id,
                    "Experiment design": item.design["experiment_design"],
                    "Experiment design type": design_type,
                    "Therapeutic regimen ID": "",
                    "DOID of cancer subtype": "",
                    "Pediatric oncology": "",
                    **fact.model_dump(by_alias=True),
                    "Source": "GEO",
                    "Reference(Pubmed ID)": pubmed,
                    "Platform": _platform(metadata),
                    "Species": species,
                    "EMT relevance": item.design["emt_relevance"],
                }
                # 非时序设计下时序强相关字段标记为不适用，其余列照常抽取。
                if status == "exclude":
                    for column in NONTIMECOURSE_BLANKED_COLUMNS:
                        row[column] = NONTIMECOURSE_MARKER
                rows.append({key: str(row[key]).strip() for key in SAMPLE_INFO_COLUMNS})
    # 同一 GSM 可属于多个共享 Baseline 设计，因此唯一键必须包含 Experiment design ID。
    keys = [(r["Source dataset"], r["Experiment design ID"], r["Sample ID"]) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate final sample_info key")
    return sorted(rows, key=lambda r: (r["Source dataset"], r["Experiment design ID"], r["Sample ID"]))
```

- [ ] **Step 5: 运行测试确认通过**

Run: `uv run pytest tests/test_sample_info.py tests/test_cell_audit.py -q`
Expected: PASS（`test_graph_writes_full_and_narrow_csv` 依赖 EXPECTED 列表，同步后通过）。

- [ ] **Step 6: 提交**

```bash
git add extraction/models.py extraction/pipeline.py tests/test_sample_info.py
git commit -m "feat(sample-info): 主表扩为36列并纳入非时序设计

- 新增 Experiment design type 标签列（第7列），include→时序、exclude→非时序；
- merge_rows 准入放宽为 include+exclude，非时序设计 5 个时序强相关字段填「不适用-非时序」；
- 新增 NONTIMECOURSE_MARKER / NONTIMECOURSE_BLANKED_COLUMNS 常量。
"
```

---

### Task 2: Experiment design ID 长期固定

**Files:**
- Modify: `extraction/validation.py:61-77`（make_design_id）
- Modify: `tests/test_sample_info.py`（追加测试）

**Interfaces:**
- Consumes: `make_design_id(gse_id, design, gsm_ids) -> str`（签名不变）。
- Produces: 稳定 ID，仅由 gse_id 与排序成员集决定，与 design 文本字段无关。

- [ ] **Step 1: 写失败测试**

在 `tests/test_sample_info.py` 追加：

```python
def test_make_design_id_stable_across_model_text_changes():
    from extraction.models import ExperimentDesign
    from extraction.validation import make_design_id

    base = {
        "subject_model_scope": "A549", "intervention_arm": "Drug A",
        "time_relationship": "Baseline/24h", "pairing_description": "无配对",
        "experiment_design": "A549 细胞模型在 Drug A 干预前后采样。",
        "assignment_criteria": "A549 Drug A baseline/24h",
        "shared_baseline_criteria": "A549 baseline",
        "emt_relevance": "No", "status": "include", "status_reason": None,
    }
    d1 = ExperimentDesign(**base)
    d2 = ExperimentDesign(**{**base, "experiment_design": "完全不同的一句话",
                             "intervention_arm": "另一个表达方式"})
    assert make_design_id("GSE1", d1, ["GSM1", "GSM2"]) == make_design_id("GSE1", d2, ["GSM1", "GSM2"])


def test_make_design_id_changes_with_members_and_gse():
    from extraction.models import ExperimentDesign
    from extraction.validation import make_design_id

    design = ExperimentDesign(
        subject_model_scope="A549", intervention_arm="Drug A",
        time_relationship="Baseline/24h", pairing_description="无配对",
        experiment_design="A549 干预前后采样", assignment_criteria="A549",
        shared_baseline_criteria="baseline", emt_relevance="No",
        status="include", status_reason=None,
    )
    assert make_design_id("GSE1", design, ["GSM1"]) != make_design_id("GSE1", design, ["GSM1", "GSM2"])
    assert make_design_id("GSE1", design, ["GSM1"]) != make_design_id("GSE2", design, ["GSM1"])
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_sample_info.py -q -k "make_design_id"`
Expected: FAIL —— 模型文本不同的两个设计当前哈希不同。

- [ ] **Step 3: 实现**

替换 `extraction/validation.py:61-77` 的 `make_design_id` 为：

```python
def make_design_id(gse_id: str, design: ExperimentDesignBase, gsm_ids: Iterable[str]) -> str:
    """根据 GSE 与完整成员集合生成长期固定的设计 ID，不依赖模型生成的文本字段。"""
    definition = {
        "gse_id": gse_id,
        "members": sorted(set(gsm_ids)),
    }
    payload = json.dumps(definition, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode()
    return f"{gse_id}_D_{hashlib.sha256(payload).hexdigest()[:8]}"
```

`design` 参数保留（公共接口签名不变，仅不再参与哈希）。

- [ ] **Step 4: 运行测试确认通过**

Run: `uv run pytest tests/test_sample_info.py -q -k "make_design_id or merge_admits or timecourse_tag"`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add extraction/validation.py tests/test_sample_info.py
git commit -m "feat(sample-info): 设计ID改为仅由GSE与成员集决定

剔除 subject_model_scope、intervention_arm、experiment_design 等全部模型文本字段，
使 Experiment design ID 在 Prompt/模型版本变化下长期固定。
"
```

---

### Task 3: run_gse 对 exclude 设计执行关系任务

**Files:**
- Modify: `extraction/pipeline.py:397-399`（Stage 1C 准入条件）
- Modify: `extraction/prompts.py:106-113`（relationship_prompt 措辞）
- Modify: `tests/test_sample_info.py`（追加测试）

**Interfaces:**
- Consumes: Task 1 的 `NONTIMECOURSE_MARKER`、36 列契约。
- Produces: `run_gse` 对 include 与 exclude 设计都填充 `DesignResult.relations`；仅 uncertain 跳过。

- [ ] **Step 1: 写失败测试**

在 `tests/test_sample_info.py` 追加（放在 `FakeModel` 类定义之后）：

```python
class ExcludeFakeModel(FakeModel):
    def response(self, schema, prompt):
        if schema.__name__ == "DesignDiscoveryResult":
            return {"gse_summary": "横断面单时间点比较", "designs": [{
                "subject_model_scope": "A549", "intervention_arm": "Drug A",
                "time_relationship": "单时间点，无干预前后", "pairing_description": "无配对",
                "experiment_design": "A549 细胞模型单时间点横断面比较。",
                "assignment_criteria": "A549 横断面", "shared_baseline_criteria": "无基线",
                "status": "exclude", "status_reason": "所有组在同一阶段采样",
                "emt_relevance": "No"}]}
        return super().response(schema, prompt)


def test_run_gse_runs_relationship_for_exclude_design(tmp_path):
    cache = write_cache(tmp_path)
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = ExcludeFakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    relation_prompts = [prompt for name, prompt in model.calls if name == "RelationshipResult"]
    assert relation_prompts, "exclude 设计也应执行关系字段任务"
    rows = result["rows"]
    assert len(rows) == 2
    assert rows[0]["Experiment design type"] == "非时序"
    assert rows[0]["Patient ID"] == "A549"           # 关系字段照常抽取
    assert rows[0]["Sampling time"] == "不适用-非时序"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_sample_info.py -q -k "run_gse_runs_relationship_for_exclude"`
Expected: FAIL —— 当前 `run_gse` 对 exclude 设计直接 continue，`relation_prompts` 为空。

- [ ] **Step 3: 实现 run_gse**

`extraction/pipeline.py:397-399`，把：

```python
            if design["status"] != "include":
                out.designs.append(DesignResult({**design, "design_id": design_id}, ids))
                continue
```

改为：

```python
            if design["status"] == "uncertain":
                out.designs.append(DesignResult({**design, "design_id": design_id}, ids))
                continue
```

（include 与 exclude 设计随后都会走到关系字段抽取分支。）

- [ ] **Step 4: 实现 relationship_prompt 措辞**

`extraction/prompts.py:111`，把：

```python
任务：结合当前 include 设计，为当前批次 GSM 联合抽取关系字段，每个输入 GSM 必须正好返回一条记录。
```

改为：

```python
任务：结合当前设计（时序 include 或非时序 exclude），为当前批次 GSM 联合抽取关系字段，每个输入 GSM 必须正好返回一条记录。
```

英文版 `relationship_prompt_en` 相应把 `Task: using the current include design` 改为 `Task: using the current design (time-course include or non-time-course exclude)`。

- [ ] **Step 5: 运行测试确认通过**

Run: `uv run pytest tests/test_sample_info.py -q -k "run_gse or relationship_prompt"`
Expected: PASS（含既有 `test_relationship_prompt_mentions_paper_briefs`）。

- [ ] **Step 6: 提交**

```bash
git add extraction/pipeline.py extraction/prompts.py tests/test_sample_info.py
git commit -m "feat(sample-info): exclude非时序设计也执行关系字段任务

仅 uncertain 跳过关系抽取；exclude 设计的 Patient ID/治疗/癌种等可存字段照常抽取，
5 个时序字段在合并阶段由 Task 1 覆盖为标记。
"
```

---

### Task 4: discovery prompt 的 status 语义更新

**Files:**
- Modify: `extraction/prompts.py:86`（discovery_prompt status 行）
- Modify: `extraction/prompts.py:263-274` 与 `:322-334`（discover_experiment_designs judge 描述）
- Modify: `tests/test_sample_info.py`（追加测试）

**Interfaces:**
- Consumes: 无。
- Produces: 语义更新的 discovery prompt 文本；judge 描述同步。

- [ ] **Step 1: 写失败测试**

在 `tests/test_sample_info.py` 追加：

```python
def test_discovery_prompt_explains_exclude_still_enters_main_table():
    discovery = build_registry().get("discover_experiment_designs")
    prompt = discovery.prompt_builder({"gse": {}, "gsms": []})
    assert "exclude 表示非时序/横断面设计" in prompt
    assert "不适用-非时序" in prompt
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_sample_info.py -q -k "discovery_prompt_explains"`
Expected: FAIL —— 当前 prompt 无该表述。

- [ ] **Step 3: 实现 discovery_prompt**

`extraction/prompts.py:86`，把：

```python
- status：流程路由字段，必须填写 include、exclude 或 uncertain。include 表示满足当前时序主表准入条件，exclude 表示明确不满足，uncertain 表示证据不足。
```

改为：

```python
- status：流程路由字段，必须填写 include、exclude 或 uncertain。include 表示时序设计（干预轴上采样阶段 ≥ 2），进入主表且字段完整；exclude 表示非时序/横断面设计（所有组在同一阶段采样），仍进入主表，但 Sampling time、Original response status、Response group、Response group category 与 EMT relevance 标记为「不适用-非时序」；uncertain 表示证据不足，不进入主表。
```

（分类判据——同一干预轴上采样阶段 ≥ 2 才 include、单阶段横断面 exclude——保持不变。）

- [ ] **Step 4: 更新 judge 描述**

`extraction/prompts.py` zh judge `discover_experiment_designs` 的描述末尾追加：

```python
            "exclude 非时序设计仍进入主表，但其时序/疗效字段应标记为不适用。"
```

en judge 对应描述末尾追加：

```python
            "Exclude non-time-course designs still enter the main table, but their time/response fields should be marked not-applicable. "
```

- [ ] **Step 5: 运行测试确认通过**

Run: `uv run pytest tests/test_sample_info.py -q -k "discovery_prompt_explains or prompts_define"`
Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add extraction/prompts.py tests/test_sample_info.py
git commit -m "feat(sample-info): 设计发现prompt明确exclude非时序设计仍进主表

仅更新 status 语义描述与 judge 提示，分类判据不变。
"
```

---

### Task 5: cell_audit 识别非时序行并放行标记列

**Files:**
- Modify: `extraction/cell_audit.py:15`（import）、`:92-110`（deterministic_cell_verdict）、`:113-137`（row_audit_context）、`:140-155`（design_audit_context）
- Modify: `tests/test_cell_audit.py`（追加测试）

**Interfaces:**
- Consumes: `NONTIMECOURSE_MARKER`（Task 1）；行内 `Experiment design type` 列。
- Produces: `deterministic_cell_verdict` 对标记值返回确定性 pass；行/设计审计上下文 status 由标签列推导。

- [ ] **Step 1: 写失败测试**

在 `tests/test_cell_audit.py` 追加：

```python
def test_deterministic_nontimecourse_marker_is_pass():
    from extraction.models import NONTIMECOURSE_MARKER
    hit = deterministic_cell_verdict("Sampling time", NONTIMECOURSE_MARKER)
    assert hit is not None
    assert hit.verdict.verdict == "pass"
    assert hit.deterministic


def test_row_audit_context_reflects_nontimecourse_status():
    context = row_audit_context(_row(**{"Experiment design type": "非时序"}), _inputs())
    assert context["design_context"]["status"] == "exclude"
    assert context["relationship_evidence"]["design_context"]["status"] == "exclude"


def test_row_audit_nontimecourse_marker_cells_pass_without_llm():
    row = _row(**{"Experiment design type": "非时序"})
    marker = "不适用-非时序"
    row["Sampling time"] = marker
    row["Original response status"] = marker
    row["Response group"] = marker
    row["Response group category"] = marker
    expected_llm = [c for c in ROW_EVALUATED_COLUMNS
                    if c not in ("Sampling time", "Original response status",
                                 "Response group", "Response group category")]
    llm = FakeAuditLLM(cells=[[_pass_verdict(c) for c in expected_llm]])
    audit = run_row_audit(row, _inputs(), llm)
    assert audit.status == "pass"
    assert audit.missing_cells == []
    marker_cells = [c for c in audit.cells if c.verdict.cell in (
        "Sampling time", "Original response status", "Response group",
        "Response group category")]
    assert marker_cells
    assert all(c.deterministic and c.verdict.verdict == "pass" for c in marker_cells)


def test_design_audit_nontimecourse_emt_marker_is_pass():
    from extraction.models import NONTIMECOURSE_MARKER
    rows = [_row(**{"Experiment design type": "非时序",
                    "EMT relevance": NONTIMECOURSE_MARKER})]
    llm = FakeAuditLLM(cells=[[_pass_verdict("Experiment design")]])
    audit = run_design_audit("GSE1", "GSE1_D1", rows, _inputs(), llm)
    assert audit.status == "pass"
    emt = next(c for c in audit.cells if c.verdict.cell == "EMT relevance")
    assert emt.deterministic and emt.verdict.verdict == "pass"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_cell_audit.py -q -k "nontimecourse or marker"`
Expected: FAIL —— 标记值当前落入 LLM 判定、status 硬编码 include。

- [ ] **Step 3: 实现 deterministic_cell_verdict**

`extraction/cell_audit.py:15`，把 import 改为：

```python
from extraction.models import SAMPLE_INFO_COLUMNS, SAMPLE_INFO_NARROW_COLUMNS, NONTIMECOURSE_MARKER
```

`extraction/cell_audit.py:92-110`，在 `deterministic_cell_verdict` 函数体开头插入：

```python
    if value == NONTIMECOURSE_MARKER:
        return AuditedCell(CellVerdict(
            cell=column, verdict="pass",
            evidence_source=_evidence_source(column),
            reason="非时序设计下该时序/疗效字段标记为不适用",
        ), deterministic=True)
```

- [ ] **Step 4: 实现上下文 status 推导**

新增模块级辅助函数（放在 `row_audit_context` 之前）：

```python
def _design_status(row: dict[str, str]) -> str:
    """按行内 Experiment design type 列推导设计状态；缺省按时序 include。"""
    return "exclude" if row.get("Experiment design type") == "非时序" else "include"
```

`row_audit_context` 内两处 `"status": "include"`（design_context 与 relationship_evidence.design_context）改为 `"status": _design_status(row)`。

`design_audit_context` 内 `"status": "include"` 改为：

```python
            "status": "exclude" if first.get("Experiment design type") == "非时序" else "include",
```

- [ ] **Step 5: 运行测试确认通过**

Run: `uv run pytest tests/test_cell_audit.py tests/test_sample_info.py -q`
Expected: PASS（既有 `test_row_audit_context_has_labeled_evidence_slices` 的 `_row()` 无标签列，默认 include 仍成立）。

- [ ] **Step 6: 提交**

```bash
git add extraction/cell_audit.py tests/test_cell_audit.py
git commit -m "feat(cell-audit): 非时序行标记列确定性判pass

- deterministic_cell_verdict 识别「不适用-非时序」标记并返回 pass；
- 行/设计审计上下文 status 由 Experiment design type 列推导，不再硬编码 include。
"
```

---

### Task 6: 文档与 master-doc 更新

**Files:**
- Modify: `docs/sample_info_v2_field_spec.md`（36 列、新列、5 列标记规则）
- Modify: `docs/sample_info_v2_design.md`（36 列契约、设计 ID 稳定化）
- Modify: `README.md`（35 → 36 列）
- Modify: `master-doc-build/gen_xml.py`（35 列 → 36 列相关文字）
- Modify: `master-doc-build/gen_updates.py`（FIELDS 插入第 7 列并重排、flowchart）
- Modify: `master-doc-build/gen_nontimecourse_summary.py`（sec6 结论改为已实施）

**Interfaces:**
- Consumes: 全部前序任务已定稿的契约与常量。

- [ ] **Step 1: 更新 field_spec**

`docs/sample_info_v2_field_spec.md`：
- 第 1 节「共 35 列」改为「共 36 列」；
- 第 3 节最终列顺序表在 `Experiment design`（#6）后插入一行：

```text
| 7 | `Experiment design type` | 确定性生成；include→`时序`，exclude→`非时序` |
```

- 其余行号整体 +1，并在第 4 节或第 7 节补充：非时序（exclude）设计下 `Sampling time`、`Original response status`、`Response group`、`Response group category`、`EMT relevance` 5 列统一填 `不适用-非时序`，其余列照常抽取。
- 第 6 节固定空列列表保持不变（4 列恒空），新增说明：`Experiment design type` 为确定性标签列，不进模型任务。

- [ ] **Step 2: 更新 v2_design 文档**

`docs/sample_info_v2_design.md`：
- 第 3 节「最终表共 35 列」改为「36 列」，字段表插入第 7 行 `Experiment design type` 并重排；
- 第 3 节补充 `Experiment design ID` 的稳定化说明（仅 GSE + 成员集哈希，不依赖模型文本）；
- 第 6 节缺失值分类补充第三种：非时序设计下 5 个时序字段统一填 `不适用-非时序`。

- [ ] **Step 3: 更新 README**

`README.md`：把「35 列」改为「36 列」，并顺带说明新列 `Experiment design type` 与 `不适用-非时序` 标记（第 3、116、176、183 行附近）。

- [ ] **Step 4: 更新 master-doc 生成脚本**

`master-doc-build/gen_updates.py`：
- `FIELDS` 列表在 `("6", "Experiment design", ...)` 之后插入：

```python
    ("7", "Experiment design type", "设计类型标签：时序 / 非时序。", "无（确定性生成：include→时序，exclude→非时序）"),
```

  并把其后所有元组序号 +1；
- 同步重排 `SOURCES` 字典的序号键（插入 `"7": RULE`，原 7–35 依次 +1 为 8–36；信息源类别不变，仅 `EMT relevance` 从 35 移到 36、`Sampling time` 从 19 移到 20 等）；
- 更新 `("2", "Experiment design ID", ...)` 定义为「仅由 GSE 与完整成员集确定性生成，长期固定」；
- 更新 5 个时序字段（现在序号为 Sampling time=20、Original response status=26、Response group=27、Response group category=28、EMT relevance=36）的定义，追加「非时序设计下填 `不适用-非时序`」；
- flowchart 中 `J["35 列 scCT-DB 对齐样本表"]` 与 `35 列` 文字改为 `36 列`。

`master-doc-build/gen_xml.py`：把 `35 列` 相关文字（第 73、85、100、144、151、176 行附近）改为 `36 列`，并在版本说明里补一行「v2.1 非时序设计纳入 + 标签列」。

`master-doc-build/gen_nontimecourse_summary.py`：把 sec6 结论段（`ROWS` 上方 `<h2>结论</h2>` 的 `<p>`）从「是否纳入取决于业务取舍」改为「已实施：exclude 非时序设计进入主表，5 列统一填 `不适用-非时序`，其余 26 列照常抽取」。重新运行生成 `sections/sec6_nontimecourse.xml`。

- [ ] **Step 5: 运行完整测试并提交**

Run: `uv run pytest -q`
Expected: 全部通过。

```bash
git add docs/sample_info_v2_field_spec.md docs/sample_info_v2_design.md README.md master-doc-build/
git commit -m "docs(sample-info): 同步非时序设计纳入的36列契约与master-doc

更新字段规范、设计文档、README 与飞书主文档生成脚本，说明新标签列、5 列标记规则与稳定设计 ID。
"
```

---

## Self-Review

**Spec coverage：**
- 纳入范围（仅 exclude）→ Task 1、3。
- 5 列留空 + 标记 `不适用-非时序` → Task 1。
- 关系任务对 exclude 照跑 → Task 3。
- 标签列（第 7 列、主表 + 窄表）→ Task 1。
- 稳定 ID → Task 2。
- discovery prompt / judge → Task 4。
- cell_audit → Task 5。
- master-doc / 文档 / README → Task 6。
- uncertain 仍排除 → Task 1 merge 测试。

**占位符扫描：** 无 TBD/TODO；每个代码步骤都给出完整实现与可运行测试。

**类型一致性：** `NONTIMECOURSE_MARKER`/`NONTIMECOURSE_BLANKED_COLUMNS` 在 Task 1 定义、Task 1/3/5 使用；`_design_status` 在 Task 5 定义与使用一致；`make_design_id` 签名不变。窄表列追加到末尾，`EXPECTED_SAMPLE_INFO_NARROW_COLUMNS` 与 `SAMPLE_INFO_NARROW_COLUMNS` 顺序一致。
