"""Standalone URL-driven CLI, with saved-inventory resume and local verification."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlparse

from . import __version__
from .core import PMCPageBrowser, SupplementLink, process_articles, _manifest_row, _write_manifest
from .inputs import collect_inputs
from .report import verify, write_json
from .session import browser_session


SCOPE = "all formats under exact Supplementary Material / Supplementary Materials headings"


def build_parser():
    parser = argparse.ArgumentParser(description="下载 PMC 文章 Supplementary Material 栏目下的全部附件")
    parser.add_argument("urls", nargs="*", help="一个或多个 PMC_URL，也接受 PMC 编号")
    parser.add_argument("-i", "--input", action="append", default=[], help="UTF-8 TXT/CSV/TSV 文件；可重复，- 代表标准输入")
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("downloads"))
    parser.add_argument("--public-source", action="store_true", help="直接从 PMC 官方公开云存储下载目标栏目附件，无需浏览器")
    connection = parser.add_mutually_exclusive_group()
    connection.add_argument("--debug-port", type=int, help="接入现有 Chrome/比特浏览器的本机调试端口")
    connection.add_argument("--browser-id", help="使用本地比特浏览器已有的配置 ID")
    parser.add_argument("--browser-path", type=Path, help="Chrome/Edge 可执行文件路径")
    parser.add_argument("--headless", action="store_true", help="以无头模式启动 Chrome/Chromium，适合无 DISPLAY 的服务器")
    parser.add_argument("--proxy", help="浏览器代理，例如 http://127.0.0.1:10808 或 socks5://127.0.0.1:1080")
    parser.add_argument("--profile-dir", type=Path, default=Path.home() / ".pmc-downloader" / "browser-profile")
    parser.add_argument("--keep-browser", action="store_true", help="结束后保留浏览器和本次标签，便于人工处理验证页")
    parser.add_argument("--verification-timeout", type=int, default=300, help="自动处理网页验证并等待放行的最长秒数，默认 300")
    parser.add_argument("--download-timeout", type=int, default=21600, help="每个附件允许的最长秒数，默认 21600")
    parser.add_argument("--download-mode", choices=("range", "native"), default="range")
    parser.add_argument("--range-chunk-kib", type=int, default=1024, help="Range 分段 KiB，默认 1024")
    parser.add_argument("--retries", type=int, default=3, help="失败文章自动重试轮数，默认 3；0 表示不重试")
    parser.add_argument("--retry-delay", type=float, default=15, help="重试轮的基础等待秒数，逐轮线性递增，默认 15")
    parser.add_argument("--resume-inventory", action="store_true", help="复用同输出目录中已经发现的精确栏目清单")
    parser.add_argument("--tab-id", help="在已打开的 PMC 同源标签中续传；须配合 --debug-port/--browser-id 和 --resume-inventory")
    parser.add_argument("--list-only", action="store_true", help="仅发现目标附件，生成清单，不开始附件下载")
    parser.add_argument("--verify", action="store_true", help="仅核验输出目录内的清单和文件，不打开浏览器")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def validate_options(args):
    for key in ("download_timeout", "verification_timeout"):
        if getattr(args, key) <= 0:
            raise ValueError(f"--{key.replace('_', '-')} 必须大于 0")
    if not 1 <= args.range_chunk_kib <= 8192:
        raise ValueError("--range-chunk-kib must be between 1 and 8192")
    if args.download_mode not in {"range", "native"}:
        raise ValueError("--download-mode 必须是 range 或 native")
    if args.retries < 0:
        raise ValueError("--retries 不能为负数")
    if args.retry_delay < 0:
        raise ValueError("--retry-delay 不能为负数")
    if args.debug_port is not None and not 1 <= args.debug_port <= 65535:
        raise ValueError("--debug-port 必须介于 1 和 65535")
    if args.tab_id and not ((args.debug_port or args.browser_id) and args.resume_inventory):
        raise ValueError("--tab-id 需要 --resume-inventory，并指定 --debug-port 或 --browser-id")
    if args.tab_id and args.download_mode != "range":
        raise ValueError("复用已打开标签续传需要 --download-mode range")
    if args.list_only and args.verify:
        raise ValueError("--list-only 和 --verify 不可同时使用")


def read_confirmed(root, article):
    path = root / article.pmcid / "attachment_inventory.json"
    if not path.exists():
        return None
    item = json.loads(path.read_text(encoding="utf-8"))
    if item.get("pmcid") != article.pmcid or item.get("scope") != SCOPE:
        raise ValueError(f"{path} 的文章或栏目范围不符")
    if collect_inputs([item["article_url"]])[0].pmcid != article.pmcid:
        raise ValueError(f"{path} 的文章地址不符")
    links = []
    for record in item["attachments"]:
        parsed = urlparse(record["url"])
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"{path} 包含无效附件地址")
        links.append(SupplementLink(**record))
    return item, links


class InventoryBrowser(PMCPageBrowser):
    def __init__(self, *args, confirmed=None, reuse_tab=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.confirmed = confirmed or {}
        self.reuse_tab = reuse_tab
        self.original_inventory = {}

    def open_article(self, article):
        if self.reuse_tab:
            if article.pmcid not in self.confirmed:
                raise ValueError(f"{article.pmcid} 没有已确认的栏目清单，不能使用 --tab-id")
            if (urlparse(self.page.url).hostname != "pmc.ncbi.nlm.nih.gov"
                    or not self.page.run_js("return !!document.querySelector('#article, article');")):
                raise ValueError("所选标签必须是已正常打开的 PMC 文章页")
            self.current_article_url = self.page.url
            print("  使用已打开的 PMC 同源标签与保存的栏目清单", flush=True)
        else:
            super().open_article(article)

    def find_supplement_links(self, article):
        if article.pmcid in self.confirmed:
            item, links = self.confirmed[article.pmcid]
            self.original_inventory[article.pmcid] = item
            print(f"  复用栏目清单：{item.get('discovered_at', '')}", flush=True)
            return links
        return super().find_supplement_links(article)


def failed_articles(root, articles):
    """Return the input articles whose manifest currently records a failed result."""
    manifest = Path(root) / "download_manifest.csv"
    if not manifest.exists():
        return list(articles)
    import csv
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    failed_pmcids = {row.get("pmcid") for row in rows if row.get("status") == "failed"}
    return [article for article in articles if article.pmcid in failed_pmcids]


def run(args):
    validate_options(args)
    root = Path(args.output_dir).expanduser().resolve()
    if args.verify:
        report = verify(root)
        report["exit_code"] = 0 if report["ok"] else 1
        return report
    articles = collect_inputs(args.urls, args.input, stdin=sys.stdin.read() if "-" in args.input else None)
    if args.public_source:
        if args.list_only or args.resume_inventory or args.debug_port or args.browser_id or args.tab_id:
            raise ValueError("公开数据源模式不支持浏览器、清单复用或 list-only 参数")
        from .public_source import run_public
        return run_public(articles, root)
    confirmed = {}
    if args.resume_inventory:
        for article in articles:
            existing = read_confirmed(root, article)
            if existing is not None:
                confirmed[article.pmcid] = existing
            elif args.tab_id:
                raise ValueError(f"{article.pmcid} 没有附件清单，请先正常运行以发现栏目链接")
    root.mkdir(parents=True, exist_ok=True)
    write_json(root / "input_articles.json", {"scope": SCOPE, "articles": [asdict(a) for a in articles]})
    no_proxy = os.environ.get("NO_PROXY", os.environ.get("no_proxy", ""))
    os.environ["NO_PROXY"] = ",".join(filter(None, (no_proxy, "127.0.0.1", "localhost", "::1")))
    adapter = None
    try:
        with browser_session(args) as page:
            adapter = InventoryBrowser(page, download_timeout=args.download_timeout,
                                       verification_timeout=args.verification_timeout,
                                       download_mode=args.download_mode, range_chunk_kib=args.range_chunk_kib,
                                       confirmed=confirmed, reuse_tab=bool(args.tab_id))
            try:
                rows = process_articles(articles, root, adapter, delay_between_articles=1.2, discover_only=args.list_only)
                if not args.list_only:
                    for attempt in range(1, args.retries + 1):
                        pending = failed_articles(root, articles)
                        if not pending:
                            break
                        delay = args.retry_delay * attempt
                        names = ", ".join(article.pmcid for article in pending)
                        print(f"自动重试第 {attempt}/{args.retries} 轮：{len(pending)} 篇上次失败（{names}），等待 {delay:.0f} 秒…", flush=True)
                        if delay:
                            time.sleep(delay)
                        retry_rows = process_articles(pending, root, adapter, delay_between_articles=1.2)
                        retried = {article.pmcid for article in pending}
                        rows = [row for row in rows if row["pmcid"] not in retried] + retry_rows
            finally:
                if adapter.native_downloads:
                    adapter.native_downloads.close()
                for pmcid, original in adapter.original_inventory.items():
                    path = root / pmcid / "attachment_inventory.json"
                    current = json.loads(path.read_text(encoding="utf-8"))
                    current.update(discovered_at=original.get("discovered_at", ""),
                                   discovery_method="reused_confirmed_inventory",
                                   inventory_reused_at=current["discovered_at"])
                    write_json(path, current)
    except KeyboardInterrupt:
        print("已中断；已完成结果及已提交的分段断点保留。", file=sys.stderr)
        return {"ok": False, "exit_code": 130, "output_dir": str(root)}
    except Exception as exc:
        print(f"浏览器运行失败：{exc}", file=sys.stderr)
        # Preserve any completed entries, including when a browser cannot be connected.
        manifest = root / "download_manifest.csv"
        import csv
        previous = []
        if manifest.exists():
            with manifest.open(encoding="utf-8-sig", newline="") as stream:
                previous = list(csv.DictReader(stream))
        records = {(r["pmcid"], r["attachment_url"]): r for r in previous}
        records.update({(a.pmcid, ""): _manifest_row(a, status="failed", error=f"browser_setup_or_run_failed: {exc}") for a in articles})
        _write_manifest(manifest, list(records.values()))
        summary = {"ok": False, "exit_code": 3, "error": str(exc), "output_dir": str(root)}
        write_json(root / "run_summary.json", summary)
        return summary
    counts = {status: sum(r["status"] == status for r in rows)
              for status in ("downloaded", "skipped_existing", "failed", "no_attachments", "discovered")}
    summary = {"article_count": len(articles), "scope": SCOPE, **counts,
               "output_dir": str(root), "manifest": str(root / "download_manifest.csv")}
    if args.list_only:
        summary.update(ok=not counts["failed"], exit_code=1 if counts["failed"] else 0, discovery_only=True)
    else:
        report = verify(root, [a.pmcid for a in articles])
        summary.update(verified=report["verified"], verification_failed=report["failed"],
                       ok=report["ok"] and not counts["failed"],
                       verification=str(root / "verification.json"))
        summary["exit_code"] = 0 if summary["ok"] else 1
    write_json(root / "run_summary.json", summary)
    return summary


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = run(args)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"输入或清单错误：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result["exit_code"]
