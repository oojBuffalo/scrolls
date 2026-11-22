"""GitHub fetch adapter (IDEAS.md §6, ADR 0007, ADR 0084).

Repository metadata comes from the keyless GitHub REST API; the
searchable content is the README, fetched as base64 JSON and decoded
locally so the shared transport needs no media-type negotiation. The
README is optional enrichment: repos without one still become
metadata-only scrolls, and `provenance.extraction_method` records which
path produced the item. Author-curated repo topics become `concepts` —
the first adapter to populate them, feeding the KB's concept pages.
Setting `GITHUB_TOKEN` (or `GH_TOKEN`) lifts the unauthenticated rate
limit; both raw payloads are kept in `raw_text` for rebuilds.

Issues and pull requests are a second content kind on the same source
(ADR 0084): a `/issues/<n>` or `/pull/<n>` URL detects as `owner/repo#<n>`
— a discussion thread distinct from the repo — and `fetch_item` dispatches
on the `#` in the source id (the Hugging Face one-source-many-kinds shape,
ADR 0041), keeping the repo path byte-unchanged. The issues endpoint serves
both issues and PRs, so one path covers them; the kind and state (open /
closed / merged) go to `tags`, the curated labels to `concepts`.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any, Callable

from scrolls.dates import to_utc_iso
from scrolls.items import ScrollItem
from scrolls.sources import FetchError
from scrolls.sources import discussion
from scrolls.sources import forge
from scrolls.sources import http
from scrolls.sources import urls
from scrolls.sources.common import fetched, request
from scrolls.sources.text import normalize_markdown

API_ROOT = "https://api.github.com"
WEB_ROOT = "https://github.com"
_API_VERSION = "2022-11-28"

GetJson = Callable[[str], Any]


def fetch_item(item: ScrollItem, *, get_json: GetJson | None = None) -> ScrollItem:
    """Fetch a detected GitHub repo or issue/PR thread; return it at stage 'fetched'.

    Dispatches on the source id: an `owner/repo#<n>` id is a discussion thread
    (`_fetch_issue`, ADR 0084), a plain `owner/repo` id is a repository. Raises
    FetchError when the identity is missing or the primary request fails; an
    enrichment (README, comments) only downgrades to metadata-only. The input
    item is never mutated.
    """
    get_json = get_json or _get_json
    if not item.source_id or "/" not in item.source_id:
        raise FetchError(f"cannot determine github repository for item {item.id!r}")
    if "#" in item.source_id:
        return _fetch_issue(item, get_json)

    repo_url = f"{API_ROOT}/repos/{item.source_id}"
    repo = request(get_json, "github API request", repo_url)
    if not isinstance(repo, dict):
        raise FetchError("github API returned a non-object repository response")

    # The README is optional: missing files 404 and odd payloads decode to
    # nothing, and neither should fail an otherwise-identified repo.
    try:
        readme = _decode_readme(get_json(f"{repo_url}/readme"))
    except Exception:
        readme = None

    hashed = readme or json.dumps(repo, sort_keys=True, ensure_ascii=False)
    return fetched(
        item,
        adapter="github",
        method="github-api:repo+readme" if readme else "github-api:repo",
        hashed=hashed,
        title=repo.get("full_name") or item.title,
        author=(repo.get("owner") or {}).get("login") or None,
        published_at=to_utc_iso(repo.get("created_at")) or item.published_at,
        canonical_url=repo.get("html_url"),
        raw_text=json.dumps({"repo": repo, "readme": readme}, ensure_ascii=False),
        extracted_text=readme,
        summary=repo.get("description") or None,
        concepts=tuple(repo.get("topics") or ()),
    )


def _decode_readme(payload: dict[str, Any]) -> str | None:
    if payload.get("encoding") != "base64":
        return None
    # b64decode discards the newlines GitHub chunks content with
    decoded = base64.b64decode(payload.get("content") or "").decode(
        "utf-8", errors="replace"
    )
    return decoded if decoded.strip() else None


def _fetch_issue(item: ScrollItem, get_json: GetJson) -> ScrollItem:
    """Fetch a GitHub issue or pull-request thread (ADR 0084).

    The source id is `owner/repo#<number>`. The issues endpoint serves both
    issues and PRs (a PR carries a `pull_request` object), so one GET fetches
    the thread; the conversation comments cost a second GET, taken only when
    the thread has any and degrading to body-only on failure (the HN/Discourse
    economy, ADR 0031/0054). The body is already Markdown, so there is no HTML
    to strip (Lobsters' economy, ADR 0046).
    """
    repo, _, number = item.source_id.partition("#")
    if "/" not in repo or not number.isdigit():
        raise FetchError(f"cannot determine github issue for item {item.id!r}")

    issue_url = f"{API_ROOT}/repos/{repo}/issues/{number}"
    issue = request(get_json, "github API request", issue_url)
    if not isinstance(issue, dict) or not issue.get("number"):
        raise FetchError(f"github issue not found: {item.source_id}")

    comments = (
        forge.optional_dicts(get_json, f"{issue_url}/comments?per_page=100")
        if issue.get("comments")
        else []
    )

    body = normalize_markdown(issue.get("body") or "")
    comments_text = _format_comments(comments)
    extracted = "\n\n".join(part for part in (body, comments_text) if part) or None

    raw = json.dumps({"issue": issue, "comments": comments}, ensure_ascii=False)
    hashed = extracted or raw
    method = "github-api:issue+comments" if comments_text else "github-api:issue"
    return fetched(
        item,
        adapter="github",
        method=method,
        hashed=hashed,
        title=forge.thread_title(f"{repo}#{number}", issue),
        author=(issue.get("user") or {}).get("login") or None,
        published_at=to_utc_iso(issue.get("created_at")) or item.published_at,
        canonical_url=issue.get("html_url") or item.url,
        raw_text=raw,
        extracted_text=extracted,
        summary=forge.thread_summary(
            body, issue, count_field="comments", label="GitHub"
        ),
        tags=forge.issue_tags(issue),
        concepts=forge.labels(issue.get("labels")),
        # A thread belongs to its repository, so a `github.com/<owner>/<repo>`
        # link makes the issue↔repo edge `scrolls related`/`graph` resolves to
        # the saved repo item. URLs in the body (cross-references to other
        # issues, PRs, docs) become outbound edges the way a social post's
        # body links do (ADR 0051), deduped and never self-linking the thread
        # — the shared body-link grammar (ADR 0094).
        links=urls.body_edge_links(
            f"{WEB_ROOT}/{repo}", issue.get("html_url") or "", body
        ),
    )


def _format_comments(comments: list[dict[str, Any]]) -> str:
    """The conversation as a Markdown subsection, bylined like a Lobsters thread.

    Comments without an author or body carry nothing usable and are skipped;
    the rest are bylined with the commenter the way Lobsters/Stack Exchange
    byline a reply (ADR 0046/0033). The `### Comments` subsection is assembled
    by the shared thread renderer (ADR 0093). Returns "" when nothing remains.
    """
    rendered = []
    for comment in comments:
        text = normalize_markdown(comment.get("body") or "")
        if not text:
            continue
        who = (comment.get("user") or {}).get("login")
        byline = f"Comment by {who}" if who else "Comment"
        rendered.append(discussion.Comment(byline, text))
    return discussion.format_thread(rendered, heading="Comments")


def _api_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": _API_VERSION,
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get_json(url: str) -> dict[str, Any]:
    return http.get_json(url, headers=_api_headers())
