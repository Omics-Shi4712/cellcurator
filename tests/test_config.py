import pytest

from extraction.config import expand_env_references, load_config


def test_expand_env_references_reads_process_environment(monkeypatch):
    monkeypatch.setenv("SHARED_API_KEY", "secret-value")

    assert expand_env_references("${SHARED_API_KEY}", name="LLM_API_KEY") == "secret-value"


def test_expand_env_references_rejects_missing_reference(monkeypatch):
    monkeypatch.delenv("MISSING_SHARED_KEY", raising=False)

    with pytest.raises(ValueError, match="MISSING_SHARED_KEY"):
        expand_env_references("${MISSING_SHARED_KEY}", name="LLM_API_KEY")


def test_load_config_expands_llm_references(monkeypatch):
    values = {
        "LLM_BASE_URL": "${SHARED_BASE_URL}",
        "LLM_API_KEY": "${SHARED_API_KEY}",
        "LLM_MODEL": "${SHARED_MODEL}",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SHARED_BASE_URL", "https://api.example/v1")
    monkeypatch.setenv("SHARED_API_KEY", "secret-value")
    monkeypatch.setenv("SHARED_MODEL", "deepseek-v4-flash")

    config = load_config()

    assert config.llm.base_url == "https://api.example/v1"
    assert config.llm.api_key == "secret-value"
    assert config.llm.model == "deepseek-v4-flash"
