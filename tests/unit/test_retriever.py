"""Tests for RAG retrieval routing: version boosting and "latest" queries."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from src.processing.text_cleaner import extract_versions
from src.rag import retriever


def _days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _hit(item_id: str, title: str, score: float, days: int = 30, source: str = "rss/x") -> dict:
    return {
        "item_id": item_id,
        "title": title,
        "score": score,
        "published_at": _days_ago(days),
        "source": source,
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Kubernetes v1.35 Sneak Peek", ["1.35"]),
        ("v1.35.11", ["1.35.11"]),
        ("Kubernetes v1.35.0-beta.0", ["1.35.0"]),
        ("Amazon EKS Upgrade Journey: From 1.35 to 1.36", ["1.35", "1.36"]),
        ("What's deprecated in 1.35?", ["1.35"]),
        ("Week Ending August 23, 2026", []),
    ],
)
def test_extract_versions(text, expected):
    assert extract_versions(text) == expected


def test_project_sources_matches_repo_and_feed_names():
    sources = retriever._project_sources("What's new in Istio?")
    assert "github/istio/istio" in sources
    assert "rss/istio-news" in sources


def test_project_sources_matches_hyphenated_prefix():
    assert "github/aws/karpenter-provider-aws" in retriever._project_sources("latest karpenter")


def test_project_sources_ignores_unrelated_query():
    assert retriever._project_sources("how do pods get scheduled?") == []


def _run(query: str, search_side_effect):
    with (
        patch.object(retriever, "embed_text", return_value=[0.0]),
        patch.object(retriever, "qdrant_search", side_effect=search_side_effect),
        patch.object(retriever, "_enrich_hit", return_value={"body": ""}),
    ):
        return retriever.retrieve(query, top_k=3)


def test_version_query_boosts_matching_title():
    def search(_vec, limit, sources=None, label=None, versions=None):
        if versions:
            return [_hit("v135", "Kubernetes v1.35 Sneak Peek", 0.60)]
        return [
            _hit("v137", "Kubernetes v1.37 Sneak Peek", 0.75),
            _hit("v136", "Kubernetes v1.36 Sneak Peek", 0.73),
        ]

    results = _run("What's deprecated in Kubernetes 1.35?", search)
    assert results[0]["item_id"] == "v135"


def test_latest_query_ranks_target_source_by_date():
    def search(_vec, limit, sources=None, label=None, versions=None):
        if sources == ["cve/kubernetes"]:
            return [
                _hit("old", "CVE-2020-1", 0.60, days=1500, source="cve/kubernetes"),
                _hit("new", "CVE-2026-9", 0.45, days=20, source="cve/kubernetes"),
            ]
        return [_hit("blog", "Blog about CVEs", 0.55, days=200)]

    results = _run("Latest security CVEs in Kubernetes", search)
    assert results[0]["item_id"] == "new"


def test_duplicate_hits_keep_best_score():
    def search(_vec, limit, sources=None, label=None, versions=None):
        return [_hit("a", "Same item", 0.7)]

    results = _run("Latest CVE", search)
    assert [r["item_id"] for r in results] == ["a"]


@pytest.mark.parametrize(
    ("query_versions", "title", "expected"),
    [
        (["1.35"], "Kubernetes v1.35 Sneak Peek", True),
        (["1.35"], "v1.35.11", True),
        (["1.35.11"], "kubernetes 1.35", True),
        (["1.35"], "Kubernetes v1.37 Sneak Peek", False),
        (["1.3"], "Kubernetes v1.35 Sneak Peek", False),
        (["1.35"], "Ingress NGINX Retirement", None),
    ],
)
def test_version_match(query_versions, title, expected):
    assert retriever._version_match(query_versions, title) is expected


def test_version_query_drops_other_versions():
    def search(_vec, limit, sources=None, label=None, versions=None):
        return [
            _hit("v135", "Kubernetes v1.35 Sneak Peek", 0.60),
            _hit("v137", "Kubernetes v1.37 Sneak Peek", 0.75),
            _hit("blog", "Ingress NGINX Retirement", 0.50),
        ]

    ids = [r["item_id"] for r in _run("What's deprecated in Kubernetes 1.35?", search)]
    assert ids == ["v135", "blog"]


def test_eol_items_demoted_unless_lifecycle_question():
    def search(_vec, limit, sources=None, label=None, versions=None):
        return [
            _hit("eol", "kubernetes 1.35", 0.70, source="eol/kubernetes"),
            _hit("blog", "Kubernetes v1.35 Sneak Peek", 0.66),
        ]

    assert _run("What's deprecated in Kubernetes 1.35?", search)[0]["item_id"] == "blog"
    assert _run("When does Kubernetes 1.35 reach end of life?", search)[0]["item_id"] == "eol"
