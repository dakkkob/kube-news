"""Tests for text cleaning utilities."""

from src.processing.text_cleaner import build_document, clean_text, normalize_whitespace, strip_html


def test_strip_html_removes_tags():
    result = strip_html("<p>hello <b>world</b></p>")
    assert "<p>" not in result
    assert "<b>" not in result
    assert "hello" in result
    assert "world" in result


def test_strip_html_decodes_entities():
    assert "a & b" in strip_html("a &amp; b")


def test_normalize_whitespace():
    assert normalize_whitespace("  hello   world  \n\n  foo  ") == "hello world foo"


def test_clean_text_full_pipeline():
    raw = "<p>Hello   <b>World</b></p>\n\n  Extra  spaces  "
    result = clean_text(raw)
    assert "Hello" in result
    assert "World" in result
    assert "<p>" not in result
    assert "\n" not in result


def test_clean_text_truncates():
    long_text = "x" * 3000
    result = clean_text(long_text, max_length=100)
    assert len(result) == 100


def test_build_document_title_and_body():
    item = {"title": "K8s 1.31 Released", "body": "New features include..."}
    doc = build_document(item)
    assert "K8s 1.31 Released" in doc
    assert "New features include" in doc


def test_build_document_title_only():
    item = {"title": "Just a Title"}
    doc = build_document(item)
    assert doc == "Just a Title"


def test_build_document_empty():
    assert build_document({}) == ""
    assert build_document({"title": "", "body": ""}) == ""


def test_build_document_uses_content_fallback():
    item = {"title": "Title", "content": "<p>HTML content</p>"}
    doc = build_document(item)
    assert "Title" in doc
    assert "HTML content" in doc
    assert "<p>" not in doc


def test_strip_html_keeps_version_ranges():
    text = (
        "#### Affected Versions\nkcm: <= v1.34.11\nkcm: <= v1.35.8\n"
        "#### Fixed Versions\nkcm: >= v1.34.12\n"
    )
    result = strip_html(text)
    assert "<= v1.34.11" in result
    assert "<= v1.35.8" in result
    assert ">= v1.34.12" in result


def test_strip_html_still_removes_tags_with_attributes_and_comments():
    result = strip_html('<a href="x">link</a><br/><!-- note --> a < b')
    assert result.split() == ["link", "a", "<", "b"]


def test_snippet_short_body_returned_whole():
    from src.processing.text_cleaner import extract_relevant_snippet

    assert extract_relevant_snippet("Short body.", "anything", max_length=100) == "Short body."


def test_snippet_fills_budget_after_keyword_intro():
    """Keywords only in the intro must not cut off the content that follows it."""
    from src.processing.text_cleaner import extract_relevant_snippet

    intro = "Announcing Istio 1.32.0. We are pleased to announce Istio 1.32.0."
    changes = " ".join(f"Feature number {i} adds support for thing {i}." for i in range(40))
    body = f"{intro} {changes}"

    snippet = extract_relevant_snippet(body, "What changed in Istio 1.32.0?", max_length=600)
    assert snippet.startswith("Announcing Istio 1.32.0.")
    assert "Feature number 0 adds" in snippet
    assert len(snippet) > 500  # budget used, not just the 2 matching sentences
    assert len(snippet) <= 600


def test_snippet_keeps_best_window_and_fills_backwards_at_end():
    from src.processing.text_cleaner import extract_relevant_snippet

    filler = " ".join(f"Unrelated sentence {i} about nothing." for i in range(60))
    body = f"{filler} The GHSA-r567 advisory fixes an istiod crash."

    snippet = extract_relevant_snippet(body, "GHSA-r567 istiod crash", max_length=400)
    assert snippet.endswith("The GHSA-r567 advisory fixes an istiod crash.")
    assert len(snippet) > 300
    assert len(snippet) <= 400
