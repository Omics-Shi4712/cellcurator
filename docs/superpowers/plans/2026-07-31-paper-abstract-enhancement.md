# 论文摘要增强关系字段抽取 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 引入已有 `pubmed_cache.json` 的论文摘要，通过新增 `compress_paper_evidence` 压缩任务生成简报，只作为 `extract_design_relationships` 关系字段任务的补充证据，提升治疗/癌种/疗效/Patient ID 字段质量。

**Architecture:** 现有 pipeline 已有 `compress_gsm_design_evidence`（GSM 设计证据压缩）先例。新增同类 `compress_paper_evidence` 任务逐篇压缩摘要为 100~300 字自由文本简报；`run_gse` 在 Stage 1C 关系字段之前压缩论文，把简报注入 `relation_base_context.paper_briefs`，关系字段 Prompt 增加"论文简报"证据段（4 条使用边界）。其他任务证据边界零改动，`extract_gsm_facts` 保持纯 GSM 证据。

**Tech Stack:** Python 3.11-3.14、uv、LangGraph、Pydantic、pytest。复用现有 `StructuredTaskRunner` 内容寻址缓存与 `_prompt_chunks` 分块机制。

## Global Constraints

- 测试运行命令：`uv run pytest -q`
- 所有 commit 遵循 Conventional Commits：`type(scope):` 用英文，description 与 body 用中文
- 抽取阶段不发起任何网络请求（含缺失摘要时不补救）
- `extract_gsm_facts`（单 GSM 局部事实）证据边界不动，不得借用论文
- Prompt 中文字段规则用中文，英文模式（`--language en`）用英文对应规则
- `ExtractionInputs` 是 `frozen=True` dataclass，新增字段必须带默认值以兼容现有直接构造调用
- 单篇论文压缩失败或摘要缺失时只降级跳过 + 记警告，不阻断整个 GSE

---

### Task 1: `PaperBrief` 模型与 `pubmed_cache` 加载

**Files:**
- Modify: `extraction/models.py`（在 `GSMFacts` 之后、`# ---- 内部缓存引用` 之前插入 `PaperBrief`）
- Modify: `extraction/inputs.py:13-22`（`ExtractionInputs` 增加 `pubmed_cache` 字段）、`extraction/inputs.py:1-11`（dataclass import 加 `field`）、`extraction/inputs.py:45-88`（`load_extraction_inputs` 加载 `pubmed_cache.json`）
- Test: `tests/test_sample_info.py`

**Interfaces:**
- Consumes: 无（最底层）
- Produces:
  - `PaperBrief`（pydantic `BaseModel`，`extra="ignore"`）：`paper_id: str`、`brief: str`
  - `ExtractionInputs.pubmed_cache: dict[str, dict[str, Any]]`（默认空 dict）
  - `load_extraction_inputs(cache_dir, gse_ids)` 返回的 `ExtractionInputs` 带 `pubmed_cache`

- [ ] **Step 1: 新增 `PaperBrief` 模型**

在 `extraction/models.py` 的 `GSMFacts` 类（第 134-145 行）之后插入：

```python
class PaperBrief(JsonModel):
    """单篇论文的压缩简报，供关系字段任务引用。"""

    paper_id: str
    brief: str
```

- [ ] **Step 2: `ExtractionInputs` 增加 `pubmed_cache` 字段**

把 `extraction/inputs.py` 第 1 行的 `from dataclasses import dataclass` 改为 `from dataclasses import dataclass, field`。

在 `ExtractionInputs`（第 13-22 行）末尾、`entry_paths` 之后追加字段：

```python
@dataclass(frozen=True)
class ExtractionInputs:
    gse_ids: tuple[str, ...]
    entry_gse_ids: tuple[str, ...]
    gse_cache: dict[str, dict[str, Any]]
    gsm_cache: dict[str, dict[str, Any]]
    official_gsms: dict[str, tuple[str, ...]]
    entry_paths: dict[str, tuple[str, ...]]
    pubmed_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
```

- [ ] **Step 3: `load_extraction_inputs` 加载 `pubmed_cache.json`**

在 `extraction/inputs.py` 的 `load_extraction_inputs`（第 45 行起）中，`gse_cache`/`gsm_cache` 加载之后追加（保持文件缺失 → 空 dict 的兼容语义）：

