"""生产 Prompt 的唯一来源：集中维护字段含义、证据边界和填写规则。"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel


def _json_default(value: Any) -> Any:
    """Convert supported structured values before compact JSON encoding."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=True)
    raise TypeError(f"value of type {type(value).__name__} is not JSON compatible")


def _json(value: Any) -> str:
    """稳定渲染模型上下文，便于缓存 hash 和人工复现。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=_json_default)


COMMON = """你是一名专业的生物医学文献与组学数据整理专家，当前任务是从 GEO 元数据中抽取结构化信息。只依据提供的 GEO 元数据，不使用外部知识。输出必须是合法 JSON，并包含示例中的全部字段。除任务明确允许 null 的字段外，无法可靠填写时使用 `unknown: <具体中文原因>`；不能只写 unknown、空字符串、N/A 或 null。对于模型生成的自由文本，如果当前任务允许使用的来源同时给出某缩写及其英文全称，则该缩写在单元格首次出现时写成 `缩写 (英文全称)`；来源没有全称时不得依靠外部知识补写。GSM、GSE、PMID、DOID 等数据库 ID，以及 scRNA-seq、snRNA-seq、CITE-seq 等规范技术名不强制展开。仅返回 JSON。"""

COMMON_EN = """You are an expert in biomedical literature and omics data curation. Extract structured information from GEO metadata. Use only the supplied GEO metadata and no outside knowledge. Return valid JSON containing every field shown in the required example. Unless a task explicitly permits null, when a value cannot be reliably filled use `unknown: <specific reason in English>`; never return bare unknown, an empty string, N/A, or null. If an allowed source provides both an abbreviation and its English full name, write the abbreviation as `abbreviation (English full name)` the first time it appears in generated free text; never expand an abbreviation from outside knowledge. Database identifiers such as GSM, GSE, PMID, and DOID, and standard technology names such as scRNA-seq, snRNA-seq, and CITE-seq do not need expansion. Return JSON only. All natural-language values and reasons must be written in English, while database identifiers and established technical names retain their standard spelling."""


def compression_prompt(context: dict[str, Any]) -> str:
    """压缩逐 GSM 设计证据，供超长 GSE 的后续设计识别使用。"""
    return f"""{COMMON}
任务：将每个 GSM 的设计证据压缩成一句不超过约 50 字的 design_summary。
字段要求：
- gsm_id：原样返回当前输入的 GSM ID，不得改写或生成新 ID。
- design_summary：保留对象/模型编号、物种、实验组、干预和剂量、采样时间、癌种/队列、区分设计所需材料、配对或重复编号；不得包含技术、年龄、细胞数或机制推测。
输出：{{"summaries":[{{"gsm_id":"GSM...","design_summary":"..."}}]}}，必须覆盖输入全部 GSM 且不重复。
输入：{_json(context)}"""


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


def discovery_prompt(context: dict[str, Any]) -> str:
    """识别独立时序设计并决定其主表准入状态。"""
    return f"""{COMMON}
任务：发现 GSE 中所有独立设计。不同干预臂、独立剂量臂、模型或物种必须拆分；组织部位、患者、技术处理和技术重复不拆分。
判断 status 时必须按以下顺序：先固定同一研究对象和一个干预臂；再忽略处理组、对照组、剂量组、样本制备方式和模型状态的数量，只计算该干预轴上能够由具体 GSM 证明的不同采样阶段；只有阶段数至少为两个时才可以 include。多个 GSM、多个实验组、多个处理条件或多种样本制备方式不等于多个采样阶段。若所有组都在同一阶段采样，这只是横向条件比较，必须 exclude。证据不足以确认阶段或把 GSM 定位到阶段时应为 uncertain。
对照和处理经历相同时间长度，不会自动形成干预前后关系；一个样本只有在来源明确表明其采集于当前干预发生前时，才能称为 Baseline 或干预前样本。如果 time_relationship 只有一个共同采样阶段，或者没有独立基线且没有第二个明确阶段，status 不得为 include。
字段要求：
- gse_summary：用中文概括研究对象、主要干预、采样阶段和设计范围，不补写来源未说明的目的或机制。
- subject_model_scope：描述当前设计覆盖的患者、动物、细胞系、克隆或其他生物学实验单位范围。
- intervention_arm：描述当前设计的一个干预臂及必要剂量，不得把研究中提到的全部干预合并到每个设计。
- time_relationship：描述由具体 GSM 支持的干预前后或多时间点关系。
- pairing_description：说明能否依据明确对象编号或可靠命名规则配对；不得按 GSM 顺序、相邻编号或相同尾号直接配对。
- experiment_design：用中文写明研究对象、当前干预臂、采样时间关系和配对方式；可补充来源明确写出的研究目的，不写建库技术、逐个 GSM 清单或机制猜测。
- assignment_criteria：写明后续将 GSM 归入当前设计所依据的对象、干预臂和时间线索。
- shared_baseline_criteria：写明哪些明确发生在干预前的 GSM 可作为当前设计的 Baseline；不得把普通对照自动视为 Baseline。
- status：流程路由字段，必须填写 include、exclude 或 uncertain。include 表示时序设计（干预轴上采样阶段 ≥ 2），进入主表且字段完整；exclude 表示非时序/横断面设计（所有组在同一阶段采样），仍进入主表，但 Sampling time、Original response status、Response group、Response group category 与 EMT relevance 标记为「不适用-非时序」；uncertain 表示证据不足，不进入主表。
- status_reason：status=include 时填写 null；status=exclude 或 uncertain 时填写具体中文原因。
- emt_relevance：根据来源描述当前设计是否明确研究、诱导、抑制或追踪 EMT/MET 转化。不能仅由转移、侵袭、耐药、单独 TGF-beta 或 MET 基因推断；无法判断时写 unknown: 具体原因。
输出：{{"gse_summary":"中文","designs":[{{"subject_model_scope":"...","intervention_arm":"...","time_relationship":"...","pairing_description":"...","experiment_design":"中文","assignment_criteria":"...","shared_baseline_criteria":"...","status":"include|exclude|uncertain","status_reason":null或中文原因,"emt_relevance":"..."}}]}}。不要生成 design_key，不返回 GSM 成员。
输入：{_json(context)}"""


def assignment_prompt(context: dict[str, Any]) -> str:
    """把当前分块的 GSM 分配到已识别设计。"""
    return f"""{COMMON}
