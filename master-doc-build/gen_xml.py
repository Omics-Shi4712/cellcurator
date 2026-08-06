#!/usr/bin/env python3
"""生成飞书主文档各节 Docx XML 片段。

读入 master-doc-build/ 下三份 CSV（v1 表 / v2 表 / 字段清单），按
docs/superpowers/plans/2026-08-04-feishu-master-doc.md 的 Task 3-7 内容规格，
生成 sections/sec{1..5}.xml（共 6 个文件，其中「三、版本详情」拆为
sec3_v1.xml 与 sec3_v2.xml 两个文件，分别对应 v1 / v2 小节）。

每份输出都是可被 `lark-cli docs +create / +update --command append --content @...`
直接喂入的完整 XML 片段。表格用标准 HTML 结构（thead 内 <th> 加背景色），
流程图用 <whiteboard type="mermaid">，旧文档引用用 <cite type="doc">。
"""

import csv
import os

BASE = os.path.dirname(os.path.abspath(__file__))
SECTIONS = os.path.join(BASE, "sections")

V1_CSV = os.path.join(BASE, "v1_table.csv")
V2_CSV = os.path.join(BASE, "v2_table.csv")
FIELD_CSV = os.path.join(BASE, "field_relation.csv")

# ---- 旧文档 token（计划 Global Constraints）----
DOC_V1_RESULT = "LHm4dZL1KokQuRx7jJhc4EzIntr"  # v1 结果
DOC_V2_REVIEW = "JYgFduoQdoHcWCxffdNcJSDbnmg"  # v2 评审
DOC_FIELD_DEF = "K9P0dZIlXosSbmxnRUJcHbhQnEd"  # 字段定义与 Prompt


def esc(text):
    """XML 文本转义：仅转义文本内容中的 & < >（标签本身不转义）。"""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def csv_to_table(csv_path, header_bg="light-gray", has_header=True):
    """读取 CSV，生成飞书 <table> XML。

    - has_header=True：首行为表头，<th> 加 background-color，其余行用 <td>。
    - has_header=False（field_relation.csv 无表头）：固定生成
      <th>#</th><th>字段</th> 两列表头，全部行进入 <tbody>。
    单元格文本经 esc() 转义。
    """
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if has_header:
        header, body = rows[0], rows[1:]
    else:
        header, body = ["#", "字段"], rows
    # 每个 <tr> 独占一行，便于 grep -c 按行统计表行数。
    out = ["<table>", "<thead><tr>"]
    for h in header:
        out.append('<th background-color="{}">{}</th>'.format(header_bg, esc(h)))
    out.append("</tr></thead>")
    out.append("<tbody>")
    for row in body:
        out.append("<tr>")
        for cell in row:
            out.append("<td>{}</td>".format(esc(cell)))
        out.append("</tr>")
    out.append("</tbody>")
    out.append("</table>")
    return "\n".join(out)


# ---- ① 项目与当前状态（Task 3）----

MERMAID_PIPELINE = """\
flowchart LR
    A[GEO/PubMed 元数据] --> B[Stage 1 识别实验设计]
    B --> C[设计内 GSM 归组 抽取干预与疾病关系]
    C --> D[Stage 2 抽取单 GSM 样本字段]
    D --> E[确定性合并]
    E --> F[36 列 scCT-DB 对齐样本表]"""


def sec1():
    return """<title>样本信息抽取 · 版本迭代与数据管理</title>
<h1>一、项目与当前状态</h1>
<h2>抽取流水线</h2>
<whiteboard type="mermaid">
{0}
</whiteboard>
<h2>当前状态</h2>
<callout emoji="📌">
<p><b>当前版本：</b>v2.1（36 列）　<b>最近评审：</b>2026-07-30　<b>数据规模：</b>5 GSE / 主表 14 行</p>
<p><b>待办：</b>4 条新增需求（Experiment design ID 长期固定 / Sampling location category 定义待定 / Sampling location 以原文为准 / 第二阶段抽取改通用性）</p>
<p><b>规范权威来源：</b>仓库 <code>docs/sample_info_v2_field_spec.md</code>（已同步实现）</p>
</callout>
""".format(MERMAID_PIPELINE)


