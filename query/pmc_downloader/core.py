"""Download all files from PMC Supplementary Material using the browser session."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, unquote, urljoin, urlparse


MANIFEST_FIELDS = (
    "pmid",
    "pmcid",
    "article_url",
    "attachment_name",
    "attachment_url",
    "saved_path",
    "relative_path",
    "status",
    "bytes",
    "sha256",
    "error",
)

SUPPLEMENTARY_MATERIAL_HEADING = re.compile(r"^supplementary materials?$", re.IGNORECASE)
DOWNLOADABLE_SUFFIXES = {
    ".7z", ".avi", ".csv", ".doc", ".docx", ".fasta", ".gif", ".gz", ".jpeg",
    ".jpg", ".mov", ".mp3", ".mp4", ".pdf", ".png", ".ppt", ".pptx", ".rar", ".rtf",
    ".svg", ".tif", ".tiff", ".tsv", ".txt", ".wav", ".xls", ".xlsx", ".xml", ".zip",
}
# .html is intentionally excluded: PMC sometimes lists index pages as attachments;
# the real data files within those pages are listed separately and downloaded directly.
TEMP_SUFFIXES = (".crdownload", ".part", ".tmp", ".download")


@dataclass(frozen=True)
class ArticleInput:
    pmid: str
    url: str
    pmcid: str


@dataclass(frozen=True)
class SupplementLink:
    url: str
    label: str
    filename: str


class ArticleAccessError(RuntimeError):
    """An article access failure with a small, credential-free page snapshot."""

    def __init__(self, reason: str, diagnostics: dict):
        super().__init__(reason)
        self.diagnostics = diagnostics


def parse_input(content: str) -> list[ArticleInput]:
    """Parse the user's tab-separated PMID and PMC_URL file."""
    if not content.strip():
        return []

    reader = csv.DictReader(content.lstrip("\ufeff").splitlines(), delimiter="\t")
    if not reader.fieldnames:
        raise ValueError("Input must have PMID and PMC_URL columns")
    normalized = {name.strip().lstrip("\ufeff").upper(): name for name in reader.fieldnames if name}
    pmid_column = normalized.get("PMID")
    url_column = normalized.get("PMC_URL")
    if not pmid_column or not url_column:
        raise ValueError("Input must have PMID and PMC_URL columns")

    rows: list[ArticleInput] = []
    for line_number, row in enumerate(reader, start=2):
        pmid = (row.get(pmid_column) or "").strip()
        url = (row.get(url_column) or "").strip()
        if not pmid and not url:
            continue
        if not pmid:
            raise ValueError(f"Missing PMID on line {line_number}")
        parsed = urlparse(url)
        pmcid_match = re.search(r"/articles/(PMC\d+)(?:/|$)", parsed.path, re.IGNORECASE)
        if (
            parsed.scheme not in {"http", "https"}
            or (parsed.hostname or "").lower() not in {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}
            or not pmcid_match
        ):
            raise ValueError(f"Invalid PMC article URL on line {line_number}: expected a PMC article URL")
        rows.append(ArticleInput(pmid=pmid, url=url, pmcid=pmcid_match.group(1).upper()))
    return rows


def is_supplementary_material_heading(text: str) -> bool:
    """Match the exact Supplementary Material section title, singular or plural."""
    normalized = re.sub(r"\s+", " ", str(text or "")).strip().rstrip(":.")
    return bool(SUPPLEMENTARY_MATERIAL_HEADING.fullmatch(normalized))


