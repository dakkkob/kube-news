"""Tests for the LLM labeller (answer parsing and the API call)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from src.processing.llm_labeller import MAX_CHARS, MODEL, llm_label, parse_label


def test_parse_label_accepts_label_with_noise():
    assert parse_label("blog") == "blog"
    assert parse_label(" Feature.\n") == "feature"
    assert parse_label("`release`") == "release"


def test_parse_label_rejects_other_answers():
    assert parse_label("news") == "unknown"
    assert parse_label("") == "unknown"


def test_llm_label_calls_the_model_with_a_truncated_document():
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Blog"))],
        usage=SimpleNamespace(total_tokens=321),
    )
    assert llm_label(client, "x" * 5000) == ("blog", 321)
    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["model"] == MODEL
    assert kwargs["temperature"] == 0
    assert len(kwargs["messages"][1]["content"]) == MAX_CHARS
