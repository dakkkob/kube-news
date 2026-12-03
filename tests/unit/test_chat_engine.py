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
