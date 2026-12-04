"""Retrieve relevant items from Qdrant and fetch full text from S3."""

from __future__ import annotations

import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import cache
from typing import Any

from src.config import load_sources_config
from src.processing.embedder import embed_text
from src.processing.text_cleaner import extract_versions
from src.storage.qdrant_client import search as qdrant_search
from src.storage.s3_client import get_item

logger = logging.getLogger(__name__)

RECENCY_WEIGHT = 0.1
RECENCY_WEIGHT_BOOSTED = 0.4
RECENCY_HALF_LIFE_DAYS = 90
CANDIDATE_MULTIPLIER = 4
FILTERED_CANDIDATES = 5
MIN_RELEVANCE_SCORE = 0.3

# "Latest X" queries: pull every item of the target sources and rank mostly by date.
LATEST_RECENCY_WEIGHT = 0.7
LATEST_POOL_SIZE = 100

# Version-specific queries ("deprecated in 1.35"): extra filtered search + score boost.
VERSION_CANDIDATES = 10
VERSION_BOOST = 0.15

# eol/* items are short "version X: support dates" records that match many queries
# strongly; demote them unless the question is about support / lifecycle.
EOL_PENALTY = 0.1
_LIFECYCLE_KEYWORDS = ("eol", "end of life", "end-of-life", "support", "lifecycle", "expire")

# Pre-releases (1.32.0-rc.1) usually have empty / link-only bodies, so their embedding is
# little more than the title and outranks the real release for "what changed in 1.32.0".
PRERELEASE_PENALTY = 0.2
_PRERELEASE_RE = re.compile(r"\d[-.]?(alpha|beta|rc)[.\d]*\b", re.IGNORECASE)
_PRERELEASE_QUERY_RE = re.compile(
    r"\b(alpha|beta|rc|pre-?release|release candidate)", re.IGNORECASE
)

_RECENCY_KEYWORDS = frozenset(
    {
        "latest",
        "recent",
        "newest",
        "new",
        "current",
        "today",
        "this week",
        "this month",
        "last week",
        "last month",
    }
)

# Maps query keywords → Qdrant filter params for hybrid retrieval.
_INTENT_FILTERS: list[dict[str, Any]] = [
    {
        "keywords": ["cve", "vulnerability", "vulnerabilities", "security advisory"],
        "sources": ["cve/kubernetes"],
        "label": None,
    },
    {
        "keywords": ["deprecated", "deprecation", "removed", "eol", "end of life", "end-of-life"],
        "sources": [
            "rss/kubernetes-blog",
            "rss/lwkd",
            "eol/kubernetes",
            "eol/amazon-eks",
        ],
        "label": None,
    },
    {
        "keywords": ["security", "patch", "fixes"],
        "sources": ["cve/kubernetes"],
        "label": None,
    },
    {
        "keywords": ["kyverno", "cel policy", "cel policies"],
        "sources": ["eol/kyverno"],
        "label": None,
    },
]


def _asks_about_lifecycle(query: str) -> bool:
    query_lower = query.lower()
    return any(re.search(rf"\b{re.escape(kw)}", query_lower) for kw in _LIFECYCLE_KEYWORDS)


def _is_prerelease(title: str) -> bool:
    return bool(_PRERELEASE_RE.search(title))


def _versions_compatible(a: str, b: str) -> bool:
    """ "1.35" matches "1.35" and "1.35.11" (either way round), but not "1.36" or "1.3"."""
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def _version_match(query_versions: list[str], title: str) -> bool | None:
    """True if the title mentions a queried version, False if it mentions only other
    versions, None if the title has no version at all."""
    title_versions = extract_versions(title)
    if not title_versions:
        return None
    return any(_versions_compatible(q, t) for q in query_versions for t in title_versions)


def _is_recency_sensitive(query: str) -> bool:
    """Check if a query is asking for recent/latest information."""
    query_lower = query.lower()
    return any(kw in query_lower for kw in _RECENCY_KEYWORDS)


def _expand_query(query: str) -> str:
    """Light query expansion for better embedding matching."""
    q = query.strip()
    if len(q.split()) <= 3:
        q = f"Kubernetes {q}"
    return q


def _detect_intent(query: str) -> dict[str, Any] | None:
    """Detect query intent and return Qdrant filter params, or None."""
    query_lower = query.lower()
    for intent in _INTENT_FILTERS:
        if any(kw in query_lower for kw in intent["keywords"]):
            return {"sources": intent["sources"], "label": intent["label"]}
    return None


@cache
def _source_aliases() -> dict[str, list[str]]:
    """Map project names (e.g. "istio", "karpenter") to the sources that cover them.

    Aliases are the repo / feed / product name and its first hyphen-separated part,
    so "karpenter-provider-aws" and "istio-news" are found by "karpenter" and "istio".
    """
    cfg = load_sources_config()
    sources: list[tuple[str, str]] = [
        *((f"github/{r.owner}/{r.repo}", r.repo) for r in cfg.github_repos),
        *((f"rss/{f.name}", f.name) for f in cfg.rss_feeds),
        *((f"eol/{p.product}", p.product) for p in cfg.endoflife_products),
    ]
    aliases: dict[str, list[str]] = {}
    for source, name in sources:
        for alias in {name.lower(), name.lower().split("-")[0]}:
            aliases.setdefault(alias, []).append(source)
    return aliases


def _project_sources(query: str) -> list[str]:
    """Sources for projects named in the query, e.g. "What's new in Istio?" -> istio sources."""
    query_lower = query.lower()
    found: list[str] = []
    for alias, sources in _source_aliases().items():
        if re.search(rf"(?<![\w-]){re.escape(alias)}(?![\w-])", query_lower):
            found.extend(s for s in sources if s not in found)
    return found