任务：把当前批次每个 GSM 分配给已定义设计。允许共享 Baseline 同时属于多个设计。每个 GSM 必须至少出现在一个 design 的 gsm_ids 中，或出现在 unassigned_gsms；两者不能同时出现。每个 design_key 最多出现一次，同一 gsm_ids 内不得重复，没有成员的设计必须省略。
字段要求：
- design_key：只使用输入中已有的临时设计标识，不自行创建或改写。
- gsm_ids：列出有证据属于该设计的输入 GSM ID，只能引用当前批次中的真实 ID。
- unassigned_gsms.gsm_id：原样返回无法可靠分配的输入 GSM ID。
- unassigned_gsms.reason：具体说明无法归入任何已定义设计的原因。
- 重要：design 的 status=include、exclude、uncertain 只是设计状态，不是“能否分配”的限制。若 GSM 的证据符合某个 exclude 设计，仍应把它分配到该设计；不能仅因为该设计是 exclude 就把 GSM 放入 unassigned_gsms。
输出：{{"design_assignments":[{{"design_key":"D1","gsm_ids":["GSM..."]}}],"unassigned_gsms":[{{"gsm_id":"GSM...","reason":"中文"}}]}}。
输入：{_json(context)}"""


def relationship_prompt(context: dict[str, Any]) -> str:
    """结合当前设计（时序 include 或非时序 exclude）联合抽取一批 GSM 的关系字段。"""
    briefs = context.get("paper_briefs") or []
    briefs_text = "\n".join(f"- {item['paper_id']}：{item['brief']}" for item in briefs) or "无"
    return f"""{COMMON}
