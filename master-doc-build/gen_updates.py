# -*- coding: utf-8 -*-
"""生成主文档更新内容：业务化流程图 + 字段字典表（字段×定义×提示词要点）。"""
import html

# ---------- 1. 业务化流程图（去代码化） ----------
FLOWCHART = """flowchart TD
    A["GEO/PubMed 元数据<br/>GSE / GSM / 论文摘要"]
    B["汇总待抽取样本"]
    C1["设计线 · 按数据集并行"]
    C2["样本线 · 按样本并行"]
    D["① 实验设计识别<br/>找出数据集内的独立时序设计"]
    E["② 样本归组<br/>归入所属设计：纳入 / 排除 / 待定"]
    F["③ 关系字段抽取<br/>患者 / 治疗方案 / 癌种 / 疗效<br/>（可参考论文摘要作背景）"]
    G["④ 样本事实抽取<br/>采样时间 / 采样部位 / 细胞 / 分选<br/>技术 / 年龄 / 测序方法"]
    H["合并两线结果"]
    I["补全确定性字段<br/>样本 ID / 数据集 / 平台 / 物种 / PMID"]
    J["36 列 scCT-DB 对齐样本表"]
    A --> B
    B --> C1
    B --> C2
    C1 --> D --> E --> F
    C2 --> G
    F --> H
    G --> H
    H --> I --> J"""

