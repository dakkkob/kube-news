"""GitHub API client for fetching releases and KEP content."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any

import httpx

from src.config import GITHUB_TOKEN

logger = logging.getLogger(__name__)

BASE_URL = "https://api.github.com"
TIMEOUT = 30.0

# Link-only release bodies (e.g. Istio: "[Artifacts](...)\n[Release Notes](https://istio.io/...)")
# give classification, embedding and RAG nothing to work with; the notes page is fetched instead.
LINK_ONLY_MAX_BODY_LEN = 400  # longer bodies have real content of their own
LINK_ONLY_MAX_TEXT_CHARS = 20  # word chars left once links are removed
MAX_NOTES_CHARS = 20_000  # cap fetched text (S3 body / RAG context, not the embedding)

_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"https?://\S+")
_NOTES_LABEL_RE = re.compile(r"release\s*notes|changelog|change\s*log|announc", re.IGNORECASE)
# github.com pages (discussions, rendered files) are JS-heavy / whole-file, so they are not
# followed as HTML. The exception is a link to a section of a Markdown file in a repo (e.g.
# Trivy: ".../blob/v0.77.0/CHANGELOG.md#0770-2026-12-01"): the raw file is fetched instead and
# the anchored section cut out.
_UNFOLLOWED_HOSTS_RE = re.compile(r"^https?://(www\.)?github\.com/", re.IGNORECASE)
_GITHUB_MD_SECTION_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/]+)/([^/]+)/blob/([^#?]+\.md)#([^\s#]+)$",
    re.IGNORECASE,
)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def _item_id(source: str, unique_key: str) -> str:
    return hashlib.sha256(f"{source}:{unique_key}".encode()).hexdigest()


def fetch_releases(owner: str, repo: str, per_page: int = 30) -> list[dict[str, Any]]:
    """Fetch releases from a GitHub repository.

    Returns normalized items ready for S3 storage.
    """
    url = f"{BASE_URL}/repos/{owner}/{repo}/releases"
    items = []

    with httpx.Client(timeout=TIMEOUT, headers=_headers(), follow_redirects=True) as client:
        response = client.get(url, params={"per_page": per_page})
        response.raise_for_status()
        releases = response.json()

    source = f"github/{owner}/{repo}"
    for release in releases:
        tag = release.get("tag_name", "unknown")
        item = {
            "item_id": _item_id(source, tag),
            "source": source,
            "source_type": "github_release",
            "title": release.get("name") or tag,
            "body": release.get("body", ""),
            "url": release.get("html_url", ""),
            "tag": tag,
            "published_at": release.get("published_at", ""),
            "is_prerelease": release.get("prerelease", False),
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        items.append(item)

    logger.info("Fetched %d releases from %s/%s", len(items), owner, repo)
    return items


def find_release_notes_url(body: str | None) -> str | None:
    """Return the release-notes URL if ``body`` is nothing but links, else None.

    Only links labelled like release notes / changelog / announcement are followed
    (not e.g. "[Artifacts](...)" download listings).
    """
    if not body or len(body) > LINK_ONLY_MAX_BODY_LEN:
        return None
    links: list[tuple[str, str]] = _MD_LINK_RE.findall(body)
    if not links and not _BARE_URL_RE.search(body):
        return None
    rest = _BARE_URL_RE.sub("", _MD_LINK_RE.sub("", body))
    if len(re.findall(r"\w", rest)) > LINK_ONLY_MAX_TEXT_CHARS:
        return None
    for label, url in links:
        if _NOTES_LABEL_RE.search(label) and not _UNFOLLOWED_HOSTS_RE.match(url):
            return url
    # Changelog section links, labelled or bare (older Trivy bodies: "## Changelog\n<url>").
    bare_urls: list[str] = _BARE_URL_RE.findall(_MD_LINK_RE.sub("", body))
    for candidate in [url for _, url in links] + bare_urls:
        candidate = candidate.rstrip(".,;)>")
        if _GITHUB_MD_SECTION_RE.match(candidate):
            return candidate
    return None


class _PageTextParser(HTMLParser):
    """Collect visible text, separately for <article>, <main> and the whole page."""

    _SKIP = frozenset(
        [
            "script",
            "style",
            "noscript",
            "template",
            "svg",
            "nav",
            "header",
            "footer",
            "aside",
            "form",
        ]
    )
    _BLOCK = frozenset(
        [
            "p",
            "div",
            "li",
            "br",
            "tr",
            "pre",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "section",
            "table",
        ]
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.article_depth = 0
        self.main_depth = 0
        self.article: list[str] = []
        self.main: list[str] = []
        self.page: list[str] = []

    def _emit(self, text: str) -> None:
        if self.skip_depth:
            return
        self.page.append(text)
        if self.main_depth:
            self.main.append(text)
        if self.article_depth:
            self.article.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self.skip_depth += 1
        elif tag == "article":
            self.article_depth += 1
        elif tag == "main":
            self.main_depth += 1
        if tag in self._BLOCK:
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
        elif tag == "article":
            self.article_depth = max(0, self.article_depth - 1)
        elif tag == "main":
            self.main_depth = max(0, self.main_depth - 1)
        if tag in self._BLOCK:
            self._emit("\n")

    def handle_data(self, data: str) -> None:
        self._emit(data)


def html_to_text(html_text: str) -> str:
    """Main text of an HTML page: <article> if present, else <main>, else the whole page."""
    parser = _PageTextParser()
    parser.feed(html_text)
    parser.close()
    for parts in (parser.article, parser.main, parser.page):
        lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in "".join(parts).split("\n"))
        text = "\n".join(line for line in lines if line)
        if text:
            return text
    return ""


def _github_heading_slug(heading: str) -> str:
    """GitHub's anchor for a heading: "[0.77.0](...) (2026-12-01)" -> "0770-2026-12-01"."""
    text = _MD_LINK_RE.sub(r"\1", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def markdown_section(markdown: str, anchor: str) -> str:
    """Return the section under the heading whose GitHub anchor is ``anchor`` ("" if absent).

    The section runs until the next heading of the same or a higher level. Links are reduced
    to their labels (changelog lines carry PR / commit URLs that add nothing for RAG).
    """
    anchor = anchor.lower()
    lines = markdown.splitlines()
    start: int | None = None
    level = 0
    for i, line in enumerate(lines):
        m = _MD_HEADING_RE.match(line)
        if not m:
            continue
        if start is None:
            if _github_heading_slug(m.group(2)) == anchor:
                start, level = i, len(m.group(1))
        elif len(m.group(1)) <= level:
            lines = lines[start:i]
            break
    else:
        if start is None:
            return ""
        lines = lines[start:]
    section = _MD_LINK_RE.sub(r"\1", "\n".join(lines))
    return re.sub(r"\n{3,}", "\n\n", section).strip()


def _fetch_github_md_section(owner: str, repo: str, path: str, anchor: str) -> str:
    raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{path}"
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as client:
            response = client.get(raw_url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Could not fetch %s: %s", raw_url, exc)
        return ""
    section = markdown_section(response.text, anchor)
    if not section:
        logger.warning("Section #%s not found in %s", anchor, raw_url)
    return section


def fetch_release_notes(url: str) -> str:
    """Fetch a release-notes page and return its main text ("" on any failure)."""
    if m := _GITHUB_MD_SECTION_RE.match(url):
        return _fetch_github_md_section(*m.groups())[:MAX_NOTES_CHARS]
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as client:
            response = client.get(url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Could not fetch release notes %s: %s", url, exc)
        return ""

    content_type = response.headers.get("content-type", "")
    text = html_to_text(response.text) if "html" in content_type else response.text.strip()
    return text[:MAX_NOTES_CHARS]


def enrich_link_only_body(item: dict[str, Any]) -> bool:
    """Replace a link-only release body with the linked release notes' text.

    The original body is kept at the top (it holds the links). Returns True if enriched.
    """
    url = find_release_notes_url(item.get("body"))
    if not url:
        return False
    notes = fetch_release_notes(url)
    if not notes:
        return False
    item["body"] = f"{item.get('body', '').strip()}\n\n{notes}"
    item["body_source_url"] = url
    logger.info("Enriched link-only release %s from %s", item.get("title"), url)
    return True


def fetch_keps(owner: str = "kubernetes", repo: str = "enhancements") -> list[dict[str, Any]]:
    """Fetch KEP (Kubernetes Enhancement Proposal) metadata.

    Browses the keps/ directory tree and fetches kep.yaml files for metadata.
    """
    url = f"{BASE_URL}/repos/{owner}/{repo}/git/trees/master"
    items: list[dict[str, Any]] = []

    with httpx.Client(timeout=TIMEOUT, headers=_headers(), follow_redirects=True) as client:
        # Get the top-level tree
        response = client.get(url, params={"recursive": "false"})
        response.raise_for_status()
        tree = response.json()

        # Find the keps directory
        keps_tree = None
        for entry in tree.get("tree", []):
            if entry["path"] == "keps" and entry["type"] == "tree":
                keps_tree = entry
                break

        if not keps_tree:
            logger.warning("Could not find keps/ directory in %s/%s", owner, repo)
            return items

        # Get the keps subtree (one level — SIG directories)
        response = client.get(keps_tree["url"], params={"recursive": "true"})
        response.raise_for_status()
        keps_entries = response.json()

        # Find README.md files in KEP directories (they contain the proposal)
        kep_readmes = [
            entry
            for entry in keps_entries.get("tree", [])
            if entry["path"].endswith("/README.md") and entry["type"] == "blob"
        ]

        # Limit to most recent KEPs to stay within rate limits
        for entry in kep_readmes[:100]:
            kep_path = entry["path"]
            kep_number = kep_path.split("/")[-2] if "/" in kep_path else kep_path

            item = {
                "item_id": _item_id("github/kubernetes/enhancements", kep_path),
                "source": "github/kubernetes/enhancements",
                "source_type": "kep",
                "title": f"KEP: {kep_number}",
                "url": f"https://github.com/{owner}/{repo}/tree/master/keps/{kep_path}",
                "kep_path": kep_path,
                "blob_sha": entry.get("sha", ""),
                "fetched_at": datetime.now(UTC).isoformat(),
            }
            items.append(item)

    logger.info("Fetched %d KEP entries from %s/%s", len(items), owner, repo)
    return items
