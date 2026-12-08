#!/usr/bin/env python3
"""用 LLM 找出同时包含样本/患者 ID 与癌症/疾病类型字段的论文附件表格。

每次 LLM 判断的输入是一个 ``文件 + sheet``：候选表头及每个字段最多 10 个
非空样例值。结果默认写到本脚本所在目录，原始附件只读不修改。

示例（需先设置项目 .env 或 LLM_BASE_URL/LLM_API_KEY/LLM_MODEL）：
    python query/find_patient_cancer_tables.py --project data_projects/v5_1109
    python query/find_patient_cancer_tables.py --project data_projects/v5_1109 --pmid 34671548 --max-files 20
    python query/find_patient_cancer_tables.py --project data_projects/v5_1109 --workers 4
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel, Field


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = Path(__file__).resolve().parent
SUPPORTED_SUFFIXES = {".xlsx", ".xls", ".xlsm", ".xlsb", ".ods", ".csv", ".tsv", ".tab", ".txt"}
# 服务端已于 2026-11-03 下线旧模型；保留映射是为了即使 .env 未更新也能继续运行。
RETIRED_MODEL_ALIASES = {
    "deepseek-v4-flash": "deepseek-v4.1-flash",
}

# 某些补充材料含有 openpyxl 不支持的扩展标记。它们会被 openpyxl 丢弃，
# 但不影响单元格内容读取；只屏蔽这一条已知提示，不屏蔽其它 UserWarning。
warnings.filterwarnings(
    "ignore",
    message=r"Unknown extension is not supported and will be removed",
    category=UserWarning,
    module=r"openpyxl\.worksheet\._reader",
)

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from extraction.config import load_config  # noqa: E402
from extraction.llm import create_chat_model  # noqa: E402
from extraction.tasks import StructuredTaskRunner, TaskSpec, TokenPolicy  # noqa: E402


class CandidateJudgement(BaseModel):
    """一个候选表头的 LLM 判断结果。"""

    header_row_zero_based: int
    contains_both: bool = False
    sample_patient_id_fields: list[str] = Field(default_factory=list)
    cancer_tumor_disease_fields: list[str] = Field(default_factory=list)
    reasoning: str = ""


class SheetJudgement(BaseModel):
    """一个 sheet 一次请求返回全部候选表头判断。"""

    judgements: list[CandidateJudgement] = Field(default_factory=list)


ID_HINTS = (
    "sample", "patient", "subject", "donor", "case", "participant", "specimen",
    "individual", "病人", "患者", "样本", "标本", "受试者", "供体", "病例", "编号",
)
CANCER_HINTS = (
    "cancer", "tumor", "tumour", "disease", "diagnos", "neoplasm", "malignan",
    "histolog", "carcinoma", "lymphoma", "leukemia", "癌", "肿瘤", "疾病", "诊断",
    "病理", "病种", "癌种",
)


def has_hint(candidate: dict[str, Any], hints: tuple[str, ...]) -> bool:
    """在本地快速检查字段名和样例值是否含有语义线索。"""
    text = " ".join(
        [str(field["field_name"]) for field in candidate["fields"]]
        + [value for field in candidate["fields"] for value in field["sample_values"]]
    ).casefold()
    return any(hint.casefold() in text for hint in hints)


def likely_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留至少出现一类线索的候选；真正语义判断仍交给 LLM。"""
    return [
        candidate for candidate in candidates
        if has_hint(candidate, ID_HINTS) or has_hint(candidate, CANCER_HINTS)
    ]


def prompt_builder(context: dict[str, Any]) -> str:
    return f"""你是生物医学补充材料表格审核专家。只根据输入表格的字段名和每个字段最多10个真实样例值判断，不使用论文外部知识。

任务：判断这个表格（当前 sheet）是否同时包含：
1. 样本ID或患者ID：例如 sample ID、sample name、patient ID、subject ID、donor ID、病例编号、受试者编号等。必须是能标识样本/患者/实验对象的字段；单纯的行号、组别、基因名、GSM/GSE列不算患者ID，但明确的样本编号可以算样本ID。
2. 癌症类型、肿瘤类型或疾病类型：例如 cancer type/subtype、tumor type、disease、diagnosis、histology、癌种、肿瘤、疾病、诊断、病理类型等。只有疾病/癌症语义字段算，治疗方案、分期、器官部位本身不自动算。

要求：
- 必须由字段名和样例值共同支持；不要仅因字段名含有 sample/patient/disease 的片段就武断判断。
- 返回原始字段名，大小写、空格和符号尽量保持不变。
- 只有两类字段都存在时 contains_both 才为 true。
- 当前 sheet 可能包含多个候选表头；对每个候选表头返回一条 judgement。
- header_row_zero_based 必须原样返回输入中的候选表头行号。
- 只返回 JSON，格式必须是：{{"judgements":[{{"header_row_zero_based":0,"contains_both":false,"sample_patient_id_fields":[],"cancer_tumor_disease_fields":[],"reasoning":"..."}}]}}。

输入：{json.dumps(context, ensure_ascii=False)}"""


