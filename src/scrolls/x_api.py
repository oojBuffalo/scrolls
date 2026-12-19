"""X API v2 bookmarks — the official path's parser and transport (ADR 0108).

The OAuth fallback reaches a different endpoint from the cookie default, and
that endpoint returns a completely different shape: `GET /2/users/:id/bookmarks`
answers a flat `data[]` array with side-loaded `includes`, where the internal
GraphQL answers a nested timeline. So the two paths need two parsers.

What they must **not** differ on is the item. Both mint `x:<tweetId>`, both
capture the same fields, and both record `saved_at_source: "synced_at"` —
because the official endpoint exposes no bookmark timestamp either. Only
`provenance.extraction_method` distinguishes them, which is exactly the
distinction custody should keep: same artifact, different route.

UNVERIFIED AGAINST LIVE X, AND EXPECTED TO STAY THAT WAY
--------------------------------------------------------
This module has never seen a real X API v2 response. The field lists, the
`includes` side-loading, the `meta.next_token` pagination and the error
mapping were all written from X's published documentation, and the fixtures in
`tests/test_x_api.py` were written from the same reading — so the tests cannot
catch a place where the documentation and the live payload disagree, which is
exactly where a parser written this way tends to be wrong.

Reaching a real response needs a registered X developer app on a paid plan,
which the maintainer deliberately does not hold. See `x_oauth.py` for the full
reasoning. The cookie default is verified live against 479 real bookmarks.

If you exercise this path, the parity test in `tests/test_x_api.py` is the one
to trust: it pins this parser and the GraphQL parser to identical items for
the same bookmark. A live payload that breaks parity is the bug worth
reporting, because it means the route changed the artifact.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from scrolls.items import ScrollItem, make_item_id
# Shared with the GraphQL parser so both paths build identical items and walk
# alike.
from scrolls.x_bookmarks import _links, build_item, numeric_id, record_bookmark_ids, service_errors
from scrolls.x_graphql import BookmarksSync, PageFetcher, _retry_after

API_ROOT = "https://api.x.com/2"
ME_URL = f"{API_ROOT}/users/me"

_DEFAULT_PAGE_SIZE = 100  # X's maximum for this endpoint
_DEFAULT_DELAY_SECONDS = 0.6
_TIMEOUT_SECONDS = 30

# Ask for everything the cookie path already captures; a field omitted here is
# simply absent from the response, so parity is decided by this tuple.
TWEET_FIELDS = (
    "created_at",
    "note_tweet",
    "entities",
    "attachments",
    "referenced_tweets",
    "author_id",
)
USER_FIELDS = ("username", "name")
MEDIA_FIELDS = ("type", "url", "preview_image_url")
EXPANSIONS = ("author_id", "referenced_tweets.id", "attachments.media_keys")


class XAPIError(Exception):
    """An official-API bookmarks request failed."""


class XAPIAuthError(XAPIError):
    """The access token was rejected or lacks the bookmark.read scope."""


class XAPIRateLimited(XAPIError):
    """X asked us to slow down.

    Attributes:
        retry_after: Seconds X asked us to wait, when it said.
    """

    def __init__(self, message: str = "rate limited", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class BookmarksPage:
    """One parsed page of the official bookmarks response.

    Attributes:
        items: Fetched `x` items, in the order X returned them.
        next_token: Pagination token for the following page, or None.
        failures: Per-entry problems that did not abort the page.
        seen: The item id of every record on the page, readable or not.
        unidentified: Records with no id, so nobody can say what they were.
        recognized: Whether the page supplied records or explicitly
            reported zero records.
        errors: Service or page errors which make a walk incomplete.
    """

    items: tuple[ScrollItem, ...] = ()
    next_token: str | None = None
    failures: tuple[dict, ...] = ()
    seen: tuple[str, ...] = ()
    unidentified: int = 0
    recognized: bool = True
    errors: tuple[str, ...] = ()


def parse_bookmarks_page(payload: dict, *, synced_at: str) -> BookmarksPage:
    """Parse one API v2 bookmarks response into items and a page token.

    Args:
        payload: The decoded JSON body of a `/2/users/:id/bookmarks` call.
        synced_at: UTC ISO-8601 timestamp for this run, used as the `saved_at`
            fallback and as `provenance.fetched_at`.

    Returns:
        A BookmarksPage. A malformed entry becomes a failure rather than
        aborting the page, matching the GraphQL parser and `scrolls fetch`.

    Note:
        Unverified against live X — see the module docstring. This function
        carries the most documentation-derived guesswork in the module: the
        shape of `includes`, which fields arrive expanded, and how media
        attaches to a record. The lenient failure handling above is deliberate
        insurance against exactly that.
    """
    if not isinstance(payload, dict):
        return BookmarksPage(recognized=False)
    records = payload.get("data")
    meta = payload.get("meta", {})
    detail = payload.get("detail")
    errors = service_errors(payload) + ((str(detail),) if detail else ())
    if not isinstance(meta, dict):
        errors += ("invalid bookmarks metadata",)
        meta = {}
    count = meta.get("result_count")
    if not isinstance(records, list):
        # The API can omit data on an empty page. Merely having a meta
        # object, even one announcing missing results, is insufficient.
        if "data" in payload or type(count) is not int or count != 0:
            return BookmarksPage(recognized=False, errors=errors)
        records = []
    # A payload can lose the whole metadata object, including next_token.
    # Salvage the records, but only compare with a matching page count.
    if type(count) is not int or count != len(records):
        errors += ("inconsistent bookmarks count",)
    next_token = meta.get("next_token")
    if "next_token" in meta and (not isinstance(next_token, str) or not next_token.strip()):
        errors += ("invalid bookmarks continuation",)
        next_token = None

    users, tweets, media, clean = _expansions(payload.get("includes", {}))
    if not clean:
        errors += ("incomplete bookmarks expansions",)

    items: list[ScrollItem] = []
    failures: list[dict] = []
    seen: list[str] = []
    unidentified = 0
    for record in records:
        record_id = numeric_id(record.get("id")) if isinstance(record, dict) else None
        if not record_id:
            unidentified += 1
            failures.append({"entry_id": "", "error": "record has no tweet id"})
            continue
        seen.append(make_item_id("x", record_id, ""))
        try:
            items.append(_to_item(record, record_id, users, tweets, media, synced_at))
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            failures.append({"entry_id": record_id, "error": str(exc)})

    return BookmarksPage(
        tuple(items),
        next_token,
        tuple(failures),
        tuple(seen),
        unidentified,
        errors=errors,
    )


def _expansions(includes: object) -> tuple[dict, dict, dict, bool]:
    """Index readable expansions and report whether every row was usable.

    An absent expansion is normal. A malformed or conflicting one must not
    lose the rest of the page, attribute a post to the wrong author, or let
    this walk declare a bookmark absent.
    """
    users: dict = {}
    tweets: dict = {}
    media: dict = {}
    if not isinstance(includes, dict):
        return users, tweets, media, False
    clean = True
    # The bookmarks reference calls them posts. The v2 fields guide and
    # older payloads use tweets. Both identify the same quoted posts.
    for group, index, key, fields in (
        ("users", users, "id", ("username", "name")),
        ("tweets", tweets, "id", ("author_id", "text")),
        ("posts", tweets, "id", ("author_id", "text")),
        ("media", media, "media_key", ("type", "url", "preview_image_url")),
    ):
        rows = includes.get(group, [])
        if not isinstance(rows, list):
            clean = False
            continue
        for row in rows:
            identity = row.get(key) if isinstance(row, dict) else None
            if not isinstance(identity, str) or not identity.strip():
                clean = False
                continue
            if any(row.get(k) is not None and not isinstance(row[k], str) for k in fields):
                clean = False
                continue
            if group in ("tweets", "posts") and any(
                not isinstance(row[k], dict) or not isinstance(row[k].get("text"), str)
                for k in ("note_tweet", "note_post") if k in row
            ):
                clean = False
                continue
            if identity in index and index[identity] != row:
                # Keep a sentinel so a third occurrence cannot revive an
                # ambiguous mapping.
                index[identity] = None
                clean = False
            else:
                index[identity] = row
    return users, tweets, media, clean


def _to_item(
    record: dict, tweet_id: str, users: dict, tweets: dict, media: dict, synced_at: str
) -> ScrollItem:
    """Build one fetched `x` item from an identified API v2 post."""
    author = users.get(record.get("author_id")) or {}
    return build_item(
        tweet_id=tweet_id,
        handle=author.get("username") or "",
        name=author.get("name") or "",
        body=_body_text(record),
        quoted=_quoted(record, users, tweets),
        published_at=lambda: _parse_posted_at(record.get("created_at")),
        raw=record,
        links=lambda: _links(record),
        media=lambda: _media(record, media),
        synced_at=synced_at,
        adapter="x-bookmarks",
        extraction_method="x:api-v2",
        provenance_extra={},
    )


def _body_text(record: dict) -> str:
    """Long-form note text when present, else the truncated `text`."""
    note = (record.get("note_tweet") or record.get("note_post") or {}).get("text")
    return note or record.get("text") or ""


def _quoted(record: dict, users: dict, tweets: dict) -> tuple[str, str]:
    """Handle and text of the quoted post, side-loaded from `includes`."""
    for reference in record.get("referenced_tweets") or record.get("referenced_posts") or ():
        if not isinstance(reference, dict) or reference.get("type") != "quoted":
            continue
        quoted = tweets.get(reference.get("id"))
        if not quoted:
            continue
        author = users.get(quoted.get("author_id")) or {}
        return author.get("username") or "", _body_text(quoted)
    return "", ""


def _media(record: dict, media: dict) -> tuple:
    """Media references, resolved from media keys through `includes.media`."""
    found = []
    for key in (record.get("attachments") or {}).get("media_keys") or ():
        entry = media.get(key)
        if not entry:
            continue
        # A video carries no `url`; its still frame is the addressable artifact.
        location = entry.get("url") or entry.get("preview_image_url")
        if location:
            found.append({"type": entry.get("type") or "media", "url": location})
    return tuple(found)


def _parse_posted_at(value: str | None) -> str | None:
    """Parse X's ISO-8601 `created_at` ('2026-06-01T15:34:00.000Z')."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