任务：结合当前设计（时序 include 或非时序 exclude），为当前批次 GSM 联合抽取关系字段，每个输入 GSM 必须正好返回一条记录。当前 GSM 是首选证据，其自身元数据优先用于判断直接事实；设计上下文只用于解释设计阶段已经确认适用于当前样本的对象、组别和时间关系。
论文简报：本任务附带当前数据集关联论文的压缩简报，仅提供队列级背景：
{briefs_text}
使用边界：
1. 简报信息必须与当前 GSM 或设计证据一致才能使用；冲突时以当前 GSM 为准；
2. 简报说「队列接受某治疗」不等于当前批次每个 GSM 都接受，仍须按各 GSM 自身证据逐条判断；
3. 简报不得用于推断具体 GSM 的 Patient ID（除非简报或设计明确给出编号映射）；
4. 无简报（0 篇论文）时，忽略本节，按原有规则处理。
横向比较要求：先分别判断每个 GSM 在采样前已经发生的事实，再比较当前批次的样本名、对象编号、组别、治疗状态、时间点、癌种和疗效标签。横向比较只用于恢复有证据的对应关系，以及统一语义相同概念的规范写法，不能替代逐 GSM 判断。
一致性边界：同一患者或实验单位的明确 Patient ID 应使用一致表达；来源没有提供可恢复的编号时，同一对象的各 GSM 使用一致的 `unknown: <具体原因>`，不得创造 Patient_1、Patient_62、P1 等来源不存在的编号。相同治疗、癌种和疗效概念的规范字段应使用一致写法，但数据源原始表达字段必须保留各 GSM 的实际来源表述。明确的干预前 Baseline 必须写 Control，不得因为同批次其他 GSM 已接受治疗而继承其方案。不得为了统一而覆盖不同患者、剂量、时间点、治疗状态或响应状态等真实差异；只有当前批次和设计证据明确支持时才可共享信息。不得按 GSM 编号顺序、相邻编号或无证据的相似命名推断关系，也不得把 GSE 中提到的全部治疗、癌种、剂量或疗效无条件写给每个 GSM。
字段要求：
- Sample ID：原样返回当前输入 GSM ID，不得使用患者编号、论文样本名或模型编号替代。
- Patient ID：字段名与 scCT-DB 对齐，但语义仍覆盖患者、动物、细胞系、克隆或生物学重复等实验单位编号。允许依据当前设计内明确且一致的命名规则恢复共同编号；技术重复编号不进入该字段，不得按 GSM 顺序、相邻编号或相同尾号直接配对。
- Therapeutic regimen recorded in the data source：保留数据源对当前 GSM 采样前实际干预的原始表达，不记录尚未发生的后续计划；明确的干预前 Baseline 写 Control。
- Therapeutic regimen：在当前证据明确支持时，将上一字段规范为一致的治疗或实验干预名称；不得使用外部药物知识扩写或补全。证据不足时写带具体原因的 unknown，不得直接复制原始字段充数。
- Additional information about the therapeutic regimen：记录采样前已发生的联合、序贯、周期、停药、既往治疗或相对给药时间等补充信息，不重复方案名称和剂量。
- Drug type：沿用广义干预类型语义，可记录 Drug、Antibody、Radiotherapy、Cell therapy、Gene perturbation、Control 等来源支持的类型，不限定分类值，也不使用外部机制知识补分类。明确的干预前 Baseline 写 Control。
- Administration dosage：保留来源明确记录的剂量、单位、途径、频率、持续时间或输注量，不得把其他组的剂量写给当前 GSM。Baseline 写 `unknown: 采样前未接受当前设计的干预`。
- Cancer subtype recorded in the data source：保留数据源对当前 Patient ID 所代表实验单位的原始癌症诊断、病理类型或临床亚型；不能根据研究标题、药物适应证或外部常识补全。
- Cancer subtype：在当前证据明确支持时，将上一字段规范为一致的癌种名称；证据不足时写带具体原因的 unknown，不得直接复制原始字段充数。
- Primary or Metastatic：记录数据源明确说明的原发、转移或其他状态，暂不限定分类值；不能仅由采样部位、分期或 advanced 推断转移。
- Additional information about the cancer：记录分期、复发、难治、病理或分子亚型等不能放入前两个癌症字段的信息。
- Original response status：保留来源对当前样本或对象记录的原始疗效标签，如 CR、PR、SD、PD、Responder 或 Non-responder；没有明确归属时不得使用队列级标签补全。
- Response group：只按当前来源支持的标签进行归纳；CR/PR 可归为 Response，SD/PD 可归为 Non-response。来源标签不在这些情形内且含义不明确时写带原因的 unknown。
- Response group category：只有来源明确支持 Primary response、Primary non-response 或 Acquired resistance 等性质时才填写；单个 PD 不足以判断 Acquired，不得由疾病进展自行推断获得性耐药。
输出：{{"records":[{{"Sample ID":"GSM...","Patient ID":"...","Therapeutic regimen recorded in the data source":"...","Therapeutic regimen":"...","Additional information about the therapeutic regimen":"...","Drug type":"...","Administration dosage":"...","Cancer subtype recorded in the data source":"...","Cancer subtype":"...","Primary or Metastatic":"...","Additional information about the cancer":"...","Original response status":"...","Response group":"...","Response group category":"..."}}]}}。records 必须完整覆盖当前批次输入 GSM，每个 GSM 正好一条，不得返回批次外 GSM。
输入：{_json(context)}"""


def gsm_facts_prompt(context: dict[str, Any]) -> str:
    """只从当前 GSM 抽取九个局部事实。"""
    return f"""{COMMON}