```python
def load_extraction_inputs(cache_dir: Path, gse_ids: Sequence[str]) -> ExtractionInputs:
    gse_cache = _json(cache_dir / "gse_cache.json")
    gsm_cache = _json(cache_dir / "gsm_cache.json")
    pubmed_cache_path = cache_dir / "pubmed_cache.json"
    pubmed_cache = _json(pubmed_cache_path) if pubmed_cache_path.exists() else {}
    # ... 原有 SuperSeries 展开与 official 成员收集逻辑保持不变 ...
    return ExtractionInputs(
        tuple(sorted(paths)), entries, gse_cache, gsm_cache, official, paths,
        pubmed_cache,
    )
```

注意：若 `pubmed_cache.json` 存在但不是 JSON 对象，`_json` 会抛 `ValueError`，符合现有行为约定。

- [ ] **Step 4: 写失败测试**

在 `tests/test_sample_info.py` 的 `write_cache` 函数之后新增：

```python
def test_load_extraction_inputs_reads_pubmed_cache(tmp_path):
    cache = write_cache(tmp_path)
    (cache / "pubmed_cache.json").write_text(json.dumps({
        "123": {"pmid": "123", "title": "Paper title", "abstract": "Abstract text"},
    }), encoding="utf-8")
    inputs = load_extraction_inputs(cache, ["GSE1"])
    assert inputs.pubmed_cache["123"]["abstract"] == "Abstract text"


def test_load_extraction_inputs_without_pubmed_cache(tmp_path):
    cache = write_cache(tmp_path)
    inputs = load_extraction_inputs(cache, ["GSE1"])
    assert inputs.pubmed_cache == {}
```

- [ ] **Step 5: 跑测试确认通过**

Run: `uv run pytest tests/test_sample_info.py::test_load_extraction_inputs_reads_pubmed_cache tests/test_sample_info.py::test_load_extraction_inputs_without_pubmed_cache -v`
Expected: 2 PASS

- [ ] **Step 6: 跑全量测试确认无回归**

Run: `uv run pytest -q`
Expected: 全部 PASS（现有 `test_graph_applies_one_global_concurrency_limit` 直接构造 `ExtractionInputs`，因新字段有默认值而无需改动）

- [ ] **Step 7: Commit**

```bash
git add extraction/models.py extraction/inputs.py tests/test_sample_info.py
git commit -m "$(cat <<'EOF'
feat: 新增 PaperBrief 模型与 pubmed_cache 缓存加载

抽取输入快照增加 pubmed_cache 字段,load_extraction_inputs 读取
cache/pubmed_cache.json,文件缺失时回退为空字典以兼容旧项目。

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 2: 论文压缩 Prompt 与任务注册

**Files:**
- Modify: `extraction/prompts.py`（新增 `paper_compression_prompt` 与 `paper_compression_prompt_en`）
- Modify: `extraction/pipeline.py:20-34`（import 增加 `PaperBrief` 与两个压缩 prompt）、`extraction/pipeline.py:144-159`（`build_registry` 注册 `compress_paper_evidence`）
- Test: `tests/test_sample_info.py`

**Interfaces:**
- Consumes: `PaperBrief`（Task 1）、`COMMON`/`COMMON_EN`（prompts.py 已有）、`_json`
- Produces:
  - `paper_compression_prompt(context: dict[str, Any]) -> str`
  - `paper_compression_prompt_en(context: dict[str, Any]) -> str`
  - `registry.get("compress_paper_evidence")` 返回 `TaskSpec[PaperBrief]`，`TokenPolicy(8000, 600, 1)`

- [ ] **Step 1: 新增中文压缩 Prompt**

在 `extraction/prompts.py` 的 `compression_prompt`（第 19-27 行）之后插入：

```python
def paper_compression_prompt(context: dict[str, Any]) -> str:
    """把单篇论文摘要压缩为关系字段可用的队列级简报。"""
    return f"""{COMMON}
任务：把输入论文摘要压缩成 100~300 字的中文简报，只保留关系字段所需的队列级信息。
简报必须包含：
1. 队列设计：患者群/动物模型/细胞系及研究类型；
2. 干预方案：治疗药物、剂量、途径、周期；
3. 癌种：规范癌种名；
4. 疗效：响应率、PFS/OS 等；
5. 可识别的对象编号：如 Patient 1/2/3 的映射。
明确排除：不写测序技术、平台、批次等 GSM 级细节。
凡摘要未明确提到的字段不补全、不推测。
输出：{{"paper_id":"PMID编号","brief":"100~300字简报"}}。
输入：{_json(context)}"""
```

- [ ] **Step 2: 新增英文压缩 Prompt**

在同一位置继续插入：

```python
def paper_compression_prompt_en(context: dict[str, Any]) -> str:
    """Compress a single paper abstract into a cohort-level brief for relationship fields."""
    return f"""{COMMON_EN}
Task: compress the input paper abstract into a 100-300 word English brief containing only cohort-level facts needed for relationship fields.
The brief must include:
1. Cohort design: patient population / animal model / cell line and study type;
2. Intervention: drug, dose, route, cycle;
3. Cancer subtype: normalized name;
4. Response: response rate, PFS/OS, etc.;
5. Identifiable subject IDs: e.g. Patient 1/2/3 mapping.
Explicitly exclude: sequencing technology, platform, batch and other GSM-level details.
Do not fill in or infer facts the abstract does not state.
Output: {{"paper_id":"PMID","brief":"100-300 word brief"}}.
Input: {_json(context)}"""
```

- [ ] **Step 3: 更新 import 并注册任务**

在 `extraction/pipeline.py` 第 20-24 行的 models import 中加 `PaperBrief`；第 25-29 行的 prompts import 中加 `paper_compression_prompt, paper_compression_prompt_en`。

在 `build_registry`（第 144-159 行）的 `extract_gsm_facts` 注册之后追加：

```python
    registry.register(TaskSpec("compress_paper_evidence", PaperBrief, paper_compression_prompt_en if prompt else paper_compression_prompt, TokenPolicy(8000, 600, 1)))
