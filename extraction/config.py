"""应用配置加载：统一从项目 .env 或进程环境变量读取运行参数。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_local_env() -> None:
    """加载仓库根目录的 .env，且不覆盖进程中已经设置的环境变量。"""
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class LLMSettings:
    """模型连接参数的唯一配置来源。"""

    base_url: str
    api_key: str
    model: str
    max_output_tokens: int
    request_timeout: float


@dataclass(frozen=True)
class ExecutionSettings:
    """模型任务的并发、尝试次数和重试间隔。"""

    max_concurrency: int
    max_attempts: int
    retry_delay_seconds: float


@dataclass(frozen=True)
class AppConfig:
    """由顶层统一传递的模型与执行配置。"""

    llm: LLMSettings
    execution: ExecutionSettings


def load_config() -> AppConfig:
    """校验必填配置，并把环境变量转换为类型明确的不可变配置对象。"""
    # 命令行只选择项目和数据范围，模型地址和密钥不进入命令历史。
    load_local_env()

    def required(name: str) -> str:
        """读取必填变量，避免缺少配置时运行到模型调用阶段才失败。"""
        value = os.getenv(name)
        if not value:
            raise ValueError(f"Missing required environment variable: {name}")
        return value
    config = AppConfig(
        llm=LLMSettings(
            base_url=required("LLM_BASE_URL"),
            api_key=required("LLM_API_KEY"),
            model=required("LLM_MODEL"),
            max_output_tokens=int(os.getenv("LLM_MAX_OUTPUT_TOKENS", "20000")),
            request_timeout=float(os.getenv("LLM_REQUEST_TIMEOUT", "180")),
        ),
        execution=ExecutionSettings(
            max_concurrency=int(os.getenv("LLM_MAX_CONCURRENCY", "12")),
            max_attempts=int(os.getenv("LLM_MAX_ATTEMPTS", "2")),
            retry_delay_seconds=float(os.getenv("LLM_RETRY_DELAY_SECONDS", "2")),
        ),
    )
    if config.execution.max_concurrency < 1:
        raise ValueError("LLM_MAX_CONCURRENCY must be at least 1")
    if config.execution.max_attempts < 1:
        raise ValueError("LLM_MAX_ATTEMPTS must be at least 1")
    if config.execution.retry_delay_seconds < 0:
        raise ValueError("LLM_RETRY_DELAY_SECONDS must not be negative")
    return config
