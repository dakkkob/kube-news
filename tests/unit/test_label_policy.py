"""Tests for the label rules: source type (a GitHub release is `security` or `release`) and
deprecation keywords."""

from unittest.mock import patch

from src.processing.classifier import classify_text
from src.processing.label_policy import apply_label_policy, deprecation_label, policy_label

SCORES = {"feature": 0.6, "security": 0.1, "release": 0.2, "deprecation": 0.1}


def test_github_release_feature_becomes_release():
    assert apply_label_policy("feature", 0.6, SCORES, "github_release") == ("release", 0.9)


def test_github_release_unknown_and_deprecation_become_release():
    assert apply_label_policy("unknown", 0.25, SCORES, "github_release")[0] == "release"
    assert apply_label_policy("deprecation", 0.5, SCORES, "github_release")[0] == "release"


def test_github_release_security_is_kept():
    scores = {"security": 0.8, "release": 0.2}
    assert apply_label_policy("security", 0.8, scores, "github_release") == ("security", 0.8)


def test_other_sources_are_unchanged():
    for source_type in ("rss", "kep", None):
        assert apply_label_policy("feature", 0.6, SCORES, source_type) == ("feature", 0.6)


def test_policy_label_for_stored_labels():
    assert policy_label("feature", "github_release") == "release"
    assert policy_label("unknown", "github_release") == "release"
    assert policy_label("security", "github_release") == "security"
    assert policy_label("feature", "kep") == "feature"


@patch("src.processing.classifier.USE_LOCAL_CLASSIFIER", True)
@patch("src.processing.classifier._has_local_model", return_value=True)
@patch("src.processing.classifier._classify_local")
def test_classify_text_applies_the_rule(mock_local, _mock_has):
    mock_local.return_value = {
        "label": "feature",
        "confidence": 0.6,
        "all_scores": SCORES,
        "label_source": "distilbert-v6",
    }
    result = classify_text("Cilium 1.19.0: new features", source_type="github_release")
    assert (result["label"], result["confidence"]) == ("release", 0.9)
    assert result["label_source"] == "distilbert-v6"
    mock_local.return_value = {**mock_local.return_value, "label": "feature"}
    assert classify_text("KEP-1234: new feature", source_type="kep")["label"] == "feature"


def test_deprecation_label_follows_the_keyword_rule():
    assert deprecation_label("feature", True) == "deprecation"
    assert deprecation_label("release", True) == "deprecation"
    assert deprecation_label("security", True) == "security"
    assert deprecation_label("feature", False) == "feature"


@patch("flows.process_and_embed.classify_text")
def test_classify_items_labels_keyword_deprecations(mock_classify):
    from flows.process_and_embed import classify_items

    mock_classify.return_value = {
        "label": "feature",
        "confidence": 0.7,
        "label_source": "distilbert-v7",
    }
    items = [
        {"item_id": "a", "title": "Deprecating the foo API", "source_type": "kep"},
        {"item_id": "b", "title": "A new foo API", "source_type": "kep"},
        {"item_id": "c", "title": "Removal of foo", "label": "blog", "prelabeled": True},
    ]
    labels = [i["label"] for i in classify_items.fn(items)]
    assert labels == ["deprecation", "feature", "blog"]
