"""Model wrapper that degrades gracefully when the gateway rejects
structured-output (response_format) requests.

Some OpenAI-compatible gateways (and some models behind them) return
HTTP 400 "This model does not support the requested response_format" when
LangChain's with_structured_output() is used. That failure is deterministic:
retrying never helps. This wrapper retries the same prompt as a plain chat
completion and lets the runner's existing JSON-fence parser handle the text.
"""
from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger(__name__)

# matches ```json ... ``` or ``` ... ``` fences
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL)


def _strip_fence(text: str) -> str:
    """Remove a markdown JSON fence if present, else return text as-is."""
    m = _FENCE_RE.match(text)
    if m:
        return m.group(1)
    # also handle leading ```json without a closing fence
    if text.lstrip().startswith("```"):
        lines = text.lstrip().splitlines()
        # drop the first line if it is a fence opener
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        # drop trailing ``` if present
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text.strip()


class PlainJsonStructuredAdapter:
    """Drop-in replacement for ``model.with_structured_output(schema)``.

    Tries the native structured call first; on a response_format rejection it
    falls back to a plain completion whose content is parsed as JSON by the
    caller. Returns the same ``{"parsed": ..., "raw": ...}`` shape that
    ``include_raw=True`` produces.
    """

    _UNSUPPORTED_MARKERS = (
        "response_format",
        "does not support the requested",
        "invalid_request_error",
        "output format",
    )

    def __init__(self, model, schema):
        self._model = model
        self._schema = schema
        self._structured = None
        self._structured_failed = False

    def _maybe_build_structured(self):
        if self._structured is None and not self._structured_failed:
            try:
                self._structured = self._model.with_structured_output(
                    self._schema, include_raw=True
                )
            except Exception as exc:  # noqa: BLE001
                if _is_unsupported(exc):
                    self._structured_failed = True
                else:
                    raise
        return self._structured

    def invoke(self, prompt: str, config: dict | None = None):
        if not self._structured_failed:
            structured = self._maybe_build_structured()
            if structured is not None:
                try:
                    return _invoke_with_config(structured, prompt, config)
                except Exception as exc:  # noqa: BLE001
                    if not _is_unsupported(exc):
                        raise
                    logger.warning(
                        "Gateway rejected structured output; falling back to plain "
                        "JSON completion: %s", exc
                    )
                    self._structured_failed = True
        # plain completion path
        plain = self._model
        result = _invoke_with_config(plain, prompt, config)
        content = getattr(result, "content", result)
        if isinstance(content, str):
            content = _strip_fence(content)
        return {"parsed": None, "raw": content, "parsing_error": None}


def _is_unsupported(exc: Exception) -> bool:
    """Detect the gateway's 'model does not support response_format' rejection."""
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status == 400 and any(m in text for m in PlainJsonStructuredAdapter._UNSUPPORTED_MARKERS):
        return True
    return any(m in text for m in ("does not support the requested response_format",
                                   "does not support the requested response format"))


def _invoke_with_config(target, prompt: str, config: dict | None):
    """Invoke while tolerating minimal test doublets that reject ``config``."""
    try:
        return target.invoke(prompt, config=config) if config else target.invoke(prompt)
    except TypeError as exc:
        if "config" not in str(exc):
            raise
        return target.invoke(prompt)


class StructuredFallbackModel:
    """Model proxy whose ``with_structured_output`` degrades to plain JSON.

    The runner calls ``model.with_structured_output(schema, include_raw=True)``
    once per task. Wrapping the model here keeps that call site untouched while
    making the fallback automatic for gateways that reject ``response_format``.
    """

    def __init__(self, model):
        self._wrapped = model

    def __getattr__(self, name):
        # proxy everything else (invoke, bind, etc.) to the real model
        return getattr(self._wrapped, name)

    def with_structured_output(self, schema, **kwargs):
        return PlainJsonStructuredAdapter(self._wrapped, schema)
