"""结构化模型任务基础设施：任务注册、Prompt 调用、确定性校验与内容寻址缓存。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from .config import ExecutionSettings

OutputT = TypeVar("OutputT", bound=BaseModel)

QUOTA_EXCEEDED_MARKERS = (
    "local:pre_consume_token_quota_failed",
    "token quota is not enough",
    "quota is not enough",
    "token quota exhausted",
    "quota exhausted",
    "invalid tokens multiple times",  # 429 错误：token 无效或频繁调用
    "error code: 401",  # 401 认证错误，通常是 quota 或 token 问题
    "error code: 429",  # 429 速率限制错误
)


def _strip_json_fence(value: str) -> str:
    """移除LLM返回的markdown代码块包裹，如 ```json {...} ```。"""
    text = value.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            return "\n".join(lines[1:-1]).strip()
    return text


def stable_hash(value: Any) -> str:
    """对可 JSON 序列化内容计算稳定 hash，用作缓存身份的一部分。"""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class TokenPolicy:
    """单个任务的输入预算、预期输出预算和最大记录数。"""

    max_input_tokens: int
    expected_output_tokens: int
    # _prompt_chunks() 中每次模型调用最多包含的 GSM/摘要记录数；未使用该函数的任务不受此项控制。
    max_records: int = 100


@dataclass(frozen=True)
class TaskSpec(Generic[OutputT]):
    """一次结构化模型任务所需的完整执行配置。"""

    # 任务唯一名称，用于查找任务和区分缓存目录。
    name: str
    # Pydantic 输出模型，用于生成 JSON Schema 并检查模型返回的基础结构。
    output_model: type[OutputT]
    # Prompt 构造函数：接收任务上下文，返回发送给模型的完整提示词。
    prompt_builder: Callable[[dict[str, Any]], str]
    # 单次调用的输入长度、预期输出长度和记录数量限制。
    token_policy: TokenPolicy


class TaskRegistry:
    """显式任务注册表，避免运行时动态扫描导致任务契约不透明。"""

    def __init__(self, language: str = "zh") -> None:
        self.language = language
        self._items: dict[str, TaskSpec[Any]] = {}

    def register(self, spec: TaskSpec[Any]) -> None:
        """注册任务；重复名称通常意味着版本或路由配置错误。"""
        if spec.name in self._items:
            raise ValueError(f"duplicate task: {spec.name}")
        self._items[spec.name] = spec

    def get(self, name: str) -> TaskSpec[Any]:
        """按稳定任务名取得契约。"""
        return self._items[name]

    def __iter__(self):
        return iter(self._items.values())


class StructuredTaskRunner:
    """按顶层执行策略调用结构化模型，并记录每次尝试。"""

    schema_version = "1"

    def __init__(self, model: Any, work_dir: Path, execution: ExecutionSettings,
                 model_config: dict[str, Any] | None = None,
                 callbacks: list[Any] | None = None, run_name: str | None = None,
                 tags: list[str] | None = None):
        self.model = model
        self.work_dir = work_dir
        self.execution = execution
        self.model_config = model_config or {}
        self.callbacks = callbacks or []
        self.run_name = run_name
        self.tags = tags or []
        self.stats = {"cache_hits": 0, "successes": 0, "failures": 0}
        self.attempts: list[dict[str, Any]] = []
        self._stats_lock = threading.Lock()

    def _increment_stat(self, name: str) -> None:
        """并发任务共享 runner，统计计数需要原子更新。"""
        with self._stats_lock:
            self.stats[name] += 1

    def _record_attempt(self, spec: TaskSpec[Any], entity_id: str, attempt: int,
                        started_at: float, status: str, failure_type: str | None = None,
                        error: Exception | None = None) -> None:
        """记录一次可观测的模型尝试及其结果。

        Args:
            spec: 当前任务定义。
            entity_id: 当前 GSE、GSM 或分块标识。
            attempt: 从 1 开始的尝试序号。
            started_at: ``time.monotonic()`` 产生的开始时间。
            status: 本次尝试的 ``success`` 或 ``failure`` 状态。
            failure_type: 失败阶段，成功时为 ``None``。
            error: 本次失败抛出的异常，成功时为 ``None``。

        Returns:
            无返回值；记录追加到线程安全的运行统计中。
        """
        record = {
            "task_name": spec.name,
            "entity_id": entity_id,
            "attempt": attempt,
            "status": status,
            "failure_type": failure_type,
            "error": str(error) if error is not None else None,
            "duration_seconds": round(time.monotonic() - started_at, 3),
        }
        with self._stats_lock:
            self.attempts.append(record)

    @staticmethod
    def _is_quota_exceeded_error(error: Exception) -> bool:
        """识别余额不足类 403；这类错误继续重试没有意义。"""
        text = str(error).lower()
        return any(marker in text for marker in QUOTA_EXCEEDED_MARKERS)

    def execution_report(self) -> dict[str, Any]:
        """汇总当前进程内的缓存命中、调用尝试和重试情况。

        Returns:
            可直接序列化为 JSON 的全局统计、逐任务统计和逐次尝试记录。
        """
        with self._stats_lock:
            stats = dict(self.stats)
            attempts = list(self.attempts)
        by_task: dict[str, Counter[str]] = defaultdict(Counter)
        retried_entities = set()
        for item in attempts:
            task = by_task[item["task_name"]]
            task["attempts"] += 1
            task[item["status"]] += 1
            if item["failure_type"]:
                task[item["failure_type"]] += 1
            if item["attempt"] > 1:
                task["retry_attempts"] += 1
                retried_entities.add((item["task_name"], item["entity_id"]))
        return {
            "policy": {
                "max_concurrency": self.execution.max_concurrency,
                "max_attempts": self.execution.max_attempts,
                "retry_delay_seconds": self.execution.retry_delay_seconds,
                "sdk_max_retries": 0,
            },
            "summary": {
                **stats,
                "model_attempts": len(attempts),
                "retry_attempts": sum(item["attempt"] > 1 for item in attempts),
                "retried_tasks": len(retried_entities),
            },
            "by_task": {name: dict(counts) for name, counts in sorted(by_task.items())},
            "attempts": attempts,
        }

    def run(self, spec: TaskSpec[OutputT], context: dict[str, Any], entity_id: str,
            source_metadata: Any, validator: Callable[[OutputT], None] | None = None) -> OutputT:
        """按顶层最大尝试次数执行、校验并缓存一个结构化任务。

        Args:
            spec: 当前结构化任务定义。
            context: 用于构造 Prompt 的输入上下文。
            entity_id: 当前 GSE、GSM 或分块标识。
            source_metadata: 用于校验缓存来源是否变化的原始元数据。
            validator: 可选的任务级业务校验函数。

        Returns:
            通过结构和业务校验的模型结果。

        Raises:
            Exception: 所有显式尝试均失败时，抛出最后一次失败。
            ValueError: Prompt 估算长度超过当前任务预算时抛出。
        """
        # 将任务、输入、提示词和模型配置组成稳定身份，保证重复运行可复用缓存。
        prompt = spec.prompt_builder(context)
        estimate = (len(prompt.encode("utf-8")) + 3) // 4
        if estimate > spec.token_policy.max_input_tokens:
            raise ValueError(f"{spec.name} input is too large: {estimate} estimated tokens")
        identity = {
            "task": spec.name, "input": context,
            "prompt": prompt, "schema": spec.output_model.model_json_schema(),
            "model": self.model_config,
        }
        path = self.work_dir / spec.name / entity_id / f"{stable_hash(identity)}.json"
        # 读取缓存时再次运行当前 validator，避免规则升级后复用已经不合法的旧结果。
        cached = self._read(path, spec, source_metadata, validator)
        if cached is not None:
            self._increment_stat("cache_hits")
            return cached
        result: OutputT | None = None
        for attempt in range(1, self.execution.max_attempts + 1):
            started_at = time.monotonic()
            try:
                raw = self._invoke(spec, prompt, entity_id, attempt)
            except Exception as exc:
                self._record_attempt(spec, entity_id, attempt, started_at, "failure", "model_call", exc)
                if self._is_quota_exceeded_error(exc) or attempt == self.execution.max_attempts:
                    self._increment_stat("failures")
                    raise
            else:
                try:
                    result = self._parse(spec, raw)
                except Exception as exc:
                    self._record_attempt(spec, entity_id, attempt, started_at, "failure", "schema_validation", exc)
                    if attempt == self.execution.max_attempts:
                        self._increment_stat("failures")
                        raise
                else:
                    try:
                        if validator:
                            validator(result)
                    except Exception as exc:
                        self._record_attempt(spec, entity_id, attempt, started_at, "failure", "business_validation", exc)
                        if attempt == self.execution.max_attempts:
                            self._increment_stat("failures")
                            raise
                    else:
                        self._record_attempt(spec, entity_id, attempt, started_at, "success")
                        break
            if self.execution.retry_delay_seconds:
                time.sleep(self.execution.retry_delay_seconds)
        if result is None:
            raise RuntimeError(f"{spec.name} produced no validated result")
        # 只有通过 Schema 与业务校验的结果才写缓存；异常响应不会污染后续运行。
        payload = {
            "schema_version": self.schema_version,
            "task_name": spec.name,
            "source_metadata_hash": stable_hash(source_metadata),
            "model_config": self.model_config,
            "raw_result": result.model_dump(mode="json", by_alias=True),
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._atomic_write(path, payload)
        self._increment_stat("successes")
        return result

    def _invoke(self, spec: TaskSpec[Any], prompt: str, entity_id: str, attempt: int) -> Any:
        """调用一次结构化模型，并附带任务、实体和尝试序号。"""
        structured = self.model.with_structured_output(spec.output_model, include_raw=True)
        config = {
            "callbacks": self.callbacks,
            "tags": self.tags,
            "run_name": self.run_name or spec.name,
            "metadata": {
                "task_name": spec.name,
                "entity_id": entity_id,
                "attempt": attempt,
            },
        }
        try:
            response = structured.invoke(prompt, config=config)
        except TypeError as exc:
            # 测试使用的最小 runnable 可能不接受 LangChain config 参数。
            if "config" not in str(exc):
                raise
            response = structured.invoke(prompt)
        # 优先使用 LangChain 已解析结果；解析失败时保留 raw 交给统一 Pydantic 入口处理。
        if isinstance(response, dict) and response.get("parsed") is not None:
            return response["parsed"]
        if isinstance(response, spec.output_model):
            return response
        if isinstance(response, dict) and "raw" in response:
            raw_content = response["raw"]
            # 如果LangChain返回的raw是AIMessage，提取其content
            if hasattr(raw_content, "content"):
                raw_content = raw_content.content
            # 如果是字符串且包含JSON fence，尝试清理后手动解析
            if isinstance(raw_content, str) and raw_content.strip().startswith("```"):
                try:
                    cleaned = _strip_json_fence(raw_content)
                    parsed = json.loads(cleaned)
                    return spec.output_model.model_validate(parsed)
                except Exception:
                    # 清理失败，返回原始raw让后续_parse处理
                    pass
            return raw_content
        return response

    @staticmethod
    def _parse(spec: TaskSpec[OutputT], raw: Any) -> OutputT:
        """把模型返回统一转换为当前任务声明的 Pydantic 类型。

        处理三种情况：
        1. 已经是目标模型实例 → 直接返回
        2. 字符串（可能被markdown包裹）→ 清理后解析为JSON再验证
        3. 字典或其他 → 直接验证
        """
        if isinstance(raw, spec.output_model):
            return raw
        if isinstance(raw, str):
            # 移除可能的markdown代码块包裹，然后解析JSON
            cleaned = _strip_json_fence(raw)
            parsed = json.loads(cleaned)
            return spec.output_model.model_validate(parsed)
        return spec.output_model.model_validate(raw)

    def _read(self, path: Path, spec: TaskSpec[OutputT], source_metadata: Any,
              validator: Callable[[OutputT], None] | None) -> OutputT | None:
        """读取并重新验证缓存；任一身份或内容不匹配都视为缓存未命中。"""
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("schema_version") != self.schema_version:
                return None
            if payload.get("task_name") != spec.name:
                return None
            if payload.get("source_metadata_hash") != stable_hash(source_metadata):
                return None
            result = spec.output_model.model_validate(payload["raw_result"])
            if validator:
                validator(result)
            return result
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return None

    @staticmethod
    def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
        """先写同目录临时文件再原子替换，避免进程中断留下半份 JSON。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temp = Path(raw)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
