"""Transport for X's internal GraphQL bookmarks endpoint (lineage:
`docs/inspiration/fieldtheory-cli-inspiration.md`).

This is the same endpoint x.com calls in the browser, reached with the
session cookies `x_session.py` extracts. It needs no developer account and
costs nothing, which is why it is the default path.

The tradeoff is honest and worth stating where the code lives: the query id
below is one of X's internal build hashes. X rotates them on deploy, and when
that happens this endpoint returns 404 and the on-ramp stops working until the
id is refreshed. That is the maintenance bill for not requiring a paid API
key, and `scrolls sync x --bookmarks` reports it as a rotated-id error rather
than as an empty collection — the failure mode that would otherwise look like
"you have no bookmarks".

Pagination ends on any of: no cursor, an empty page (X keeps offering a cursor
past the end), a repeated cursor, or the caller's limit.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from scrolls.items import ScrollItem
from scrolls.x_bookmarks import parse_bookmarks_page, record_bookmark_ids
from scrolls.x_session import XSession

# X's public web-client bearer. Not a secret — it ships in x.com's JavaScript
# and is identical for every visitor; the session cookies do the authenticating.
X_PUBLIC_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
    "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)

# Internal build hash — rotated by X without notice. See the module docstring.
# Last confirmed working against live X on 2026-08-18. A 404 here means it has
# rotated since; the date is what tells you that rather than a code bug.
BOOKMARKS_QUERY_ID = "Z9GWmP0kP2dajyckAaDUBw"
BOOKMARKS_OPERATION = "Bookmarks"

# The single-post read behind the `x` fetch adapter, so a bookmarked post can be
# re-captured one at a time and `scrolls verify` can tell drift from rot. Same
# rotation risk as the bookmarks id above, and read out of x.com's own JS bundle
# rather than guessed. Last confirmed working against live X on 2026-08-24.
TWEET_QUERY_ID = "GZsN2Pc4knAoit6pXa4HSA"
TWEET_OPERATION = "TweetResultByRestId"

_ENDPOINT = "https://x.com/i/api/graphql/{query_id}/{operation}"

_CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_DEFAULT_PAGE_SIZE = 100
_DEFAULT_DELAY_SECONDS = 0.6
_DEFAULT_MAX_ATTEMPTS = 4
_BACKOFF_BASE_SECONDS = 15
_BACKOFF_CAP_SECONDS = 120
_TIMEOUT_SECONDS = 30

# The feature flags x.com sends. X rejects the call when a required flag is
# absent, and adds new ones over time; unknown extras are ignored. This set was
# confirmed accepted by live X on 2026-08-18; a 400 naming a flag means the set
# has drifted and needs the missing one added.
GRAPHQL_FEATURES: dict[str, bool] = {
    "graphql_timeline_v2_bookmark_timeline": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "tweetypie_unmention_optimization_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "tweet_awards_web_tipping_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}


# A 404 from a rotated query id looks exactly like the emptiest possible honest
# answer, and the two lead somewhere completely different. Each operation says
# which wrong conclusion not to draw.
_ROTATION_NOTE = {
    BOOKMARKS_OPERATION: "This is not an empty bookmark collection.",
    TWEET_OPERATION: "This is not a deleted post.",
}


class XGraphQLError(Exception):
    """A bookmarks request failed."""


class XAuthExpired(XGraphQLError):
    """The browser session is no longer valid."""


class XQueryIdRotated(XGraphQLError):
    """X rotated the internal query id; the pinned one no longer resolves."""


class XRateLimited(XGraphQLError):
    """X asked us to slow down.

    Attributes:
        retry_after: Seconds X asked us to wait, when it said.
    """

    def __init__(self, message: str = "rate limited", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class BookmarksSync:
    """The outcome of walking the bookmarks collection.

    Attributes:
        items: Every item collected, in the order X returned them.
        failures: Per-entry parse problems that did not abort the walk.
        pages: How many pages were fetched.
        error: The error that ended the walk early, if one did.
        seen: The item id of every bookmark the walk passed, readable or not.
        unidentified: Entries the walk could not name.
        complete: The walk ended on X's own end signal, unlimited and
            unbroken, with no repeated posts (ADR 0118).
        account: The numeric id of the account whose bookmarks were walked,
            when the route names one (the official API route does).
    """

    items: tuple[ScrollItem, ...] = ()
    failures: tuple[dict, ...] = ()
    pages: int = 0
    error: str | None = None
    seen: tuple[str, ...] = ()
    unidentified: int = 0
    complete: bool = False
    account: str | None = None


PageFetcher = Callable[[str, dict], dict]


def build_headers(session: XSession) -> dict[str, str]:
    """The headers X's web client sends.

    `x-csrf-token` must equal the `ct0` cookie or X answers 403.
    """
    return {
        "authorization": f"Bearer {X_PUBLIC_BEARER}",
        "x-csrf-token": session.csrf_token,
        "x-twitter-auth-type": "OAuth2Session",
        "x-twitter-active-user": "yes",
        "x-twitter-client-language": "en",
        "content-type": "application/json",
        "user-agent": _CHROME_UA,
        "cookie": session.cookie_header,
    }


def _graphql_url(query_id: str, operation: str, variables: dict[str, Any]) -> str:
    """The GraphQL URL for one operation, carrying its variables and the feature flags.

    Args:
        query_id: X's internal build hash for the operation.
        operation: The operation's name.
        variables: The operation's variables, serialized compactly.

    Returns:
        The full request URL.
    """
    query = urllib.parse.urlencode(
        {
            "variables": json.dumps(variables, separators=(",", ":")),
            "features": json.dumps(GRAPHQL_FEATURES, separators=(",", ":")),
        }
    )
    endpoint = _ENDPOINT.format(query_id=query_id, operation=operation)
    return f"{endpoint}?{query}"


def build_url(*, cursor: str | None = None, count: int = _DEFAULT_PAGE_SIZE) -> str:
    """The bookmarks URL for one page."""
    variables: dict[str, Any] = {
        "count": count,
        "includePromotedContent": False,
    }
    if cursor:
        variables["cursor"] = cursor
    return _graphql_url(BOOKMARKS_QUERY_ID, BOOKMARKS_OPERATION, variables)


def build_tweet_url(tweet_id: str) -> str:
    """The single-post URL for one tweet id."""
    variables: dict[str, Any] = {
        "tweetId": tweet_id,
        "withCommunity": False,
        "includePromotedContent": False,
        "withVoice": False,
    }
    return _graphql_url(TWEET_QUERY_ID, TWEET_OPERATION, variables)


def fetch_tweet(
    session: XSession,
    tweet_id: str,
    *,
    get_page: PageFetcher | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
) -> dict:
    """Read one post by id, over the same session the bookmarks walk uses.

    The re-capture half of the collection on-ramp: `fetch_bookmarks` learns
    which posts you saved, this reads one of them again so custody can say
    whether it still says what it said. Both authenticate with the browser
    session, so a protected account you follow re-reads exactly as it captured.

    Args:
        session: The browser session to authenticate with.
        tweet_id: X's numeric post id.
        get_page: Injected fetcher, for tests. Defaults to a real request.
        sleep: Injected sleep, for tests.
        max_attempts: Attempts before giving up on rate limits.

    Returns:
        The decoded GraphQL payload. A post that no longer exists is a normal
        200 whose `data.tweetResult` is empty, so the caller — not the
        transport — decides what an empty result means.

    Raises:
        XGraphQLError: The request failed, the session expired, or the pinned
            query id has rotated.
    """
    fetcher = get_page or _http_get_tweet
    return _fetch_with_backoff(
        fetcher,
        build_tweet_url(tweet_id),
        build_headers(session),
        sleep=sleep,
        max_attempts=max_attempts,
    )


def fetch_bookmarks(
    session: XSession,
    *,
    synced_at: str,
    limit: int | None = None,
    page_size: int = _DEFAULT_PAGE_SIZE,
    get_page: PageFetcher | None = None,
    sleep: Callable[[float], None] = time.sleep,
    delay: float = _DEFAULT_DELAY_SECONDS,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    stop_on_error: bool = False,
) -> BookmarksSync:
    """Walk the bookmarks collection and return fetched items.

    Args:
        session: The browser session to authenticate with.
        synced_at: UTC ISO-8601 timestamp for this run.
        limit: Stop after this many items; None walks the whole collection.
        page_size: Items requested per page.
        get_page: Injected page fetcher, for tests. Defaults to a real request.
        sleep: Injected sleep, for tests.
        delay: Seconds to pause between successful pages.
        max_attempts: Attempts per page before giving up on rate limits.
        stop_on_error: Return what was collected instead of raising when a page
            fails mid-walk.

    Returns:
        A BookmarksSync. Items already collected are always kept.

    Raises:
        XGraphQLError: A page failed and `stop_on_error` is False.
    """
    fetcher = get_page or _http_get_page
    headers = build_headers(session)

    items: list[ScrollItem] = []
    failures: list[dict] = []
    seen: dict[str, None] = {}
    unidentified = 0
    seen_cursors: set[str] = set()
    cursor: str | None = None
    pages = 0
    error: str | None = None
    complete = False
    # A page that carried service errors beside its timeline may be missing
    # entries, so the walk still imports but is never complete.
    partial = False

    while True:
        url = build_url(cursor=cursor, count=page_size)
        try:
            payload = _fetch_with_backoff(
                fetcher, url, headers, sleep=sleep, max_attempts=max_attempts
            )
        except XGraphQLError as exc:
            if stop_on_error:
                error = str(exc)
                break
            raise

        pages += 1
        page = parse_bookmarks_page(payload, synced_at=synced_at)
        if not page.timeline:
            # An HTTP 200 carrying only `errors` read nothing; calling it an
            # empty page would end the walk as if the collection were empty.
            message = "; ".join(page.errors) or "no bookmarks timeline in the response"
            failure = XGraphQLError(f"{BOOKMARKS_OPERATION} failed: {message}")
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
        # X keeps offering a cursor past the end of the collection, so an empty
        # page — not a missing cursor — is the real terminator. Empty means no
        # bookmark entries at all: a page of deleted posts is not the end.
        if not (page.seen or page.unidentified) or not page.next_cursor:
            complete = True
            break
        if page.next_cursor in seen_cursors:
            break
        seen_cursors.add(page.next_cursor)
        cursor = page.next_cursor
        sleep(delay)

    return BookmarksSync(
        tuple(items),
        tuple(failures),
        pages,
        error,
        tuple(seen),
        unidentified,
        complete and not partial,
    )


def _fetch_with_backoff(
    fetcher: PageFetcher,
    url: str,
    headers: dict,
    *,
    sleep: Callable[[float], None],
    max_attempts: int,
) -> dict:
    """Fetch one page, backing off on rate limits."""
    for attempt in range(max_attempts):
        try:
            return fetcher(url, headers)
        except XRateLimited as exc:
            if attempt == max_attempts - 1:
                raise XGraphQLError(
                    f"X rate limit not cleared after {max_attempts} attempts"
                ) from exc
            wait = exc.retry_after
            if wait is None:
                wait = min(
                    _BACKOFF_BASE_SECONDS * (2**attempt), _BACKOFF_CAP_SECONDS
                )
            sleep(wait)
    raise XGraphQLError("exhausted attempts")  # pragma: no cover - loop always returns


def _http_get(
    url: str, headers: dict, *, query_id: str, operation: str
) -> dict:
    """Fetch one GraphQL response over HTTPS, mapping X's codes to typed errors."""
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise _map_http_error(exc, query_id=query_id, operation=operation) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise XGraphQLError(f"{operation} request failed: {exc}") from exc