def select_supplement_links(raw_links: Iterable[dict], article_url: str) -> list[SupplementLink]:
    """Keep attachment links of any format inside the exact requested section."""
    selected: list[SupplementLink] = []
    seen: set[str] = set()
    for item in raw_links:
        href = (item.get("href") or "").strip()
        if not href:
            continue
        section_heading = item.get("section_heading") or ""
        if not is_supplementary_material_heading(section_heading):
            continue
        resolved = urljoin(article_url, href).split("#", 1)[0]
        parsed = urlparse(resolved)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        if href.startswith("#"):
            continue
        label = re.sub(r"\s+", " ", (item.get("text") or "").strip())
        query = parse_qs(parsed.query)
        path_name = unquote(Path(parsed.path).name).strip()
        file_names = [path_name]
        for key in ("filename", "file"):
            file_names.extend(query.get(key, []))
        if Path(parsed.path).suffix.lower() in {".html", ".htm"}:
            # PMC lists some supplement index pages under /bin/; their real data files
            # are listed as separate attachments, so skip the index page itself.
            continue
        if (
            "/bin/" not in parsed.path.lower()
            and Path(parsed.path).suffix.lower() not in DOWNLOADABLE_SUFFIXES
            and not any(key.lower() in {"download", "filename", "file"} for key in query)
            and not re.fullmatch(r"download(?: supplement(?:ary|al)?(?: (?:material|data|file))?)?", label, re.IGNORECASE)
        ):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        name = path_name
        if not name or Path(name).suffix.lower() not in DOWNLOADABLE_SUFFIXES:
            name = next(
                (unquote(value).strip() for key in ("filename", "file") for value in query.get(key, [])
                 if value.strip()),
                name,
            )
        if not name or name in {".", ".."}:
            name = label or "supplement"
        selected.append(SupplementLink(url=resolved, label=label or name, filename=safe_filename(name)))
    return selected


def safe_filename(name: str) -> str:
    """Return a safe, readable basename suitable for Windows and POSIX."""
    name = unquote(str(name or "")).replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().rstrip(". ")
    if name in {"", ".", ".."}:
        return "supplement"
    return name[:180]


