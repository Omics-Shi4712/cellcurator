"""Checked, restartable attachment ranges fetched inside the current browser session."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RangeResponse:
    status: int
    headers: dict
    data: bytes


class RangeProtocolError(RuntimeError):
    """A response cannot safely be combined with the committed attachment bytes."""


class BrowserRangeFetcher:
    """Fetch bounded same-origin bytes without exporting browser credentials."""

    SCRIPT = """
const [url, start, end, etag, timeoutMs] = arguments;
return (async () => {
  if (new URL(url, location.href).origin !== location.origin) {
    return {error: 'cross_origin_range_forbidden'};
  }
  const controller = new AbortController();
  const progress = {url, start, end, started: Date.now(), stage: 'waiting_headers', received: 0};
  window.__pmcRangeProgress = progress;
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let reader;
  try {
    const requestHeaders = {Range: `bytes=${start}-${end}`};
    if (etag) requestHeaders['If-Range'] = etag;
    const response = await fetch(url, {
      credentials: 'include', mode: 'same-origin', redirect: 'error',
      cache: 'no-store', headers: requestHeaders, signal: controller.signal,
    });
    const headers = {};
    for (const name of ['content-type', 'content-length', 'content-range',
                        'etag', 'accept-ranges', 'content-encoding', 'retry-after']) {
      headers[name] = response.headers.get(name) || '';
    }
    Object.assign(progress, {stage: 'reading_body', status: response.status, headers});
    reader = response.body?.getReader();
    if (response.status !== 206) {
      if (reader) await reader.cancel();
      progress.stage = 'rejected_status';
      return {status: response.status, headers, body: ''};
    }
    if (!reader) throw new Error('range_response_body_missing');
    const chunks = [];
    let received = 0;
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      received += value.byteLength;
      progress.received = received;
      if (received > end - start + 1) {
        await reader.cancel();
        return {fatal: 'range_response_exceeds_requested_length'};
      }
      chunks.push(value);
    }
    const bytes = new Uint8Array(received);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    let binary = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    progress.stage = 'complete';
    progress.finished = Date.now();
    return {status: response.status, headers, body: btoa(binary)};
  } catch (error) {
    progress.stage = 'failed';
    progress.error = String(error);
    progress.finished = Date.now();
    return {error: String(error)};
  } finally {
    clearTimeout(timer);
    if (reader) { try { await reader.cancel(); } catch (_) {} }
  }
})();
"""

    def __init__(self, page):
        self.page = page

    def __call__(self, url, start, end, etag, timeout):
        result = self.page.run_js(
            self.SCRIPT, url, start, end, etag or "", max(1, int(timeout * 1000)),
            timeout=timeout + 10,
        )
        if not isinstance(result, dict):
            raise OSError("browser_range_result_missing")
        if result.get("fatal") or result.get("error") == "cross_origin_range_forbidden":
            raise RangeProtocolError(result.get("fatal") or result["error"])
        if result.get("error"):
            raise OSError(result["error"])
        try:
            return RangeResponse(int(result["status"]), result["headers"],
                                 base64.b64decode(result["body"], validate=True))
        except (KeyError, ValueError, TypeError) as exc:
            raise RangeProtocolError("browser_range_malformed_result") from exc


def _save_json(path: Path, value: dict):
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


def validate_pdf(path: Path) -> int:
    """Require both a PDF header and a readable nonempty page tree."""
    from pypdf import PdfReader
    try:
        with Path(path).open("rb") as stream:
            if not stream.read(5) == b"%PDF-":
                raise ValueError("missing PDF header")
            stream.seek(0)
            reader = PdfReader(stream, strict=False)
            count = len(reader.pages)
            if count < 1:
                raise ValueError("empty page tree")
            for page in reader.pages:
                if page.get("/Type") != "/Page":
                    raise ValueError("invalid page object")
            return count
    except Exception as exc:
        raise RangeProtocolError(f"invalid_pdf: {exc}") from exc


class RangeDownloader:
    def __init__(self, fetch, *, chunk_size=1024 * 1024, attempts=4,
                 retry_delay=1, timeout=600, request_timeout=180):
        if not (1 <= chunk_size <= 8 * 1024 * 1024) or attempts < 1 or timeout <= 0 or request_timeout <= 0:
            raise ValueError("invalid_range_download_options")
        self.fetch = fetch
        self.chunk_size = chunk_size
        self.attempts = attempts
        self.retry_delay = retry_delay
        self.timeout = timeout
        self.request_timeout = request_timeout
        self.diagnostics = []

    def _request(self, url, start, end, etag, deadline):
        last_error = None
        for attempt in range(self.attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"range_download_timeout: next_byte={start}")
            started = time.monotonic()
            try:
                response = self.fetch(url, start, end, etag, min(self.request_timeout, remaining))
                self.diagnostics.append({
                    "start": start, "end": end, "attempt": attempt + 1,
                    "status": response.status, "headers": response.headers,
                    "received": len(response.data), "seconds": round(time.monotonic() - started, 3),
                })
                if response.status == 429:
                    retry_after = next((str(value) for key, value in response.headers.items()
                                        if str(key).lower() == 'retry-after'), '')
                    raise RangeProtocolError(f"range_rate_limited: HTTP 429; Retry-After={retry_after or 'not supplied'}")
                if response.status == 408 or 500 <= response.status <= 599:
                    raise OSError(f"HTTP {response.status}")
                return response
            except RangeProtocolError:
                raise
            except (OSError, TimeoutError) as exc:
                last_error = exc
                self.diagnostics.append({"start": start, "end": end, "attempt": attempt + 1, "error": str(exc)})
                if attempt + 1 < self.attempts:
                    print(f"    retry range {start}-{end}: {exc}", flush=True)
                    delay = min(self.retry_delay * (2 ** attempt), max(0, deadline - time.monotonic()))
                    if delay:
                        time.sleep(delay)
        raise RuntimeError(f"range_request_failed: bytes={start}-{end}; {last_error}") from last_error

    @staticmethod
    def _validate(response, start, end, *, total=None, etag=None, pdf_only=True):
        headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
        if response.status != 206:
            raise RangeProtocolError(f"range_status_not_206: HTTP {response.status}")
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("content-range", ""))
        if not match:
            raise RangeProtocolError("range_content_range_missing_or_invalid")
        actual_start, actual_end, actual_total = map(int, match.groups())
        if actual_total < 1 or actual_start != start or actual_end != min(end, actual_total - 1):
            raise RangeProtocolError("range_content_range_mismatch")
        if total is not None and actual_total != total:
            raise RangeProtocolError("range_total_changed")
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if pdf_only and content_type not in ("application/pdf", "application/octet-stream"):
            raise RangeProtocolError("range_content_type_not_pdf")
        if not pdf_only and (not content_type or content_type in ("text/html", "application/xhtml+xml")
                             or content_type.startswith("text/html")):
            raise RangeProtocolError("range_content_type_not_attachment")
        actual_etag = headers.get("etag", "")
        if not re.fullmatch(r'"[^"\r\n]+"', actual_etag):
            raise RangeProtocolError("range_strong_etag_required")
        if etag is not None and actual_etag != etag:
            raise RangeProtocolError("range_etag_changed")
        if headers.get("content-encoding", "").lower() not in ("", "identity"):
            raise RangeProtocolError("range_encoded_response_rejected")
        expected = actual_end - actual_start + 1
        if len(response.data) != expected or headers.get("content-length", str(expected)) != str(expected):
            raise RangeProtocolError("range_length_mismatch")
        return actual_total, actual_etag

    @staticmethod
    def _restore(part, sidecar, url, total, etag):
        if part.exists() != sidecar.exists():
            raise RangeProtocolError("resume_state_incomplete")
        if not part.exists():
            return {"version": 1, "url": url, "total": total, "etag": etag, "chunks": []}, 0
        try:
            state = json.loads(sidecar.read_text(encoding="utf-8"))
            if state.get("version") != 1 or state.get("url") != url:
                raise RangeProtocolError("resume_source_mismatch")
            if state.get("total") != total or state.get("etag") != etag:
                raise RangeProtocolError("resume_remote_changed")
            committed = 0
            with part.open("rb") as stream:
                for chunk in state["chunks"]:
                    size = chunk["size"]
                    if not isinstance(size, int) or not 1 <= size <= 8 * 1024 * 1024 or committed + size > total:
                        raise RangeProtocolError("resume_chunk_size_invalid")
                    data = stream.read(size)
                    if len(data) != size or hashlib.sha256(data).hexdigest() != chunk["sha256"]:
                        raise RangeProtocolError("resume_hash_mismatch")
                    committed += size
            # A crash can leave bytes after the last atomically committed chunk.
            if part.stat().st_size != committed:
                with part.open("r+b") as stream:
                    stream.truncate(committed)
            return state, committed
        except (ValueError, KeyError, TypeError) as exc:
            raise RangeProtocolError("resume_metadata_invalid") from exc

    def download(self, url: str, target: Path) -> Path:
        target = Path(target)
        if target.exists():
            raise FileExistsError(target)
        self.diagnostics = []
        error_report = target.with_name(target.name + ".range-error.json")
        try:
            result = self._download(url, target)
        except Exception as exc:
            try:
                _save_json(error_report, {"url": url, "error": str(exc),
                                          "timestamp": time.time(), "requests": self.diagnostics})
            except OSError as report_error:
                print(f"    could not save range diagnostics: {report_error}", flush=True)
            raise
        if error_report.exists():
            try:
                error_report.unlink()
            except OSError as cleanup_error:
                print(f"    Attachment saved; could not remove old error report: {cleanup_error}", flush=True)
        return result

    def _download(self, url: str, target: Path) -> Path:
        target = Path(target)
        if target.exists():
            raise FileExistsError(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        sidecar = target.with_name(target.name + ".part.json")
        deadline = time.monotonic() + self.timeout
        pdf_only = target.suffix.lower() == ".pdf"
        probe = self._request(url, 0, 0, "", deadline)
        total, etag = self._validate(probe, 0, 0, pdf_only=pdf_only)
        state, offset = self._restore(part, sidecar, url, total, etag)
        if not part.exists():
            # Commit the empty checkpoint before creating data. A crash here is
            # detectable and cannot silently turn unknown bytes into a resume.
            part.touch(exist_ok=False)
            _save_json(sidecar, state)
        if offset:
            print(f"    resuming verified ranges at {offset}/{total} bytes", flush=True)
        with part.open("r+b") as stream:
            stream.seek(offset)
            while offset < total:
                end = min(offset + self.chunk_size, total) - 1
                response = self._request(url, offset, end, etag, deadline)
                self._validate(response, offset, end, total=total, etag=etag, pdf_only=pdf_only)
                if pdf_only and offset == 0 and not response.data.startswith(b"%PDF-"):
                    raise RangeProtocolError("range_pdf_signature_missing")
                stream.write(response.data)
                stream.flush()
                os.fsync(stream.fileno())
                state["chunks"].append({"size": len(response.data), "sha256": hashlib.sha256(response.data).hexdigest()})
                _save_json(sidecar, state)
                offset += len(response.data)
                print(f"    verified ranges {offset}/{total} bytes: {target.name}", flush=True)
        if part.stat().st_size != total:
            raise RangeProtocolError("range_final_size_mismatch")
        from .core import validate_download
        valid, reason = validate_download(part, filename=target.name)
        if not valid:
            raise RangeProtocolError(f"invalid_attachment: {reason}")
        pages = validate_pdf(part) if pdf_only else None
        digest = hashlib.sha256()
        with part.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if target.exists():
            raise FileExistsError(target)
        state.update(pages=pages, sha256=digest.hexdigest(), file_type=target.suffix.lower(),
                     content_type=probe.headers.get("content-type", ""), requests=self.diagnostics)
        _save_json(target.with_name(target.name + ".range.json"), state)
        # Windows rename fails if the destination appeared while downloading.
        part.rename(target)
        try:
            sidecar.unlink()
        except OSError as cleanup_error:
            print(f"    Attachment saved; could not remove old checkpoint: {cleanup_error}", flush=True)
        return target