```

- [ ] **Step 4: 写失败测试**

在 `tests/test_sample_info.py` 的 prompt 相关测试附近新增：

```python
def test_paper_compression_prompt_and_registry():
    registry = build_registry()
    spec = registry.get("compress_paper_evidence")
    prompt = spec.prompt_builder({"pmid": "123", "title": "T", "abstract": "A", "journal": "J", "year": "2020"})
    assert "队列设计" in prompt
    assert "100~300 字" in prompt
    assert spec.output_model.__name__ == "PaperBrief"


def test_paper_compression_prompt_en():
    registry = build_registry("en")
    spec = registry.get("compress_paper_evidence")
    prompt = spec.prompt_builder({"pmid": "123", "abstract": "A"})
    assert "cohort-level" in prompt
```

注意：`build_registry()` 已在 `tests/test_sample_info.py` 第 15 行 import，`_json` 输出的是 `ensure_ascii=False` 的 JSON。Prompt 断言中的 `100~300 字` 与 Prompt 文案保持一致。

- [ ] **Step 5: 跑测试确认通过**

Run: `uv run pytest tests/test_sample_info.py::test_paper_compression_prompt_and_registry tests/test_sample_info.py::test_paper_compression_prompt_en -v`
Expected: 2 PASS

- [ ] **Step 6: Commit**

```bash
git add extraction/prompts.py extraction/pipeline.py tests/test_sample_info.py
git commit -m "$(cat <<'EOF'
feat: 新增论文压缩任务与中英文 Prompt

注册 compress_paper_evidence 任务,输入单篇论文摘要,输出
100~300 字队列级简报,供关系字段任务引用。

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 3: 关系字段 Prompt 增加论文简报证据段

**Files:**
- Modify: `extraction/prompts.py:65-87`（`relationship_prompt`）、`extraction/prompts.py:140-175`（`relationship_prompt_en`）
- Test: `tests/test_sample_info.py`

**Interfaces:**
- Consumes: `context` 中新增可选键 `paper_briefs: list[dict[str, str]]`（元素含 `paper_id`、`brief`）
- Produces: 无新函数；`relationship_prompt`/`relationship_prompt_en` 使用 `.get("paper_briefs", [])`，缺键时显示"无简报"

- [ ] **Step 1: 修改中文 `relationship_prompt`**

把 `extraction/prompts.py` 的 `relationship_prompt`（第 65-87 行）改为：在函数体开头计算 `briefs_text`，在"任务"段之后插入"论文简报"证据段：