# ---------- 2. 字段字典（36 列，来自 field_spec + prompts.py 实际实现） ----------
# (序号, 字段名, 定义, 当前提示词要点)
FIELDS = [
    ("1", "scCT-DB dataset ID", "当前项目没有对应策展数据源，固定留空。", "无（固定空列，不进入模型任务）"),
    ("2", "Experiment design ID", "仅由 GSE 与完整成员集哈希确定性生成的稳定 ID，长期固定，不依赖模型文本。", "无（确定性生成；仅由 GSE+成员集决定，长期固定）"),
    ("3", "Sample ID", "当前 GEO 样本 accession（GSM）。", "无（确定性复制；原样返回当前输入 GSM ID）"),
    ("4", "Patient ID", "患者、动物、细胞系、克隆或生物学重复等实验单位编号。", "关系任务：对齐 scCT-DB 但语义覆盖实验单位；允许按设计内明确一致的命名规则恢复共同编号；禁止按 GSM 顺序/相邻编号配对；来源无编号时用一致的 unknown:原因，不得创造编号"),
    ("5", "Source dataset", "直接包含当前 GSM 且设计实际所属的 GSE accession。", "无（确定性复制）"),
    ("6", "Experiment design", "研究对象、当前干预臂、采样时间关系和配对方式的中文说明。", "设计发现任务生成；不写建库技术、逐个 GSM 清单或机制猜测"),
    ("7", "Experiment design type", "设计类型标签：时序 / 非时序。", "无（确定性生成：include→时序，exclude→非时序）"),
    ("8", "Therapeutic regimen recorded in the data source", "数据源对当前样本采样前实际干预的原始表达。", "关系任务：保留原始表达；明确的干预前 Baseline 写 Control；不记录未发生的后续计划"),
    ("9", "Therapeutic regimen", "按来源证据规范表达的治疗或实验干预名称。", "关系任务：证据明确支持时规范为一致名称；禁止外部药物知识扩写；证据不足写 unknown:原因，不复制原始字段充数"),
    ("10", "Therapeutic regimen ID", "当前不执行 DrugBank 等 ID 映射，固定留空。", "无（固定空列）"),
    ("11", "Additional information about the therapeutic regimen", "联合、序贯、周期、停药、既往治疗或相对给药时间等补充信息。", "关系任务：只记录采样前已发生的补充信息，不重复方案名称和剂量"),
    ("12", "Drug type", "广义干预类型（Drug / Antibody / Radiotherapy / Cell therapy / Gene perturbation / Control 等）。", "关系任务：沿用广义类型语义；不限定分类值、不用外部机制知识补分类；明确基线写 Control"),
    ("13", "Administration dosage", "剂量、单位、途径、频率、持续时间或输注量。", "关系任务：保留来源明确记录的值；不得把其他组剂量下推；Baseline 写 unknown:采样前未接受当前设计的干预"),
    ("14", "Cancer subtype recorded in the data source", "当前实验单位的原始癌症诊断、病理类型或临床亚型。", "关系任务：保留数据源原始表达；不能根据研究标题、药物适应证或外部常识补全"),
    ("15", "Cancer subtype", "按来源证据规范表达的癌种名称。", "关系任务：证据明确支持时规范为一致癌种；证据不足写 unknown:原因，不复制原始字段充数"),
    ("16", "DOID of cancer subtype", "当前不执行疾病本体映射，固定留空。", "无（固定空列）"),
    ("17", "Primary or Metastatic", "来源明确说明的原发、转移或其他状态。", "关系任务：只记录来源明确说明的状态；不能仅由采样部位、分期或 advanced 推断转移"),
    ("18", "Pediatric oncology", "当前不抽取，固定留空；不根据 Age 推断。", "无（固定空列）"),
    ("19", "Additional information about the cancer", "分期、复发、难治、病理或分子亚型等补充信息。", "关系任务：记录不能放入前两个癌种字段的信息"),
    ("20", "Sampling time", "相对于干预的采样时间或阶段（Baseline、Pre/Post-treatment、Cycle N Day N 等）。非时序设计下填 `不适用-非时序`。", "单 GSM 任务：规范拼写/大小写/表达结构；不换算数值单位、不算日期差；参照事件不明确时保留原标签"),
    ("21", "Sampling location", "材料实际采集或取得的最具体部位。", "单 GSM 任务：只记录当前 GSM 明确的最具体部位；不得按癌种反推、不得写处理后的细胞群；GSM 明确出现 PBMC/PBMCs 时允许写 Peripheral blood"),
    ("22", "Sampling location category", "采样位置和材料的粗分类。", "单 GSM 任务：按实际来源粗分类（常用 Tumor tissue / Peripheral blood / Bone marrow / Ascites 等，不受枚举限制）；不得按患者癌种代替"),
    ("23", "Sampling cell", "从采样材料初始取得、作为建库输入的细胞或细胞群。", "单 GSM 任务：记录初始取得、作为后续处理输入的细胞/细胞群；不混入分选后的最终入库细胞群，不用聚类结果反推"),
    ("24", "Cell sorting", "建库前执行的分选、富集或去除及最终入库细胞群。", "单 GSM 任务：只填明确记录；未说明时写 unknown:当前GSM未说明建库前的细胞分选或富集过程；仅明确全细胞未分选才写 No sorting"),
    ("25", "Number of cells in the sample", "当前 GSM 对应的细胞数及口径。", "单 GSM 任务：记录当前 GSM 明确细胞数；多口径优先 after QC 其次 loaded，保留原始口径；不分摊 GSE 总数"),
    ("26", "Original response status", "来源对当前样本或对象记录的原始疗效标签（CR/PR/SD/PD/Responder 等）。非时序设计下填 `不适用-非时序`。", "关系任务：保留来源原始标签；无明确归属不得用队列级标签补全"),
    ("27", "Response group", "按来源标签归纳的响应组。非时序设计下填 `不适用-非时序`。", "关系任务：CR/PR 可归为 Response，SD/PD 可归为 Non-response；含义不明确写 unknown:原因"),
    ("28", "Response group category", "原发响应、原发不响应或获得性耐药等总体类别。非时序设计下填 `不适用-非时序`。", "关系任务：仅来源明确支持原发响应/原发不响应/获得性耐药时填写；单个 PD 不足以判断获得性耐药"),
    ("29", "Source", "数据来源数据库，当前固定为 GEO。", "无（确定性生成：GEO 固定为 GEO）"),
    ("30", "Reference(Pubmed ID)", "GEO 官方关联或已有可靠映射中的 PMID。", "无（确定性复制：GEO 官方关联/可靠映射；多值分号连接）"),
    ("31", "Technology", "单细胞建库技术或化学版本。", "单 GSM 任务：识别原始技术描述后输出规范技术名；有版本证据保留版本，否则只写技术家族；不得写 Illumina 测序仪或 GPL 编号"),
    ("32", "Platform", "当前 GSM 的 platform_id 与 instrument_model。", "无（确定性生成：platform_id + \": \" + instrument_model；缺失写 unknown:当前GSM未提供测序平台信息）"),
    ("33", "Species", "当前 GSM 明确记录的物种。", "无（确定性复制：当前 GSM organism）"),
    ("34", "Age", "供体或动物年龄，保留原始数值、单位和表达。", "单 GSM 任务：保留当前 GSM 原始表达；不使用队列范围或其他 GSM 补全"),
    ("35", "Sequencing method", "数据模态或检测方法。", "单 GSM 任务：综合当前 GSM 自身 library/source/description 判断；不强制枚举"),
    ("36", "EMT relevance", "当前设计是否明确研究、诱导、抑制或追踪 EMT/MET 转化。非时序设计下填 `不适用-非时序`。", "设计发现任务：不能仅由转移/侵袭/耐药/单独 TGF-β 或 MET 基因推断；无法判断写 unknown:具体原因"),
]

