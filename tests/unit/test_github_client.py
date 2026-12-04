"""Tests for GitHub ingestion client."""

from unittest.mock import MagicMock, patch

from src.ingestion.github_client import fetch_releases

SAMPLE_RELEASE = {
    "tag_name": "v1.31.0",
    "name": "Kubernetes v1.31.0",
    "body": "## What's New\n\n### Deprecations\n\n- Removed `flowcontrol.apiserver.k8s.io/v1beta3`",
    "html_url": "https://github.com/kubernetes/kubernetes/releases/tag/v1.31.0",
    "published_at": "2024-08-13T00:00:00Z",
    "prerelease": False,
}


@patch("src.ingestion.github_client.httpx.Client")
def test_fetch_releases(mock_client_cls):
    mock_response = MagicMock()
    mock_response.json.return_value = [SAMPLE_RELEASE]
    mock_response.raise_for_status = MagicMock()

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.get.return_value = mock_response
    mock_client_cls.return_value = mock_client

    items = fetch_releases("kubernetes", "kubernetes")

    assert len(items) == 1
    item = items[0]
    assert item["source"] == "github/kubernetes/kubernetes"
    assert item["source_type"] == "github_release"
    assert item["title"] == "Kubernetes v1.31.0"
    assert item["tag"] == "v1.31.0"
    assert "Deprecations" in item["body"]
    assert item["item_id"]  # Should be a hash


@patch("src.ingestion.github_client.httpx.Client")
def test_fetch_releases_empty(mock_client_cls):
    mock_response = MagicMock()
    mock_response.json.return_value = []
    mock_response.raise_for_status = MagicMock()

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.get.return_value = mock_response
    mock_client_cls.return_value = mock_client

    items = fetch_releases("kubernetes", "kubernetes")
    assert items == []


def test_item_ids_are_deterministic():
    """Same input should produce the same item_id."""
    from src.ingestion.github_client import _item_id

    id1 = _item_id("github/kubernetes/kubernetes", "v1.31.0")
    id2 = _item_id("github/kubernetes/kubernetes", "v1.31.0")
    assert id1 == id2

    id3 = _item_id("github/kubernetes/kubernetes", "v1.30.0")
    assert id1 != id3


# --- Link-only release bodies -------------------------------------------------

ISTIO_BODY = (
    "[Artifacts](https://blob.istio.io/istio-release/releases/1.32.1/)\r\n"
    "[Release Notes](https://istio.io/news/releases/1.32.x/announcing-1.32.1/)"
)

NOTES_HTML = """
<html><head><title>x</title><script>var a = 1;</script></head>
<body>
  <nav>Docs Blog Community</nav>
  <main>
    <article>
      <h1>Announcing Istio 1.32.1</h1>
      <p>This release contains <b>security fixes</b>.</p>
      <ul><li>Fixed CVE-2026-0001 &amp; friends.</li></ul>
    </article>
    <aside>Related posts</aside>
  </main>
  <footer>© Istio</footer>
</body></html>
"""


def test_find_release_notes_url_link_only():
    from src.ingestion.github_client import find_release_notes_url

    assert (
        find_release_notes_url(ISTIO_BODY)
        == "https://istio.io/news/releases/1.32.x/announcing-1.32.1/"
    )


def test_find_release_notes_url_ignores_real_content_and_other_links():
    from src.ingestion.github_client import find_release_notes_url

    assert find_release_notes_url("") is None
    assert find_release_notes_url(None) is None
    assert find_release_notes_url("\r\n") is None
    # Only an artifacts link: nothing worth following
    assert find_release_notes_url("[Artifacts](https://blob.istio.io/x/)") is None
    # Short, but real content around the link
    assert (
        find_release_notes_url(
            "- [BUGFIX] TSDB: avoid WAL corruption in Agent mode, see "
            "[changelog](https://github.com/prometheus/prometheus/blob/main/CHANGELOG.md)"
        )
        is None
    )
    # github.com changelog pages hold the whole file, not this release's section
    assert (
        find_release_notes_url(
            "[Changelog](https://github.com/aquasecurity/trivy/blob/v0.77.0/CHANGELOG.md#0770)"
        )
        is None
    )
    # Long bodies are never treated as link-only
    assert find_release_notes_url(SAMPLE_RELEASE["body"] * 20) is None


def test_html_to_text_prefers_article_and_skips_chrome():
    from src.ingestion.github_client import html_to_text

    text = html_to_text(NOTES_HTML)
    assert text.splitlines()[0] == "Announcing Istio 1.32.1"
    assert "This release contains security fixes." in text
    assert "Fixed CVE-2026-0001 & friends." in text
    for noise in ("var a", "Docs Blog", "Related posts", "© Istio"):
        assert noise not in text


def test_html_to_text_falls_back_to_page():
    from src.ingestion.github_client import html_to_text

    assert html_to_text("<html><body><p>Hello</p><p>World</p></body></html>") == "Hello\nWorld"


def _mock_http(mock_client_cls, *, text="", content_type="text/html", error=None):
    mock_response = MagicMock()
    mock_response.text = text
    mock_response.headers = {"content-type": content_type}
    mock_response.raise_for_status = MagicMock(side_effect=error)
    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.get.return_value = mock_response
    mock_client_cls.return_value = mock_client
    return mock_client


@patch("src.ingestion.github_client.httpx.Client")
def test_enrich_link_only_body(mock_client_cls):
    from src.ingestion.github_client import enrich_link_only_body

    client = _mock_http(mock_client_cls, text=NOTES_HTML)
    item = {"title": "Istio 1.32.1", "body": ISTIO_BODY}

    assert enrich_link_only_body(item) is True
    client.get.assert_called_once_with("https://istio.io/news/releases/1.32.x/announcing-1.32.1/")
    assert item["body"].startswith("[Artifacts]")  # original links kept
    assert "This release contains security fixes." in item["body"]
    assert item["body_source_url"] == "https://istio.io/news/releases/1.32.x/announcing-1.32.1/"


@patch("src.ingestion.github_client.httpx.Client")
def test_enrich_skips_bodies_with_content(mock_client_cls):
    from src.ingestion.github_client import enrich_link_only_body

    item = {"title": "Kubernetes v1.31.0", "body": SAMPLE_RELEASE["body"]}
    assert enrich_link_only_body(item) is False
    assert item["body"] == SAMPLE_RELEASE["body"]
    mock_client_cls.assert_not_called()


@patch("src.ingestion.github_client.httpx.Client")
def test_enrich_keeps_body_when_fetch_fails(mock_client_cls):
    import httpx

    from src.ingestion.github_client import enrich_link_only_body

    _mock_http(
        mock_client_cls,
        error=httpx.HTTPStatusError("404", request=MagicMock(), response=MagicMock()),
    )
    item = {"title": "Istio 1.32.1", "body": ISTIO_BODY}

    assert enrich_link_only_body(item) is False
    assert item["body"] == ISTIO_BODY
    assert "body_source_url" not in item