def _recency_score(published_at: str) -> float:
    """Compute a 0-1 recency score using exponential decay.

    Items published today score ~1.0; items one half-life old score ~0.5.
    """
    if not published_at:
        return 0.0
    try:
        pub_date = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        if pub_date.tzinfo is None:
            pub_date = pub_date.replace(tzinfo=UTC)
        age_days = max((datetime.now(UTC) - pub_date).days, 0)
        return math.exp(-math.log(2) * age_days / RECENCY_HALF_LIFE_DAYS)
    except (ValueError, TypeError):
        return 0.0


def _enrich_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """Fetch the full item from S3 and extract the body."""
    s3_key = hit.get("s3_key", "")
    body = ""
    extra_meta: dict[str, Any] = {}
    if s3_key:
        try:
            full_item = get_item(s3_key)
            body = full_item.get("body", "") or full_item.get("content", "") or ""
            # Carry structured metadata for thin-body items
            for key in ("cve_id", "cycle", "latest_version", "eol_date", "is_eol", "lts", "tag"):
                if key in full_item:
                    extra_meta[key] = full_item[key]
        except Exception:
            logger.warning("Failed to fetch S3 item: %s", s3_key)
    return {"body": body, **extra_meta}


def retrieve(query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """Embed a query, search Qdrant, and enrich results with S3 full text.

    Hybrid retrieval on top of a primary semantic search:
    - intent-filtered search (CVE, deprecation, ...) so relevant source types appear;
    - "latest / what's new" queries naming a project or intent rank that project's
      items mostly by date instead of similarity;
    - queries containing a version ("1.35") pull in and boost items with that version
      in the title, and drop items whose title names only other versions;
    - eol/* support-date records are demoted unless the question is about lifecycle;
    - pre-releases (alpha / beta / rc) are demoted unless the question asks about them.

    Returns a list of dicts with keys: item_id, source, title, url,
    published_at, label, score, body (plus optional structured metadata).
    """
    intent = _detect_intent(query)
    targets = _project_sources(query)
    versions = extract_versions(query)
    recent = _is_recency_sensitive(query)

    # "Kubernetes " expansion only helps vague queries; it drowns out named projects.
    query_vector = embed_text(query if targets or versions else _expand_query(query))
    default_weight = RECENCY_WEIGHT_BOOSTED if recent else RECENCY_WEIGHT

    # (hit, recency_weight) candidates; the same item may come from several searches.
    candidates = [
        (h, default_weight) for h in qdrant_search(query_vector, limit=top_k * CANDIDATE_MULTIPLIER)
    ]

    # A topical intent ("latest CVEs in Kubernetes" -> cve/kubernetes) beats the named project,
    # unless the intent only covers part of that project: "latest Kyverno release" must search
    # github/kyverno/kyverno, not just the eol/kyverno records the kyverno intent maps to.
    intent_sources = (intent or {}).get("sources") or []
    if intent_sources and not set(intent_sources) <= set(targets):
        latest_sources = intent_sources
    else:
        latest_sources = targets
    try:
        if recent and latest_sources:
            pool = qdrant_search(query_vector, limit=LATEST_POOL_SIZE, sources=latest_sources)
            candidates += [(h, LATEST_RECENCY_WEIGHT) for h in pool]
        elif intent:
            filtered = qdrant_search(
                query_vector,
                limit=FILTERED_CANDIDATES,
                sources=intent.get("sources"),
                label=intent.get("label"),
            )
            candidates += [(h, default_weight) for h in filtered]
        if versions:
            by_version = qdrant_search(query_vector, limit=VERSION_CANDIDATES, versions=versions)
            candidates += [(h, default_weight) for h in by_version]
    except Exception:
        logger.warning(
            "Filtered search failed (missing index?), using semantic only", exc_info=True
        )

    # Score every candidate, keeping the best score per item.
    lifecycle_query = _asks_about_lifecycle(query)
    prerelease_query = bool(_PRERELEASE_QUERY_RE.search(query))
    best: dict[str, tuple[float, dict[str, Any]]] = {}
    for hit, recency_weight in candidates:
        item_id = hit.get("item_id", "")
        version_match = _version_match(versions, hit.get("title", "")) if versions else None
        if version_match is False:
            continue  # e.g. "v1.37 Sneak Peek" for a question about 1.35
        similarity = hit.get("score", 0.0)
        recency = _recency_score(hit.get("published_at", ""))
        combined = similarity * (1 - recency_weight) + recency * recency_weight
        if version_match:
            combined += VERSION_BOOST
        if hit.get("source", "").startswith("eol/") and not lifecycle_query:
            combined -= EOL_PENALTY
        if not prerelease_query and _is_prerelease(hit.get("title", "")):
            combined -= PRERELEASE_PENALTY
        if item_id not in best or combined > best[item_id][0]:
            best[item_id] = (combined, hit)

    ranked = sorted(best.values(), key=lambda x: x[0], reverse=True)
    ranked = [(score, hit) for score, hit in ranked if score >= MIN_RELEVANCE_SCORE][:top_k]

    # Fetch full text from S3 only for the final results, in parallel.
    hits = [hit for _, hit in ranked]
    with ThreadPoolExecutor(max_workers=max(len(hits), 1)) as executor:
        bodies = list(executor.map(_enrich_hit, hits))
    return [
        {
            "item_id": hit.get("item_id", ""),
            "source": hit.get("source", ""),
            "title": hit.get("title", ""),
            "url": hit.get("url", ""),
            "published_at": hit.get("published_at", ""),
            "label": hit.get("label", ""),
            "score": round(score, 4),
            **body,
        }
        for (score, hit), body in zip(ranked, bodies, strict=True)
    ]
