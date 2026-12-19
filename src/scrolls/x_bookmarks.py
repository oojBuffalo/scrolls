"""Native X bookmarks collection parsing (lineage:
`docs/inspiration/fieldtheory-cli-inspiration.md`).

Turns one page of X's internal GraphQL bookmarks response into fetched `x`
items. The transport lives in `x_graphql.py` and the browser session in
`x_session.py`; this module is pure so the response shape — the part X
changes without notice — is testable against fixtures alone.

Item ids are `x:<tweetId>`, matching what `sources/detect.py` produces for
x.com status URLs, so `scrolls add` of a post and a later bookmarks pull
converge on one item. Items enter at stage 'fetched': the GraphQL payload
already carries the body, so there is nothing left to fetch.

Two shape notes, both learned from the response rather than assumed:

- **Author** moved from `core.user_results.result.legacy` to `…result.core`.
  Both are read; whichever is present wins.
- **There is no bookmark timestamp.** X orders bookmarks by an opaque
  `sortIndex` that is, in Field Theory's own words, "useful for chronology,
  not timestamps". Rather than invent a save time by decoding it, `saved_at`
  falls back to the sync time and `provenance.saved_at_source` records that it
  did. The raw `sortIndex` is preserved for ordering.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from scrolls.items import ScrollItem, make_item_id

_POSTED_AT_FORMAT = "%a %b %d %H:%M:%S %z %Y"  # "Mon Jun 01 15:34:00 +0000 2026"
_MAX_TITLE_LENGTH = 80
_CURSOR_PREFIX = "cursor-bottom"
# Every pagination entry (`cursor-top-…`, `cursor-bottom-…`) is navigation,
# not a save; a bookmarked post's entry is `tweet-<id>`.
_PAGINATION_PREFIX = "cursor-"
_NUMERIC_ID = re.compile(r"[0-9]{1,19}")
_TWEET_ENTRY = re.compile(rf"tweet-({_NUMERIC_ID.pattern})")

# X wraps some posts in a visibility envelope; the real tweet hangs off `.tweet`.
_VISIBILITY_TYPENAME = "TweetWithVisibilityResults"
# Anything else non-Tweet (TweetTombstone, TweetUnavailable) is a bookmark whose
# post was deleted or hidden. It is a fact about X, not a parse failure.
_TWEET_TYPENAMES = {"Tweet", _VISIBILITY_TYPENAME}


@dataclass(frozen=True)
class BookmarksPage:
    """One parsed page of the bookmarks timeline.

    Attributes:
        items: Fetched `x` items, in the order X returned them.
        next_cursor: Cursor for the following page, or None at the end.
        failures: Per-entry problems that did not abort the page, each a dict
            with `entry_id` and `error`.
        seen: The item id of every bookmark on the page, readable or not: a
            deleted post is still bookmarked (ADR 0118).
        unidentified: Entries that are neither pagination nor a nameable
            post, so a comparison cannot know what they were.
        timeline: Whether the response included an explicit entries array.
            X can answer HTTP 200 with only `errors`; that is not an empty
            collection.
        errors: Service or page errors which make a walk incomplete.
    """

    items: tuple[ScrollItem, ...] = ()
    next_cursor: str | None = None
    failures: tuple[dict, ...] = ()
    seen: tuple[str, ...] = ()
    unidentified: int = 0
    timeline: bool = True
    errors: tuple[str, ...] = ()


class _InvalidPostID(ValueError):
    """Conflicting post identities prevent a membership comparison."""


def record_bookmark_ids(seen: dict[str, None], page: tuple[str, ...]) -> bool:
    """Remember every post in walk order. Return whether each was new.

    A changing collection can repeat a post under a fresh cursor, even if
    the page counts still add up. Both X routes keep importing in that
    case, but neither can establish which posts are missing.
    """
    before = len(seen)
    seen.update(dict.fromkeys(page))
    return len(seen) - before == len(page)


def numeric_id(value: object) -> str | None:
    """An X user or post ID, without coercing arbitrary JSON into an identity."""
    text = str(value) if type(value) is int else value
    return text if isinstance(text, str) and _NUMERIC_ID.fullmatch(text) else None


def parse_bookmarks_page(payload: dict, *, synced_at: str) -> BookmarksPage:
    """Parse one GraphQL bookmarks response into items and a cursor.

    Args:
        payload: The decoded JSON body of a Bookmarks GraphQL call.
        synced_at: UTC ISO-8601 timestamp for this sync run, used as the
            `saved_at` fallback and as `provenance.fetched_at`.

    Returns:
        A BookmarksPage. A malformed entry becomes a failure rather than
        aborting the page, mirroring `scrolls fetch` batch semantics.
    """
    items: list[ScrollItem] = []
    failures: list[dict] = []
    seen: list[str] = []
    unidentified = 0
    next_cursor: str | None = None

    entries, partial = _entries(payload)
    for entry in entries or ():
        if not isinstance(entry, dict):
            unidentified += 1
            continue
        entry_id = entry.get("entryId")
        if not isinstance(entry_id, str):
            entry_id = ""
        if entry_id.startswith(_PAGINATION_PREFIX):
            if entry_id.startswith(_CURSOR_PREFIX):
                content = entry.get("content")
                value = content.get("value") if isinstance(content, dict) else None
                if not isinstance(value, str) or not value.strip():
                    partial = True
                elif next_cursor is not None and value != next_cursor:
                    partial = True
                else:
                    next_cursor = value
            elif not entry_id.startswith("cursor-top"):
                partial = True
            continue

        match = _TWEET_ENTRY.fullmatch(entry_id)
        expected_id = make_item_id("x", match.group(1), "") if match else None
        if expected_id:
            seen.append(expected_id)
        else:
            unidentified += 1

        try:
            result = _tweet_result(entry)
            if result is None:
                continue
            item = _to_item(result, entry, synced_at)
            if expected_id and item.id != expected_id:
                # Conflicting IDs cannot establish which save we actually saw.
                raise _InvalidPostID("bookmark entry and post IDs disagree")
            items.append(item)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            if isinstance(exc, _InvalidPostID):
                partial = True
            failures.append({"entry_id": entry_id, "error": str(exc)})

    errors = service_errors(payload)
    if partial:
        errors += ("incomplete bookmarks timeline",)
    return BookmarksPage(
        tuple(items),
        next_cursor,
        tuple(failures),
        tuple(seen),
        unidentified,
        timeline=entries is not None,
        errors=errors,
    )


def service_errors(payload: dict) -> tuple[str, ...]:
    """The messages of the `errors` array an X response carried, if any.

    Args:
        payload: A decoded GraphQL or API v2 response.

    Returns:
        One message per error, in order; empty when there were none.
    """
    if not isinstance(payload, dict) or "errors" not in payload:
        return ()
    errors = payload["errors"]
    if not isinstance(errors, list):
        return ("malformed service errors",)
    return tuple(
        str(error.get("message") or error.get("detail") or error)
        if isinstance(error, dict)
        else str(error)
        for error in errors
    )


def _entries(payload: dict) -> tuple[list | None, bool]:
    """Return readable entries and whether any part of the page was lost.

    An explicit empty array ends a walk. Missing arrays, alerts and unknown
    instruction shapes cannot establish an empty account (ADR 0118).
    """
    node = payload
    for key in ("data", "bookmark_timeline_v2", "timeline", "instructions"):
        if not isinstance(node, dict):
            return None, False
        node = node.get(key)
    if not isinstance(node, list):
        return None, False

    entries = None
    partial = False
    for instruction in node:
        kind = instruction.get("type") if isinstance(instruction, dict) else None
        if kind in ("TimelineClearCache", "TimelineTerminateTimeline"):
            continue
        if kind != "TimelineAddEntries" or not isinstance(instruction.get("entries"), list):
            partial = True
            continue
        if entries is None:
            entries = []
        entries.extend(instruction["entries"])
    return entries, partial


def _tweet_result(entry: dict) -> dict | None:
    """The tweet subtree for an entry, or None if it holds no live post."""
    result = (
        ((entry.get("content") or {}).get("itemContent") or {})
        .get("tweet_results", {})
        .get("result")
    )
    return _live(result)


def tweet_result(payload: dict, *, expected_id: str | None = None) -> dict | None:
    """Read a single post. Only a confirmed absence may become SourceGone.

    An error document or an unfamiliar shape can arrive with HTTP 200, too.
    Never copy the service's private response into a verification event.

    Raises:
        ValueError: The response cannot establish this post's state.
    """
    if not isinstance(payload, dict) or service_errors(payload) or "error" in payload:
        raise ValueError("X did not return a clean single-post response")
    data = payload.get("data")
    slot = data.get("tweetResult") if isinstance(data, dict) else None
    if not isinstance(slot, dict):
        raise ValueError("missing X post result")
    if not slot:
        return None

    result = slot.get("result")
    if isinstance(result, dict) and result.get("__typename") == _VISIBILITY_TYPENAME:
        result = result.get("tweet")
    if not isinstance(result, dict):
        raise ValueError("invalid X post result")
    legacy = result.get("legacy", {})
    if not isinstance(legacy, dict):
        raise ValueError("invalid X post fields")
    if expected_id is not None:
        for fields, key in ((result, "rest_id"), (legacy, "id_str")):
            if key in fields and numeric_id(fields[key]) != expected_id:
                raise ValueError("X returned a different post ID")

    kind = result.get("__typename")
    if kind in ("TweetTombstone", "TweetUnavailable"):
        return None
    if kind not in (None, "Tweet"):
        raise ValueError("unrecognized X post result")
    if not _body_text(result, legacy) and not isinstance(legacy.get("full_text"), str):
        raise ValueError("missing X post text")
    return result


def _live(result: Any) -> dict | None:
    """The tweet subtree of a `result` node, or None if it holds no live post.

    Unwraps a visibility envelope; a non-Tweet `__typename` (tombstone,
    unavailable) means the post is gone.

    Args:
        result: The `result` node of a tweet-results subtree.

    Returns:
        The tweet dict, or None when the node is not a live post.
    """
    if not isinstance(result, dict):
        return None
    typename = result.get("__typename")
    if typename == _VISIBILITY_TYPENAME:
        result = result.get("tweet") or result
    elif typename is not None and typename not in _TWEET_TYPENAMES:
        return None
    return result


def item_from_tweet_result(
    result: dict, *, synced_at: str, adapter: str = "x-bookmarks"
) -> ScrollItem:
    """Build one fetched `x` item from a tweet subtree.

    The shared extraction behind both X on-ramps. The bookmarks walk and the
    single-post re-capture read the *same* subtree shape out of the *same*
    GraphQL API, so routing both through here is what makes a re-capture
    hash-comparable to the original capture by construction rather than by
    coincidence — the property `scrolls verify` rests on.

    Args:
        result: The tweet subtree, already unwrapped of any visibility envelope.
        synced_at: UTC ISO-8601 timestamp for this capture.
        adapter: Which on-ramp is calling, recorded in provenance.

    Returns:
        A fetched `x` item.

    Raises:
        ValueError: The subtree carries no usable tweet id.
    """
    return _to_item(result, {}, synced_at, adapter=adapter)


def _to_item(
    result: dict, entry: dict, synced_at: str, *, adapter: str = "x-bookmarks"
) -> ScrollItem:
    """Build one fetched `x` item from a tweet subtree.

    Raises:
        ValueError: The subtree carries no usable tweet id.
    """
    legacy = result.get("legacy") or {}
    tweet_id = numeric_id(result.get("rest_id", legacy.get("id_str")))
    if not tweet_id:
        raise _InvalidPostID("entry has no tweet id")
    if "id_str" in legacy and numeric_id(legacy["id_str"]) != tweet_id:
        raise _InvalidPostID("conflicting X post IDs")

    handle, name = _author(result)
    sort_index = entry.get("sortIndex")
    return build_item(
        tweet_id=tweet_id,
        handle=handle,
        name=name,
        body=_body_text(result, legacy),
        quoted=_quoted(result),
        published_at=lambda: _parse_posted_at(legacy.get("created_at")),
        raw=result,
        links=lambda: _links(legacy),
        media=lambda: _media(legacy),
        synced_at=synced_at,
        adapter=adapter,
        extraction_method="x:graphql-internal",
        provenance_extra=(
            {"sort_index": sort_index} if isinstance(sort_index, str) and sort_index else {}
        ),
    )


def build_item(
    *,
    tweet_id: str,
    handle: str,
    name: str,
    body: str,
    quoted: tuple[str, str],
    published_at: Callable[[], str | None],
    raw: dict,
    links: Callable[[], tuple],
    media: Callable[[], tuple],
    synced_at: str,
    adapter: str,
    extraction_method: str,
    provenance_extra: dict[str, Any],
) -> ScrollItem:
    """Build one fetched `x` item; the constructor both X routes share.

    What each route reads out of its own response shape stays with that
    route's parser. This is the part that must not differ between them: the
    id and URL, the quote suffix, the title, the author line, the hash and the
    provenance order (ADR 0108).

    `published_at`, `links` and `media` are callables so each runs at the
    field's position in the constructor call, after the title step, which is
    the order a malformed record's first error surfaced in before the two
    routes shared this constructor.

    Args:
        tweet_id: The post's numeric id.
        handle: The author's handle, or empty.
        name: The author's display name, or empty.
        body: The post's own text.
        quoted: Handle and text of the quoted post, or empty strings.
        published_at: Reads the post's UTC ISO-8601 time, or None.
        raw: The response subtree the item was read from, kept as `raw_text`.
        links: Reads the expanded link URLs.
        media: Reads the media references.
        synced_at: UTC ISO-8601 timestamp for this capture.
        adapter: Which on-ramp is calling, recorded in provenance.
        extraction_method: Which route read the post, recorded in provenance.
        provenance_extra: Route-specific provenance keys, placed last.

    Returns:
        A fetched `x` item.
    """
    url = (
        f"https://x.com/{handle}/status/{tweet_id}"
        if handle
        else f"https://x.com/i/status/{tweet_id}"
    )

    extracted = body
    quoted_handle, quoted_text = quoted
    if quoted_text:
        extracted += f"\n\nQuoting @{quoted_handle or 'unknown'}: {quoted_text}"

    provenance: dict[str, Any] = {
        "adapter": adapter,
        "fetched_at": synced_at,
        "extraction_method": extraction_method,
        # X exposes no bookmark timestamp; say so rather than imply one.
        "saved_at_source": "synced_at",
        **provenance_extra,
    }

    return ScrollItem(
        id=make_item_id("x", tweet_id, url),
        source="x",
        source_id=tweet_id,
        url=url,
        saved_at=synced_at,
        title=_make_title(handle, _collapse(extracted), tweet_id),
        author=f"{name} (@{handle})" if name and handle else (name or handle or None),
        published_at=published_at(),
        raw_text=json.dumps(raw, ensure_ascii=False, sort_keys=True),
        extracted_text=extracted or None,
        links=links(),
        media=media(),
        content_hash="sha256:" + hashlib.sha256(extracted.encode("utf-8")).hexdigest(),
        provenance=provenance,
        stage="fetched",
    )


def _author(result: dict) -> tuple[str, str]:
    """Handle and display name, reading the newer `core` shape then `legacy`."""
    user = ((result.get("core") or {}).get("user_results") or {}).get("result") or {}
    for holder in (user.get("core") or {}, user.get("legacy") or {}):
        handle = holder.get("screen_name") or ""
        name = holder.get("name") or ""
        if handle or name:
            return handle, name
    return "", ""


def _body_text(result: dict, legacy: dict) -> str:
    """Long-form note text when present, else the legacy (truncated) text."""
    note = (
        (result.get("note_tweet") or {})
        .get("note_tweet_results", {})
        .get("result", {})
        .get("text")
    )
    return note or legacy.get("full_text") or ""


def _quoted(result: dict) -> tuple[str, str]:
    """Handle and text of the quoted post, or empty strings when absent."""
    quoted = (result.get("quoted_status_result") or {}).get("result")
    if not isinstance(quoted, dict):
        return "", ""
    if quoted.get("__typename") == _VISIBILITY_TYPENAME:
        quoted = quoted.get("tweet") or quoted
    quoted_legacy = quoted.get("legacy") or {}
    handle, _ = _author(quoted)
    return handle, _body_text(quoted, quoted_legacy)


def _links(legacy: dict) -> tuple:
    urls = (legacy.get("entities") or {}).get("urls") or ()
    return tuple(
        url["expanded_url"] for url in urls if isinstance(url, dict) and url.get("expanded_url")
    )


def _media(legacy: dict) -> tuple:
    entries = (legacy.get("extended_entities") or {}).get("media") or (
        legacy.get("entities") or {}
    ).get("media") or ()
    return tuple(
        {"type": media.get("type") or "media", "url": media["media_url_https"]}
        for media in entries
        if isinstance(media, dict) and media.get("media_url_https")
    )


def _make_title(handle: str, collapsed_text: str, tweet_id: str) -> str:
    prefix = f"@{handle}: " if handle else ""
    title = f"{prefix}{collapsed_text}" if collapsed_text else f"{prefix}status {tweet_id}"
    if len(title) > _MAX_TITLE_LENGTH:
        title = title[: _MAX_TITLE_LENGTH - 1].rstrip() + "…"
    return title


def _parse_posted_at(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, _POSTED_AT_FORMAT)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _collapse(text: str) -> str:
    return " ".join(text.split())