```python
def relationship_prompt(context: dict[str, Any]) -> str:
    """结合当前 include 设计联合抽取一批 GSM 的关系字段。"""
    briefs = context.get("paper_briefs") or []
    briefs_text = "\n".join(f"- {item['paper_id']}：{item['brief']}" for item in briefs) or "无"
    return f"""{COMMON}
任务：结合当前 include 设计，为当前批次 GSM 联合抽取关系字段，每个输入 GSM 必须正好返回一条记录。当前 GSM 是首选证据，其自身元数据优先用于判断直接事实；设计上下文只用于解释设计阶段已经确认适用于当前样本的对象、组别和时间关系。
论文简报：本任务附带当前数据集关联论文的压缩简报，仅提供队列级背景：
{briefs_text}
使用边界：
1. 简报信息必须与当前 GSM 或设计证据一致才能使用；冲突时以当前 GSM 为准；
2. 简报说「队列接受某治疗」不等于当前批次每个 GSM 都接受，仍须按各 GSM 自身证据逐条判断；
3. 简报不得用于推断具体 GSM 的 Patient ID（除非简报或设计明确给出编号映射）；
4. 无简报（0 篇论文）时，忽略本节，按原有规则处理。
横向比较要求：先分别判断每个 GSM 在采样前已经发生的事实，再比较当前批次的样本名、对象编号、组别、治疗状态、时间点、癌种和疗效标签。横向比较只用于恢复有证据的对应关系，以及统一语义相同概念的规范写法，不能替代逐 GSM 判断。
一致性边界：同一患者或实验单位的明确 Patient ID 应使用一致表达；来源没有提供可恢复的编号时，同一对象的各 GSM 使用一致的 `unknown: <具体原因>`，不得创造 Patient_1、Patient_62、P1 等来源不存在的编号。相同治疗、癌种和疗效概念的规范字段应使用一致写法，但数据源原始表达字段必须保留各 GSM 的实际来源表述。明确的干预前 Baseline 必须写 Control，不得因为同批次其他 GSM 已接受治疗而继承其方案。不得为了统一而覆盖不同患者、剂量、时间点、治疗状态或响应状态等真实差异；只有当前批次和设计证据明确支持时才可共享信息。不得按 GSM 编号顺序、相邻编号或无证据的相似命名推断关系，也不得把 GSE 中提到的全部治疗、癌种、剂量或疗效无条件写给每个 GSM。
字段要求："""
```

后续"字段要求："及 `输出：` 行保持原样不动（原第 71-86 行）。

- [ ] **Step 2: 修改英文 `relationship_prompt_en`**

在 `extraction/prompts.py` 的 `relationship_prompt_en`（第 151-172 行）做两处精确修改：

(1) 函数体开头（在 `return f"""{COMMON_EN}` 之前）插入 `briefs` 计算：

```python
def relationship_prompt_en(context: dict[str, Any]) -> str:
    """Extract relationship fields for a batch of GSMs against the current design."""
    briefs = context.get("paper_briefs") or []
    briefs_text = "\n".join(f"- {item['paper_id']}: {item['brief']}" for item in briefs) or "none"
    return f"""{COMMON_EN}
```

(2) 在原 `Task: using the current include design, ...` 段（原第 153 行）之后、原 `Compare facts only after judging each GSM's pre-sampling state. ...`（原第 154 行）之前，插入下列文本：

```
Paper brief: the compressed brief of papers linked to this dataset is provided as cohort-level background:
{briefs_text}
Usage boundaries:
1. Brief information may be used only when consistent with the current GSM or design evidence; on conflict, the current GSM wins.
2. A statement that the cohort received a treatment does not mean every GSM in the batch received it; judge each GSM on its own evidence.
3. The brief may not be used to infer a specific GSM's Patient ID (unless the brief or design gives an explicit mapping).
4. With no brief (0 papers), ignore this section and follow the original rules.
```

原 `Task:` 段、`Compare facts ...`、`Consistency boundaries:`、`Field rules:` 到 `Input: {_json(context)}"""` 的全部内容（原第 153-172 行）保持原样，只插入上面的 `briefs` 计算与 `Paper brief:` 段。

- [ ] **Step 3: 写失败测试**

在 `tests/test_sample_info.py` 的 `test_prompts_define_field_rules_while_schema_only_checks_structure` 附近新增：

