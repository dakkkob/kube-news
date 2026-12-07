"""RAG chat engine: build prompt with retrieved context, call gpt-4o-mini."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from openai import OpenAI
from openai.types.chat import ChatCompletionChunk

from src.config import OPENAI_API_KEY
from src.processing.text_cleaner import extract_relevant_snippet
from src.rag.retriever import _is_recency_sensitive, retrieve

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are a Kubernetes ecosystem expert assistant. Answer questions using ONLY \
the provided context from Kubernetes-related updates, releases, \
deprecations, security advisories, and blog posts.

Rules:
- Base your answers strictly on the provided context.
- Cite sources using [Source N] notation matching the numbered sources below, \
including in lists: every item gets the citation of the source it comes from.
- If the context doesn't contain enough information, say so explicitly — but first \
share what it does contain. Release entries often only have a version, date and link: \
list those (e.g. "the latest Istio releases are 1.31.4 (2026-11-06) [Source 1], \
1.30.8 (2026-11-02) [Source 2], ...") rather than refusing.
- Always present relevant information from the context, even if the sources are older. \
Only mention how old the sources are if the context includes a "Freshness note".
- Focus on actionable information: what changed, what's deprecated, what to migrate to.
- Be concise but thorough.\
"""

# Placed right before the question: a rule in the system prompt loses against an earlier
# answer that already states the fact (the model copies it and cites an unrelated source).
HISTORY_REMINDER = (
    "Earlier messages are only for understanding what the question refers to. Answer from "
    "the Context above and cite only its numbered sources. If the Context doesn't support a "
    "fact from an earlier answer, don't cite a source for it: say it was mentioned earlier "
    "but isn't in the sources found for this question."
)

MAX_CONTEXT_CHARS = 12000
# "[Source 2]", "[Sources 1, 3]", "[Source 1, Source 4]" (with the preceding space)
_SOURCE_REF_RE = re.compile(r"\s?\[Sources?\s+\d+(?:\s*(?:,|and)\s*(?:Source\s+)?\d+)*\]")
STALE_AFTER = timedelta(days=90)


def _format_metadata(result: dict[str, Any]) -> str:
    """Build a metadata line from structured fields (for thin-body items)."""
    parts = []
    if result.get("label"):
        parts.append(f"Category: {result['label']}")
    if result.get("cve_id"):
        parts.append(f"CVE: {result['cve_id']}")
    if result.get("tag"):
        parts.append(f"Version: {result['tag']}")
    if result.get("cycle"):
        parts.append(f"Cycle: {result['cycle']}")
    if result.get("latest_version"):
        parts.append(f"Latest: {result['latest_version']}")
    if result.get("eol_date"):
        parts.append(f"EOL: {result['eol_date']}")
    if result.get("is_eol") is True:
        parts.append("Status: End of Life")
    if result.get("lts") is True:
        parts.append("LTS: Yes")
    return " | ".join(parts)


def _build_context(results: list[dict[str, Any]], query: str) -> str:
    """Format retrieved results into numbered context blocks."""
    blocks = []
    budget = MAX_CONTEXT_CHARS
    for i, r in enumerate(results, 1):
        body = extract_relevant_snippet(r.get("body", ""), query, max_length=3000)
        source = r.get("source", "unknown")
        title = r.get("title", "Untitled")
        url = r.get("url", "")
        date = r.get("published_at", "")[:10]

        header = f"[Source {i}] {title}\nFrom: {source} | Date: {date}\nURL: {url}"

        # Add structured metadata — especially useful when body is thin
        meta = _format_metadata(r)
        if meta:
            header += f"\n{meta}"

        block = f"{header}\n{body}" if body else header
        if len(block) > budget:
            block = block[:budget]
        blocks.append(block)
        budget -= len(block)
        if budget <= 0:
            break

    return "\n\n---\n\n".join(blocks)


def _freshness_note(results: list[dict[str, Any]], query: str) -> str:
    """For "latest" questions whose newest result is old, tell the model so it can say so."""
    if not _is_recency_sensitive(query):
        return ""
    dates = [r["published_at"][:10] for r in results if r.get("published_at")]
    if not dates:
        return ""
    newest = max(dates)
    try:
        newest_dt = datetime.fromisoformat(newest).replace(tzinfo=UTC)
    except ValueError:
        return ""
    if datetime.now(UTC) - newest_dt <= STALE_AFTER:
        return ""
    return (
        f"Freshness note: the newest matching item in the knowledge base is from {newest}; "
        "tell the user the information may not be the latest."
    )


def _sources(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "title": r["title"],
            "url": r["url"],
            "source": r["source"],
            "published_at": r["published_at"],
            "score": round(r["score"], 3),
        }
        for r in results
    ]


def _sanitize_history(history: list[dict[str, str]]) -> list[dict[str, str]]:
    """Drop [Source N] markers from earlier answers.

    They refer to that turn's source list; left in, the model reuses them for facts from
    the earlier answer and they end up pointing at unrelated sources of the current turn.
    """
    return [
        {**msg, "content": _SOURCE_REF_RE.sub("", msg["content"])}
        if msg.get("role") == "assistant"
        else msg
        for msg in history
    ]


def chat_stream(
    query: str,
    top_k: int = 5,
    conversation_history: list[dict[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], Iterator[str]]:
    """Retrieve context, then stream the LLM answer.

    Returns (sources, answer_chunks): sources are available immediately, the answer
    arrives as text chunks while the LLM generates it.
    """
    results = retrieve(query, top_k=top_k)
    context = _build_context(results, query)
    note = _freshness_note(results, query)

    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    if conversation_history:
        messages.extend(_sanitize_history(conversation_history))
    user_message = f"Context:\n{context}\n\n"
    if note:
        user_message += f"{note}\n\n"
    if conversation_history:
        user_message += f"{HISTORY_REMINDER}\n\n"
    user_message += f"Question: {query}"
    messages.append({"role": "user", "content": user_message})

    client = OpenAI(api_key=OPENAI_API_KEY)
    stream = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=messages,  # type: ignore[arg-type]
        temperature=0.3,
        max_tokens=1024,
        stream=True,
    )

    def chunks() -> Iterator[str]:
        for chunk in stream:
            if not isinstance(chunk, ChatCompletionChunk):
                continue
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    return _sources(results), chunks()


def chat(
    query: str,
    top_k: int = 5,
    conversation_history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Run a RAG query and wait for the full answer.

    Returns dict with keys: answer, sources (list of {title, url, source, score}).
    """
    sources, chunks = chat_stream(query, top_k=top_k, conversation_history=conversation_history)
    return {"answer": "".join(chunks), "sources": sources}
