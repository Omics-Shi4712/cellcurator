import json

import pytest

from extraction.inputs import load_extraction_inputs, resolve_gse_ids


def write_caches(tmp_path, gses, gsms):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "gse_cache.json").write_text(json.dumps(gses), encoding="utf-8")
    (cache / "gsm_cache.json").write_text(json.dumps(gsms), encoding="utf-8")
    return cache


def test_explicit_scope_and_mapping_scope_are_stable(tmp_path):
    mapping = tmp_path / "mapping.csv"
    mapping.write_text("gse_id\nGSE2\nGSE1\nGSE2\n", encoding="utf-8")
    assert resolve_gse_ids(mapping) == ["GSE1", "GSE2"]
    assert resolve_gse_ids(mapping, ["GSE2,GSE1", "GSE2"]) == ["GSE1", "GSE2"]


def test_superseries_resolves_to_direct_subseries_and_expands_all_official_gsms(tmp_path):
    cache = write_caches(tmp_path, {
        "GSE100": {"sample_ids": ["GSM1", "GSM2"], "relations": ["SuperSeries of: GSE101"]},
        "GSE101": {"sample_ids": ["GSM1", "GSM2"], "relations": ["SubSeries of: GSE100"]},
    }, {"GSM1": {}, "GSM2": {}})
    result = load_extraction_inputs(cache, ["GSE100"])
    assert result.entry_gse_ids == ("GSE100",)
    assert result.gse_ids == ("GSE101",)
    assert result.entry_paths == {"GSE101": ("GSE100", "GSE101")}
    assert result.official_gsms["GSE101"] == ("GSM1", "GSM2")


def test_missing_official_gsm_fails_before_llm(tmp_path):
    cache = write_caches(tmp_path, {"GSE1": {"sample_ids": ["GSM404"]}}, {})
    with pytest.raises(ValueError, match="GSM404"):
        load_extraction_inputs(cache, ["GSE1"])