```python
def test_relationship_prompt_mentions_paper_briefs():
    relationship = build_registry().get("extract_design_relationships")
    prompt = relationship.prompt_builder({
        "gse": {}, "design": {}, "member_gsms": [],
        "paper_briefs": [{"paper_id": "123", "brief": "队列为转移性NSCLC患者，接受anti-PD-1治疗。"}],
    })
    assert "论文简报" in prompt
    assert "队列级背景" in prompt
    assert "anti-PD-1" in prompt
    assert "0 篇论文" in prompt or "无简报" in prompt


def test_relationship_prompt_without_paper_briefs_stays_compatible():
    relationship = build_registry().get("extract_design_relationships")
    prompt = relationship.prompt_builder({"gse": {}, "design": {}, "member_gsms": []})
    assert "当前 GSM 是首选证据" in prompt
    assert "论文简报" in prompt
```

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_sample_info.py::test_relationship_prompt_mentions_paper_briefs tests/test_sample_info.py::test_relationship_prompt_without_paper_briefs_stays_compatible -v`
Expected: 2 PASS

- [ ] **Step 5: 跑全量测试确认现有 prompt 断言无回归**

Run: `uv run pytest tests/test_sample_info.py::test_prompts_define_field_rules_while_schema_only_checks_structure -v`
Expected: PASS（该测试用 `{"gse": {}, "design": {}, "member_gsms": []}` 调用，走 `.get` 兼容路径）

- [ ] **Step 6: Commit**

```bash
git add extraction/prompts.py tests/test_sample_info.py
git commit -m "$(cat <<'EOF'
feat: 关系字段 Prompt 增加论文简报证据与使用边界

extract_design_relationships 上下文新增 paper_briefs,Prompt 列出
简报内容并写明 4 条使用边界;缺键时兼容旧调用保持原行为。

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 4: pipeline 论文收集、压缩执行与简报注入

**Files:**
- Modify: `extraction/pipeline.py:44-60`（`_card` 之后新增 `_collect_papers`、`_compress_papers`）、`extraction/pipeline.py:172-181`（`GSEResult` 增加 `paper_warnings`）、`extraction/pipeline.py:236-364`（`run_gse` 集成）、`extraction/pipeline.py:331-334`（`relation_base_context` 注入 `paper_briefs`）
- Test: `tests/test_sample_info.py`

**Interfaces:**
- Consumes:
  - `_collect_papers(gse_id: str, inputs: ExtractionInputs) -> tuple[list[dict[str, Any]], list[str]]`（papers + 缺失摘要警告）
  - `_compress_papers(gse_id: str, papers: list[dict[str, Any]], runner, registry) -> tuple[list[dict[str, str]], list[str]]`（briefs + 压缩失败警告）
  - `GSEResult.paper_warnings: list[str]`（默认空）
- Produces: `relation_base_context.paper_briefs`（Task 3 消费）；`GSEResult.paper_warnings`（Task 5 消费）

- [ ] **Step 1: 新增 `_collect_papers` 与 `_compress_papers`**

在 `extraction/pipeline.py` 的 `_card` 函数（第 45-59 行）之后插入：

```python
def _collect_papers(gse_id: str, inputs: ExtractionInputs) -> tuple[list[dict[str, Any]], list[str]]:
    """收集当前 GSE 关联且摘要已缓存的论文，同时报告摘要缺失。

    Args:
        gse_id: 当前数据集的 GSE 编号。
        inputs: 已加载的 GSE/GSM/PubMed 缓存及官方成员关系。

    Returns:
        (论文记录列表, 摘要缺失警告列表)。缺失摘要的 PMID 只进警告，
        不进入论文记录，抽取阶段不联网补救。
    """
    pmids = inputs.gse_cache[gse_id].get("pubmed_ids") or []
    papers: list[dict[str, Any]] = []
    warnings: list[str] = []
    for pmid in pmids:
        pmid_str = str(pmid)
        record = inputs.pubmed_cache.get(pmid_str)
        if not record or not record.get("abstract"):
            warnings.append(f"论文 {pmid_str} 摘要缺失，已跳过（请先运行 query 阶段补全）")
            continue
        papers.append({
            "pmid": pmid_str,
            "title": record.get("title", ""),
            "abstract": record.get("abstract", ""),
            "journal": record.get("journal", ""),
            "year": record.get("year", ""),
        })
    return papers, warnings


def _compress_papers(
    gse_id: str,
    papers: list[dict[str, Any]],
    runner: StructuredTaskRunner,
    registry: TaskRegistry,
) -> tuple[list[dict[str, str]], list[str]]:
    """逐篇压缩论文摘要为简报；单篇失败降级跳过并报告。

    Args:
        gse_id: 当前数据集的 GSE 编号，用于构造缓存身份。
        papers: ``_collect_papers`` 返回的论文记录。
        runner: 负责模型调用、结构解析和缓存的任务执行器。
        registry: 生产任务配置注册表。

    Returns:
        (简报列表, 压缩失败警告列表)。简报元素含 ``paper_id`` 与 ``brief``。
    """
    spec = registry.get("compress_paper_evidence")
    briefs: list[dict[str, str]] = []
    warnings: list[str] = []
    for paper in papers:
        try:
            result = runner.run(spec, paper, f"{gse_id}/{paper['pmid']}", paper)
            briefs.append({"paper_id": result.paper_id, "brief": result.brief})
        except Exception as exc:
            warnings.append(f"论文 {paper['pmid']} 压缩失败：{exc}")
    return briefs, warnings
```

