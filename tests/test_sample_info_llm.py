import pytest

from extraction.llm import LLMCache, LLMCaller


def test_llm_cache_round_trip(tmp_path):
    cache = LLMCache(tmp_path / "llm_cache")
    key = cache.make_key("fake", "model", 100, "prompt")

    assert cache.get(key) is None
    cache.put(key, {"value": "ok"})

    assert cache.get(key) == {"value": "ok"}


def test_parse_json_accepts_markdown_object():
    assert LLMCaller._parse_json('```json\n{"value": "ok"}\n```') == {"value": "ok"}


def test_parse_json_rejects_non_object():
    with pytest.raises(ValueError, match="JSON object"):
        LLMCaller._parse_json('["not", "an", "object"]')
