"""Tests for scoring against the gold set."""

import pytest

from src.mlops.gold_eval import LABELS, format_report, load_gold, score


def test_score_counts_unknown_as_wrong():
    gold = ["release", "release", "security", "deprecation"]
    predicted = ["release", "unknown", "security", "release"]
    result = score(gold, predicted)
    assert result["accuracy"] == 0.5
    assert result["unknown"] == 1
    assert result["per_class"]["deprecation"]["recall"] == 0.0
    assert result["per_class"]["release"]["precision"] == 0.5
    matrix = dict(zip(LABELS, result["confusion"]["matrix"], strict=True))
    assert matrix["release"][-1] == 1  # one release predicted as unknown
    assert matrix["deprecation"][LABELS.index("release")] == 1


def test_score_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        score(["release"], [])


def test_format_report_lists_every_class():
    report = format_report("v9", score(["release", "blog"], ["release", "release"]))
    assert report.startswith("v9: accuracy 0.500")
    assert all(label in report for label in LABELS)


def test_gold_file_loads():
    items = load_gold()
    assert len(items) >= 167
    assert {i["label"] for i in items} <= set(LABELS)