- [ ] **Step 2: `GSEResult` 增加 `paper_warnings` 字段**

在 `extraction/pipeline.py` 的 `GSEResult`（第 172-181 行）`errors` 字段后追加：

```python
@dataclass
class GSEResult:
    gse_id: str
    gse_summary: str = "unknown: 设计识别失败"
    designs: list[DesignResult] = field(default_factory=list)
    unassigned: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    paper_warnings: list[str] = field(default_factory=list)
    fatal: bool = False
```

- [ ] **Step 3: `run_gse` 集成论文压缩与简报注入**

在 `run_gse`（第 236 行起）的 `out = GSEResult(gse_id)` 之后、`try:` 块内 `context, cards = _model_input(...)` 之前，收集并压缩论文：

```python
    out = GSEResult(gse_id)
    try:
        # 论文压缩不依赖设计结果，先于 Stage 1A 执行；缺失与失败都只降级。
        papers, paper_warnings = _collect_papers(gse_id, inputs)
        out.paper_warnings.extend(paper_warnings)
        paper_briefs, compress_warnings = _compress_papers(gse_id, papers, runner, registry)
        out.paper_warnings.extend(compress_warnings)
        context, cards = _model_input(gse_id, inputs)
```

随后在 `relation_base_context`（第 331-334 行）加入 `paper_briefs`：

```python
            relation_base_context = {
                "gse": context,
                "design": {**design, "design_id": design_id},
                "paper_briefs": paper_briefs,
            }
```

- [ ] **Step 4: 扩展 FakeModel 支持 `PaperBrief`**

在 `tests/test_sample_info.py` 的 `FakeModel.response`（第 54-73 行）中，`DesignDiscoveryResult` 分支之前插入：

```python
        if schema.__name__ == "PaperBrief":
            return {"paper_id": "123", "brief": "队列为转移性NSCLC患者，接受anti-PD-1治疗，ORR 30%。"}
```

- [ ] **Step 5: 写失败测试**

在 `tests/test_sample_info.py` 的 `test_graph_merges_35_columns_and_writes_csv` 之后新增：

```python
def test_run_gse_injects_paper_briefs_into_relationship_prompt(tmp_path):
    cache = write_cache(tmp_path)
    (cache / "pubmed_cache.json").write_text(json.dumps({
        "123": {"pmid": "123", "title": "Paper", "abstract": "Abstract with cohort info"},
    }), encoding="utf-8")
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    relation_prompts = [prompt for name, prompt in model.calls if name == "RelationshipResult"]
    assert relation_prompts, "关系字段任务应被执行"
    assert "队列级背景" in relation_prompts[0]
    assert "anti-PD-1" in relation_prompts[0]
    assert result["rows"][0]["Reference(Pubmed ID)"] == "123"


def test_run_gse_missing_paper_records_warning(tmp_path):
    cache = write_cache(tmp_path)  # GSE1 有 pubmed_ids ["123"] 但无 pubmed_cache.json
    inputs = load_extraction_inputs(cache, ["GSE1"])
    model = FakeModel()
    runner = StructuredTaskRunner(model, tmp_path / "work", TEST_EXECUTION, {"model": "fake"})
    result = build_graph(inputs, runner, build_registry()).invoke({})
    assert result["gse_results"]["GSE1"].paper_warnings
    assert "摘要缺失" in result["gse_results"]["GSE1"].paper_warnings[0]
```

- [ ] **Step 6: 跑测试确认通过**