# --- transport -----------------------------------------------------------


def build_headers(access_token: str) -> dict[str, str]:
    """The headers the official API expects."""
    return {
        "authorization": f"Bearer {access_token}",
        "content-type": "application/json",
    }


def build_url(user_id: str, *, token: str | None = None, count: int = _DEFAULT_PAGE_SIZE) -> str:
    """The bookmarks URL for one page."""
    query = {
        "max_results": count,
        "tweet.fields": ",".join(TWEET_FIELDS),
        "user.fields": ",".join(USER_FIELDS),
        "media.fields": ",".join(MEDIA_FIELDS),
        "expansions": ",".join(EXPANSIONS),
    }
    if token:
        query["pagination_token"] = token
    return f"{API_ROOT}/users/{user_id}/bookmarks?{urllib.parse.urlencode(query)}"


def resolve_user_id(access_token: str, *, get: PageFetcher | None = None) -> str:
    """Look up the authenticated user's numeric id.

    The bookmarks endpoint is addressed by user id, which the OAuth grant
    does not include, so this is one unavoidable extra call per run.

    Raises:
        XAPIError: X returned no user id.

    Note:
        Unverified against live X — see the module docstring.
    """
    payload = (get or _http_get)(ME_URL, build_headers(access_token))
    data = payload.get("data") if isinstance(payload, dict) else None
    user_id = numeric_id(data.get("id")) if isinstance(data, dict) else None
    if not user_id or service_errors(payload) or "detail" in payload or "error" in payload:
        # An account response can contain private profile details.
        raise XAPIError("X returned no user id for the stored grant")
    return user_id


