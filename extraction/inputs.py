"""抽取输入解析：选择目标 GSE、展开 SuperSeries，并校验本地 GEO 缓存。"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence


@dataclass(frozen=True)
class ExtractionInputs:
    """流程使用的只读输入快照，以及入口 GSE 到实际叶子 GSE 的映射。"""

    gse_ids: tuple[str, ...]
    entry_gse_ids: tuple[str, ...]
    gse_cache: dict[str, dict[str, Any]]
    gsm_cache: dict[str, dict[str, Any]]
    official_gsms: dict[str, tuple[str, ...]]
    entry_paths: dict[str, tuple[str, ...]]
    pubmed_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    original_gse_mapping: dict[str, str] = field(default_factory=dict)  # processed_gse -> original_entry_gse



def _json(path: Path) -> dict[str, Any]:
    """读取必须为 JSON 对象的缓存文件。"""
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def resolve_gse_ids(mapping_path: Path, explicit_ids: Sequence[str] | None = None) -> list[str]:
    """优先使用显式 GSE；未指定时从 mapping.csv 收集并去重。"""
    if explicit_ids:
        return sorted({part.strip() for item in explicit_ids for part in item.split(",") if part.strip()})
    with mapping_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "gse_id" not in reader.fieldnames:
            raise ValueError(f"mapping has no gse_id column: {mapping_path}")
        return sorted({str(row.get("gse_id") or "").strip() for row in reader if row.get("gse_id")})


def load_extraction_inputs(cache_dir: Path, gse_ids: Sequence[str], gse_original_overrides: dict[str, str] | None = None) -> ExtractionInputs:
    """加载缓存，并把 SuperSeries 展开到真正包含官方 GSM 的叶子 GSE。"""
    gse_cache = _json(cache_dir / "gse_cache.json")
    gsm_cache = _json(cache_dir / "gsm_cache.json")
    pubmed_cache_path = cache_dir / "pubmed_cache.json"
    pubmed_cache = _json(pubmed_cache_path) if pubmed_cache_path.exists() else {}
    entries = tuple(sorted(set(gse_ids)))
    if not entries:
        raise ValueError("no target GSE IDs were selected")
    missing = [gse for gse in entries if gse not in gse_cache]
    if missing:
        raise ValueError(f"GSE cache is missing: {', '.join(missing)}")
    # 键是实际执行抽取的叶子 GSE，值保留从入口到叶子的完整路径。
    paths: dict[str, tuple[str, ...]] = {}

    def visit(gse: str, path: tuple[str, ...]) -> None:
        # 记录父级路径，既保留来源关系，也能尽早发现异常循环引用。
        if gse in path:
            raise ValueError(f"cyclic SuperSeries relation: {' -> '.join((*path, gse))}")
        # 只递归缓存中确实存在的子项；未知引用不猜测也不发起网络请求。
        relations = gse_cache[gse].get("relations") or []
        children = sorted({m.group(1) for item in relations
                           if (m := re.search(r"SuperSeries of:\s*(GSE\d+)", str(item)))
                           and m.group(1) in gse_cache})
        if children:
            for child in children:
                visit(child, (*path, gse))
        else:
            paths.setdefault(gse, (*path, gse))

    for gse in entries:
        visit(gse, ())
    # 两个抽取阶段都以 GEO 官方 sample_ids 为全集，不允许模型自行增删样本。
    official: dict[str, tuple[str, ...]] = {}
    for gse, metadata in ((key, gse_cache[key]) for key in sorted(paths)):
        raw = metadata.get("sample_ids") or []
        if isinstance(raw, str):
            raw = [raw]
        ids = tuple(sorted({str(item).strip() for item in raw if str(item).strip()}))
        if not ids:
            raise ValueError(f"{gse} has no official sample_ids")
        missing_gsm = [gsm for gsm in ids if gsm not in gsm_cache]
        if missing_gsm:
            raise ValueError(f"GSM cache is missing official samples: {', '.join(missing_gsm)}")
        official[gse] = ids

    # 构建 original_gse_mapping: 处理的叶子 GSE -> 原始入口 GSE
    # paths[leaf_gse] = (entry_gse, ..., parent_gse, leaf_gse)
    # 如果路径长度 > 1，说明是超系列展开，第一个元素是入口超系列
    # 如果路径长度 == 1，说明本身就是叶子，没有展开
    original_gse_mapping = {}
    for leaf_gse, path in paths.items():
        if len(path) > 1:
            original_gse_mapping[leaf_gse] = path[0]
        else:
            original_gse_mapping[leaf_gse] = leaf_gse
    # mapping.csv中的original_gse_id优先：当输入已是子系列时树遍历无法推断超系列
    if gse_original_overrides:
        for gse, original in gse_original_overrides.items():
            if gse in original_gse_mapping and original:
                original_gse_mapping[gse] = original

    return ExtractionInputs(tuple(sorted(paths)), entries, gse_cache, gsm_cache, official, paths, pubmed_cache, original_gse_mapping)
