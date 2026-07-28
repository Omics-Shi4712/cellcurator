from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Generic, TypeVar

from pydantic import BaseModel, ValidationError


class ContextScope(str, Enum):
    GSM_ONLY = "GSM_ONLY"
    GSE_WITH_GSMS = "GSE_WITH_GSMS"
    DESIGN_ASSIGNMENT = "DESIGN_ASSIGNMENT"


OutputT = TypeVar("OutputT", bound=BaseModel)


@dataclass(frozen=True)
class TokenPolicy:
    max_input_tokens: int
    expected_output_tokens: int
    max_records: int = 100


@dataclass(frozen=True)
class LLMTaskSpec(Generic[OutputT]):
    name: str
    version: str
    context_scope: ContextScope
    input_model: type[BaseModel] | None
    output_model: type[OutputT]
    prompt_builder: Callable[[Any], str]
    token_policy: TokenPolicy


def stable_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class StructuredTaskRunner:
    """Runs one validated structured task with one repair and a stage cache."""

    schema_version = "1"

    def __init__(self, caller: Any, work_dir: Path, provider: str, model: str):
        self.caller = caller
        self.work_dir = work_dir
        self.provider = provider
        self.model = model
        self._stats = {"cache_hits": 0, "successes": 0, "failures": 0}
        self._stats_lock = threading.Lock()

    def _bump(self, key: str) -> None:
        with self._stats_lock:
            self._stats[key] += 1

    def stats(self) -> dict[str, int]:
        with self._stats_lock:
            return dict(self._stats)

    def run(
        self,
        spec: LLMTaskSpec[OutputT],
        context: Any,
        cache_path: Path,
        source_metadata: Any,
        result_validator: Callable[[OutputT], None] | None = None,
    ) -> OutputT:
        if spec.input_model is not None:
            context = spec.input_model.model_validate(context).model_dump(mode="json")
        prompt = spec.prompt_builder(context)
        estimated = (len(prompt.encode("utf-8")) + 3) // 4
        if estimated > spec.token_policy.max_input_tokens:
            raise ValueError(f"{spec.name} input is too large: {estimated} estimated tokens")
        prompt_hash = stable_hash({"task": spec.name, "version": spec.version, "prompt": prompt})
        source_hash = stable_hash(source_metadata)
        cached = self._read_cache(cache_path, spec, prompt_hash, source_hash, result_validator)
        if cached is not None:
            self._bump("cache_hits")
            return cached
        try:
            raw = self.caller.call(prompt)
            try:
                result = spec.output_model.model_validate(raw)
                if result_validator:
                    result_validator(result)
            except (ValidationError, ValueError) as first_error:
                # 结构化结果校验失败时仅修复 JSON；保留原 Prompt，避免修复过程改变业务任务。
                repair = (
                    f"{prompt}\n\n上一次 JSON 未通过校验。错误：{first_error}\n"
                    f"上一次响应：{json.dumps(raw, ensure_ascii=False, sort_keys=True)}\n"
                    "请只返回完整修正后的 JSON，不要解释。"
                )
                raw = self.caller.call(repair)
                result = spec.output_model.model_validate(raw)
                if result_validator:
                    result_validator(result)
        except Exception:
            self._bump("failures")
            raise
        payload = {
            "schema_version": self.schema_version,
            "task_name": spec.name,
            "task_version": spec.version,
            "prompt_hash": prompt_hash,
            "source_metadata_hash": source_hash,
            "provider": self.provider,
            "model": self.model,
            "result": result.model_dump(mode="json", by_alias=True),
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            self._atomic_json(cache_path, payload)
        except Exception:
            self._bump("failures")
            raise
        self._bump("successes")
        return result

    def _read_cache(self, path, spec, prompt_hash, source_hash, validator):
        try:
            with path.open(encoding="utf-8") as handle:
                payload = json.load(handle)
            if any((
                payload.get("schema_version") != self.schema_version,
                payload.get("task_name") != spec.name,
                payload.get("task_version") != spec.version,
                payload.get("prompt_hash") != prompt_hash,
                payload.get("source_metadata_hash") != source_hash,
                payload.get("provider") != self.provider,
                payload.get("model") != self.model,
            )):
                return None
            result = spec.output_model.model_validate(payload["result"])
            if validator:
                validator(result)
            return result
        except (OSError, KeyError, json.JSONDecodeError, ValidationError, ValueError):
            return None

    @staticmethod
    def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temporary = Path(raw)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