def _http_get_page(url: str, headers: dict) -> dict:
    """Fetch one bookmarks page."""
    return _http_get(
        url, headers, query_id=BOOKMARKS_QUERY_ID, operation=BOOKMARKS_OPERATION
    )


def _http_get_tweet(url: str, headers: dict) -> dict:
    """Fetch one single-post response."""
    return _http_get(
        url, headers, query_id=TWEET_QUERY_ID, operation=TWEET_OPERATION
    )


def _map_http_error(
    exc: urllib.error.HTTPError,
    *,
    query_id: str = BOOKMARKS_QUERY_ID,
    operation: str = BOOKMARKS_OPERATION,
) -> XGraphQLError:
    """Turn an HTTP status into the error that tells the user what to do."""
    if exc.code == 429:
        return XRateLimited(retry_after=_retry_after(exc))
    if exc.code in (401, 403):
        return XAuthExpired(
            "the X session is no longer valid — open your browser, go to "
            "https://x.com, and make sure you are logged in"
        )
    if exc.code == 404:
        return XQueryIdRotated(
            f"X no longer recognizes the pinned {operation.lower()} query id "
            f"({query_id}); it rotates on X deploys and needs refreshing. "
            + _ROTATION_NOTE.get(operation, "")
        )
    return XGraphQLError(f"{operation} request failed with HTTP {exc.code}")


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    """Seconds to wait, from whichever header X populated."""
    headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    raw = headers.get("retry-after")
    if raw:
        try:
            return float(raw)
        except ValueError:
            return None
    reset = headers.get("x-rate-limit-reset")
    if reset:
        try:
            return max(0.0, float(reset) - time.time())
        except ValueError:
            return None
    return None