任务：仅从当前一个 GSM 抽取九个局部事实。所有字段只能使用当前 GSM，不得借用 GSE、论文摘要或其他 GSM；字段未知时保留该 GSM，并填写 `unknown: <具体中文原因>`。
字段要求：
- Sampling time：规范拼写、大小写和表达结构。常用表达包括 Baseline、Screening、Pre-treatment、Pre-dose、Pre-infusion、On-treatment、Post-treatment、Post-dose、Post-infusion、Follow-up、Relapse、Progression、Acquired resistance、Cycle N Day N。例如 `post treatment day 7` 可写为 `Post-treatment: Day 7`。不执行数值或单位换算，不得计算日期差：`7 days` 不改成 `1 week`，`24 hours` 不改成 `1 day`。只有 D7、T2 等标签而参照事件不明确时保留原标签，不自行解释。
- Sampling location：记录当前 GSM 明确提供的最具体实际采样部位，如 Lung tumor、Axillary lymph node、Peripheral blood 或 Bone marrow aspirate。不得根据癌种反推部位，也不得把 CD45+ cells 等处理后细胞群写入本字段。仅当当前 GSM 明确出现 PBMC、PBMCs、peripheral blood mononuclear cell 或 peripheral blood mononuclear cells 时，Sampling location 和 Sampling location category 均可写 Peripheral blood；该例外不扩展到 whole blood、buffy coat 或其他血液相关表达。
- Sampling location category：按当前样本实际来自哪里给出粗粒度类别，常用写法包括 Tumor tissue、Non-tumor tissue、Peripheral blood、Bone marrow、Lymph node、Ascites、Pleural effusion、Other body fluid、Cell culture、Organoid/tissue culture、Other biological material，但输出不受枚举限制。不得按患者癌种代替实际样本来源分类。
- Sampling cell：记录从采样材料中初始取得、作为后续处理输入的细胞或细胞群，如 PBMC、BMMC、tumor cell suspension 或 nuclei；不要把后续分选得到的最终入库细胞群混入本字段，也不能用聚类结果反推。
- Cell sorting：记录建库前是否进一步分选、富集或去除，以及最终入库细胞群，如 FACS-sorted live CD45+ cells 或 MACS-enriched CD8+ T cells。只有来源明确说明使用全部细胞且未分选时才写 No sorting; whole-cell suspension；未记录分选时必须写 `unknown: 当前GSM未说明建库前的细胞分选或富集过程`。
- Number of cells in the sample：记录当前 GSM 明确对应的细胞数；有多种口径时优先 after QC，其次 loaded，并保留原始口径。不得使用 GSE 总数分摊或自行计算。
- Technology：先识别当前 GSM 的原始技术描述，再按来源证据输出规范技术名称。常用写法包括 10x Genomics Chromium、Smart-seq2、Microwell-seq、Drop-seq、inDrop、CEL-seq2、Seq-Well、BD Rhapsody。来源明确提供 assay、端类型或化学版本时保留，如 10x Genomics Chromium 3' Gene Expression v3；没有版本证据时只写技术家族。不得把 Illumina 等测序仪、仪器型号或 GPL 编号写入 Technology；Platform 由代码生成，不在本任务输出。
- Age：记录当前 GSM 对应供体或动物的年龄，保留原始数值、单位和表达；不使用 GSE 队列范围或其他 GSM 的年龄补全。
- Sequencing method：记录当前 GSM 的数据模态或检测方法，暂不限定分类值；可综合当前 GSM 自身的 library、source、description 等字段判断。
输出：{{"Sampling time":"...","Sampling location":"...","Sampling location category":"...","Sampling cell":"...","Cell sorting":"...","Number of cells in the sample":"...","Technology":"...","Age":"...","Sequencing method":"..."}}。
当前 GSM：{_json(context)}"""


def compression_prompt_en(context: dict[str, Any]) -> str:
    return f"""{COMMON_EN}
Task: compress the design evidence for each GSM into one design_summary of no more than about 50 words.
Field rules:
- gsm_id: return the input GSM ID exactly; do not rewrite or invent IDs.
- design_summary: retain subject/model IDs, species, experimental group, intervention and dose, sampling time, cancer type/cohort, design-distinguishing material, pairing or replicate IDs; omit technology, age, cell counts, and mechanistic speculation.
Output: {{"summaries":[{{"gsm_id":"GSM...","design_summary":"..."}}]}}. Cover every input GSM exactly once.
Input: {_json(context)}"""


def discovery_prompt_en(context: dict[str, Any]) -> str:
    return f"""{COMMON_EN}
Task: identify every independent design in the GSE and decide whether it enters the main table. Split different intervention arms, independent dose arms, models, or species; do not split tissue sites, patients, technical processing, or technical replicates.
For status, first fix one biological subject/model and one intervention arm. Then ignore the number of treatment/control groups, dose groups, preparation methods, and model states, and count only distinct sampling stages on that intervention axis that are directly supported by GSM evidence. Set include only when at least two stages are supported. Multiple GSMs, groups, conditions, or preparation methods do not prove multiple stages. A design sampled at one stage only is a cross-sectional comparison and must be exclude. Use uncertain when the stage or GSM-to-stage assignment cannot be established.
A control and a treated sample collected after the same elapsed time do not create a pre/post relationship. Call a sample Baseline or pre-intervention only when its source explicitly says it was collected before the current intervention. If time_relationship contains only one common stage, or lacks both an independent baseline and a second explicit stage, status must not be include.
Field rules:
- gse_summary: summarize the subject/model, main intervention, sampling stages, and design scope in English; do not add an unstated purpose or mechanism.
- subject_model_scope: describe the patients, animals, cell lines, clones, or other biological units covered by this design.
- intervention_arm: describe one intervention arm and necessary dose; do not merge all interventions in the study.
- time_relationship: describe the pre/post or multi-stage relationship supported by specific GSMs.
- pairing_description: state whether explicit subject IDs or reliable naming rules support pairing; never pair by GSM order, adjacent IDs, or matching suffixes alone.
- experiment_design: describe subject/model, current intervention arm, sampling relationship, and pairing in English. Include only source-supported purpose; omit library technology, GSM lists, and mechanistic speculation.
- assignment_criteria: state the subject, intervention, and timeline clues used to assign GSMs.
- shared_baseline_criteria: state which explicitly pre-intervention GSMs may serve as Baseline; do not treat an ordinary control as Baseline automatically.
- status: exactly include, exclude, or uncertain. include means a time-course design (at least two sampling stages on one intervention axis) that enters the main table with full fields; exclude means a non-time-course/cross-sectional design (all groups sampled at one stage) that still enters the main table, but Sampling time, Original response status, Response group, Response group category, and EMT relevance are marked "不适用-非时序"; uncertain means insufficient evidence and the design does not enter the main table.
- status_reason: null for include; a specific English reason for exclude or uncertain.
- emt_relevance: state whether the source explicitly studies, induces, inhibits, or tracks EMT/MET. Do not infer it from metastasis, invasion, resistance, TGF-beta alone, or MET genes; use `unknown: <specific reason>` when unsupported.
Output: {{"gse_summary":"...","designs":[{{"subject_model_scope":"...","intervention_arm":"...","time_relationship":"...","pairing_description":"...","experiment_design":"...","assignment_criteria":"...","shared_baseline_criteria":"...","status":"include|exclude|uncertain","status_reason":null or "...","emt_relevance":"..."}}]}}. Do not create design_key or return GSM members.
Input: {_json(context)}"""


def assignment_prompt_en(context: dict[str, Any]) -> str:
    return f"""{COMMON_EN}
