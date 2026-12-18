"""Where an item's stored label came from, and whether it may be used for training.

``label_source`` values written to DynamoDB:

- ``ingestion``      label set by the ingestion flow (CVE feed -> security, EOL cycles -> eol)
- ``zero-shot``      zero-shot BART-MNLI (the process flow's fallback, scripts/reclassify_all.py)
- ``gpt-4o-mini``    LLM training labels (scripts/llm_relabel.py, src/processing/llm_labeller.py):
                     far closer to the gold set than zero-shot for RSS items
- ``distilbert-vN``  the fine-tuned classifier, model version N
- ``manual``         hand-checked gold set (``evals/classifier_gold.yaml``,
                     scripts/apply_gold_labels.py): held out of training, it is the test set
                     (models/classifier/eval_gold.py)

The fine-tuned model must not be trained on its own (or a predecessor's) predictions:
doing so reinforces its mistakes. v1 collapsed onto ``security`` and never predicted
``deprecation`` that way (see docs/backlog.md).
"""

from __future__ import annotations

from typing import Any

INGESTION = "ingestion"
ZERO_SHOT = "zero-shot"
MANUAL = "manual"
LLM = "gpt-4o-mini"
MODEL_PREFIX = "distilbert-"

# Not MANUAL: the gold set measures the models, so no model may be trained on it
TRAINABLE_SOURCES = frozenset({INGESTION, ZERO_SHOT, LLM})

# Labels a zero-shot relabelling run (scripts/reclassify_all.py) must leave alone. LLM labels
# too: on gold RSS items they score 0.79 accuracy, zero-shot at best 0.47.
FIXED_SOURCES = frozenset({INGESTION, MANUAL, LLM})

# Items stored before label_source existed: everything processed from this date on was
# labelled by the fine-tuned model (v1 went live on the EC2 worker on 2026-03-31);
# earlier items carry zero-shot labels from scripts/reclassify_all.py.
FINE_TUNED_LIVE_SINCE = "2026-03-31"


def model_label_source(model_version: str) -> str:
    """label_source for a prediction of the fine-tuned model, e.g. ``v4`` -> ``distilbert-v4``."""
    return f"{MODEL_PREFIX}{model_version}"


def label_source(item: dict[str, Any]) -> str:
    """Return the item's label_source, inferring it for items stored before it was recorded."""
    explicit = item.get("label_source")
    if explicit:
        return str(explicit)
    if not item.get("confidence"):
        # Only ingestion-time labels are stored without a classifier confidence.
        return INGESTION
    if str(item.get("fetched_at", "")) < FINE_TUNED_LIVE_SINCE:
        return ZERO_SHOT
    return f"{MODEL_PREFIX}unknown"


def is_trainable(item: dict[str, Any]) -> bool:
    """True if the item's label may be trained on: not the fine-tuned model's, not gold."""
    return label_source(item) in TRAINABLE_SOURCES
