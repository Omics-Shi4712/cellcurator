# -*- coding: utf-8 -*-
"""生成「小结：当前表能否存放非时序实验设计」XML 片段并追加到飞书主文档。

用法：python3 master-doc-build/gen_nontimecourse_summary.py
产出 sections/sec6_nontimecourse.xml，可被
  lark-cli docs +update --doc <token> --command append --content @<file>
直接喂入。
"""
import os

BASE = os.path.dirname(os.path.abspath(__file__))


def esc(text):
    """XML 文本转义：仅转义文本内容中的 & < >（标签本身不转义）。"""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# (序号, 字段, 类别, 能否存放, 原因)
ROWS = [
    # ---- 恒空 4 ----
    ("1", "scCT-DB dataset ID", "固定空列", "恒空（不涉及）", "项目无策展数据源，固定留空"),
    ("9", "Therapeutic regimen ID", "固定空列", "恒空（不涉及）", "不执行 DrugBank 等 ID 映射，固定留空"),
    ("15", "DOID of cancer subtype", "固定空列", "恒空（不涉及）", "不执行疾病本体映射，固定留空"),
    ("17", "Pediatric oncology", "固定空列", "恒空（不涉及）", "当前不抽取，固定留空"),
    # ---- 不能存 5 ----
    ("19", "Sampling time", "样本事实", "不能存", "时序语义；非时序单时间点横断面所有样本同一时间点、退化，无时间点只能 unknown"),
    ("25", "Original response status", "疗效", "不能存", "疗效标签（CR/PR/...）；非时序设计若不测疗效只能 unknown"),
    ("26", "Response group", "疗效", "不能存", "响应组归纳；同上"),
    ("27", "Response group category", "疗效", "不能存", "核心破坏点：Acquired resistance 需先初始响应再复发（时间演化），单时间点无此语义"),
    ("35", "EMT relevance", "设计级", "基本不能存", "「追踪转化」是动态语义；非时序静态对比至多写「研究 EMT」，否则 unknown"),
    # ---- 能存 26 ----
    ("2", "Experiment design ID", "确定性", "能存", "任何设计都有稳定 ID"),
    ("3", "Sample ID", "确定性", "能存", "GSM 直接复制"),
    ("4", "Patient ID", "关系", "能存", "广义实验单位编号，任何设计都有"),
    ("5", "Source dataset", "确定性", "能存", "GSE 直接复制"),
    ("6", "Experiment design", "设计级", "能存", "横断面设计也能写设计说明"),
    ("7", "Therapeutic regimen recorded in the data source", "治疗", "能存", "设计有干预（即使单时间点）即可记"),
    ("8", "Therapeutic regimen", "治疗", "能存", "同上规范表达"),
    ("10", "Additional information about the therapeutic regimen", "治疗", "能存", "联合/序贯/剂量等补充"),
    ("11", "Drug type", "治疗", "能存", "干预类型"),
    ("12", "Administration dosage", "治疗", "能存", "剂量/途径/频率"),
    ("13", "Cancer subtype recorded in the data source", "癌种", "能存", "原始癌种表达"),
    ("14", "Cancer subtype", "癌种", "能存", "规范癌种"),
    ("16", "Primary or Metastatic", "癌种", "能存", "原发/转移状态，单时间点可区分"),
    ("18", "Additional information about the cancer", "癌种", "能存", "分期/复发/难治等"),
    ("20", "Sampling location", "样本事实", "能存", "单样本固有属性"),
    ("21", "Sampling location category", "样本事实", "能存", "同上"),
    ("22", "Sampling cell", "样本事实", "能存", "同上"),
    ("23", "Cell sorting", "样本事实", "能存", "同上"),
    ("24", "Number of cells in the sample", "样本事实", "能存", "同上"),
    ("28", "Source", "确定性", "能存", "GEO"),
    ("29", "Reference(Pubmed ID)", "确定性", "能存", "文献 ID"),
    ("30", "Technology", "样本事实", "能存", "建库技术"),
    ("31", "Platform", "确定性", "能存", "测序平台"),
    ("32", "Species", "确定性", "能存", "物种"),
    ("33", "Age", "样本事实", "能存", "供体/动物年龄"),
    ("34", "Sequencing method", "样本事实", "能存", "检测方法"),
]

HEADER = ("#", "字段", "类别", "能否存放", "原因")


def build():
    out = [
        "<h1>小结：当前表能否存放非时序实验设计内容</h1>",
        "<p>此前主表对设计准入设了门槛：只有「同一干预轴上可被 GSM 证明的采样阶段 ≥ 2」的时序（干预前后 / 多时间点）设计才能进入主表；单时间点横断面等非时序设计被排除。根因是这张表对齐 scCT-DB，语义主轴是「干预 → 时间演化 → 疗效/耐药」——时间编码类字段在非时序下会退化或语义崩塌。</p>",
        "<p>对非时序设计逐字段核查：35 列中 4 列恒空（不涉及存储），26 列仍能存放合理信息（确定性列、癌种、治疗、样本事实），只有 5 列「时间/疗效编码」字段无法存放合理语义——其中 Response group category 最严重（Acquired resistance 必须先初始响应再复发，单时间点没有该语义）。</p>",
        "<h2>结论</h2>",
        "<p><b>已实施</b>：exclude（非时序/横断面）设计已进入主表，`Sampling time`、`Original response status`、`Response group`、`Response group category`、`EMT relevance` 5 列统一填 `不适用-非时序`，其余 26 列照常抽取。</p>",
        "<h2>35 个字段 × 非时序设计能否存放</h2>",
        "<p>说明：表中字段序号对应旧版 35 列 schema（本节产出时尚未升级到 36 列契约），序号不代表当前最新列序。</p>",
        "<table>",
        "<thead><tr>",
    ]
    for h in HEADER:
        out.append('<th background-color="light-gray">{}</th>'.format(esc(h)))
    out.append("</tr></thead>")
    out.append("<tbody>")
    for row in ROWS:
        out.append("<tr>")
        for cell in row:
            out.append("<td>{}</td>".format(esc(cell)))
        out.append("</tr>")
    out.append("</tbody>")
    out.append("</table>")
    path = os.path.join(BASE, "sections", "sec6_nontimecourse.xml")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print("wrote", path, "| rows:", len(ROWS))


if __name__ == "__main__":
    build()
