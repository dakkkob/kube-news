"""Tests for the RAG chat engine: streaming and the freshness note."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from openai.types import chat as openai_types

from src.rag import chat_engine


def _result(days_old: int) -> dict:
    return {
        "title": "t",
        "url": "u",
        "source": "cve/kubernetes",
        "published_at": (datetime.now(UTC) - timedelta(days=days_old)).isoformat(),
        "score": 0.5,
        "body": "",
    }


def test_freshness_note_only_for_stale_latest_questions():
    assert chat_engine._freshness_note([_result(400)], "Latest CVEs") != ""
    assert chat_engine._freshness_note([_result(10)], "Latest CVEs") == ""
    assert chat_engine._freshness_note([_result(400)], "How does pod resize work?") == ""


def _chunk(text: str | None):
    return openai_types.ChatCompletionChunk(
        id="x",
        object="chat.completion.chunk",
        created=0,
        model="m",
        choices=[{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    )


def test_chat_stream_returns_sources_and_streams_text():
    client = MagicMock()
    client.chat.completions.create.return_value = iter([_chunk("Hel"), _chunk(None), _chunk("lo")])
    with (
        patch.object(chat_engine, "retrieve", return_value=[_result(10)]),
        patch.object(chat_engine, "OpenAI", return_value=client),
    ):
        sources, chunks = chat_engine.chat_stream("Latest CVEs")
        assert [s["source"] for s in sources] == ["cve/kubernetes"]
        assert "".join(chunks) == "Hello"
        assert client.chat.completions.create.call_args.kwargs["stream"] is True


def test_chat_joins_stream():
    client = MagicMock()
    client.chat.completions.create.return_value = iter([_chunk("a"), _chunk("b")])
    with (
        patch.object(chat_engine, "retrieve", return_value=[]),
        patch.object(chat_engine, "OpenAI", return_value=client),
    ):
        assert chat_engine.chat("q") == {"answer": "ab", "sources": []}


def test_freshness_note_reaches_the_prompt():
    client = MagicMock()
    client.chat.completions.create.return_value = iter([])
    with (
        patch.object(chat_engine, "retrieve", return_value=[_result(400)]),
        patch.object(chat_engine, "OpenAI", return_value=client),
    ):
        chat_engine.chat("Latest CVEs")
    user_msg = client.chat.completions.create.call_args.kwargs["messages"][-1]["content"]
    assert "Freshness note" in user_msg


def test_sanitize_history_drops_old_source_refs():
    history = [
        {"role": "user", "content": "What changed in [Source 1]?"},  # user text untouched
        {
            "role": "assistant",
            "content": (
                "Istio 1.30.9 fixed GHSA-r567 [Source 1]. See also [Sources 2, 3] "
                "and [Source 1, Source 4]. Not a ref: [Artifacts]."
            ),
        },
    ]
    cleaned = chat_engine._sanitize_history(history)
    assert cleaned[0] == history[0]
    assert cleaned[1]["content"] == (
        "Istio 1.30.9 fixed GHSA-r567. See also and. Not a ref: [Artifacts]."
    )
    assert history[1]["content"].endswith("[Artifacts].")  # input not mutated


def test_history_reaches_the_prompt_without_source_refs():
    client = MagicMock()
    client.chat.completions.create.return_value = iter([])
    history = [
        {"role": "user", "content": "What changed in Istio 1.30.9?"},
        {"role": "assistant", "content": "It fixed GHSA-r567 [Source 2]."},
    ]
    with (
        patch.object(chat_engine, "retrieve", return_value=[_result(10)]),
        patch.object(chat_engine, "OpenAI", return_value=client),
    ):
        chat_engine.chat("Which release fixed GHSA-r567?", conversation_history=history)
    messages = client.chat.completions.create.call_args.kwargs["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[2]["content"] == "It fixed GHSA-r567."