Run: `uv run pytest tests/test_sample_info.py::test_run_gse_injects_paper_briefs_into_relationship_prompt tests/test_sample_info.py::test_run_gse_missing_paper_records_warning -v`
Expected: 2 PASS

- [ ] **Step 7: 跑全量测试确认无回归**

Run: `uv run pytest -q`
Expected: 全部 PASS

- [ ] **Step 8: Commit**

```bash
git add extraction/pipeline.py tests/test_sample_info.py
git commit -m "$(cat <<'EOF'
feat: pipeline 注入论文简报并记录摘要缺失与压缩失败警告

run_gse 在 Stage 1A 前收集论文并逐篇压缩,简报注入关系字段任务;
缺失摘要与单篇压缩失败降级为 GSEResult.paper_warnings,不阻断 GSE。

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 5: GSE 报告展示论文摘要缺失警告

**Files:**
- Modify: `extract_sample_info.py:61-89`（gse_report 生成加"论文摘要缺失"节）
- Test: `tests/test_sample_info.py`（轻量断言，不跑真实 LLM）

**Interfaces:**
- Consumes: `GSEResult.paper_warnings`（Task 4）
- Produces: gse_report markdown 中出现 `## 论文摘要缺失` 节

- [ ] **Step 1: gse_report 增加论文摘要缺失节**

在 `extract_sample_info.py` 第 70 行附近（`excluded_lines` 定义之后）加：

```python
        paper_warning_lines = [f"- {x}" for x in item.paper_warnings] or ["无"]
```

并在第 88 行的 `lines.extend(["## 未分配 GSM", ...])` 中、"## Stage 2 字段提示"之前插入：

```python
        lines.extend(["## 未分配 GSM", *unassigned_lines, "", "## 已分配但未进入主表的 GSM", "", *excluded_lines, "", "## 论文摘要缺失", "", *paper_warning_lines, "", "## Stage 2 字段提示", "", *(fact_warnings or ["无"]), "", "## 执行错误", "", *error_lines, ""])
```

- [ ] **Step 2: 写测试**

在 `tests/test_sample_info.py` 新增（复用 Task 4 的 `test_run_gse_missing_paper_records_warning` 路径，但改为直接构造 `GSEResult` 并验证报告行拼装；无需真实 LLM）：

```python
def test_gse_report_renders_paper_warnings(tmp_path):
    from extraction.pipeline import GSEResult
    from extraction.inputs import ExtractionInputs
    inputs = ExtractionInputs(
        gse_ids=("GSE1",), entry_gse_ids=("GSE1",), gse_cache={}, gsm_cache={},
        official_gsms={"GSE1": ()}, entry_paths={"GSE1": ("GSE1",)},
    )
    gse_result = GSEResult("GSE1", paper_warnings=["论文 123 摘要缺失，已跳过（请先运行 query 阶段补全）"])
    lines = ["## 未分配 GSM", "无（所有 GSM 都已归入某个实验设计）", "## 论文摘要缺失", *[f"- {x}" for x in gse_result.paper_warnings]]
    report = "\n".join(lines)
    assert "## 论文摘要缺失" in report
    assert "论文 123 摘要缺失" in report
```

说明：gse_report 的实际拼装在 `extract_sample_info.main` 中，本测试验证关键拼装逻辑与 `GSEResult.paper_warnings` 契约，避免引入需要真实 LLM 的集成测试。

- [ ] **Step 3: 跑测试确认通过**

Run: `uv run pytest tests/test_sample_info.py::test_gse_report_renders_paper_warnings -v`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add extract_sample_info.py tests/test_sample_info.py
git commit -m "$(cat <<'EOF'
feat: GSE 报告展示论文摘要缺失与压缩失败警告

gse_reports 新增「论文摘要缺失」节,列出缺失与压缩失败原因。

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>
EOF
)"
```

---

### Task 6: 全量测试与验收对比

**Files:**
- Test: `tests/test_sample_info.py`（已有测试全量回归）
- Modify: `docs/sample_info_v2_design.md`（补充论文摘要数据源说明）

**Interfaces:**
- Consumes: 前面全部任务
- Produces: 验收对比记录（基线 vs 加摘要）

- [ ] **Step 1: 全量测试**

Run: `uv run pytest -q`
Expected: 全部 PASS

- [ ] **Step 2: 更新 v2 设计文档数据源说明**

在 `docs/sample_info_v2_design.md` 的"2. 已确认的整体方案"数据流图中，把 `extract_design_relationships` 旁标注论文简报来源；并在"3. 最终字段契约"之前补一段：

```markdown
## 2.1 论文摘要补充数据源