# ---------- 3. 字段信息源映射（按序号） ----------
# 三类：GSE+GSM（跨样本关系/设计任务）、单 GSM（样本事实任务）、规则抽取（确定性/固定）
RELATION = "GSE+GSM（关系任务）"
DESIGN = "GSE+GSM（设计任务）"
FACT = "单 GSM"
RULE = "规则抽取"
EMPTY = "固定空列"
SOURCES = {
    "1": EMPTY, "2": RULE, "3": RULE, "4": RELATION, "5": RULE, "6": DESIGN,
    "7": RULE, "8": RELATION, "9": RELATION, "10": EMPTY, "11": RELATION, "12": RELATION,
    "13": RELATION, "14": RELATION, "15": RELATION, "16": EMPTY, "17": RELATION,
    "18": EMPTY, "19": RELATION, "20": FACT, "21": FACT, "22": FACT,
    "23": FACT, "24": FACT, "25": FACT, "26": RELATION, "27": RELATION,
    "28": RELATION, "29": RULE, "30": RULE, "31": FACT, "32": RULE,
    "33": RULE, "34": FACT, "35": FACT, "36": DESIGN,
}


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def field_table_xml() -> str:
    rows = ["<thead><tr><th>#</th><th>字段</th><th>定义</th><th>当前提示词（要点）</th><th>信息源</th></tr></thead>", "<tbody>"]
    for num, name, definition, prompt in FIELDS:
        rows.append(
            f"<tr><td>{num}</td><td><b>{esc(name)}</b></td><td>{esc(definition)}</td>"
            f"<td>{esc(prompt)}</td><td>{esc(SOURCES[num])}</td></tr>"
        )
    rows.append("</tbody>")
    return "<table>" + "".join(rows) + "</table>"


def main() -> None:
    import pathlib
    out = pathlib.Path("master-doc-build/updates")
    out.mkdir(parents=True, exist_ok=True)
    (out / "flowchart_business.xml").write_text(
        f'<whiteboard type="mermaid">\n{FLOWCHART}\n</whiteboard>', encoding="utf-8")
    (out / "field_dict.xml").write_text(
        "<h2>字段清单与当前提示词</h2><p>以下为 36 列字段的完整字典：定义 + 当前提示词要点 + 信息源（来自仓库 <code>extraction/prompts.py</code> 与 <code>docs/sample_info_v2_field_spec.md</code>）。信息源三类：<b>GSE+GSM</b>（跨样本关系/设计任务）、<b>单 GSM</b>（样本事实任务）、<b>规则抽取</b>（确定性生成/直接复制）；固定空列不进入模型任务。</p>"
        + field_table_xml(), encoding="utf-8")
    print("written:")


if __name__ == "__main__":
    main()