Task: assign every GSM in the current batch to the defined designs. A shared Baseline may belong to multiple designs. Each GSM must occur in at least one design's gsm_ids or in unassigned_gsms, but never both. Use each design_key at most once; do not duplicate IDs within gsm_ids; omit designs with no members.
Field rules:
- design_key: use only temporary design identifiers present in the input; do not create or rewrite them.
- gsm_ids: include only real GSM IDs from the current batch with evidence for that design.
- unassigned_gsms.gsm_id: return an input GSM ID exactly when it cannot be assigned reliably.
- unassigned_gsms.reason: give a specific English reason.
Output: {{"design_assignments":[{{"design_key":"D1","gsm_ids":["GSM..."]}}],"unassigned_gsms":[{{"gsm_id":"GSM...","reason":"..."}}]}}.
Input: {_json(context)}"""


def relationship_prompt_en(context: dict[str, Any]) -> str:
    """Extract relationship fields for a batch of GSMs against the current design."""
    briefs = context.get("paper_briefs") or []
    briefs_text = "\n".join(f"- {item['paper_id']}: {item['brief']}" for item in briefs) or "none"
    return f"""{COMMON_EN}
Task: using the current design (time-course include or non-time-course exclude), jointly extract relationship fields for the current GSM batch. Return exactly one record per input GSM. The current GSM is the primary evidence; its metadata has priority for direct facts. Use design context only to explain subject, group, and timeline already established for this sample.
Paper brief: the compressed brief of papers linked to this dataset is provided as cohort-level background:
{briefs_text}
Usage boundaries:
1. Brief information may be used only when consistent with the current GSM or design evidence; on conflict, the current GSM wins.
2. A statement that the cohort received a treatment does not mean every GSM in the batch received it; judge each GSM on its own evidence.
3. The brief may not be used to infer a specific GSM's Patient ID (unless the brief or design gives an explicit mapping).
4. With no brief (0 papers), ignore this section and follow the original rules.
Compare facts only after judging each GSM's pre-sampling state. Cross-sample comparison may recover supported correspondence and normalize equivalent wording, but never replace per-GSM evidence.
Consistency boundaries: use one expression for an explicitly identified subject across its GSMs. If no recoverable ID is supplied, use the same `unknown: <specific reason>` for that subject; never invent Patient_1, Patient_62, P1, or similar IDs. Normalize equivalent treatment, cancer, and response concepts consistently, but preserve each GSM's source wording in recorded-in-source fields. An explicitly pre-intervention Baseline must be Control and must not inherit treatment from other GSMs. Do not overwrite true differences in patient, dose, time, treatment state, or response. Never infer relationships from GSM order, adjacency, similar names, or all treatments/cancers/doses/response labels mentioned somewhere in the GSE.
Field rules:
- Sample ID: return the input GSM ID exactly.
- Patient ID: align the field name with scCT-DB while covering patient, animal, cell-line, clone, or biological replicate IDs. Use only explicit and consistent naming evidence; technical replicate IDs do not belong here.
- Therapeutic regimen recorded in the data source: preserve the source wording for intervention actually received before sampling; do not record future plans; explicit pre-intervention Baseline is Control.
- Therapeutic regimen: normalize only when current evidence supports it; do not expand drug knowledge externally. Otherwise use a specific unknown reason.
- Additional information about the therapeutic regimen: record prior combination, sequence, cycle, discontinuation, prior therapy, or relative dosing time; do not repeat regimen or dose.
- Drug type: use source-supported broad types such as Drug, Antibody, Radiotherapy, Cell therapy, Gene perturbation, or Control; do not infer mechanism. Pre-intervention Baseline is Control.
- Administration dosage: preserve source-supported dose, unit, route, frequency, duration, or infusion amount. Baseline is `unknown: no current-design intervention before sampling`.
- Cancer subtype recorded in the data source: preserve the source diagnosis, pathology, or clinical subtype for the represented subject; do not infer from title, indication, or outside knowledge.
- Cancer subtype: normalize only with explicit support; otherwise use a specific unknown reason.
- Primary or Metastatic: record explicit primary, metastatic, or other status; do not infer metastasis from site, stage, or advanced.
- Additional information about the cancer: record stage, relapse, refractory status, pathology, or molecular subtype not fitting the previous fields.
- Original response status: preserve the source label for the sample or subject, such as CR, PR, SD, PD, Responder, or Non-responder; do not use a cohort label without explicit assignment.
- Response group: infer only from supported labels; CR/PR may be Response and SD/PD may be Non-response. Otherwise use a specific unknown reason.
- Response group category: fill only when the source explicitly supports Primary response, Primary non-response, or Acquired resistance. A single PD does not prove Acquired resistance.
Output: {{"records":[{{"Sample ID":"GSM...","Patient ID":"...","Therapeutic regimen recorded in the data source":"...","Therapeutic regimen":"...","Additional information about the therapeutic regimen":"...","Drug type":"...","Administration dosage":"...","Cancer subtype recorded in the data source":"...","Cancer subtype":"...","Primary or Metastatic":"...","Additional information about the cancer":"...","Original response status":"...","Response group":"...","Response group category":"..."}}]}}. Cover the current batch exactly once and never return an out-of-batch GSM.
Input: {_json(context)}"""


def gsm_facts_prompt_en(context: dict[str, Any]) -> str:
    return f"""{COMMON_EN}
