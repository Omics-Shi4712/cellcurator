from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

try:
    from anthropic import Anthropic
except ImportError:
    Anthropic = None

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

try:
    from ..settings import DEFAULT_LLM_MODE, LLM_PROVIDERS, MODEL_ALIASES
except ImportError:
    from settings import DEFAULT_LLM_MODE, LLM_PROVIDERS, MODEL_ALIASES


class LLMCache:
    """线程安全的提示词哈希磁盘缓存。"""

    def __init__(self, cache_dir: Path) -> None:
        self._cache_dir = cache_dir
        self._lock = threading.Lock()
        self._stats = {"hits": 0, "misses": 0}

    @staticmethod
    def make_key(provider_name: str, llm_model: str, max_tokens: int, prompt: str) -> str:
        payload = f"{provider_name}\0{llm_model}\0{max_tokens}\0{prompt}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        try:
            with path.open(encoding="utf-8") as handle:
                value = json.load(handle)
            return value if isinstance(value, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, value: dict[str, Any]) -> None:
        path = self._path(key)
        temporary = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=False)
            os.replace(temporary, path)
        except OSError as exc:
            logging.getLogger(__name__).warning("LLM cache write failed (%s): %s", path, exc)
        finally:
            temporary.unlink(missing_ok=True)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    def bump(self, field: str) -> None:
        with self._lock:
            self._stats[field] += 1

    def _path(self, key: str) -> Path:
        return self._cache_dir / key[:2] / f"{key}.json"


class LLMCaller:
    """封装模型客户端、重试、JSON 解析和响应缓存。"""

    def __init__(
        self,
        provider_name: str = DEFAULT_LLM_MODE,
        llm_model: str = "",
        max_tokens: int = 1024,
        request_timeout: float = 180.0,
        cache: LLMCache | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        if provider_name not in LLM_PROVIDERS:
            raise ValueError(f"unknown provider_name '{provider_name}', must be one of {list(LLM_PROVIDERS)}")
        if request_timeout <= 0:
            raise ValueError("request_timeout must be positive")

        provider = LLM_PROVIDERS[provider_name]
        self._provider_name = provider_name
        self._sdk = provider["sdk"]
        self._model_name = MODEL_ALIASES.get(llm_model, llm_model) if llm_model else provider["default_model"]
        self._max_tokens = max_tokens
        self._cache = cache
        self._logger = logger or logging.getLogger(__name__)

        if self._sdk == "openai" and OpenAI is not None:
            self._client = OpenAI(
                base_url=provider["base_url"],
                api_key=provider["api_key"],
                timeout=request_timeout,
                max_retries=0,
            )
        elif self._sdk == "anthropic" and Anthropic is not None:
            self._client = Anthropic(base_url=provider["base_url"], api_key=provider["api_key"])
        else:
            self._client = None

    @property
    def model_name(self) -> str:
        return self._model_name

    def call(self, prompt: str, max_retries: int = 2) -> dict[str, Any]:
        """调用模型并返回解析后的 JSON 对象，最终失败时返回空对象。"""
        if self._client is None:
            self._logger.warning("%s SDK not installed for provider '%s'", self._sdk, self._provider_name)
            return {}

        cache_key = (
            self._cache.make_key(self._provider_name, self._model_name, self._max_tokens, prompt)
            if self._cache is not None
            else ""
        )
        if cache_key:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.bump("hits")
                return cached

        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                text = self._request(prompt)
                parsed = self._parse_json(text)
                if cache_key:
                    self._cache.put(cache_key, parsed)
                    self._cache.bump("misses")
                self._logger.info("LLM call OK model=%s attempt=%s", self._model_name, attempt + 1)
                return parsed
            except Exception as exc:
                last_error = exc
                self._logger.warning("LLM call error attempt %s: %s", attempt + 1, exc)
                if attempt < max_retries:
                    time.sleep(0.5 * (2**attempt))

        self._logger.error("LLM failed after %s attempts: %s", max_retries + 1, last_error)
        return {}

    def _request(self, prompt: str) -> str:
        """向配置的 SDK 发送一次无重试请求。"""
        if self._sdk == "openai":
            response = self._client.chat.completions.create(
                model=self._model_name,
                max_tokens=self._max_tokens,
                messages=[{"role": "user", "content": prompt}],
            )
            if not response.choices:
                raise ValueError(f"empty response choices; usage={response.usage}")
            choice = response.choices[0]
            text = (choice.message.content or "").strip()
            if not text:
                raise ValueError(f"empty response text; finish_reason={choice.finish_reason}; usage={response.usage}")
            return text

        response = self._client.messages.create(
            model=self._model_name,
            max_tokens=self._max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        if not response.content:
            raise ValueError("empty response content")
        text = response.content[0].text.strip()
        if not text:
            raise ValueError("empty response text")
        return text

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any]:
        """从纯文本或 Markdown 代码块中解析 JSON 对象。"""
        if text.startswith("```"):
            lines = text.splitlines()
            text = "\n".join(lines[1:-1]).strip() if len(lines) > 2 else text
        if not text.startswith("{") and "{" in text:
            text = text[text.find("{"):text.rfind("}") + 1]
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("LLM response must be a JSON object")
        return parsed
