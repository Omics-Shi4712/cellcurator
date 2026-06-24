#!/usr/bin/env python3
"""
LLM utility functions for metadata extraction.

Provides a unified interface for calling different LLM providers
(OpenAI-compatible, Anthropic) with retry logic and JSON parsing, plus
schema-driven per-column extraction that merges multi-source context using a
Painter's Algorithm layering (low priority painted first, high priority on
top — higher-priority sources OVERWRITE lower when sources conflict).
"""

import json
import hashlib
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from anthropic import Anthropic
    HAS_ANTHROPIC = True
except ImportError:
    HAS_ANTHROPIC = False

try:
    from openai import OpenAI
    HAS_OPENAI = True
except ImportError:
    HAS_OPENAI = False

try:
    from ..settings import DEFAULT_LLM_MODE, LLM_PROVIDERS, MODEL_ALIASES
except ImportError:
    from settings import DEFAULT_LLM_MODE, LLM_PROVIDERS, MODEL_ALIASES
COLUMN_PROMPTS: Dict[str, str] = {}

## ---------------------------------------------------------------------------
# Prompt-hash disk cache
# ---------------------------------------------------------------------------
# Each LLM call is keyed by SHA-256 over (llm_mode, model_name, max_tokens,
# prompt). A hit returns the parsed JSON dict immediately, skipping the API
# round-trip. Cache files live at <CACHE_DIR>/<hash[:2]>/<hash>.json — one
# tiny file per call, sharded by the first two hex chars to avoid huge
# directory listings.
_DEFAULT_CACHE_DIR = Path(__file__).parent.parent / "data_projects" / "test" / "cache" / "llm_cache"

