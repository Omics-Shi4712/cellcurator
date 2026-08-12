import json
from pathlib import Path


TEST_DATA_DIR = Path(__file__).parents[1] / "data_projects" / "test"


def _load_fixture(filename: str) -> dict:
    with (TEST_DATA_DIR / filename).open(encoding="utf-8") as handle:
        return json.load(handle)


def test_second_gse_testset_is_distinct_and_well_formed() -> None:
    first = _load_fixture("sample_info_5gse_testset.json")
    second = _load_fixture("sample_info_10gse_testset.json")

    gse_ids = second["gse_ids"]
    assert len(gse_ids) == 10
    assert len(set(gse_ids)) == 10
    assert set(gse_ids).isdisjoint(first["gse_ids"])

    cases = second["cases"]
    assert [case["gse_id"] for case in cases] == gse_ids
    for case in cases:
        assert set(case) == {"gse_id", "gsm_count", "scenario", "review_focus"}
        assert 2 <= case["gsm_count"] <= 4
        assert case["scenario"]
        assert case["review_focus"]