def read_table(path: Path) -> dict[str, pd.DataFrame]:
    """读取文件中的所有 sheet；文本表格返回一个名为 ``<file>`` 的 sheet。"""
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv", ".tab", ".txt"}:
        separators = {".csv": None, ".tsv": "\t", ".tab": "\t", ".txt": None}
        # sep=None 使用 Python engine 自动识别逗号、制表符等分隔符。
        return {path.name: pd.read_csv(path, sep=separators[suffix], header=None, dtype=str,
                                       encoding="utf-8-sig", encoding_errors="replace",
                                       engine="python", on_bad_lines="skip")}
    return pd.read_excel(path, sheet_name=None, header=None, dtype=str)


def clean_value(value: Any) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def make_candidates(frame: pd.DataFrame, max_header_rows: int = 30) -> list[dict[str, Any]]:
    """为前若干行分别构造候选表头；去掉完全空列和空字段名。"""
    frame = frame.dropna(axis=0, how="all").dropna(axis=1, how="all")
    if frame.empty:
        return []
    candidates: list[dict[str, Any]] = []
    for header_row in range(min(max_header_rows, len(frame))):
        fields: list[dict[str, Any]] = []
        seen: dict[str, int] = {}
        for column in range(frame.shape[1]):
            name = clean_value(frame.iat[header_row, column])
            if not name:
                continue
            seen[name] = seen.get(name, 0) + 1
            rendered_name = name if seen[name] == 1 else f"{name} [重复列{seen[name]}]"
            values: list[str] = []
            for value in frame.iloc[header_row + 1:, column].tolist():
                text = clean_value(value)
                if text and text not in values:
                    values.append(text[:300])
                if len(values) == 10:
                    break
            fields.append({"field_name": rendered_name, "sample_values": values})
        if fields:
            candidates.append({"header_row_zero_based": header_row, "fields": fields})
    return candidates


def discover_tables(root: Path, pmids: set[str] | None, max_files: int | None) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        try:
            relative = path.relative_to(root)
            pmid = relative.parts[0]
        except (ValueError, IndexError):
            continue
        if pmids and pmid not in pmids:
            continue
        found.append((pmid, path.resolve()))
    return found[:max_files] if max_files else found


def judge_file(pmid: str, path: Path, runner: StructuredTaskRunner,
               spec: TaskSpec[SheetJudgement], prefilter: bool = True) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    sheets = read_table(path)
    for sheet_name, frame in sheets.items():
        candidates = make_candidates(frame)
        if prefilter:
            candidates = likely_candidates(candidates)
        if not candidates:
            continue
        context = {"pmid": pmid, "attachment_path": str(path), "sheet": str(sheet_name),
                   "candidates": candidates}
        entity_id = f"{pmid}/{path.name}/{sheet_name}"
        result = runner.run(spec, context, entity_id, context)
        for judgement in result.judgements:
            if judgement.contains_both:
                outputs.append({
                    "pmid": pmid,
                    "attachment_path": str(path),
                    "sheet": str(sheet_name),
                    "header_row_zero_based": judgement.header_row_zero_based,
                    "sample_patient_id_fields": "; ".join(judgement.sample_patient_id_fields),
                    "cancer_tumor_disease_fields": "; ".join(judgement.cancer_tumor_disease_fields),
                    "reasoning": judgement.reasoning,
                })
    return outputs


