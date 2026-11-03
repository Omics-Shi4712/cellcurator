"""Focused tests for DOID exact and embedding-assisted resolution."""

from conversion.standardization.doid_solver import DOIDResolver


def test_resolves_gold_truth_doid_name_and_synonym():
    resolver = DOIDResolver(auto_embed=False)

    result = resolver.resolve_name(" Acute Myeloid Leukemia ")
    assert result.status == "matched"
    assert result.doid == "DOID:9119"
    assert result.name == "acute myeloid leukemia"

    synonym = resolver.resolve_name("acute myelogenous leukemia")
    assert synonym.status == "matched"
    assert synonym.doid == "DOID:9119"
    assert synonym.match_type == "synonym"


def test_resolves_alt_id_and_missing_values():
    resolver = DOIDResolver(auto_embed=False)

    alt_id = resolver.resolve_name("DOID:9118")
    assert alt_id.status == "matched"
    assert alt_id.doid == "DOID:9119"
    assert alt_id.match_type == "alt_id"
    assert resolver.resolve_name("unknown: not provided").status == "unknown"
    assert resolver.resolve_name(None).status == "unknown"


def test_hierarchy_only_resolves_unique_most_specific_candidate():
    resolver = DOIDResolver(auto_embed=False)
    result = resolver._resolve_candidates("melanoma subtype", {"DOID:1909", "DOID:8923"}, "name")

    assert result.status == "hierarchy_resolved"
    assert result.doid == "DOID:8923"
    assert len(result.candidates) == 2


def test_gold_truth_report_excludes_non_doid_labels_from_accuracy():
    from conversion.standardization.evaluate_doid import DEFAULT_TSV, evaluate_tsv

    report = evaluate_tsv(DEFAULT_TSV, DOIDResolver(auto_embed=False))

    assert report["row_count"] == 1138
    assert report["non_doid_gold_rows"] == 144
    source = report["columns"]["Cancer subtype recorded in the data source"]
    assert source["gold_doid_rows"] == 994
    assert source["mapped_gold_doid_rows"] > 0


def test_embedding_is_used_only_after_exact_matching(monkeypatch, tmp_path):
    resolver = DOIDResolver(auto_embed=True, embedding_cache_path=tmp_path / "embeddings.json")
    target = "DOID:9119"
    target_name = resolver.raw_graph.nodes[target]["name"]
    monkeypatch.setattr(
        resolver,
        "_embedding_vectors",
        lambda texts, key: [[1.0, 0.0] if text in {"unmapped AML wording", target_name} else [0.0, 1.0] for text in texts],
    )
    monkeypatch.setenv("OPENAI_API_KEY_LLM", "test-only-key")

    results = resolver.resolve_many(["Acute myeloid leukemia", "unmapped AML wording"])

    assert results["Acute myeloid leukemia"].match_type == "name"
    assert results["unmapped AML wording"].status == "embedding_matched"
    assert results["unmapped AML wording"].doid == target
