"""Validate and normalize URL-only inputs, with optional PMID metadata."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

from .core import ArticleInput


def article_input(value: str, pmid: str = "") -> ArticleInput:
    value = str(value).strip().strip('"\'')
    if re.fullmatch(r"PMC[0-9]+", value, re.I):
        pmcid = value.upper()
    else:
        parsed = urlparse(value)
        match = re.fullmatch(r"/(?:pmc/)?articles/(PMC[0-9]+)/?", parsed.path, re.I)
        if (parsed.scheme not in {"http", "https"}
                or parsed.hostname not in {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}
                or parsed.username or parsed.password or not match):
            raise ValueError(f"不是有效的 PMC 文章地址：{value}")
        pmcid = match.group(1).upper()
    pmid = str(pmid or "").strip()
    if pmid and not pmid.isdigit():
        raise ValueError(f"{pmcid} 的 PMID 不是数字：{pmid}")
    return ArticleInput(pmid, f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/", pmcid)


def parse_source(content: str) -> list[ArticleInput]:
    content = content.lstrip("\ufeff")
    lines = [line for line in content.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if not lines:
        return []
    delimiter = "\t" if "\t" in lines[0] else ","
    header = next(csv.reader([lines[0]], delimiter=delimiter))
    columns = {name.strip().upper(): name for name in header}
    if "PMC_URL" in columns:
        rows = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)
        articles = []
        for line_number, row in enumerate(rows, 2):
            value = (row.get(columns["PMC_URL"]) or "").strip()
            pmid = (row.get(columns.get("PMID", "")) or "").strip()
            if not value:
                if any(str(v or "").strip() for v in row.values()):
                    raise ValueError(f"第 {line_number} 行缺少 PMC_URL")
                continue
            articles.append(article_input(value, pmid))
        return articles
    return [article_input(line) for line in lines]


def collect_inputs(urls=(), files=(), *, stdin: str | None = None) -> list[ArticleInput]:
    articles = [article_input(url) for url in urls]
    for path in files:
        if str(path) == "-":
            articles.extend(parse_source(stdin or ""))
        else:
            articles.extend(parse_source(Path(path).read_text(encoding="utf-8-sig")))
    unique = {}
    for item in articles:
        previous = unique.get(item.pmcid)
        if previous:
            if previous.pmid and item.pmid and previous.pmid != item.pmid:
                raise ValueError(f"{item.pmcid} 对应了不同的 PMID")
            item = replace(previous, pmid=previous.pmid or item.pmid)
        unique[item.pmcid] = item
    if not unique:
        raise ValueError("请提供至少一个 PMC_URL，或使用 --input urls.txt")
    return list(unique.values())