# ---- ② 版本时间线（Task 4）----

def sec2():
    return """<h1>二、版本时间线</h1>
<table>
<thead><tr><th background-color="light-gray">版本</th><th background-color="light-gray">日期</th><th background-color="light-gray">关键变更</th><th background-color="light-gray">列数</th><th background-color="light-gray">数据范围</th><th background-color="light-gray">状态</th></tr></thead>
<tbody>
<tr><td>v1</td><td>~07-29</td><td>首版小批量抽取</td><td>25</td><td>4 GSE / 11 行</td><td>已评审，多数意见 v2 吸收</td></tr>
<tr><td>v2</td><td>07-30</td><td>35 列字段对齐、批次抽取、降低误判、支持中英文</td><td>35</td><td>5 GSE / 14 行</td><td>已评审，4 条新增需求待定</td></tr>
<tr><td>v2.1</td><td>08-05</td><td>非时序设计纳入 + 标签列</td><td>36</td><td>5 GSE / 14 行</td><td>已实施</td></tr>
<tr><td>v3</td><td>—</td><td>预留</td><td>—</td><td>—</td><td>—</td></tr>
</tbody>
</table>
"""


# ---- ③ v1 版本详情（Task 5）----

def sec3_v1():
    table = csv_to_table(V1_CSV)
    return """<h1>三、版本详情</h1>
<h2>v1（2026-07-29 前）</h2>
<h3>变更说明</h3>
<p>首版小批量抽取，输出 25 列中文样本表，覆盖 GSE116481、GSE147989、GSE155953，共 4 个实验设计 / 11 行。</p>
<h3>数据表（25 列 · 中文）</h3>
{table}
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
<p>参考源文档：<cite type="doc" doc-id="{0}"></cite></p>
""".format(DOC_V1_RESULT, table=table)


# ---- ③ v2 版本详情（Task 6）----

def sec3_v2():
    table = csv_to_table(V2_CSV)
    return """<h2>v2（2026-07-30）</h2>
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
{table}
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
<p>参考源文档：<cite type="doc" doc-id="{0}"></cite></p>
""".format(DOC_V2_REVIEW, table=table)


# ---- ④ 现行规范（Task 7）----

def sec4():
    table = csv_to_table(FIELD_CSV, has_header=False)
    return """<h1>四、现行规范（v2）</h1>
<p>相关历史文档：<cite type="doc" doc-id="{0}"></cite></p>
<p>权威来源：仓库 <code>docs/sample_info_v2_field_spec.md</code>（已同步到当前实现，2026-08-06 更新）。主文档不重复维护规范，以仓库为准。</p>
<h2>36 列字段顺序</h2>
{table}
<h2>全局规则要点</h2>
<ul>
<li>模型只使用当前任务提供的 GEO 元数据，不使用外部知识</li>
<li>证据不足时填写 <code>unknown: 具体中文原因</code>，不写空/unknown/N/A</li>
<li>固定空列：scCT-DB dataset ID、Therapeutic regimen ID、DOID of cancer subtype、Pediatric oncology</li>
<li>Platform 确定性生成：platform_id + ": " + instrument_model</li>
<li>Experiment design type 确定性生成：include→时序、exclude→非时序</li>
<li>非时序（exclude）设计下，Sampling time、Original response status、Response group、Response group category、EMT relevance 5 列统一填 <code>不适用-非时序</code></li>
</ul>
""".format(DOC_FIELD_DEF, table=table)


# ---- ⑤ 开放问题与下一步（Task 7）----

def sec5():
    return """<h1>五、开放问题与下一步</h1>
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
"""


def main():
    os.makedirs(SECTIONS, exist_ok=True)
    files = {
        "sec1.xml": sec1(),
        "sec2.xml": sec2(),
        "sec3_v1.xml": sec3_v1(),
        "sec3_v2.xml": sec3_v2(),
        "sec4.xml": sec4(),
        "sec5.xml": sec5(),
    }
    for name, content in files.items():
        path = os.path.join(SECTIONS, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        print("written:", path)


if __name__ == "__main__":
    main()
