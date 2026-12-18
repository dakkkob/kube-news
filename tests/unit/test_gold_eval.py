"""Tests for scoring against the gold set."""

import pytest

from src.mlops.gold_eval import (
    LABELS,
    format_comparison_md,
    format_report,
    load_gold,
    quality_gate,
    score,
)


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


GOLD = ["release", "release", "feature", "blog"]
GOOD = score(GOLD, ["release", "release", "feature", "blog"])
BAD = score(GOLD, ["release", "feature", "feature", "release"])


def test_quality_gate_passes_better_or_equal_model():
    assert quality_gate(GOOD, BAD)[0]
    assert quality_gate(GOOD, GOOD)[0]  # ties pass


def test_quality_gate_fails_worse_model():
    passed, reasons = quality_gate(BAD, GOOD)
    assert not passed
    assert len(reasons) == 2
    assert all("<" in r for r in reasons)


def test_quality_gate_fails_if_either_metric_drops():
    worse_f1 = {**GOOD, "f1_macro": GOOD["f1_macro"] - 0.01}
    passed, reasons = quality_gate(worse_f1, GOOD)
    assert not passed
    assert "≥" in reasons[0] and "<" in reasons[1]


def test_quality_gate_passes_without_current_model():
    assert quality_gate(BAD, None) == (True, ["no current model to compare with"])


def test_comparison_table_has_a_row_per_metric_and_class():
    table = format_comparison_md(GOOD, BAD, "Current (v5)")
    assert table.splitlines()[0] == "| Metric | New | Current (v5) |"
    assert "| Accuracy | 1.000 | 0.500 |" in table
    assert all(f"F1 `{label}`" in table for label in LABELS)
    assert "| Predicted `unknown` | 0 | 0 |" in table


def test_comparison_table_without_current_model():
    assert "| Accuracy | 1.000 | n/a |" in format_comparison_md(GOOD, None)
