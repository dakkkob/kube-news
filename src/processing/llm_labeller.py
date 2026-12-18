"""LLM labels for training data (distillation): gpt-4o-mini labels items, DistilBERT learns them.

The zero-shot labels the classifier is trained on call nearly every RSS article ``feature``
(382 of ~600; ``blog`` 19), so every model predicts ``feature`` for blog posts. On the 57
gold-set RSS items (2026-12-18), accuracy / ``blog`` F1:

- gpt-4o-mini with this prompt: 0.79 / 0.85
- zero-shot BART-MNLI: 0.33 / 0.44 (current labels), at best 0.47 / 0.46 (descriptive ones)
- v6 (+ the release rule): 0.37 / 0.48

Caveat: the label definitions below were written after reading the gold set (they describe
how it was labelled), so these figures are somewhat optimistic.

Used offline only (scripts/llm_relabel.py), not in the process flow: ~600 items cost ~$0.06.
"""

from __future__ import annotations

from typing import Any

from src.mlops.gold_eval import LABELS, UNKNOWN

MODEL = "gpt-4o-mini"
MAX_CHARS = 2000

PROMPT = """You label items from a Kubernetes-ecosystem news feed. Pick exactly one label:
- deprecation: announces a deprecation, removal, retirement or end of support of something (an API, feature, project or tool), including "sneak peek" posts about upcoming removals
- security: a security advisory, vulnerability (CVE) or security-fix release
- feature: announces or explains one specific new feature or capability (e.g. a feature graduating to alpha/beta/stable, a new plugin)
- release: announces a new version of a project (release notes, "Announcing X 1.2")
- blog: any other article: opinion, tutorial, how-to, case study, migration story, community or event news, survey/report, weekly newsletter
- eol: an end-of-life date for a product version (release cycle data)
Answer with the label only."""  # noqa: E501


def parse_label(answer: str) -> str:
    """The label in the model's answer, or ``unknown`` if it isn't one."""
    label = answer.strip().lower().strip(".`'\" ")
    return label if label in LABELS else UNKNOWN


def llm_label(client: Any, document: str) -> tuple[str, int]:
    """(label, tokens used) for one document. ``client`` is an ``openai.OpenAI``."""
    response = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        max_tokens=5,
        messages=[
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": document[:MAX_CHARS]},
        ],
    )
    content = response.choices[0].message.content or ""
    return parse_label(content), int(response.usage.total_tokens)
