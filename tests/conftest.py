import os

import pytest


@pytest.fixture(autouse=True)
def disable_remote_prompts(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PROMPTS_ENABLED", "false")
