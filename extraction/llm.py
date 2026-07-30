"""LLM 与观测适配层：创建 LangChain 模型，并按需接入 Langfuse。"""

from __future__ import annotations

import os
from typing import Any

from .config import LLMSettings


def create_chat_model(settings: LLMSettings) -> Any:
    """根据顶层配置创建模型，并关闭 SDK 内部不可观测的重试。"""
    from langchain_openai import ChatOpenAI

    kwargs = {
        "model": settings.model,
        "api_key": settings.api_key,
        "max_tokens": settings.max_output_tokens,
        "timeout": settings.request_timeout,
        "max_retries": 0,
    }
    if settings.base_url:
        kwargs["base_url"] = settings.base_url
    return ChatOpenAI(**kwargs)


def optional_langfuse_handler() -> Any | None:
    """返回可选 Langfuse callback；缺少配置或 SDK 异常时静默禁用观测。"""
    # Langfuse 只负责 trace，不允许成为抽取流程的硬依赖。
    if not all(os.getenv(name) for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")):
        return None
    try:
        from langfuse.langchain import CallbackHandler
        return CallbackHandler()
    except Exception:
        return None
