#!/usr/bin/env python3
"""把 v1/v2 抽取结果 CSV 打包为飞书电子表格 --sheets 协议 JSON。

两份 CSV 首行均为表头，其后为数据行；数据全为字符串类型（dtypes 全部
字符串），按 CSV 原样写入，不做任何类型推断。输出结构：

    {"sheets": [{"name": "v1", "header": true, "columns": [...], "data": [[...]]},
                {"name": "v2", "header": true, "columns": [...], "data": [[...]]}]}

等价于 scripts/sheets_df.py 中 df_to_sheet(df, name) 对全字符串
DataFrame 的产物。
"""

import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = [
    ("v1", HERE / "v1_table.csv"),
    ("v2", HERE / "v2_table.csv"),
]
OUT = HERE / "sheets_payload.json"


def csv_to_sheet(name: str, path: Path) -> dict:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        raise ValueError(f"{path.name}: 文件为空，缺少表头")
    header = [str(c) for c in rows[0]]
    data = [[str(c) for c in row] for row in rows[1:]]
    for row in data:
        if len(row) != len(header):
            raise ValueError(f"{path.name}: 数据行列数({len(row)})与表头列数({len(header)})不一致")
    return {"name": name, "header": True, "columns": header, "data": data}


def main() -> None:
    sheets = [csv_to_sheet(name, path) for name, path in SOURCES]
    payload = {"sheets": sheets}
    OUT.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    for s in sheets:
        print(f"{s['name']}: {len(s['columns'])} 列, {len(s['data'])} 数据行 -> {OUT.name}")


if __name__ == "__main__":
    main()
