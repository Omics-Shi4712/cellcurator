"""LLM 适配层：创建 LangChain 模型。"""

from __future__ import annotations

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