def atomic_write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = ["pmid", "attachment_path", "sheet", "header_row_zero_based",
               "sample_patient_id_fields", "cancer_tumor_disease_fields", "reasoning"]
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", type=Path,
        help="data_projects/<name>；默认输出到 <project>/query/paper_attachment_scan/",
    )
    parser.add_argument("--papers-root", type=Path, help="覆盖论文附件目录，默认 <project>/papers")
    parser.add_argument("--output-dir", type=Path, help="覆盖结果目录，默认 <project>/query/paper_attachment_scan")
    parser.add_argument("--pmid", action="append", help="只处理指定 PMID，可重复或逗号分隔")
    parser.add_argument("--max-files", type=int, default=None)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument(
        "--no-prefilter", action="store_true",
        help="关闭本地关键词预筛选；会增加调用量，但可避免漏掉字段名完全不含关键词的表格",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="覆盖 LLM_MODEL；默认自动将已退役的 deepseek-v4-flash 替换为 deepseek-v4.1-flash",
    )
    args = parser.parse_args()
    if args.project:
        project_dir = args.project.expanduser().resolve()
        papers_root = args.papers_root or project_dir / "papers"
        output_dir = args.output_dir or project_dir / "query" / "paper_attachment_scan"
    else:
        if not args.papers_root:
            parser.error("必须指定 --project，或同时指定 --papers-root")
        papers_root = args.papers_root
        output_dir = args.output_dir or papers_root.parent / "query" / "paper_attachment_scan"
    args.papers_root = papers_root.expanduser().resolve()
    args.output_dir = output_dir.expanduser().resolve()
    pmids = {item.strip() for raw in (args.pmid or []) for item in raw.split(",") if item.strip()}
    files = discover_tables(args.papers_root.resolve(), pmids or None, args.max_files)
    if not files:
        print("未发现可处理的表格附件", file=sys.stderr)
        return 1

    config = load_config()
    configured_model = args.model or config.llm.model
    model_name = RETIRED_MODEL_ALIASES.get(configured_model, configured_model)
    if model_name != configured_model:
        print(
            f"模型 {configured_model!r} 已退役，自动切换为 {model_name!r}；"
            "如需其它模型可使用 --model 指定。",
            file=sys.stderr,
        )
    if model_name != config.llm.model:
        config = replace(config, llm=replace(config.llm, model=model_name))
    model = create_chat_model(config.llm)
    runner = StructuredTaskRunner(
        model, args.output_dir / "llm_cache", config.execution,
        model_config={"model": config.llm.model, "base_url": config.llm.base_url},
        run_name="find_patient_cancer_tables", tags=["paper-supplement-table-scan"],
    )
    spec = TaskSpec("find_patient_cancer_table", SheetJudgement, prompt_builder,
                    TokenPolicy(max_input_tokens=24000, expected_output_tokens=4000, max_records=1))
    workers = args.workers or config.execution.max_concurrency
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    audit_path = args.output_dir / "all_judgements.jsonl"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(judge_file, pmid, path, runner, spec, not args.no_prefilter): (pmid, path)
            for pmid, path in files
        }
        for index, future in enumerate(as_completed(futures), 1):
            pmid, path = futures[future]
            try:
                results.extend(future.result())
                print(f"[{index}/{len(futures)}] 完成 PMID={pmid} {path}", flush=True)
            except Exception as exc:  # 单附件失败不影响其余附件
                errors.append({"pmid": pmid, "attachment_path": str(path), "error": repr(exc)})
                print(f"[{index}/{len(futures)}] 失败 PMID={pmid}: {exc}", file=sys.stderr, flush=True)

    # 命中同一附件多个候选表头时保留所有证据；仅完全重复记录去重。
    unique_results = list({tuple(sorted(row.items())): row for row in results}.values())
    unique_results.sort(key=lambda row: (row["pmid"], row["attachment_path"], row["sheet"], row["header_row_zero_based"]))
    atomic_write_csv(unique_results, args.output_dir / "matched_tables.csv")
    with audit_path.open("w", encoding="utf-8") as handle:
        for row in unique_results:
            handle.write(json.dumps({"matched": True, **row}, ensure_ascii=False) + "\n")
        for row in errors:
            handle.write(json.dumps({"matched": None, **row}, ensure_ascii=False) + "\n")
    (args.output_dir / "errors.json").write_text(json.dumps(errors, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output_dir / "run_report.json").write_text(json.dumps({
        "papers_root": str(args.papers_root.resolve()), "files_discovered": len(files),
        "matched_rows": len(unique_results), "errors": len(errors),
        "elapsed_seconds": round(time.time() - started, 2), "llm": runner.execution_report(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"完成：扫描 {len(files)} 个附件，命中 {len(unique_results)} 条，失败 {len(errors)} 条")
    print(f"结果：{args.output_dir / 'matched_tables.csv'}")
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())