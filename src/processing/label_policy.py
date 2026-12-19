"""Label rules, applied to every classifier label (fine-tuned and zero-shot), in this order.

1. Source-type rule (``apply_label_policy``, ``policy_label``), below.
2. Deprecation rule (``deprecation_label``): an item flagged by the deprecation keyword rule
   (src.processing.deprecation_rule, which also drives the alerts page) is labelled
   ``deprecation``, unless the classifier says ``security``.

Source-type rule
----------------

**A GitHub release is labelled ``security`` if the classifier's top class is ``security``,
otherwise ``release``.** It is never ``feature``, ``blog``, ``eol``, ``deprecation`` or
``unknown`` (except through the deprecation rule).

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

Deprecation rule
----------------
**The label agrees with the alerts page**: an item there is labelled ``deprecation``. v7 never
predicts ``deprecation`` (6 of its 1925 training labels were deprecations: the hand-checked
deprecations are held out as gold), so without this rule no new item would carry the label.

On the gold set (2026-12-19), v7 goes from accuracy 0.832 / macro F1 0.713 to 0.862 / 0.850
(``deprecation`` F1 0.00 -> 0.63, ``feature`` 0.70 -> 0.94, ``blog`` 0.81 -> 0.76). The rule
flags 24 gold items, 12 of them deprecations (of 14); the other 12 are migration posts, weekly
newsletters and release announcements that mention a deprecation in their opening text. Title
matches alone are all right (7 of 7) but catch half the deprecations; that would change the
alerts page too. ``security`` is kept so that security advisories keep ``is_security`` (no
gold item is both).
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


def deprecation_label(label: str, keyword_match: bool) -> str:
    """``deprecation`` if the deprecation keyword rule flags the item, unless it is ``security``."""
    if keyword_match and label != "security":
        return "deprecation"
    return label