def unique_path(path: Path) -> Path:
    """Return path or a numbered sibling without replacing an existing file."""
    path = Path(path)
    if not path.exists():
        return path
    for index in range(1, 10000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Could not choose a unique filename for {path.name}")


def validate_download(path: Path, *, filename: str | None = None) -> tuple[bool, str]:
    """Reject empty, temporary, HTML challenge, and extension/signature mismatches."""
    path = Path(path)
    if not path.is_file() or (filename or path.name).lower().endswith(TEMP_SUFFIXES):
        return False, "download_incomplete"
    try:
        with path.open("rb") as stream:
            data = stream.read(8192)
    except OSError as exc:
        return False, f"file_read_error: {exc}"
    if not data:
        return False, "empty_file"

    beginning = data.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    challenge_markers = (
        b"just a moment",
        b"checking your browser",
        b"verify you are human",
        b"cf-chl-",
        b"access denied",
    )
    if (
        beginning.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))
        or any(marker in beginning[:4096] for marker in challenge_markers)
    ):
        return False, "html_or_challenge_response"

    if beginning.startswith(b"{"):
        try:
            body = json.loads(data.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            body = None
        if isinstance(body, dict) and any(key in body for key in ("error", "errors", "challenge")):
            return False, "json_error_response"

    suffix = Path(filename or path.name).suffix.lower()
    if suffix in {".csv", ".tsv", ".txt"} and (
        data.startswith((b"%PDF-", b"PK\x03\x04", b"\xd0\xcf\x11\xe0"))
        or (b"\x00" in data and not data.startswith((b"\xff\xfe", b"\xfe\xff")))
    ):
        return False, "file_signature_mismatch"
    signatures = {
        ".pdf": data.startswith(b"%PDF-"),
        ".zip": data.startswith((b"PK\x03\x04", b"PK\x05\x06")),
        ".docx": data.startswith(b"PK\x03\x04"),
        ".xlsx": data.startswith(b"PK\x03\x04"),
        ".pptx": data.startswith(b"PK\x03\x04"),
        # Accept OLE2 (true xls/doc/ppt), PK-zip (xlsx/docx/pptx misnamed with old extension),
        # or plain text (TSV/CSV data stored with an .xls/.doc extension by PMC).
        ".xls": (data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") or data.startswith(b"PK\x03\x04")
                 or not data.lstrip()[:1] in (b"<", b"{") and b"\x00" not in data[:64]),
        ".doc": (data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") or data.startswith(b"PK\x03\x04")
                 or not data.lstrip()[:1] in (b"<", b"{") and b"\x00" not in data[:64]),
        ".ppt": (data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") or data.startswith(b"PK\x03\x04")
                 or not data.lstrip()[:1] in (b"<", b"{") and b"\x00" not in data[:64]),
        ".rtf": data.lstrip().startswith(b"{\\rtf"),
        ".gz": data.startswith(b"\x1f\x8b"),
        ".7z": data.startswith(b"7z\xbc\xaf\x27\x1c"),
        ".rar": data.startswith(b"Rar!\x1a\x07"),
        ".avi": data.startswith(b"RIFF") and data[8:12] == b"AVI ",
        ".mp4": data[4:8] == b"ftyp",
        ".mov": data[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"pnot", b"free", b"skip"},
        ".m4v": data[4:8] == b"ftyp",
        ".wmv": data.startswith(bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")),
        ".png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": data.startswith(b"\xff\xd8\xff"),
        ".jpeg": data.startswith(b"\xff\xd8\xff"),
        ".gif": data.startswith((b"GIF87a", b"GIF89a")),
        ".tif": data.startswith((b"II*\x00", b"MM\x00*")),
        ".tiff": data.startswith((b"II*\x00", b"MM\x00*")),
    }
    if suffix in signatures and not signatures[suffix]:
        return False, "file_signature_mismatch"
    if suffix in {".zip", ".docx", ".xlsx", ".pptx"}:
        try:
            with zipfile.ZipFile(path) as archive:
                bad_entry = archive.testzip()
                if bad_entry:
                    return False, f"archive_crc_mismatch: {bad_entry}"
                required = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
                if suffix in required and not {"[Content_Types].xml", required[suffix]}.issubset(archive.namelist()):
                    return False, "office_document_structure_missing"
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
            return False, f"invalid_archive: {exc}"
    return True, ""


def browser_download_trigger_script(url: str, filename: str) -> str:
    """Build a same-origin anchor click that asks Chrome to save the response."""
    encoded_url = json.dumps(url, ensure_ascii=False)
    encoded_filename = json.dumps(safe_filename(filename), ensure_ascii=False)
    return f"""
return (function() {{
  const anchor = document.createElement('a');
  document.getElementById('pmc-supplement-download')?.remove();
  anchor.id = 'pmc-supplement-download';
  anchor.href = {encoded_url};
  anchor.download = {encoded_filename};
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  return true;
}})();
"""


def _stable_download(path: Path, timeout: float, stable_for: float = 1.5) -> Path | None:
    """Wait for a file to stop changing and for its browser temp file to disappear."""
    deadline = time.monotonic() + timeout
    last_size: int | None = None
    stable_since: float | None = None
    while time.monotonic() < deadline:
        if path.exists() and not any(path.with_name(path.name + suffix).exists() for suffix in TEMP_SUFFIXES):
            try:
                size = path.stat().st_size
            except OSError:
                size = -1
            now = time.monotonic()
            if size > 0 and size == last_size:
                if stable_since is None:
                    stable_since = now
                if now - stable_since >= stable_for:
                    return path
            else:
                last_size = size
                stable_since = now
        else:
            last_size = None
            stable_since = None
        time.sleep(0.25)
    return None


def _manifest_row(article: ArticleInput, *, status: str, error: str = "", link: SupplementLink | None = None, path: Path | None = None) -> dict:
    size = 0
    if path and path.exists():
        try:
            size = path.stat().st_size
        except OSError:
            pass
    digest = ""
    if path and path.is_file():
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(block)
        digest = hasher.hexdigest()
    return {
        "pmid": article.pmid,
        "pmcid": article.pmcid,
        "article_url": article.url,
        "attachment_name": link.filename if link else "",
        "attachment_url": link.url if link else "",
        "saved_path": str(path) if path else "",
        "relative_path": f"{article.pmcid}/{path.name}" if path else "",
        "status": status,
        "bytes": size,
        "sha256": digest,
        "error": error,
    }


def _write_manifest(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temp_path.replace(path)


def process_articles(
    articles: Iterable[ArticleInput],
    output_dir: Path,
    browser,
    *,
    manifest_path: Path | None = None,
    delay_between_articles: float = 0,
    discover_only: bool = False,
) -> list[dict]:
    """Process each article independently, preserving a manifest after every result."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(manifest_path) if manifest_path else output_dir / "download_manifest.csv"
    previous_rows = []
    if manifest_path.exists():
        with manifest_path.open(encoding="utf-8-sig", newline="") as stream:
            previous_rows = list(csv.DictReader(stream))
    saved_by_url = {
        (row["pmcid"], row["attachment_url"]):
            (output_dir / row["relative_path"] if row.get("relative_path") else Path(row["saved_path"]))
        for row in previous_rows
        if row.get("status") in {"downloaded", "skipped_existing"} and row.get("saved_path")
    }
    stored_rows = {(row["pmcid"], row["attachment_url"]): row for row in previous_rows}
    path_owners = {path.resolve(): key for key, path in saved_by_url.items()}
    rows: list[dict] = []

    def record(row: dict) -> None:
        rows.append(row)
        key = (row["pmcid"], row["attachment_url"])
        previous = stored_rows.get(key, {})
        if not (row["status"] == "discovered" and previous.get("status") in {"downloaded", "skipped_existing"}):
            stored_rows[key] = row
        _write_manifest(manifest_path, list(stored_rows.values()))

    def finish_article(article: ArticleInput, links: list[SupplementLink]) -> None:
        urls = {link.url for link in links} or {""}
        for key in list(stored_rows):
            if key[0] == article.pmcid and key[1] not in urls:
                del stored_rows[key]
        _write_manifest(manifest_path, list(stored_rows.values()))

    article_list = list(articles)
    for article_index, article in enumerate(article_list):
        article_dir = output_dir / safe_filename(article.pmcid)
        article_dir.mkdir(parents=True, exist_ok=True)
        print(f"[{article_index + 1}/{len(article_list)}] {article.pmcid}: opening article", flush=True)
        try:
            browser.open_article(article)
            links = browser.find_supplement_links(article)
            inventory = article_dir / "attachment_inventory.json"
            inventory_temp = inventory.with_suffix(".json.tmp")
            inventory_temp.write_text(json.dumps({
                "pmid": article.pmid, "pmcid": article.pmcid, "article_url": article.url,
                "scope": "all formats under exact Supplementary Material / Supplementary Materials headings",
                "discovered_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "attachments": [asdict(link) for link in links],
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            inventory_temp.replace(inventory)
        except Exception as exc:
            print(f"  failed: {exc}", flush=True)
            diagnostics = getattr(exc, "diagnostics", None)
            if isinstance(diagnostics, dict):
                try:
                    diagnostic_dir = output_dir / ".article_access_diagnostics"
                    diagnostic_dir.mkdir(parents=True, exist_ok=True)
                    report = diagnostic_dir / f"{safe_filename(article.pmcid)}.json"
                    temporary = report.with_suffix(".json.tmp")
                    temporary.write_text(json.dumps({
                        "pmid": article.pmid, "pmcid": article.pmcid,
                        "article_url": article.url, "error": str(exc),
                        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "has_saved_inventory": (article_dir / "attachment_inventory.json").is_file(),
                        "page": diagnostics,
                    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    temporary.replace(report)
                except OSError as report_error:
                    print(f"  could not save article access diagnostic: {report_error}", flush=True)
            record(_manifest_row(article, status="failed", error=str(exc)))
            if delay_between_articles and article_index + 1 < len(article_list):
                time.sleep(delay_between_articles)
            continue
        if not links:
            record(_manifest_row(article, status="no_attachments", error="no_supplement_links_found"))
            finish_article(article, [])
            if delay_between_articles and article_index + 1 < len(article_list):
                time.sleep(delay_between_articles)
            continue

        print(f"  found {len(links)} attachment(s)", flush=True)
        if discover_only:
            for link in links:
                record(_manifest_row(article, status="discovered", link=link))
            finish_article(article, links)
            continue
        claimed_paths = set()
        reserved_paths = set(path_owners)
        destinations = {}
        for link in links:
            key = (article.pmcid, link.url)
            desired = article_dir / safe_filename(link.filename)
            saved = saved_by_url.get(key)
            if saved and saved.resolve().parent == article_dir.resolve():
                destinations[link.url] = saved
                reserved_paths.add(saved.resolve())
                continue
            if desired.resolve() in reserved_paths:
                for suffix in range(1, 10000):
                    candidate = desired.with_name(f"{desired.stem}_{suffix}{desired.suffix}")
                    if candidate.resolve() not in reserved_paths and not candidate.exists():
                        desired = candidate
                        break
                else:
                    raise RuntimeError("could_not_reserve_attachment_filename")
            destinations[link.url] = desired
            reserved_paths.add(desired.resolve())
        for link in links:
            desired_path = destinations[link.url]
            saved = saved_by_url.get((article.pmcid, link.url))
            if saved and saved.resolve().parent == article_dir.resolve() and saved.exists():
                desired_path = saved
            owner = path_owners.get(desired_path.resolve())
            unique_name = sum(safe_filename(item.filename) == safe_filename(link.filename) for item in links) == 1
            may_reuse = saved is not None or (unique_name and owner in (None, (article.pmcid, link.url)))
            if may_reuse and desired_path.exists() and desired_path.resolve() not in claimed_paths:
                valid, _reason = validate_download(desired_path)
                previous = stored_rows.get((article.pmcid, link.url), {})
                if valid and previous.get("sha256"):
                    current = _manifest_row(article, status="skipped_existing", link=link, path=desired_path)
                    valid = current["sha256"] == previous["sha256"]
                if valid:
                    claimed_paths.add(desired_path.resolve())
                    print(f"  skipped existing: {desired_path.name}", flush=True)
                    record(_manifest_row(article, status="skipped_existing", link=link, path=desired_path.resolve()))
                    continue
            destination = unique_path(desired_path)
            try:
                print(f"  downloading: {link.filename}", flush=True)
                downloaded = Path(browser.download_attachment(link, article_dir, destination.name))
                stable = downloaded
                if not stable.exists() or any(stable.with_name(stable.name + suffix).exists() for suffix in TEMP_SUFFIXES):
                    raise RuntimeError("download_incomplete_or_timed_out")
                valid, reason = validate_download(stable)
                if not valid:
                    raise RuntimeError(reason)
                if stable.resolve() != destination.resolve():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(stable), str(destination))
                claimed_paths.add(destination.resolve())
                saved_by_url[(article.pmcid, link.url)] = destination.resolve()
                path_owners[destination.resolve()] = (article.pmcid, link.url)
                print(f"  saved: {destination.name} ({destination.stat().st_size} bytes)", flush=True)
                record(_manifest_row(article, status="downloaded", link=link, path=destination.resolve()))
            except Exception as exc:
                print(f"  failed: {exc}", flush=True)
                record(_manifest_row(article, status="failed", error=str(exc), link=link))
        finish_article(article, links)
        if delay_between_articles and article_index + 1 < len(article_list):
            time.sleep(delay_between_articles)
    return rows


def process_articles_parallel(articles, output_dir, browser_factory, browser_cleanup, *, workers=3):
    """Use isolated tabs and per-article journals; only this thread writes the batch manifest."""
    articles = list(articles)
    if len({article.pmcid for article in articles}) != len(articles):
        raise ValueError("Parallel mode requires unique PMCIDs")
    output_dir = Path(output_dir).resolve()
    journals = output_dir / ".article_manifests"
    journals.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "download_manifest.csv"
    stored = []
    if manifest_path.exists():
        with manifest_path.open(encoding="utf-8-sig", newline="") as stream:
            stored = list(csv.DictReader(stream))
    for article in articles:
        journal = journals / f"{article.pmcid}.csv"
        seed = [row for row in stored if row["pmcid"] == article.pmcid]
        if journal.exists():
            with journal.open(encoding="utf-8-sig", newline="") as stream:
                existing = list(csv.DictReader(stream))
            by_url = {row["attachment_url"]: row for row in seed}
            by_url.update({row["attachment_url"]: row for row in existing})
            seed = list(by_url.values())
        _write_manifest(journal, seed)

    def run(article):
        browser = browser_factory()
        try:
            return process_articles(
                [article], output_dir, browser,
                manifest_path=journals / f"{article.pmcid}.csv",
            )
        finally:
            browser_cleanup(browser)

    results = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(run, article): article for article in articles}
        for future in as_completed(pending):
            article = pending[future]
            try:
                rows = future.result()
            except Exception as exc:
                rows = [_manifest_row(article, status="failed", error=str(exc))]
            results[article.pmcid] = rows
            stored = [row for row in stored if row["pmcid"] != article.pmcid] + rows
            _write_manifest(manifest_path, stored)
            print(f"Batch progress: {len(results)}/{len(articles)} articles finished", flush=True)
    return [row for article in articles for row in results[article.pmcid]]


class PMCPageBrowser:
    """DrissionPage adapter for article discovery and browser-native downloads."""

    def __init__(self, page, download_timeout: int = 600, native_downloads=None, download_mode="native", range_chunk_kib=1024, verification_timeout=300):
        if download_mode not in ("native", "range"):
            raise ValueError("unsupported_download_mode")
        self.page = page
        self.download_timeout = download_timeout
        self.verification_timeout = verification_timeout
        self.download_mode = download_mode
        if not 1 <= range_chunk_kib <= 8192:
            raise ValueError("invalid_range_chunk_size")
        self.range_chunk_kib = range_chunk_kib
        self.current_article_url = ""
        self._attachment_access_ok_until = 0.0
        self.native_downloads = native_downloads
        if self.native_downloads:
            register_network_page = getattr(self.native_downloads, "register_network_page", None)
            if register_network_page:
                register_network_page(self.page)

    def article_access_snapshot(self) -> dict:
        """Inspect the document only; never read cookies or change a loaded tab."""
        result = self.page.run_js(r"""
const navigation = performance.getEntriesByType('navigation')[0];
return {
  url: location.href,
  title: document.title,
  ready_state: document.readyState,
  has_article: !!document.querySelector('#article, article'),
  navigation_status: Number(navigation?.responseStatus || 0),
  text_preview: (document.body?.innerText || '').slice(0, 1200)
};
""")
        return result if isinstance(result, dict) else {}

    def reject_plain_forbidden_page(self, snapshot: dict) -> None:
        # A Cloudflare challenge can itself use HTTP 403. Only fail fast when
        # a plain refusal is visible; challenge documents still use the normal
        # browser verification flow. An article mentioning 403 is never rejected.
        if snapshot.get("has_article"):
            return
        preview = str(snapshot.get("text_preview", ""))
        title = str(snapshot.get("title", "")).strip()
        challenge = any(marker in (title + " " + preview).lower() for marker in (
            "just a moment", "verify you are human", "checking your browser",
            "captcha", "正在验证", "人机验证",
        ))
        plain_forbidden = bool(
            re.match(r"^\s*(?:403\s+forbidden|forbidden\s*403|error\s+403)\b", preview, re.I)
            or (re.fullmatch(r"(?:403|403\s+forbidden|forbidden)", title, re.I)
                and re.match(r"^\s*(?:403|forbidden)\b", preview, re.I))
        )
        if plain_forbidden and not challenge:
            raise ArticleAccessError("article_http_403", snapshot)

    def open_article(self, article: ArticleInput) -> None:
        from .browser_support import page_looks_blocked, wait_for_cloudflare

        self.page.set.load_mode.eager()
        self.page.get(article.url, timeout=45, retry=1, interval=1)
        self.reject_plain_forbidden_page(self.article_access_snapshot())
        ready = wait_for_cloudflare(
            self.page,
            max_wait=self.verification_timeout,
            mode="simple",
            allow_refresh=True,
            target_element_xpath='//*[@id="article"] | //article',
        )
        if not ready:
            snapshot = self.article_access_snapshot()
            self.reject_plain_forbidden_page(snapshot)
            if page_looks_blocked(self.page):
                raise ArticleAccessError("cloudflare_challenge_not_passed", snapshot)
            raise ArticleAccessError("article_content_not_loaded", snapshot)
        actual_pmid = self.page.run_js(
            "return document.querySelector('meta[name=\"citation_pmid\"]')?.content || '';"
        )
        if article.pmid and actual_pmid and str(actual_pmid).strip() != article.pmid:
            raise RuntimeError(f"pmid_mismatch: expected {article.pmid}, page has {actual_pmid}")
        actual_pmcid = re.search(r"/articles/(PMC\d+)(?:/|$)", urlparse(self.page.url).path, re.I)
        if actual_pmcid and actual_pmcid.group(1).upper() != article.pmcid:
            raise RuntimeError(f"pmcid_mismatch: expected {article.pmcid}, page has {actual_pmcid.group(1)}")
        self.current_article_url = self.page.url

    def _pmc_pow_cookie_is_valid(self) -> bool:
        result = self.page.run_cdp(
            "Network.getCookies", urls=["https://pmc.ncbi.nlm.nih.gov/"]
        ) or {}
        now = time.time()
        for cookie in result.get("cookies", []):
            if cookie.get("name") != "cloudpmc-viewer-pow":
                continue
            try:
                expires = float(cookie.get("expires", -1))
            except (TypeError, ValueError):
                expires = -1
            if expires <= 0 or expires > now + 5:
                return True
        return False

    def _attachment_range_probe(self, attachment_url: str) -> tuple[bool, str]:
        """Ask for one byte; only a real, non-HTML 206 proves the endpoint lets us through."""
        from .ranges import BrowserRangeFetcher
        try:
            response = BrowserRangeFetcher(self.page)(attachment_url, 0, 0, None, 20)
        except Exception as exc:
            return False, f"probe_unavailable: {exc}"
        if response.status != 206:
            return False, f"probe_status_{response.status}"
        headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        # Only HTML/XHTML is a challenge page; text/plain and text/csv are real data.
        if content_type in ("text/html", "application/xhtml+xml"):
            return False, f"probe_challenge_{content_type}"
        return True, "ok"

    def _poll_attachment_probe(self, attachment_url: str, timeout: float = 60, interval: float = 3):
        """Wait for the challenge page to finish and the endpoint to serve real bytes again."""
        deadline = time.time() + timeout
        while True:
            ready, reason = self._attachment_range_probe(attachment_url)
            if ready or reason.startswith("probe_unavailable"):
                return ready, reason
            if time.time() >= deadline:
                return ready, reason
            time.sleep(interval)

    def _refresh_attachment_clearance(self, attachment_url: str) -> None:
        """Navigate to the attachment page so its challenge script can run, then wait."""
        print("  附件请求被验证页拦截，在浏览器中刷新放行状态…", flush=True)
        try:
            self.page.get(attachment_url, timeout=45, retry=0)
        except Exception:
            # A plain attachment response hands off to Chrome's download manager.
            pass
        ready, reason = self._poll_attachment_probe(attachment_url, timeout=60)
        if not ready:
            raise RuntimeError(f"attachment_clearance_not_restored: {reason}")
        self._attachment_access_ok_until = time.time() + 120
        print("  放行状态已恢复，继续断点续传。", flush=True)

    def _prepare_pmc_attachment_access(self, attachment_url: str) -> None:
        parsed = urlparse(attachment_url)
        if (
            (parsed.hostname or "").lower() != "pmc.ncbi.nlm.nih.gov"
            or not parsed.path.startswith("/articles/instance/")
        ):
            return
        if not self.native_downloads:
            raise RuntimeError("pmc_pow_warmup_requires_native_download_manager")

        # A cookie can exist and still be insufficient: PMC's attachment edge
        # decides per request and may answer with a reCAPTCHA page (HTTP 200).
        # Probe the endpoint itself, and only trust a real 206 response.
        if time.time() < self._attachment_access_ok_until:
            return
        probe_ready, probe_reason = self._attachment_range_probe(attachment_url)
        if probe_ready:
            self._attachment_access_ok_until = time.time() + 120
            return

        # PMC's attachment endpoint can return a page that runs its own PoW
        # challenge. Let that page execute in Chrome before enabling download
        # behavior or clicking the attachment anchor; the browser supplies its cookie.
        with self.native_downloads.challenge_lock:
            if time.time() < self._attachment_access_ok_until:
                return
            # Test rigs without a real page cannot run the probe; fall back to
            # the cookie shortcut they exercise.
            if probe_reason.startswith("probe_unavailable") and self._pmc_pow_cookie_is_valid():
                return
            if not self.current_article_url:
                raise RuntimeError("pmc_pow_warmup_missing_article_context")

            from .browser_support import wait_for_cloudflare

            print(f"  附件访问检查未通过（{probe_reason}），在浏览器中重新预热…", flush=True)
            navigation_error = None
            last_status = probe_reason
            for attempt in (1, 2):
                try:
                    self.page.get(attachment_url, timeout=45, retry=0)
                except Exception as exc:
                    # Some attachment responses hand control to Chrome's download
                    # manager. The navigation itself still refreshes clearance.
                    navigation_error = exc
                from .continuation import wait_for_attachment
                cookie_ready, continuation_status = wait_for_attachment(
                    self.page, attachment_url, self._pmc_pow_cookie_is_valid, self.verification_timeout,
                )
                last_status = continuation_status or last_status
                # The challenge page needs a few seconds of execution before the
                # endpoint serves real bytes again; the pow cookie alone is stale.
                probe_ready, probe_reason = self._poll_attachment_probe(
                    attachment_url, timeout=45 if attempt == 1 else 30,
                )
                if probe_ready:
                    self._attachment_access_ok_until = time.time() + 120
                    break
                if probe_reason.startswith("probe_unavailable"):
                    # No probe (test rig or transient fetch error): trust the
                    # browser verifier's cookie result, as before.
                    probe_ready = cookie_ready
                    if probe_ready:
                        self._attachment_access_ok_until = time.time() + 120
                    break
                print(f"  第 {attempt} 次预热仍未放行（{probe_reason}），继续…", flush=True)

            if not probe_ready:
                print("  自动处理后仍未放行，已保留下载断点；可能需要人工处理当前验证。", flush=True)
                error = ArticleAccessError(
                    f"pmc_pow_cookie_missing_after_browser_warmup: {last_status}",
                    {**self.article_access_snapshot(), "continuation": last_status},
                )
                if navigation_error:
                    raise error from navigation_error
                raise error

            self.page.get(self.current_article_url, timeout=45, retry=0)
            ready = wait_for_cloudflare(
                self.page,
                max_wait=self.verification_timeout,
                mode="simple",
                allow_refresh=True,
                target_element_xpath='//*[@id="article"] | //article',
            )
            if not ready:
                raise RuntimeError("article_not_restored_after_pmc_pow_warmup")

    def find_supplement_links(self, article: ArticleInput) -> list[SupplementLink]:
        script = r"""
const root = document.querySelector('#article') || document.querySelector('article');
if (!root) return [];
const normalize = (value) => (value || '').trim().replace(/\s+/g, ' ').replace(/[.:]+$/, '');
const headings = Array.from(root.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]'));
const level = (h) => Number(h.tagName.match(/^H([1-6])$/)?.[1] || h.getAttribute('aria-level') || 6);
const follows = (left, right) => Boolean(left.compareDocumentPosition(right) & Node.DOCUMENT_POSITION_FOLLOWING);
const exact = headings.filter((h) =>
  !h.closest('nav,aside,[role="navigation"]') && /^supplementary materials?$/i.test(normalize(h.innerText || h.textContent))
);
return exact.flatMap((heading) => {
  const depth = level(heading);
  const stop = headings.find((candidate) =>
    candidate !== heading && follows(heading, candidate) && level(candidate) <= depth
  );
  const section_heading = normalize(heading.innerText || heading.textContent);
  return Array.from(root.querySelectorAll('a[href]'))
    .filter((a) => !heading.contains(a) && follows(heading, a) && (!stop || (!stop.contains(a) && follows(a, stop))))
    .map((a) => ({
      href: a.href,
      text: (a.innerText || a.textContent || '').trim().replace(/\s+/g, ' '),
      section_heading,
    }));
});
"""
        raw = self.page.run_js(script)
        if isinstance(raw, str):
            raw = json.loads(raw)
        return select_supplement_links(raw or [], article.url)

    def download_attachment(self, link: SupplementLink, directory: Path, filename: str | None = None) -> Path:
        directory = Path(directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        filename = safe_filename(filename or link.filename)
        expected = directory / filename
        if self.native_downloads is None:
            from .native import NativeDownloadManager
            self.native_downloads = NativeDownloadManager(self.page.browser, directory / ".native")
        register_network_page = getattr(self.native_downloads, "register_network_page", None)
        if register_network_page:
            register_network_page(self.page)
        self._prepare_pmc_attachment_access(link.url)
        try:
            if self.download_mode == "range":
                from .ranges import BrowserRangeFetcher, RangeDownloader
                options = {"timeout": self.download_timeout}
                if self.range_chunk_kib != 1024:
                    options["chunk_size"] = self.range_chunk_kib * 1024
                # PMC lets a session pull roughly 2 MB before answering with a
                # challenge page again. The range journal resumes from the last
                # committed chunk, so refresh clearance and continue.
                last_error = None
                for recovery in range(1, 9):
                    downloader = RangeDownloader(BrowserRangeFetcher(self.page), **options)
                    try:
                        return downloader.download(link.url, expected)
                    except Exception as exc:
                        last_error = exc
                        message = str(exc)
                        if not any(marker in message for marker in (
                                "range_status_not_206", "range_content_type")):
                            raise
                        if recovery == 8:
                            raise
                        self._attachment_access_ok_until = 0.0
                        print(f"  range 请求被拦截（{exc}），恢复放行状态后继续（{recovery}/8）…", flush=True)
                        self._refresh_attachment_clearance(link.url)
                raise last_error
            anchor = None
            try:
                self.page.run_js(browser_download_trigger_script(link.url, expected.name))
                anchor = self.page.ele("#pmc-supplement-download")
                return self.native_downloads.download(
                    link.url, expected, lambda: anchor.click.left(by_js=True),
                    timeout=self.download_timeout,
                )
            finally:
                if anchor:
                    try:
                        anchor.remove()
                    except Exception:
                        pass
        except Exception as exc:
            # A challenge page can still slip past the probe; forget the cached
            # clearance so the retry round re-warms before trying again.
            if any(marker in str(exc) for marker in ("range_status_not_206", "html_or_challenge_response")):
                self._attachment_access_ok_until = 0.0
            raise

