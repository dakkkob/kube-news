"""Score classifier predictions against the hand-checked gold set (evals/classifier_gold.yaml).

Unlike the validation split in train.py, which measures agreement with zero-shot silver
labels, the gold set was labelled and reviewed by hand, so these are real accuracy figures.
A prediction of ``unknown`` (top score under the production threshold) counts as wrong.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from sklearn.metrics import classification_report, confusion_matrix, f1_score

GOLD_FILE = Path(__file__).resolve().parent.parent.parent / "evals" / "classifier_gold.yaml"

LABELS = ["deprecation", "security", "feature", "release", "blog", "eol"]
UNKNOWN = "unknown"


def load_gold(path: Path = GOLD_FILE) -> list[dict[str, Any]]:
    """The gold items: item_id, title, source, label (and an optional note)."""
    items: list[dict[str, Any]] = yaml.safe_load(path.read_text())["items"]
    bad = [i["item_id"] for i in items if i["label"] not in LABELS]
    if bad:
        raise ValueError(f"Gold items with unknown labels: {bad}")
    return items


def score(gold: list[str], predicted: list[str]) -> dict[str, Any]:
    """Accuracy, macro / weighted F1, per-class report and confusion matrix.

    ``unknown`` predictions count as wrong and get a column of their own in the matrix.
    """
    if len(gold) != len(predicted):
        raise ValueError("gold and predicted differ in length")
    columns = LABELS + [UNKNOWN]
    report = classification_report(
        gold, predicted, labels=LABELS, output_dict=True, zero_division=0
    )
    return {
        "n": len(gold),
        "accuracy": sum(g == p for g, p in zip(gold, predicted, strict=True)) / len(gold),
        "f1_macro": f1_score(gold, predicted, labels=LABELS, average="macro", zero_division=0),
        "f1_weighted": f1_score(
            gold, predicted, labels=LABELS, average="weighted", zero_division=0
        ),
        "unknown": predicted.count(UNKNOWN),
        "per_class": {label: report[label] for label in LABELS},
        "confusion": {
            "labels": columns,
            "matrix": confusion_matrix(gold, predicted, labels=columns)[: len(LABELS)].tolist(),
        },
    }


def format_report(name: str, result: dict[str, Any]) -> str:
    """Plain-text report: headline metrics, per-class table, confusion matrix."""
    lines = [
        f"{name}: accuracy {result['accuracy']:.3f}, macro F1 {result['f1_macro']:.3f}, "
        f"weighted F1 {result['f1_weighted']:.3f} (n={result['n']}, "
        f"{result['unknown']} unknown)",
        "",
        f"{'class':<12} {'precision':>9} {'recall':>7} {'f1':>6} {'support':>8}",
    ]
    for label, row in result["per_class"].items():
        lines.append(
            f"{label:<12} {row['precision']:>9.2f} {row['recall']:>7.2f} "
            f"{row['f1-score']:>6.2f} {int(row['support']):>8}"
        )
    columns = result["confusion"]["labels"]
    lines += ["", "gold \\ predicted " + " ".join(f"{c[:5]:>5}" for c in columns)]
    for label, row in zip(LABELS, result["confusion"]["matrix"], strict=True):
        lines.append(f"{label:<17}" + " ".join(f"{n:>5}" for n in row))
    return "\n".join(lines)


GATE_METRICS = [("accuracy", "Accuracy"), ("f1_macro", "Macro F1")]


def quality_gate(
    candidate: dict[str, Any], current: dict[str, Any] | None
) -> tuple[bool, list[str]]:
    """Retrain gate: the candidate must be no worse than the current model on the gold set.

    Compares accuracy and macro F1 (ties pass). Passes when there is no current model to
    compare with. Returns (passed, one reason per metric).
    """
    if current is None:
        return True, ["no current model to compare with"]
    reasons = []
    passed = True
    for key, name in GATE_METRICS:
        new, cur = candidate[key], current[key]
        ok = new >= cur
        passed &= ok
        reasons.append(f"{name} {new:.3f} {'≥' if ok else '<'} current {cur:.3f}")
    return passed, reasons


def _comparison_values(result: dict[str, Any] | None) -> list[str]:
    """One table column: gate metrics, weighted F1, F1 per class, unknown count."""
    if result is None:
        return ["n/a"] * (len(GATE_METRICS) + len(LABELS) + 2)
    values = [f"{result[key]:.3f}" for key, _ in GATE_METRICS]
    values.append(f"{result['f1_weighted']:.3f}")
    values += [f"{result['per_class'][label]['f1-score']:.2f}" for label in LABELS]
    values.append(str(result["unknown"]))
    return values


def format_comparison_md(
    candidate: dict[str, Any], current: dict[str, Any] | None, current_name: str = "current"
) -> str:
    """Markdown table, candidate vs current on the gold set, for the retrain PR."""
    names = [name for _, name in GATE_METRICS] + ["Weighted F1"]
    names += [f"F1 `{label}` ({int(candidate['per_class'][label]['support'])})" for label in LABELS]
    names.append("Predicted `unknown`")
    lines = [f"| Metric | New | {current_name} |", "|--------|-----|---------|"]
    for name, new, cur in zip(
        names, _comparison_values(candidate), _comparison_values(current), strict=True
    ):
        lines.append(f"| {name} | {new} | {cur} |")
    return "\n".join(lines)
