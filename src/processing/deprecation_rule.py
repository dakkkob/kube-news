"""Keyword rule for ``is_deprecation``, independent of the classifier.

The flag comes from this rule alone (or from a hand-checked ``deprecation`` label), never from
the classifier's label: v1-v5 never predicted ``deprecation``, and v6's predictions are right
only 27% of the time on the gold set (models/classifier/eval_gold.py). This rule flags an
item when:

- its **title** names a deprecation, removal, retirement or end of support (any source), or
- it is a **blog post / newsletter** (RSS) whose **opening text** does.

Release-note bodies are deliberately not searched: nearly every larger release mentions a
deprecation somewhere in its changelog (containerd alone has 20 releases with a
"Deprecations" heading), which would flood the alerts page.

Dry run over the 2172 stored items (2026-12-18): 24 matches (7 by title), 9 of them already
labelled ``deprecation``. Nearly all are on topic: Sneak Peeks, kube-proxy IPVS removal,
Service ExternalIPs, the Ingress NGINX retirement and migration posts, Falco's eBPF
deprecation cycle, Helm 3 EOL, AWS Copilot CLI end of support. The weakest is a CNCF post
about upgrade effort that mentions "API deprecations" in its intro.
"""

from __future__ import annotations

import re
from typing import Any

from src.processing.text_cleaner import clean_text

_TITLE_RE = re.compile(
    r"deprecat"
    r"|\bremov(?:al|e|es|ed|ing)\b"
    r"|\bsunset"
    r"|\bend[- ]of[- ](?:support|life)\b"
    r"|\bretir(?:e|es|ed|ing|ement)\b"
    r"|\bdrop(?:s|ped|ping)? support\b",
    re.IGNORECASE,
)

# Body text is matched less loosely than titles: "remove" alone is too common in prose.
_OPENING_RE = re.compile(
    r"\bdeprecat(?:e|es|ed|ing|ions?)\b"
    r"|\bremovals?\b"
    r"|\bwill be removed\b"
    r"|\bsunset"
    r"|\bend[- ]of[- ]support\b"
    r"|\bretir(?:es|ed|ing|ement)\b",
    re.IGNORECASE,
)

OPENING_CHARS = 400


def _body(item: dict[str, Any]) -> str:
    return item.get("body") or item.get("content") or item.get("description") or ""


def matches_deprecation_keywords(item: dict[str, Any]) -> bool:
    """True if the item's title (or, for blog posts, its opening text) names a deprecation."""
    if _TITLE_RE.search(item.get("title") or ""):
        return True
    if item.get("source_type") == "rss":
        opening = clean_text(_body(item), max_length=OPENING_CHARS)
        return bool(_OPENING_RE.search(opening))
    return False


def is_deprecation(item: dict[str, Any], manual_label: str = "") -> bool:
    """The item's ``is_deprecation`` flag: the keyword rule, or a hand-checked label.

    Pass ``manual_label`` only for labels set by hand; classifier labels are ignored.
    """
    return manual_label == "deprecation" or matches_deprecation_keywords(item)
