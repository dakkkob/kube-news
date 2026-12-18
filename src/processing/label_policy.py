"""Source-type label rule, applied to every classifier label (fine-tuned and zero-shot).

**A GitHub release is labelled ``security`` if the classifier's top class is ``security``,
otherwise ``release``.** It is never ``feature``, ``blog``, ``eol``, ``deprecation`` or
``unknown``: deprecations are flagged separately (``is_deprecation``, keyword rule).

Why: the zero-shot labels the models are trained on call a third of all GitHub releases
``feature`` (321 of ~1000), and every model learnt that: ``release`` predicted as ``feature``
was the main error on the gold set (v6: 29 of 77 releases). In the hand-checked gold set, 79
of 80 GitHub releases are ``release`` or ``security`` (the other is ``deprecation``).

On the gold set (2026-12-18), v6 goes from accuracy 0.485 / macro F1 0.534 to 0.725 / 0.658
with this rule (``release`` F1 0.45 -> 0.89; ``security`` unchanged), v5 from 0.437 / 0.413
to 0.659 / 0.497. Caveat: the rule was chosen after looking at the gold set, so a fresh
sample would confirm it.

Picking between ``release`` and ``security`` by their renormalised scores does worse
(0.689 / 0.634): when the model puts almost nothing on either (both ~0.04), that is a coin
flip, and it called several feature-heavy releases ``security``.
"""

from __future__ import annotations

GITHUB_RELEASE = "github_release"


def apply_label_policy(
    label: str, confidence: float, all_scores: dict[str, float], source_type: str | None
) -> tuple[str, float]:
    """The label and confidence to store, given the classifier's output for one item.

    For a GitHub release that isn't ``security``, the confidence is that of "not security"
    (1 - the security score).
    """
    if source_type != GITHUB_RELEASE or label == "security":
        return label, confidence
    return "release", round(1.0 - all_scores.get("security", 0.0), 4)


def policy_label(label: str, source_type: str | None) -> str:
    """The rule for a stored label without scores (training data, backfills)."""
    if source_type == GITHUB_RELEASE and label != "security":
        return "release"
    return label