def _stringify(value: Any) -> str:
    """Render a resolved value as compact text for prompt inclusion."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)

class LLMCache:
    """
    Disk-backed prompt-hash cache for LLM responses.

    One instance can be shared across threads; all mutable state is protected
    by an internal lock.

    Usage:
        cache = LLMCache()
        cache = LLMCache(cache_dir=Path("/tmp/c"))  # override directory

        key = cache.make_key(llm_mode, model, max_tokens, prompt)
        hit = cache.get(key)          # None on miss
        if hit is None:
            result = call_api(...)
            cache.put(key, result)
        print(cache.stats())          # {"hits": N, "misses": M}
    """

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self._dir_override = cache_dir
        self._lock = threading.Lock()
        self._stats = {"hits": 0, "misses": 0}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def enabled(self) -> bool:
        return True

    def cache_dir(self) -> Path:
        return self._dir_override if self._dir_override is not None else _DEFAULT_CACHE_DIR

    def make_key(self, provider_name: str, llm_model: str, max_tokens: int, prompt: str) -> str:
        h = hashlib.sha256()
        payload = f"{provider_name}\0{llm_model}\0{max_tokens}\0{prompt}".encode("utf-8")
        h.update(payload)
        return h.hexdigest()

    def get(self, key: str) -> Optional[Dict]:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, value: Dict) -> None:
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Write-then-rename for atomicity under concurrent threads.
            tmp = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(value, f, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as e:
            print(f"    cache write failed ({path}): {e}")

    def stats(self) -> Dict[str, int]:
        """Return a snapshot of {hits, misses} for the current process."""
        with self._lock:
            return dict(self._stats)

    def bump(self, field: str) -> None:
        with self._lock:
            self._stats[field] += 1

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _path(self, key: str) -> Path:
        return self.cache_dir() / key[:2] / f"{key}.json"


# Module-level singleton used by LLMCaller and the legacy shim functions below.
_default_cache = LLMCache()


# Legacy module-level shims — delegate to the singleton so existing callers
# outside LLMCaller continue to work without modification.
def get_llm_cache_stats() -> Dict[str, int]:
    return _default_cache.stats()



class LLMCaller:
    """
    Encapsulates LLM provider config, client state, and the API call lifecycle
    (cache lookup → SDK dispatch → retry → JSON parse → cache write).

    One instance is meant to be shared across threads; the underlying SDK
    clients are thread-safe and the cache layer uses its own lock.

    Usage:
        caller = LLMCaller(provider_name="chatgpt", llm_model="gpt-5.4", max_tokens=1024)
        result = caller.call(prompt)   # -> Dict or {}

        # Custom cache (e.g. different directory):
        cache = LLMCache(cache_dir=Path("/tmp/my_cache"))
        caller = LLMCaller(cache=cache)
    """

    def __init__(
        self,
        provider_name: str = DEFAULT_LLM_MODE,
        llm_model: str = "",
        max_tokens: int = 1024,
        cache: Optional["LLMCache"] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        if provider_name not in LLM_PROVIDERS:
            raise ValueError(f"unknown provider_name '{provider_name}', must be one of {list(LLM_PROVIDERS)}")

        self._provider_name = provider_name
        self._max_tokens = max_tokens
        self._cache: LLMCache = cache if cache is not None else _default_cache
        self._logger = logger or logging.getLogger(__name__)

        provider = LLM_PROVIDERS[provider_name]
        self._sdk: str = provider["sdk"]
        self._model_name: str = MODEL_ALIASES.get(llm_model, llm_model) if llm_model else provider["default_model"]

        sdk_available = (self._sdk == "openai" and HAS_OPENAI) or (self._sdk == "anthropic" and HAS_ANTHROPIC)
        if not sdk_available:
            self._client = None
        elif self._sdk == "openai":
            self._client = OpenAI(base_url=provider["base_url"], api_key=provider["api_key"])
        else:
            self._client = Anthropic(base_url=provider["base_url"], api_key=provider["api_key"])



    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def available(self) -> bool:
        return self._client is not None

    def generate_prompt(
        self,
        col: "ColumnSpec",
        record_by_source: Dict[str, Any],
        gsm_id: str = "",
    ) -> str:
        """
        Build and return the instruction string for an LLM-sourced column.

        - col.prompt is set  → use it directly (copy from ColumnSpec).
        - col.prompt is None → ask the LLM to infer an appropriate instruction
                               from the evidence available in record_by_source.

        Args:
            col:               ColumnSpec for the target column.
            record_by_source:  Dict keyed by source name (input/gsm/gse/pubmed).
            gsm_id:            Current GSM ID (used for {gsm_id} placeholder).

        Returns:
            Instruction string, or "" on failure.
        """
        if col.prompt is not None:
            return col.prompt

        # No prompt defined — ask the LLM to generate one from the evidence.
        layers = self._build_painter_context(
            [(s.source_file, s.key_path, s.priority, s.method)
             for s in col.sources if s.method == "llm"],
            record_by_source,
            gsm_id,
        )
        evidence = self._format_evidence_block(layers)
        meta_prompt = (
            f"You are helping curate single-cell RNA-seq metadata.\n\n"
            f"Write a concise one-sentence instruction for extracting the field "
            f"`{col.key}` from the evidence below. The instruction will be used "
            f"inside a larger extraction prompt, so it should describe what value "
            f"to extract and any normalisation rules.\n\n"
            f"Evidence:\n{evidence}\n\n"
            f"Output the instruction only, no prose."
        )

        if self._client is None:
            self._logger.warning(f"{self._sdk} SDK not installed for provider '{self._provider_name}'")
            return ""

        last_err = None
        for attempt in range(3):
            try:
                if self._sdk == "openai":
                    response = self._client.chat.completions.create(
                        model=self._model_name,
                        max_tokens=256,
                        messages=[{"role": "user", "content": meta_prompt}],
                    )
                    text = (response.choices[0].message.content or "").strip() if response.choices else ""
                else:
                    response = self._client.messages.create(
                        model=self._model_name,
                        max_tokens=256,
                        messages=[{"role": "user", "content": meta_prompt}],
                    )
                    text = response.content[0].text.strip() if response.content else ""

                if text:
                    return text
                raise ValueError("empty response")
            except Exception as e:
                last_err = e
                if attempt < 2:
                    time.sleep(0.5 * (2 ** attempt))

        self._logger.error(f"generate_prompt failed for '{col.key}': {last_err}")
        return ""

    @staticmethod
    def _build_painter_context(
        sources: List[Tuple[str, str, int, str]],
        record_by_source: Dict[str, Any],
        gsm_id: str = "",
    ) -> List[Dict[str, Any]]:
        canvas: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for spec in sources:
            source_file, key_path, priority, method = spec[0], spec[1], spec[2], spec[3]
            resolved_path = key_path.replace("{gsm_id}", gsm_id)
            path_segments = [s for s in resolved_path.split(".") if s]
            leaf_key = path_segments[-1] if path_segments else resolved_path
            record = record_by_source.get(source_file)
            raw_value = resolve_key_path(record, key_path, gsm_id)
            text = _stringify(raw_value)
            if not text:
                continue
            layer = (source_file, resolved_path)
            prev = canvas.get(layer)
            if prev is None or priority >= prev["priority"]:
                canvas[layer] = {
                    "source": source_file,
                    "path": resolved_path,
                    "key_path": key_path,
                    "leaf_key": leaf_key,
                    "priority": priority,
                    "raw_value": raw_value,
                    "value": text,
                }
        return sorted(canvas.values(), key=lambda d: (d["priority"], d["source"], d["path"]))

    @staticmethod
    def _format_evidence_block(layers: List[Dict[str, Any]]) -> str:
        if not layers:
            return "(no evidence available)"
        lines = []
        for i, layer in enumerate(layers, 1):
            header = (
                f"[{i}] source={layer['source']} path={layer['path']} "
                f"priority={layer['priority']}"
            )
            body = f"{layer['leaf_key']}: {layer['value']}"
            lines.append(f"{header}\n{body}")
        return "\n\n".join(lines)

    def build_extraction_prompt(
        self,
        columns: List[Tuple[str, List[Tuple[str, str, int, str]]]],
        record_by_source: Dict[str, Any],
        gsm_id: str = "",
        col_prompts: Optional[Dict[str, str]] = None,
    ) -> Tuple[str, List[str]]:
        """
        Build a single merged prompt that asks for ALL llm-extractable columns
        at once, sharing context across columns to save tokens.

        col_prompts: per-column instruction overrides (from ColumnSpec.prompt).
                     Falls back to COLUMN_PROMPTS for any key not present here.

        Returns (prompt, column_keys_in_prompt). If no columns survive,
        returns ("", []).
        """
        _prompts = {**COLUMN_PROMPTS, **(col_prompts or {})}

        requested: List[str] = []
        field_specs: List[str] = []
        evidence_sections: List[str] = []

        for col_key, sources in columns:
            if col_key not in _prompts:
                continue
            layers = self._build_painter_context(sources, record_by_source, gsm_id)
            if not layers:
                continue
            requested.append(col_key)
            field_specs.append(f"- {col_key}: {_prompts[col_key]}")
            evidence_sections.append(
                f"### Evidence for `{col_key}` "
                f"(layered low→high priority; later layers OVERRIDE earlier ones)\n"
                f"{self._format_evidence_block(layers)}"
            )

        if not requested:
            return "", []

        prompt = (
            "You are extracting structured metadata for a single biological sample.\n\n"
            "For each field listed below, read the evidence block and emit the value. "
            "When evidence layers disagree, follow the painter's rule: a HIGHER priority "
            "layer (printed later) OVERRIDES a lower priority one. database = 2 outranks "
            "geo = pubmed = 1.\n\n"
            "## Fields to extract\n"
            + "\n".join(field_specs)
            + "\n\n## Evidence\n\n"
            + "\n\n".join(evidence_sections)
            + "\n\nReturn a single JSON object with exactly these keys: "
            + ", ".join(requested)
            + ". Use empty string for missing values. Output JSON only, no prose."
        )
        return prompt, requested

    def extract_columns(
        self,
        columns: List[Tuple[str, List[Tuple[str, str, int, str]]]],
        record_by_source: Dict[str, Any],
        gsm_id: str = "",
        col_prompts: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Schema-driven extraction: build a merged Painter's Algorithm prompt and
        return {column_key: extracted_value}.

        col_prompts: per-column instruction overrides (from ColumnSpec.prompt).
        Columns with no prompt in COLUMN_PROMPTS or col_prompts, or with no
        resolvable llm evidence, are omitted. Returns {} on LLM failure.
        """
        prompt, requested = self.build_extraction_prompt(columns, record_by_source, gsm_id, col_prompts)
        if not prompt:
            return {}
        result = self.call(prompt)
        if not isinstance(result, dict):
            return {}
        return {k: result.get(k, "") for k in requested}

    def call(self, prompt: str, max_retries: int = 2) -> Dict:
        """
        Call the LLM with retry logic and JSON parsing.

        Returns the parsed JSON dict from the LLM response, or {} on failure.
        Disk cache is checked before the API and populated after a successful
        parse.
        """
        if self._client is None:
            self._logger.warning(f"{self._sdk} SDK not installed for provider '{self._provider_name}'")
            return {}

        cache_key = (
            self._cache.make_key(self._provider_name, self._model_name, self._max_tokens, prompt)
            if self._cache.enabled() else ""
        )
        if cache_key:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.bump("hits")
                return cached

        last_err = None
        for attempt in range(max_retries + 1):
            try:
                if self._sdk == "openai":
                    response = self._client.chat.completions.create(
                        model=self._model_name,
                        max_tokens=self._max_tokens,
                        messages=[{"role": "user", "content": prompt}],
                    )
                    if not response.choices:
                        raise ValueError("empty response choices")
                    text = (response.choices[0].message.content or "").strip()
                else:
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

                if text.startswith("```"):
                    lines = text.split("\n")
                    text = "\n".join(lines[1:-1]) if len(lines) > 2 else text
                    text = text.strip()

                if not text.startswith("{") and "{" in text:
                    start = text.find("{")
                    end = text.rfind("}")
                    if start != -1 and end != -1 and end > start:
                        text = text[start:end + 1]

                parsed = json.loads(text)
                if cache_key and isinstance(parsed, dict):
                    self._cache.put(cache_key, parsed)
                    self._cache.bump("misses")
                self._logger.info(f"LLM call OK  model={self._model_name}  attempt={attempt+1}")
                return parsed

            except (json.JSONDecodeError, ValueError) as e:
                last_err = e
                self._logger.warning(f"LLM parse error attempt {attempt+1}: {e}")
                if attempt < max_retries:
                    time.sleep(0.5 * (2 ** attempt))
            except Exception as e:
                last_err = e
                self._logger.warning(f"LLM API error attempt {attempt+1}: {e}")
                if attempt < max_retries:
                    time.sleep(0.5 * (2 ** attempt))

        self._logger.error(f"LLM failed after {max_retries + 1} attempts: {last_err}")
        return {}