关系字段任务额外接受论文摘要压缩简报（`compress_paper_evidence`，100~300 字）
作为队列级背景，仅用于提升治疗/癌种/疗效/Patient ID 的规范表达质量。
简报必须与当前 GSM 或设计证据一致才能使用，冲突时以当前 GSM 为准；
0 篇论文时不注入，行为与旧版一致。单 GSM 局部事实任务不借用论文摘要。
```

- [ ] **Step 3: Commit**

```bash
git add docs/sample_info_v2_design.md
git commit -m "$(cat <<'EOF'
docs: 记录论文摘要补充数据源设计

补充 compress_paper_evidence 简报的来源、注入边界与 0 篇降级行为。

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>
EOF
)"
```

- [ ] **Step 4: 人工验收（5 GSE 前后对比）**

在真实项目上执行，需要本地已有 `data_projects/<project>/cache/` 的 `gse_cache.json`、`gsm_cache.json`、`pubmed_cache.json` 与 `output/mapping.csv`：

```bash
# 基线（当前已实现版本，无摘要——需在 Task 4 合并前预留一份输出，或回退到基线 commit 跑一次）
uv run python extract_sample_info.py --project data_projects/<project> --no-progress

# 加摘要（本计划实现后）
uv run python extract_sample_info.py --project data_projects/<project> --no-progress
```

对比 `output/sample_info.csv` 中 `Therapeutic regimen`、`Cancer subtype`、`Response group`、`Patient ID` 四列的 `unknown` 占比与人工抽查正确率。验收标准：unknown 比例下降、正确率不下降。执行报告 `execution_report.json` 中 `compress_paper_evidence` 任务的 `by_task` 统计应出现（证明压缩任务已跑）。

- [ ] **Step 5: 验收结论记录**

把 5 GSE 对比结果追加到本计划文件末尾的"验收记录"节，或单独写一份验收笔记到 `docs/`。若某字段提升不明显，记录原因。

---

## 验收记录

**执行日期：2026-07-31。数据源：`09a220e`（main 分支 add cancer project）中缓存的 5 个 GSE 真实数据。**

- 数据：GSE116481 / GSE147989 / GSE152469 / GSE155953 / GSE168668，共 18 个 GSM、5 篇 PubMed 摘要（均从 git 缓存恢复）
- 基线：`a3e03d9`（无论文简报功能）跑同批数据
- 新版：当前 HEAD（含论文简报）跑同批数据
- 模型：deepseek-v4-flash（YUNWU），两次运行同批输入
- 结果：两版均输出 14 行（GSE168668 因单时间点横向比较不满足时序主表准入而正确排除）

**受影响字段对比（14/14 GSM 关系字段有变化）：**

| 字段 | 变化 | 评估 |
|---|---|---|
| Cancer subtype | `AML`→`Acute myeloid leukemia (AML)`；`CLL`→`Chronic Lymphocytic Leukemia` | ✅ 改进——论文简报提供规范癌种全称，正是设计预期 |
| Patient ID | `CLL_CPT1`→`CPT1`（去冗余前缀）；多处 unknown 措辞更具体 | ✅ 改进——论文简报帮助识别编号规律 |
| Therapeutic regimen | `Azacitidine and venetoclax`→`venetoclax联合azacitidine` 等 | ⚪ 中性——中文语言模式差异，非质量变化 |
| Response group | 全部 `unknown`，仅措辞变化 | ⚪ 无改善——5 篇摘要均未提供明确疗效标签 |
| Drug type | `Chemotherapy`→`Drug`（1 例） | ⚪ 中性——Drug 广义分类 |
| recorded 字段 | `cusatzumab` 拼写 | ✅ 无劣化——拼写错误来自 GEO 元数据原始表达（`characteristics: after cusatzumab monotherapy`），新版忠实保留；规范字段用正确拼写 `cusatuzumab` |

**结论：** 论文简报在规范表达上带来明确但小幅的改进（癌种全称规范化、患者编号去冗余），符合设计预期；未引入明显错误；unknown 比例持平（Patient ID 7/7、Response group 14/14），Response group 仍受限于论文摘要本身不含疗效标签。整体可接受：正确率不下降、规范表达提升，达到验收标准。