def fetch_bookmarks(
    access_token: str,
    *,
    synced_at: str,
    user_id: str | None = None,
    limit: int | None = None,
    page_size: int = _DEFAULT_PAGE_SIZE,
    get: PageFetcher | None = None,
    sleep: Callable[[float], None] = time.sleep,
    delay: float = _DEFAULT_DELAY_SECONDS,
    stop_on_error: bool = False,
) -> BookmarksSync:
    """Walk the bookmarks collection over the official API.

    Args:
        access_token: A live OAuth access token.
        synced_at: UTC ISO-8601 timestamp for this run.
        user_id: The authenticated user's id; looked up when omitted.
        limit: Stop after this many items; None walks the whole collection.
        page_size: Items requested per page.
        get: Injected fetcher, for tests.
        sleep: Injected sleep, for tests.
        delay: Seconds to pause between pages.
        stop_on_error: Return what was collected instead of raising.

    Returns:
        A BookmarksSync. Items already collected are always kept.

    Raises:
        XAPIError: A request failed and `stop_on_error` is False.

    Note:
        Unverified against live X — see the module docstring. The cookie
        default's equivalent walk was proven live against a 479-bookmark
        collection; this one's `meta.next_token` termination has only ever
        been driven by fixtures.
    """
    fetcher = get or _http_get
    headers = build_headers(access_token)

    items: list[ScrollItem] = []
    failures: list[dict] = []
    seen: dict[str, None] = {}
    unidentified = 0
    seen_tokens: set[str] = set()
    token: str | None = None
    pages = 0
    error: str | None = None
    complete = False
    # Errors beside a page's data may mean missing records: import, but the
    # walk is never complete.
    partial = False

    try:
        resolved = (
            resolve_user_id(access_token, get=fetcher) if user_id is None else numeric_id(user_id)
        )
        if not resolved:
            raise XAPIError("invalid X user id for the stored grant")
    except XAPIError as exc:
        if not stop_on_error:
            raise
        return BookmarksSync(error=str(exc))

    while True:
        try:
            payload = fetcher(build_url(resolved, token=token, count=page_size), headers)
        except XAPIError as exc:
            if stop_on_error:
                error = str(exc)
                break
            raise

        pages += 1
        page = parse_bookmarks_page(payload, synced_at=synced_at)
        if not page.recognized:
            # An error document read nothing; it is not an empty collection.
            message = "; ".join(page.errors) or "no bookmarks in the response"
            failure = XAPIError(f"bookmarks request failed: {message}")
            if stop_on_error:
                error = str(failure)
                break
            raise failure
        partial = partial or bool(page.errors)
        items.extend(page.items)
        failures.extend(page.failures)
        if not record_bookmark_ids(seen, page.seen):
            partial = True
        unidentified += page.unidentified

        if limit is not None and len(items) >= limit:
            items = items[:limit]
            break
        # Same terminator as the GraphQL walk: an empty page ends it, whatever
        # token X still offers. Empty means no records at all.
        if not (page.seen or page.unidentified) or not page.next_token:
            complete = True
            break
        if page.next_token in seen_tokens:
            break
        seen_tokens.add(page.next_token)
        token = page.next_token
        sleep(delay)

    return BookmarksSync(
        tuple(items),
        tuple(failures),
        pages,
        error,
        tuple(seen),
        unidentified,
        complete and not partial,
        account=resolved,
    )


def _http_get(url: str, headers: dict) -> dict:
    """GET one page, mapping X's status codes to typed errors.

    Unverified against live X — see the module docstring. This is the only
    function here that opens a socket.
    """
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise _map_http_error(exc) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise XAPIError(f"bookmarks request failed: {exc}") from exc


def _map_http_error(exc: urllib.error.HTTPError) -> XAPIError:
    """Turn an HTTP status into the error that tells the user what to do.

    Unverified against live X — see the module docstring. The status codes are
    from X's documented error table; the 402 branch in particular has never
    been observed, and exists so a billing wall reads as a bill rather than as
    a bug in Scrolls.
    """
    if exc.code == 429:
        return XAPIRateLimited(retry_after=_retry_after(exc))
    if exc.code in (401, 403):
        return XAPIAuthError(
            "X rejected the stored credentials — re-authorize with "
            "`scrolls x login`, and check the app has the bookmark.read scope"
        )
    if exc.code == 402:
        return XAPIError(
            "X declined the request for billing reasons — bookmark reads are "
            "billed per resource, so check the balance in the Developer Console"
        )
    return XAPIError(f"bookmarks request failed with HTTP {exc.code}")
