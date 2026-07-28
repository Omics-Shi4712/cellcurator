from __future__ import annotations

import json
from typing import Any


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# 所有业务 Prompt 共用的证据边界与输出约束，避免各阶段采用不同的事实标准。
COMMON = """只依据提供的 GEO 元数据，不使用外部知识。所有字段必须非空；无法可靠判断时使用 `unknown: <简洁中文原因>`。仅返回 JSON。"""


def compression_prompt(context: dict[str, Any]) -> str:
    """压缩逐 GSM 设计证据，服务于元数据过长时的分块处理和后续设计识别。"""
    return f"""{COMMON}
任务：将每个 GSM 的设计证据压缩成一句不超过约 120 字的 design_summary。保留对象/模型编号、实验组、干预和剂量、采样时间、癌种/队列、区分设计所需材料、配对或重复编号；不得包含技术、年龄、细胞数或机制推测。
输出：{{"summaries":[{{"gsm_id":"GSM...","design_summary":"..."}}]}}，必须覆盖输入全部 GSM 且不重复。
输入：{_json(context)}"""


def discovery_prompt(context: dict[str, Any]) -> str:
    """识别 GSE 内的独立时序设计，决定哪些研究问题具备进入主表的资格。"""
    return f"""{COMMON}
任务：发现 GSE 中所有独立设计。不同干预臂、独立剂量臂、模型或物种必须拆分；组织部位、患者、技术重复不拆分。
判断 status 时必须按以下顺序：先固定同一研究对象和一个干预臂；再忽略处理组、对照组、剂量组和模型状态的数量，只计算该干预轴上能够由具体 GSM 证明的不同采样阶段；只有阶段数至少为两个时才可以 include。多个 GSM、多个实验组或多个处理条件不等于多个采样阶段。若所有组都在同一个阶段采样，这只是该阶段下的横向条件比较，必须 exclude。证据不足以确认阶段或把 GSM 定位到阶段时应为 uncertain。
对照和处理经历相同时间长度，不会自动形成干预前后关系；一个样本只有在来源明确表明其采集于当前干预发生前时，才能称为 Baseline 或干预前样本。如果 time_relationship 只能写出一个共同采样阶段，或者 shared_baseline_criteria 表明没有独立基线，同时也没有第二个明确阶段，则 status 不得为 include。
experiment_design 用中文写明对象、当前干预臂、时间关系和配对方式。EMT 只有来源明确研究 EMT/MET 转化才为 Yes，MET 基因、转移、侵袭、耐药或单独 TGF-beta 不能推断 Yes。
输出：{{"gse_summary":"中文", "designs":[{{"subject_model_scope":"...","intervention_arm":"...","time_relationship":"...","pairing_description":"...","experiment_design":"中文","assignment_criteria":"...","shared_baseline_criteria":"...","status":"include|exclude|uncertain","status_reason":null或中文原因,"emt_relevance":"Yes|No|unknown: 原因"}}]}}。不要生成 design_key，不返回 GSM 成员。
输入：{_json(context)}"""


def pattern_prompt(context: dict[str, Any]) -> str:
    """合并超大 GSE 的分块设计模式，为全局设计识别提供精简且不重复的证据。"""
    return f"""{COMMON}
任务：把当前一批逐 GSM 设计摘要合并为少量设计模式，只保留对象/模型、干预臂和剂量、时间关系、配对线索及共享 Baseline 规则。此步骤只压缩证据，不判断最终纳入状态，不生成最终设计，不遗漏当前批次中互不相同的模式。
输出：{{"patterns":["中文设计模式1","中文设计模式2"]}}。
输入：{_json(context)}"""


def assignment_prompt(context: dict[str, Any]) -> str:
    """把每个 GSM 分配到已识别设计，建立主表生成所需的设计成员关系。"""
    return f"""{COMMON}
任务：把当前批次每个 GSM 分配给已定义设计。允许共享 Baseline 同时属于多个设计。每个 GSM 必须至少出现在一个 design 的 gsm_ids 中，或出现在 unassigned_gsms；两者不能同时出现。没有成员的设计省略。
输出：{{"design_assignments":[{{"design_key":"D1","gsm_ids":["GSM..."]}}],"unassigned_gsms":[{{"gsm_id":"GSM...","reason":"中文"}}]}}。
输入：{_json(context)}"""


def relation_prompt(context: dict[str, Any]) -> str:
    """抽取 GSM 在当前设计中的对象、干预和癌症关系字段，表达跨样本实验语境。"""
    return f"""{COMMON}
任务：为当前 include 设计的每个 GSM 抽取关系字段，每个输入 GSM 正好一条。只写采样前实际发生的干预；Baseline 的 Intervention 和 Intervention type 必须为 Control，剂量为 unknown: 采样前未接受当前设计的干预。不得按相邻编号或顺序配对。癌症信息以 GSM 为先，只可继承输入中明确证明适用于该对象/组的信息。
Intervention type 仅可为 Control/Drug/Radiotherapy/Cell therapy/Genetic intervention/Biological stimulation/Physical/environmental intervention/Surgery/Other/unknown:原因。Primary or Metastatic 仅可为 Primary/Metastatic/Mixed/unknown:原因。
输出：{{"records":[{{"Sample ID":"GSM...","Subject/Model ID":"...","Intervention":"...","Additional intervention information":"...","Intervention type":"...","Administration dosage":"...","Cancer subtype recorded in the data source":"...","Primary or Metastatic":"...","Additional information about the cancer":"..."}}]}}。
输入：{_json(context)}"""


def gsm_facts_prompt(context: dict[str, Any]) -> str:
    """抽取单个 GSM 的局部事实，保证样本级字段不被 GSE 或其他 GSM 的信息污染。"""
    return f"""{COMMON}
任务：仅从当前一个 GSM 抽取九个局部事实。Sampling time 原样保留当前 GSM 的阶段/时间，不换算、不从其他样本推断。位置、材料、分选、细胞数、建库技术、年龄和模态均不得借用 GSE 信息。未记录分选不能写 No sorting。细胞数优先 after QC，其次 loaded。Technology 是建库技术而非测序仪。
Sampling location category 仅可为 实体组织/外周血/骨髓/体腔积液/其他体液/细胞培养物/组织或类器官培养物（写作 `组织/类器官培养物`）/其他生物材料/unknown:原因。
Sequencing method 仅在 GSM 自身可确认时写 scRNA-seq/snRNA-seq/CITE-seq；独立 VDJ、bulk RNA-seq、scATAC、空间组学或无法确认均写 unknown: 明确原因。
输出：{{"Sampling time":"...","Sampling location":"...","Sampling location category":"...","Sampling cell":"...","Cell sorting":"...","Number of cells in the sample":"...","Technology":"...","Age":"...","Sequencing method":"..."}}。
当前 GSM：{_json(context)}"""
