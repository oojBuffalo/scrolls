"""Hacker News fetch adapter (IDEAS.md §6, ADR 0031).

Item metadata comes from the keyless Firebase API
(`/v0/item/<id>.json`) in one request — no auth, no runtime dependency.
A text post (Ask HN, a Show HN with body, a comment) contributes its
HTML-stripped text as the searchable content, with the lead paragraph
as the summary the way Wikipedia leads. A link post has no body of its
own, so it degrades to a metadata-only scroll: the summary states the
discussion's points/comments, and the linked article rides along in
`links` as a bare URL — one `scrolls add` away, and resolvable by
`scrolls related`. The raw item object is kept in `raw_text` for
rebuilds, so `kids` (comment ids) survive for a future comment-tree
enrichment without a refetch.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Callable

from scrolls.dates import epoch_to_utc_iso
from scrolls.items import ScrollItem
from scrolls.sources import FetchError
from scrolls.sources import discussion
from scrolls.sources import http
from scrolls.sources.common import fetched, request

API_ROOT = "https://hacker-news.firebaseio.com/v0"

GetJson = Callable[[str], Any]


def fetch_item(item: ScrollItem, *, get_json: GetJson | None = None) -> ScrollItem:
    """Fetch a detected Hacker News item; return it at stage 'fetched'.

    Raises FetchError when the item id is missing/non-numeric, the request
    fails, or the item does not exist or was deleted/flagged. The input
    item is never mutated.
    """
    get_json = get_json or http.get_json
    if not item.source_id or not item.source_id.isdigit():
        raise FetchError(f"cannot determine hacker news item for item {item.id!r}")

    url = f"{API_ROOT}/item/{item.source_id}.json"
    data = request(get_json, "hacker news API request", url)

    if not isinstance(data, dict):  # a nonexistent id answers with JSON null
        raise FetchError(f"hacker news item not found: {item.source_id}")
    if data.get("deleted") or data.get("dead"):
        raise FetchError(f"hacker news item unavailable: {item.source_id}")

    text = _html_to_text(data.get("text") or "")
    article_url = data.get("url")
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False)
    method = "hn-firebase:item+text" if text else "hn-firebase:item"
    return fetched(
        item,
        adapter="hackernews",
        method=method,
        hashed=text or raw,
        title=_title(item, data),
        author=data.get("by") or None,
        published_at=epoch_to_utc_iso(str(data.get("time"))) or item.published_at,
        canonical_url=f"https://news.ycombinator.com/item?id={item.source_id}",
        raw_text=raw,
        extracted_text=text or None,
        summary=_summary(text, data),
        links=(article_url,) if article_url else (),
    )


def _title(item: ScrollItem, data: dict[str, Any]) -> str | None:
    """The item's title; comments carry none, so synthesize one."""
    title = data.get("title")
    if title:
        return title
    if data.get("type") == "comment":
        by = data.get("by")
        return f"Comment by {by}" if by else "Hacker News comment"
    return item.title  # feed-seeded, else None (render falls back to the id)


def _summary(text: str, data: dict[str, Any]) -> str | None:
    """A text post's lead paragraph, else a link post's discussion status.

    A link post has no body to summarize, so its honest summary is what
    Hacker News itself adds: points and comment count. With neither (a
    bare metadata stub), there is nothing honest to say.
    """
    if text:
        return text.split("\n\n", 1)[0].strip()
    return discussion.engagement(
        "Hacker News discussion",
        (data.get("score"), "point"),
        (data.get("descendants"), "comment"),
    )


def _html_to_text(html_text: str) -> str:
    """HN's limited HTML subset to plain text.

    `<p>` is a paragraph separator (HN emits no closing tag); other tags
    (`<i>`, `<a>`, `<pre><code>`) are dropped. Real markup is stripped
    before entities are unescaped, so escaped angle brackets in quoted
    code survive as literal text rather than being mistaken for tags.
    """
    text = html_text.replace("<p>", "\n\n")
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