# ---------------------------------------------------------------------------
# Schema-driven per-column extraction
# ---------------------------------------------------------------------------

def resolve_key_path(
    data: Any,
    key_path: str,
    gsm_id: str = "",
) -> Any:
    """
    Resolve a dot-separated key path against a nested dict / list structure.

    Supports:
      - dict key lookup ("foo.bar")
      - list index lookup with integer segments ("xs.0")
      - "{gsm_id}" placeholder substituted with the current sample's GSM key
      - graceful miss: returns "" when any segment is absent

    Examples:
        resolve_key_path({"a": {"b": 1}}, "a.b") -> 1
        resolve_key_path({"a": [10, 20]}, "a.1") -> 20
        resolve_key_path({"clinical_info": {"GSM1": {"x": 5}}},
                         "clinical_info.{gsm_id}.x", "GSM1") -> 5
    """
    if data is None or not key_path:
        return ""

    cur: Any = data
    for raw in key_path.split("."):
        seg = raw.replace("{gsm_id}", gsm_id) if "{gsm_id}" in raw else raw
        if seg == "":
            return ""
        if isinstance(cur, dict):
            if seg not in cur:
                return ""
            cur = cur[seg]
        elif isinstance(cur, list):
            try:
                idx = int(seg)
            except ValueError:
                return ""
            if idx < 0 or idx >= len(cur):
                return ""
            cur = cur[idx]
        else:
            return ""
    return cur
