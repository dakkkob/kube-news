"""Tests for the is_deprecation keyword rule."""

import pytest

from src.processing.deprecation_rule import is_deprecation, matches_deprecation_keywords


@pytest.mark.parametrize(
    "title",
    [
        "Scheduling the removal of the kube-proxy IPVS backend",
        "Kubernetes v1.36: Deprecation and removal of Service ExternalIPs",
        "KEP: 1164-remove-selflink",
        "Ingress NGINX Retirement: What You Need to Know",
        "Helm 3 End of Life",
        "Announcing the end-of-support for the AWS Copilot CLI",
        "Bitnami image removal from ECR Public",
    ],
)
def test_title_matches_any_source(title):
    assert matches_deprecation_keywords({"title": title, "source_type": "github_release"})


@pytest.mark.parametrize(
    "title",
    ["v1.20.0", "Kubernetes v1.37: Garhwal", "Remote clusters with Karmada", ""],
)
def test_title_without_keyword(title):
    item = {"title": title, "source_type": "github_release", "body": "Deprecations: foo"}
    assert not matches_deprecation_keywords(item)


def test_blog_opening_matches():
    item = {
        "title": "Kubernetes v1.36 Sneak Peek",
        "source_type": "rss",
        "body": "<p>Kubernetes v1.36 is coming. This release will include removals and "
        "deprecations.</p>",
    }
    assert matches_deprecation_keywords(item)


def test_blog_keyword_past_opening_ignored():
    item = {"title": "Our year", "source_type": "rss", "body": "x " * 300 + "deprecated"}
    assert not matches_deprecation_keywords(item)


def test_release_body_ignored():
    """Release notes mention deprecations too often to be a signal."""
    item = {
        "title": "containerd 2.4.0",
        "source_type": "github_release",
        "body": "## Deprecations\n- the implicit restore path is deprecated",
    }
    assert not matches_deprecation_keywords(item)


def test_is_deprecation_ignores_classifier_label():
    plain = {"title": "Kyverno v1.17.0", "source_type": "github_release"}
    assert not is_deprecation(plain)
    assert is_deprecation({"title": "Helm 3 End of Life", "source_type": "rss"})


def test_is_deprecation_trusts_manual_label():
    plain = {"title": "Kyverno v1.17.0", "source_type": "github_release"}
    assert is_deprecation(plain, manual_label="deprecation")
    assert not is_deprecation(plain, manual_label="release")
