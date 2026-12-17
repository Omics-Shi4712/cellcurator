"""Track Chrome's native downloads by URL and GUID, independently of tab order.

DrissionPage 4.1's to_download waiter can consume a delayed, unrelated event.
Keep the browser's original bytes and accept only the registered URL instead.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Condition, Lock
from urllib.parse import urlsplit, urlunsplit


@dataclass
class _Download:
    url: str
    guid: str = ""
    state: str = "pending"
    received: int = 0
    total: int = 0
    interrupt_reason: str | None = None
    network_events: list[dict] = field(default_factory=list)


class NativeDownloadManager:
    """One event receiver per browser, shared by every article tab."""

    def __init__(self, browser, staging: Path):
        self.browser = browser
        self.staging = Path(staging).resolve()
        self.staging.mkdir(parents=True, exist_ok=True)
        self._condition = Condition()
        self.challenge_lock = Lock()
        self._behavior_lock = Lock()
        self._download_behavior_enabled = False
        self._pending: dict[str, _Download] = {}
        self._by_guid: dict[str, _Download] = {}
        self._expired_urls: set[str] = set()
        self._network_drivers: dict[int, object] = {}
        self._network_requests: dict[tuple[int, str], tuple[_Download, dict]] = {}
        self.diagnostics: list[dict] = []
        browser._driver.set_callback("Browser.downloadWillBegin", self._begin)
        browser._driver.set_callback("Browser.downloadProgress", self._progress)

    def register_network_page(self, page):
        """Enable URL-scoped request diagnostics on a tab that may download files."""
        driver = page._driver
        key = id(driver)
        with self._condition:
            if key in self._network_drivers:
                return
            self._network_drivers[key] = driver
        events = (
            "Network.requestWillBeSent", "Network.responseReceived",
            "Network.loadingFinished", "Network.loadingFailed",
        )
        callbacks = (
            self._request_will_be_sent, self._response_received,
            self._loading_finished, self._loading_failed,
        )
        for event, callback in zip(events, callbacks):
            driver.set_callback(event, lambda _callback=callback, _key=key, **payload: _callback(_key, **payload))
        result = page.run_cdp("Network.enable")
        if result and "error" in result:
            with self._condition:
                self._network_drivers.pop(key, None)
            for event in events:
                driver.set_callback(event, None)
            raise RuntimeError(f"network_diagnostics_setup_failed: {result['error']}")

    @staticmethod
    def _safe_url(url: str) -> str:
        parts = urlsplit(str(url or ""))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))

    @staticmethod
    def _header(headers: dict, name: str) -> str:
        wanted = name.lower()
        for key, value in (headers or {}).items():
            if str(key).lower() == wanted:
                return str(value)
        return ""

    def _request_will_be_sent(self, target_id: int, **event):
        request_id = str(event.get("requestId", ""))
        request_key = (target_id, request_id)
        request = event.get("request", {}) or {}
        url = str(request.get("url", ""))
        with self._condition:
            match = self._network_requests.get(request_key)
            item = match[0] if match else self._pending.get(url)
            if item is None:
                return
            entry = {
                "url": self._safe_url(url),
                "range": self._header(request.get("headers", {}), "range"),
                "if_range": self._header(request.get("headers", {}), "if-range"),
            }
            redirect = event.get("redirectResponse")
            if redirect:
                entry["redirect_status"] = redirect.get("status")
            item.network_events.append({"type": "request", **entry})
            self._network_requests[request_key] = (item, entry)

    def _response_received(self, target_id: int, **event):
        request_id = str(event.get("requestId", ""))
        request_key = (target_id, request_id)
        response = event.get("response", {}) or {}
        with self._condition:
            match = self._network_requests.get(request_key)
            if match is None:
                url = str(response.get("url", ""))
                item = self._pending.get(url)
                if item is None:
                    return
                entry = {"url": self._safe_url(url), "range": "", "if_range": ""}
                item.network_events.append({"type": "request", **entry})
                self._network_requests[request_key] = (item, entry)
            else:
                item, entry = match
            headers = response.get("headers", {}) or {}
            details = {
                "type": "response",
                "status": response.get("status"),
                "mime_type": response.get("mimeType", ""),
                "content_length": self._header(headers, "content-length"),
                "content_range": self._header(headers, "content-range"),
                "accept_ranges": self._header(headers, "accept-ranges"),
                "etag": self._header(headers, "etag"),
                "last_modified": self._header(headers, "last-modified"),
            }
            entry.update(details)
            item.network_events.append(dict(details))

    def _loading_finished(self, target_id: int, **event):
        request_id = str(event.get("requestId", ""))
        request_key = (target_id, request_id)
        with self._condition:
            match = self._network_requests.get(request_key)
            if match is None:
                return
            item, entry = match
            details = {"type": "finished", "encoded_data_length": event.get("encodedDataLength")}
            entry.update(details)
            item.network_events.append(dict(details))

    def _loading_failed(self, target_id: int, **event):
        request_id = str(event.get("requestId", ""))
        request_key = (target_id, request_id)
        with self._condition:
            match = self._network_requests.get(request_key)
            if match is None:
                return
            item, entry = match
            details = {
                "type": "network_error",
                "error": event.get("errorText", ""),
                "canceled": bool(event.get("canceled", False)),
                "blocked_reason": event.get("blockedReason"),
            }
            entry.update(details)
            item.network_events.append(dict(details))

    @staticmethod
    def _network_summary(item: _Download) -> str:
        return "network=" + json.dumps(item.network_events, ensure_ascii=False, separators=(",", ":"))

    def _enable_download_behavior(self):
        with self._behavior_lock:
            if self._download_behavior_enabled:
                return
            result = self.browser._run_cdp(
                "Browser.setDownloadBehavior", behavior="allowAndName",
                downloadPath=str(self.staging), eventsEnabled=True,
            )
            if result and "error" in result:
                raise RuntimeError(f"native_download_setup_failed: {result['error']}")
            self._download_behavior_enabled = True

    def close(self):
        """Restore ordinary Chrome downloads after this batch releases the browser."""
        with self._behavior_lock:
            if self._download_behavior_enabled:
                self.browser._run_cdp("Browser.setDownloadBehavior", behavior="default", eventsEnabled=False)
                self._download_behavior_enabled = False
        self.browser._driver.set_callback("Browser.downloadWillBegin", None)
        self.browser._driver.set_callback("Browser.downloadProgress", None)
        events = (
            "Network.requestWillBeSent", "Network.responseReceived",
            "Network.loadingFinished", "Network.loadingFailed",
        )
        with self._condition:
            network_drivers = list(self._network_drivers.values())
            self._network_drivers.clear()
            self._network_requests.clear()
        for driver in network_drivers:
            for event in events:
                driver.set_callback(event, None)

    def _begin(self, **event):
        cancel_guid = None
        with self._condition:
            item = self._pending.get(event.get("url"))
            guid = event.get("guid", "")
            if not re.fullmatch(r"[0-9a-fA-F-]{36}", guid):
                return
            if item is None:
                if event.get("url") in self._expired_urls:
                    cancel_guid = guid
            elif not item.guid:
                item.guid, item.state = guid, "inProgress"
                self._by_guid[guid] = item
                self._condition.notify_all()
        if cancel_guid:
            self.browser._run_cdp("Browser.cancelDownload", guid=cancel_guid)

    def _progress(self, **event):
        with self._condition:
            item = self._by_guid.get(event.get("guid"))
            if item is None:
                return
            item.state = event.get("state", item.state)
            item.received = int(event.get("receivedBytes", 0))
            item.total = int(event.get("totalBytes", 0))
            reason = event.get("interruptReason")
            if reason:
                item.interrupt_reason = str(reason)
            self._condition.notify_all()

    def download(self, url: str, target: Path, click, *, timeout: float) -> Path:
        self._enable_download_behavior()
        item = _Download(url)
        with self._condition:
            if url in self._pending or url in self._expired_urls:
                raise RuntimeError(f"duplicate_active_download: {url}")
            self._pending[url] = item
        deadline = time.monotonic() + timeout
        next_progress = time.monotonic() + 15
        try:
            # Register first: a tiny response can complete during the click.
            click()
            with self._condition:
                while item.state != "completed":
                    if item.state == "canceled":
                        reason = item.interrupt_reason or "unknown"
                        raise RuntimeError(
                            f"browser_download_interrupted: reason={reason}; "
                            f"received={item.received}/{item.total} bytes: {url}; "
                            f"{self._network_summary(item)}"
                        )
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"browser_download_timeout: {item.received}/{item.total} bytes: {url}; "
                            f"{self._network_summary(item)}"
                        )
                    if time.monotonic() >= next_progress:
                        print(f"    receiving {item.received}/{item.total or '?'} bytes: {Path(target).name}", flush=True)
                        next_progress = time.monotonic() + 15
                    self._condition.wait(timeout=min(remaining, 1))
            source = self.staging / item.guid
            if not source.is_file():
                raise RuntimeError(f"browser_completed_file_missing: {item.guid}")
            if item.total and source.stat().st_size != item.total:
                raise RuntimeError("browser_completed_size_mismatch")
            target = Path(target)
            if target.exists():
                raise FileExistsError(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            return target
        finally:
            with self._condition:
                self._pending.pop(url, None)
                self._by_guid.pop(item.guid, None)
                self.diagnostics.append({
                    "url": self._safe_url(url),
                    "state": item.state,
                    "received_bytes": item.received,
                    "total_bytes": item.total,
                    "interrupt_reason": item.interrupt_reason,
                    "network_events": list(item.network_events),
                })
                for request_id, (request_item, _entry) in list(self._network_requests.items()):
                    if request_item is item:
                        self._network_requests.pop(request_id, None)
                if item.state != "completed":
                    self._expired_urls.add(url)
            if item.guid and item.state not in {"completed", "canceled"}:
                self.browser._run_cdp("Browser.cancelDownload", guid=item.guid)