Task: extract nine local facts from exactly one GSM. Use only this GSM; do not borrow from the GSE, paper abstract, or other GSM. If unknown, retain the GSM and write `unknown: <specific reason>`.
Field rules:
- Sampling time: normalize spelling, case, and structure. Common forms include Baseline, Screening, Pre-treatment, Pre-dose, Pre-infusion, On-treatment, Post-treatment, Post-dose, Post-infusion, Follow-up, Relapse, Progression, Acquired resistance, and Cycle N Day N. For example, `post treatment day 7` becomes `Post-treatment: Day 7`. Do not convert numbers or units or calculate date differences (`7 days` stays `7 days`; `24 hours` stays `24 hours`). Preserve D7 or T2 when the reference event is unclear.
- Sampling location: record the most specific actual sampling site explicitly supplied, such as Lung tumor, Axillary lymph node, Peripheral blood, or Bone marrow aspirate. Do not infer from cancer type or put post-processing cell populations here. Only explicit PBMC/PBMCs/peripheral blood mononuclear cell(s) permits Peripheral blood for both location fields; this exception does not include whole blood or buffy coat.
- Sampling location category: give a coarse category based on actual material, e.g. Tumor tissue, Non-tumor tissue, Peripheral blood, Bone marrow, Lymph node, Ascites, Pleural effusion, Other body fluid, Cell culture, Organoid/tissue culture, or Other biological material. Do not substitute cancer type.
- Sampling cell: record the cells or population initially obtained from the material and used as downstream input, e.g. PBMC, BMMC, tumor cell suspension, or nuclei; do not use the final sorted population or clustering results.
- Cell sorting: record pre-library sorting, enrichment, depletion, and final loaded population, e.g. FACS-sorted live CD45+ cells or MACS-enriched CD8+ T cells. Write `No sorting; whole-cell suspension` only when explicitly stated; otherwise use `unknown: this GSM does not describe pre-library sorting or enrichment`.
- Number of cells in the sample: record an explicit cell count; prefer after-QC, then loaded, and retain the source qualifier. Do not divide GSE totals or calculate.
- Technology: identify the original technology and output a standard name, e.g. 10x Genomics Chromium, Smart-seq2, Microwell-seq, Drop-seq, inDrop, CEL-seq2, Seq-Well, or BD Rhapsody. Preserve an explicitly supplied assay/read/chemistry version; without evidence use only the technology family. Do not put Illumina instruments, instrument models, or GPL IDs here; Platform is generated by code.
- Age: record the donor or animal age for this GSM with original value, unit, and wording; do not use cohort ranges or other GSMs.
- Sequencing method: record the data modality or detection method supported by this GSM's library, source, and description fields.
Output: {{"Sampling time":"...","Sampling location":"...","Sampling location category":"...","Sampling cell":"...","Cell sorting":"...","Number of cells in the sample":"...","Technology":"...","Age":"...","Sequencing method":"..."}}.
Current GSM: {_json(context)}"""


# ---------------------------------------------------------------------------
# Judge 裁判提示词（DeepEval 本地评测）。与生产抽取提示词一致，中英两版。
# ---------------------------------------------------------------------------

JUDGE_ROLE = "你是一个严格的 GEO 单细胞元数据抽取质量评审员。只依据提供的证据，不使用外部知识。"
JUDGE_ROLE_EN = (
    "You are a strict quality reviewer for GEO single-cell metadata extraction. "
    "Judge only from the supplied evidence and never use outside knowledge."
)

JUDGE_RUBRICS: dict[str, dict[str, Any]] = {
    "discover_experiment_designs": {
        "criteria": (
            "只依据提供的证据判断设计是否真正具有干预时序；检查干预臂拆分、至少两个明确采样阶段、"
            "伪时序排除、EMT 判定和 include/exclude/uncertain 的证据理由。不得使用外部知识补全事实。"
            "exclude 非时序设计仍进入主表，但其时序/疗效字段应标记为不适用。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中的证据，不用外部知识补全实验事实。",
            "核对干预时序、干预臂、采样阶段和配对关系是否被候选输出正确表达。",
            "检查伪时序、EMT relevance 与 status/status_reason 是否符合证据边界。",
            "对证据未覆盖的结论降低评价，不因 JSON 结构完整而默认正确。",
            "给出候选输出中最具体的语义错误或证据支持理由。",
        ),
    },
    "assign_gsms_to_designs": {
        "criteria": (
            "只依据提供的证据判断每个 GSM 是否被正确分配到实验设计；检查完整覆盖、共享 Baseline、"
            "多设计归属、未分配原因和设计准入边界，禁止凭空添加或遗漏 GSM。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中的证据，不使用外部知识推断 GSM 归属。",
            "核对每个证据中的 GSM 是否被分配、未分配或按规则共享，且没有非法重复。",
            "检查 design_key、unassigned reason 和设计准入边界是否得到证据支持。",
            "把覆盖、重复和遗漏等确定性契约问题与语义问题分别考虑。",
            "证据不足时降低评价，并说明具体缺少的归属依据。",
        ),
    },
    "extract_design_relationships": {
        "criteria": (
            "只依据提供的证据判断关系字段是否严格归属于当前 GSM 和当前实验设计；检查 Patient ID 的"
            "广义实验单位语义、Therapeutic regimen recorded in the data source 与 Therapeutic regimen、"
            "Cancer subtype recorded in the data source 与 Cancer subtype 的原始/规范表达，以及剂量、"
            "Original response status、Response group 和 Response group category；禁止把组级信息无条件下推。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中的证据，不用外部知识补足关系字段。",
            "逐条核对当前设计成员的 Patient ID、治疗、剂量、癌种和疗效字段来源。",
            "检查 recorded 与规范字段是否区分，并拒绝没有逐样本依据的组级下推。",
            "核对 records 是否与证据中的 GSM 一一对应且没有额外样本。",
            "证据不支持时要求 unknown 及具体原因，而不是猜测具体值。",
        ),
    },
    "extract_gsm_facts": {
        "criteria": (
            "只依据提供的当前 GSM 证据判断 GSM-only 事实；检查 Sampling time 是否规范表达但未执行单位换算"
            "或日期计算、Sampling location 是否为最具体实际采样部位、Sampling cell 与 Cell sorting 是否区分、"
            "Technology 是否为建库技术且未混入 Platform，以及细胞数、年龄、测序方法和 unknown 回填；"
            "禁止借用其他样本或论文信息。"
        ),
        "evaluation_steps": (
            "只使用 retrieval_context 中当前 GSM 的证据，不使用其他 GSM、论文或外部知识。",
            "核对九个事实字段是否来自当前 GSM，并区分采样细胞、最终入库细胞和分选信息。",
            "检查 Sampling time、Sampling location 和 Technology 是否按项目定义表达且未越界换算。",
            "未知字段必须写出非空的证据原因，不能通过猜测填充或删除样本。",
            "指出最具体的字段错误、证据支撑或证据缺口。",
        ),
    },
}

JUDGE_RUBRICS_EN: dict[str, dict[str, Any]] = {
    "discover_experiment_designs": {
        "criteria": (
            "Judge, using only the supplied evidence, whether the design genuinely has an intervention "
            "timeline; check intervention-arm splitting, at least two explicit sampling stages, exclusion "
            "of pseudo-timelines, EMT determination, and the evidence basis for include/exclude/uncertain. "
            "Do not supplement facts with outside knowledge. "
            "Exclude non-time-course designs still enter the main table, but their time/response fields should be marked not-applicable. "
        ),
        "evaluation_steps": (
            "Use only the evidence in retrieval_context; do not supplement experimental facts with outside knowledge.",
            "Verify that the intervention timeline, intervention arms, sampling stages, and pairing relationships are correctly expressed in the candidate output.",
            "Check that pseudo-timelines, EMT relevance, and status/status_reason stay within the evidence boundary.",
            "Downgrade conclusions not covered by the evidence; do not assume correctness merely because the JSON structure is complete.",
            "Point out the most specific semantic error or evidence-supported reason in the candidate output.",
        ),
    },
    "assign_gsms_to_designs": {
        "criteria": (
            "Judge, using only the supplied evidence, whether each GSM is correctly assigned to experimental "
            "designs; check complete coverage, shared Baselines, multi-design membership, unassigned reasons, "
            "and design admission boundaries; do not invent or omit GSMs."
        ),
        "evaluation_steps": (
            "Use only the evidence in retrieval_context; do not infer GSM membership from outside knowledge.",
            "Verify that each evidenced GSM is assigned, unassigned, or shared per the rules, with no illegal duplication.",
            "Check that design_key, unassigned reasons, and design admission boundaries are supported by evidence.",
            "Consider deterministic contract issues such as coverage, duplication, and omission separately from semantic issues.",
            "Downgrade when evidence is insufficient and state the specific missing membership basis.",
        ),
    },
    "extract_design_relationships": {
        "criteria": (
            "Judge, using only the supplied evidence, whether the relationship fields strictly belong to the "
            "current GSM and current experimental design; check the generalized experimental-unit semantics of "
            "Patient ID, the raw/normalized expressions of Therapeutic regimen recorded in the data source vs "
            "Therapeutic regimen and Cancer subtype recorded in the data source vs Cancer subtype, plus dosage, "
            "Original response status, Response group, and Response group category; do not unconditionally push "
            "group-level information down."
        ),
        "evaluation_steps": (
            "Use only the evidence in retrieval_context; do not supplement relationship fields with outside knowledge.",
            "Check the source of Patient ID, treatment, dosage, cancer type, and response fields for each current design member.",
            "Check that recorded and normalized fields are distinguished, and reject group-level down-pushing without per-sample support.",
            "Verify that records correspond one-to-one with the evidenced GSMs and contain no extra samples.",
            "Require unknown with a specific reason when evidence does not support a value, instead of guessing a concrete value.",
        ),
    },
    "extract_gsm_facts": {
        "criteria": (
            "Judge GSM-only facts using only the supplied current-GSM evidence; check that Sampling time is "
            "normalized without unit conversion or date calculation, Sampling location is the most specific "
            "actual sampling site, Sampling cell is distinguished from Cell sorting, Technology is a "
            "library-construction technology not mixed with Platform, plus cell count, age, sequencing method, "
            "and unknown backfilling; do not borrow from other samples or papers."
        ),
        "evaluation_steps": (
            "Use only the current GSM's evidence in retrieval_context; do not use other GSMs, papers, or outside knowledge.",
            "Verify that the nine fact fields come from the current GSM and distinguish sampled cells, final loaded cells, and sorting information.",
            "Check that Sampling time, Sampling location, and Technology follow project definitions without out-of-scope conversion.",
            "Unknown fields must carry a non-empty evidence reason; do not fill by guessing or drop samples.",
            "Point out the most specific field error, evidence support, or evidence gap.",
        ),
    },
}

JUDGE_INPUT_TEMPLATE = "评测任务：{task_name}\n评测标准：{criteria}\n实体：{entity_id}"
JUDGE_INPUT_TEMPLATE_EN = "Evaluation task: {task_name}\nEvaluation criteria: {criteria}\nEntity: {entity_id}"

# 标签含结尾冒号，保证中英两版输出格式一致。
_JUDGE_LABELS_ZH = ("任务：", "评审标准：", "固定评估步骤：\n", "输入：")
_JUDGE_LABELS_EN = ("Task: ", "Evaluation criteria: ", "Fixed evaluation steps:\n", "Input: ")


def _check_judge_language(language: str) -> None:
    if language not in {"zh", "en"}:
        raise ValueError("language must be 'zh' or 'en'")


def judge_input_text(
    task_name: str, criteria: str, entity_id: str, *, language: str = "zh"
) -> str:
    """渲染 DeepEval LLMTestCase 的 input：评测任务、评测标准与实体。"""
    _check_judge_language(language)
    template = JUDGE_INPUT_TEMPLATE_EN if language == "en" else JUDGE_INPUT_TEMPLATE
    return template.format(task_name=task_name, criteria=criteria, entity_id=entity_id)


def judge_prompt(context: dict[str, Any], *, language: str = "zh") -> str:
    """返回任务的评审标准与固定评估步骤（兼容调用者使用的完整文本）。"""
    _check_judge_language(language)
    task_name = context["task_name"]
    rubrics = JUDGE_RUBRICS_EN if language == "en" else JUDGE_RUBRICS
    rubric = rubrics.get(task_name)
    if rubric is None:
        raise ValueError(f"no judge rubric for task: {task_name}")
    steps = "\n".join(
        f"{index}. {step}" for index, step in enumerate(rubric["evaluation_steps"], 1)
    )
    role = JUDGE_ROLE_EN if language == "en" else JUDGE_ROLE
    task_label, criteria_label, steps_label, input_label = (
        _JUDGE_LABELS_EN if language == "en" else _JUDGE_LABELS_ZH
    )
    return (
        f"{role}\n"
        f"{task_label}{task_name}\n"
        f"{criteria_label}{rubric['criteria']}\n"
        f"{steps_label}{steps}\n"
        f"{input_label}{_json(context)}"
    )
