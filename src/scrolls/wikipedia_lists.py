"""Wikipedia reading lists — the saved collection behind a logged-in account.

`scrolls sync wikipedia --reading-lists` pulls what the user tapped "Save" on
in the Wikipedia app or while signed in on the web: articles synced to the
account and filed into named lists. Not the watchlist, which is "notify me
when this changes" — a different intent, deliberately out of scope.

**A collection is an index, not a capture.** This is the honest difference
from the X bookmarks pull, which gets the whole post in the same response and
so enters items at stage `fetched`. MediaWiki's reading-list entry carries
only `project`, `title` and the time you saved it — no article text at all.
So items enter at stage `detected`, exactly as the Pocket and browser-bookmark
importers do, and the existing Wikipedia fetch adapter (ADR 0002) captures
them on the next `scrolls fetch`. Claiming stage `fetched` for a row that
holds no prose would be the fabrication custody is supposed to prevent.

Identity is minted by building the article URL and handing it to the same
`detect_source` that `scrolls add` uses, rather than by re-deriving the id
here. A reading-list pull and `scrolls add` of the same article therefore
converge on one item by construction, not by two rules that agree today.

Auth is CentralAuth's, not the local wiki's, which is worth knowing because
it is not what you would guess: `centralauth_User` **and**
`centralauth_Session` are what the API accepts. A valid per-wiki
`enwikiSession` alone answers `notloggedin` — reading lists are a global
feature, so the global session is the one that counts. Verified against live
en.wikipedia.org on 2026-08-18.

The two API modules are flagged `internal` by MediaWiki (`action=paraminfo`
says so), meaning they carry no stability promise even though they are
documented at Extension:ReadingLists. That is this on-ramp's equivalent of
X's rotating query id: it works, it is the same call the Wikipedia app makes,
and if it disappears the failure says the extension is gone rather than
reporting an empty collection.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Callable
from urllib.parse import unquote, urlencode, urlparse

from scrolls.browser_cookies import BrowserCookies, CookieSpec, load_cookies
from scrolls.dates import to_utc_iso
from scrolls.items import ScrollItem, make_item_id
from scrolls.sources import http
from scrolls.sources.detect import detect_source
from scrolls.sources.urls import normalize_url
from scrolls.sources.wikipedia import encode_title

USER_ENV = "SCROLLS_WIKIPEDIA_USER"
SESSION_ENV = "SCROLLS_WIKIPEDIA_SESSION"

# CentralAuth cookies live on the registrable domain, so one pair covers every
# language edition. Chromium writes the leading dot; Firefox does not.
WIKIPEDIA_COOKIES = CookieSpec(
    service="Wikipedia",
    hosts=(".wikipedia.org", "wikipedia.org", ".wikimedia.org", "wikimedia.org"),
    required=("centralauth_User", "centralauth_Session"),
    login_url="https://en.wikipedia.org",
    env_vars=(("centralauth_User", USER_ENV), ("centralauth_Session", SESSION_ENV)),
)

# Reading lists are global, but the API is reached through any one wiki. The
# English edition is the safe host for an account of unknown home wiki.
API_ENDPOINT = "https://en.wikipedia.org/w/api.php"

_LISTS_PAGE_SIZE = "max"
_ENTRIES_PAGE_SIZE = "max"
_MAX_PAGES = 500

# The one entry failure that cannot hide a held article: no adapter here
# fetches Commons or Wiktionary, so such an entry was never held.
_NOT_WIKIPEDIA = "not a Wikipedia project"

GetJson = Callable[[str], dict[str, Any]]


class WikipediaListsError(Exception):
    """A reading-lists request failed."""


class WikipediaAuthExpired(WikipediaListsError):
    """The browser session no longer authenticates the account."""


@dataclass(frozen=True)
class WikipediaSession:
    """The CentralAuth cookies the reading-lists API authenticates with.

    Attributes:
        username: The account name, from the `centralauth_User` cookie. Public
            information — it is the signature on every edit — so it is shown
            rather than redacted, and reporting it is how a user confirms the
            pull ran as the right account.
        session: The `centralauth_Session` cookie. This one is the secret.
        origin: Where the session came from ('brave', 'firefox', 'env'),
            recorded so a capture's path is auditable.
    """

    username: str
    session: str
    origin: str

    @property
    def cookie_header(self) -> str:
        """The Cookie header MediaWiki expects."""
        return f"centralauth_User={self.username}; centralauth_Session={self.session}"

    @property
    def display_name(self) -> str:
        """The account name as a human reads it, underscores and escapes undone."""
        return unquote(self.username).replace("_", " ")

    def __repr__(self) -> str:
        """Redacted: the session cookie must not leak into a traceback."""
        return (
            f"WikipediaSession(username={self.username!r}, "
            f"origin={self.origin!r}, session=<redacted>)"
        )


def load_wikipedia_session(
    browser: str = "auto", *, profile: str | None = None
) -> WikipediaSession:
    """Read a Wikipedia session out of the user's browser.

    Args:
        browser: 'auto' tries the environment, then every installed browser.
        profile: Pin one browser profile directory by name.

    Returns:
        The resolved session.

    Raises:
        BrowserCookieError: No session could be resolved by that path.
    """
    return session_from_cookies(
        load_cookies(WIKIPEDIA_COOKIES, browser, profile=profile)
    )


def session_from_cookies(cookies: BrowserCookies) -> WikipediaSession:
    """Turn generic browser cookies into the Wikipedia-shaped session."""
    return WikipediaSession(
        username=cookies.values["centralauth_User"],
        session=cookies.values["centralauth_Session"],
        origin=cookies.origin,
    )


@dataclass(frozen=True)
class ReadingListSync:
    """The outcome of walking the reading-list collection.

    Attributes:
        items: Every article collected, in the order MediaWiki returned them.
        lists: List id to list name, for every list the account holds.
        failures: Entries that could not become items, with the reason.
        pages: How many entry pages were fetched.
        error: The error that ended the walk early, if one did.
        seen: The item id of every article the walk passed, before any limit.
        unidentified: Entries that might be a held article but could not be
            named. A non-Wikipedia project entry is not one: it can never be
            held.
        complete: The walk ended on MediaWiki's own end signal, unlimited and
            unbroken, with distinct entry IDs, distinct memberships within
            each list and matching reported list sizes (ADR 0118).
    """

    items: tuple[ScrollItem, ...] = ()
    lists: dict[int, str] | None = None
    failures: tuple[dict, ...] = ()
    pages: int = 0
    error: str | None = None
    seen: tuple[str, ...] = ()
    unidentified: int = 0
    complete: bool = False


def entry_url(project: str, title: str) -> str:
    """The article URL for one reading-list entry.

    Delegates to the fetch adapter's `encode_title`, so a link captured from
    an article and an entry pulled from a reading list are spelled the same
    way. MediaWiki hands back a display title with spaces; the canonical URL
    uses underscores.

    Args:
        project: The entry's project, e.g. `https://en.wikipedia.org`.
        title: The entry's display title.

    Returns:
        The article URL.
    """
    return f"{project.rstrip('/')}/wiki/{encode_title(title)}"


def _api_url(**params: str) -> str:
    """One MediaWiki action-API URL."""
    query = urlencode({"action": "query", "format": "json", "formatversion": "2", **params})
    return f"{API_ENDPOINT}?{query}"


def _check(payload: dict) -> dict:
    """Raise on an API error envelope; otherwise return the payload.

    MediaWiki answers 200 with an `error` object rather than an HTTP status,
    so a caller that only checks the status silently treats a rejection as an
    empty collection — the one answer a custody tool must never give.
    """
    if not isinstance(payload, dict):
        raise WikipediaListsError("reading-lists response was not an object")
    error = payload.get("error")
    if "error" in payload and (not isinstance(error, dict) or not error):
        raise WikipediaListsError("malformed reading-lists error")
    if not error:
        return payload
    code = error.get("code", "")
    info = error.get("info", "")
    if code in ("notloggedin", "assertuserfailed", "mustbeloggedin"):
        raise WikipediaAuthExpired(
            "the Wikipedia session is no longer valid — open your browser, go "
            "to https://en.wikipedia.org, and make sure you are logged in"
        )
    if code in ("unknown_meta", "unknown_list", "badvalue", "unknown_action"):
        raise WikipediaListsError(
            "this wiki does not offer the ReadingLists API "
            f"(MediaWiki said {code!r}: {info}). The extension may have been "
            "removed or disabled; this is not an empty reading list."
        )
    raise WikipediaListsError(f"reading-lists request failed ({code}): {info}")


def _page(payload: dict, field: str, token: str) -> tuple[list, str | None, bool]:
    """Read a page without turning a damaged continuation into an end signal."""
    query = payload.get("query")
    rows = query.get(field) if isinstance(query, dict) else None
    # Keep walking on a valid cursor even if this page was lost. A module
    # can also return rows while warning that a parameter was ignored.
    recognized = (
        isinstance(rows, list)
        and payload.get("warnings", {}) in ({}, [])
        and payload.get("errors", []) == []
    )
    if not isinstance(rows, list):
        rows = []
    if "continue" not in payload:
        # A missing cursor cannot overrule an explicitly unfinished batch.
        return rows, None, recognized and payload.get("batchcomplete", True) is True
    continuation = payload["continue"]
    cursor = continuation.get(token) if isinstance(continuation, dict) else None
    if not isinstance(cursor, str) or not cursor.strip():
        return rows, None, False
    return rows, cursor, recognized


def fetch_lists(
    session: WikipediaSession, *, get_json: GetJson
) -> tuple[dict[int, str], set[int], bool]:
    """Every reading list the account holds.

    Args:
        session: The authenticated session.
        get_json: Injected JSON fetcher.

    Returns:
        A (list id to name, ids of default lists, complete) triple. The
        default list is Wikipedia's unnamed catch-all — where an article goes
        when the user filed it nowhere — so it is flagged rather than treated
        as a name. `complete` is True only when MediaWiki's own end signal
        (no `rlcontinue`) ended the walk; a page cap or a repeated cursor
        leaves lists unread, and so no list walk over them is complete.

    Raises:
        WikipediaListsError: The API rejected the request.
    """
    lists, defaults, _, complete = _list_catalog(get_json)
    return lists, defaults, complete


def _list_catalog(
    get_json: GetJson,
) -> tuple[dict[int, str], set[int], dict[int, int], bool]:
    """Retain the sizes MediaWiki reports so the entries walk can check them."""
    lists: dict[int, str] = {}
    defaults: set[int] = set()
    sizes: dict[int, int] = {}
    params = {"meta": "readinglists", "rllimit": _LISTS_PAGE_SIZE}
    seen: set[str] = set()
    recognized = True
    for _ in range(_MAX_PAGES):
        payload = _check(get_json(_api_url(**params)))
        listed, cursor, valid = _page(payload, "readinglists", "rlcontinue")
        recognized = recognized and valid
        for entry in listed:
            if not isinstance(entry, dict) or type(entry.get("id")) is not int:
                recognized = False
                continue
            name = entry.get("name") or ""
            if not isinstance(name, str):
                recognized = False
                continue
            list_id = entry["id"]
            if list_id in lists:
                recognized = False
            lists[list_id] = name
            if entry.get("default"):
                defaults.add(list_id)
            if "size" in entry:
                size = entry["size"]
                if type(size) is int and size >= 0:
                    sizes[list_id] = size
                else:
                    recognized = False
        if not cursor:
            return lists, defaults, sizes, recognized
        if cursor in seen:
            break
        seen.add(cursor)
        params = {**params, "rlcontinue": cursor}
    return lists, defaults, sizes, False


def collect_reading_lists(
    session: WikipediaSession,
    *,
    imported_at: str,
    get_json: GetJson | None = None,
    limit: int | None = None,
    stop_on_error: bool = False,
) -> ReadingListSync:
    """Walk every reading list and return detected items.

    Args:
        session: The authenticated session.
        imported_at: UTC ISO-8601 fallback for an entry with no save time.
        get_json: Injected JSON fetcher; defaults to a real request.
        limit: Stop after this many articles; None walks the whole collection.
        stop_on_error: Return what was collected instead of raising when a
            page fails mid-walk.

    Returns:
        A ReadingListSync. Items already collected are always kept.

    Raises:
        WikipediaListsError: A request failed and `stop_on_error` is False.
    """
    fetch = get_json or _session_fetcher(session)
    all_lists, defaults, sizes, lists_complete = _list_catalog(fetch)
    if not all_lists:
        # No list at all: a complete, empty collection, if the walk finished.
        return ReadingListSync(lists={}, pages=0, complete=lists_complete)

    # A named list is the user's own curation and becomes a tag; the default
    # list is the absence of a choice, so it contributes none.
    tags_by_list = {
        list_id: ("" if list_id in defaults else name)
        for list_id, name in all_lists.items()
    }

    ids = "|".join(str(list_id) for list_id in sorted(all_lists))
    params = {
        "list": "readinglistentries",
        "rlelists": ids,
        "rlelimit": _ENTRIES_PAGE_SIZE,
    }

    # Keyed by item id, because Wikipedia keeps an article in the default list
    # *and* in whatever list it was filed into, so one article legitimately
    # arrives as several entries. Collapsing here rather than at the insert is
    # what keeps every list's membership: `INSERT OR IGNORE` would keep
    # whichever copy landed first and silently drop the other's tag.
    by_id: dict[str, ScrollItem] = {}

    # Size counts memberships, including other Wikimedia projects. Count
    # before filtering and merging articles. A repeated ID cannot fill a gap.
    entry_ids: set[int] = set()
    memberships: Counter[tuple[int, str, str]] = Counter()
    counts = dict.fromkeys(all_lists, 0)
    failures: list[dict] = []
    seen_cursors: set[str] = set()
    pages = 0
    error: str | None = None
    complete = False
    recognized = True

    for _ in range(_MAX_PAGES):
        try:
            payload = _check(fetch(_api_url(**params)))
        except WikipediaListsError as exc:
            if stop_on_error:
                error = str(exc)
                break
            raise

        pages += 1
        listed, cursor, valid = _page(payload, "readinglistentries", "rlecontinue")
        recognized = recognized and valid
        for entry in listed:
            if not isinstance(entry, dict):
                failures.append({"entry": None, "reason": "malformed reading-list entry"})
                continue
            entry_id, list_id = entry.get("id"), entry.get("listId")
            if (
                type(entry_id) is not int
                or entry_id in entry_ids
                or type(list_id) is not int
                or list_id not in counts
            ):
                recognized = False
            else:
                entry_ids.add(entry_id)
                counts[list_id] += 1
            try:
                item = _to_item(entry, tags_by_list, imported_at, failures, memberships)
            except (AttributeError, TypeError, ValueError):
                failures.append({"entry": entry.get("id"), "reason": "malformed reading-list entry"})
                continue
            if item is None:
                continue
            held = by_id.get(item.id)
            by_id[item.id] = item if held is None else _merge(held, item)

        if limit is not None and len(by_id) >= limit:
            break
        if not cursor:
            complete = True
            break
        if cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
        params = {**params, "rlecontinue": cursor}

    # Even with distinct entry IDs and correct counts, a repeated save can
    # occupy a missing entry's slot. One article in two lists is legitimate.
    distinct = all(n == 1 for n in memberships.values())
    sizes_match = all(counts[key] == size for key, size in sizes.items())
    items = list(by_id.values())
    return ReadingListSync(
        items=tuple(items if limit is None else items[:limit]),
        lists=all_lists,
        failures=tuple(failures),
        pages=pages,
        error=error,
        seen=tuple(by_id),
        unidentified=sum(1 for f in failures if f["reason"] != _NOT_WIKIPEDIA),
        # Both walks must finish: entries over a partial set of lists, or a
        # page that was not an entries page, leave saves unaccounted for.
        complete=complete and lists_complete and recognized and sizes_match and distinct,
    )


def _merge(held: ScrollItem, found: ScrollItem) -> ScrollItem:
    """Fold a second membership of the same article into the one held.

    Tags are unioned in first-seen order and the earliest save wins, the rule
    the Pocket and browser-bookmark importers already use for a URL saved
    twice (ADR 0030).
    """
    tags = held.tags + tuple(tag for tag in found.tags if tag not in held.tags)
    return replace(held, tags=tags, saved_at=min(held.saved_at, found.saved_at))


_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _project_host(project: str) -> str | None:
    """A reading-list project names a site. Only the title supplies an article path."""
    parsed = urlparse(project)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host or "." not in host:
        return None
    if any(not _HOST_LABEL.fullmatch(part) for part in host.split(".")):
        return None
    # An article URL in this field would mint Old/wiki/New for a save of New.
    # Check the whole input before treating any other project as out of scope.
    origin = f"{parsed.scheme}://{host}"
    port = 443 if parsed.scheme == "https" else 80
    if project.lower().removesuffix("/") not in (origin, f"{origin}:{port}"):
        return None
    return host


def _to_item(
    entry: dict, tags_by_list: dict[int, str], imported_at: str, failures: list[dict],
    memberships: Counter[tuple[int, str, str]],
) -> ScrollItem | None:
    """Count known memberships before filtering, then build an item or record why not."""
    project = (entry.get("project") or "").strip()
    title = (entry.get("title") or "").strip()
    if not project or not title:
        failures.append({"entry": entry.get("id"), "reason": "entry has no project or title"})
        return None

    host = _project_host(project)
    if not host:
        failures.append({"entry": entry.get("id"), "reason": "invalid project URL"})
        return None
    list_id = entry.get("listId")
    if not (host == "wikipedia.org" or host.endswith(".wikipedia.org")):
        # The normalized site and title are the only identity we have
        # for a project with no adapter.
        if type(list_id) is int:
            memberships[list_id, host, encode_title(title)] += 1
        # Reading lists span all of Wikimedia — Commons, Wiktionary, Wikidata.
        # Only Wikipedia has an adapter here, and minting an item for a project
        # this library cannot fetch would be a promise it can't keep.
        failures.append(
            {
                "entry": entry.get("id"),
                "project": project,
                "title": title,
                "reason": _NOT_WIKIPEDIA,
            }
        )
        return None

    url = normalize_url(entry_url(project, title))
    detected = detect_source(url)
    if detected.source != "wikipedia" or not detected.source_id:
        failures.append(
            {"entry": entry.get("id"), "title": title, "reason": "unrecognized article URL"}
        )
        return None

    # Count the same identity we hold. Desktop and mobile project URLs
    # can name one article even though the hostnames differ.
    if type(list_id) is int:
        memberships[list_id, detected.source, detected.source_id] += 1
    name = tags_by_list.get(list_id, "") if type(list_id) is int else ""
    return ScrollItem(
        id=make_item_id(detected.source, detected.source_id, url),
        source=detected.source,
        source_id=detected.source_id,
        url=url,
        # the list's title seeds the item; `scrolls fetch` replaces it with
        # the page's own title (feed-sync semantics, ADR 0021)
        title=title,
        # `created` is when this article entered the user's life. The article's
        # own dates are Wikipedia's, and belong to `fetch`, never here.
        saved_at=to_utc_iso(entry.get("created")) or imported_at,
        tags=(name,) if name else (),
    )


def _session_fetcher(session: WikipediaSession) -> GetJson:
    """A JSON fetcher carrying the session cookies and a descriptive agent."""

    def get_json(url: str) -> dict[str, Any]:
        try:
            return http.get_json(url, {"Cookie": session.cookie_header})
        except (OSError, ValueError) as exc:
            raise WikipediaListsError(f"reading-lists request failed: {exc}") from exc

    return get_json
