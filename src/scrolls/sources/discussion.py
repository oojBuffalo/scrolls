"""Shared rendering for discussion-thread adapters (ADR 0093).

Every source that fetches a conversation folds it into `extracted_text` as
the same Markdown subsection: a `### <heading>` header over one `#### <byline>`
block per contribution. That shape is shared by a dozen adapters — the four
code hosts' issue/PR threads (github/gitlab/gitea/bitbucket, ADR 0084-0087),
the link aggregators (lobsters/lemmy/piefed, ADR 0046/0052/0053), Stack
Exchange answers (ADR 0033), Discourse replies (ADR 0054), and the Fediverse
posts (mastodon/misskey/bluesky, ADR 0048/0049/0051).

What legitimately differs between them is which contributions to skip, how to
byline them (a comment, an answer with its score, a reply with its likes), how
to extract their text (Markdown, HTML, `cooked` posts), the order, and the
heading word. What does *not* differ is the assembly — the `####` block, the
blank-line join, the `### <heading>` wrapper, and the "" returned when nothing
survives. That assembly was copied into each adapter; this module owns it so
the per-source choices stay the adapter's and the rendering stays one contract.

An adapter does its source-specific work, produces the `Comment(byline, body)`
list it has already decided on, and calls `format_thread`. The result drops in
to `extracted_text` with a plain truthy join, the same as before.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from scrolls.items import ScrollItem
from scrolls.sources import FetchError
from scrolls.sources.common import clean

_TITLE_SNIPPET = 100

__all__ = [
    "Comment",
    "body",
    "engagement",
    "format_thread",
    "image_alts",
    "plural",
    "split_source_id",
    "title",
]


@dataclass(frozen=True)
class Comment:
    """One rendered contribution: a `byline` heading and its `body` text.

    `byline` is the source's already-composed attribution line (`Comment by
    alice`, `Accepted answer by ev (score 9)`, `Reply by bob (3 likes)`); it
    becomes the block's `#### ` heading. `body` is the already-extracted,
    plain-text content; an empty one is dropped by `format_thread`.
    """

    byline: str
    body: str


def format_thread(comments: Iterable[Comment], *, heading: str) -> str:
    """Assemble bylined contributions into a `### {heading}` Markdown subsection.

    Each comment becomes a `#### {byline}\n\n{body}` block, the body stripped so
    callers need not; a comment whose body is empty after stripping is dropped
    (the deleted/media-only contribution an adapter forwarded rather than
    pre-filtering). Surviving blocks are joined with a blank line under the
    `### {heading}` header, or "" is returned when none remain — so a caller
    folds the result into `extracted_text` with a plain truthy join.
    """
    blocks = [
        f"#### {comment.byline}\n\n{body}"
        for comment in comments
        if (body := comment.body.strip())
    ]
    if not blocks:
        return ""
    return f"### {heading}\n\n" + "\n\n".join(blocks)


def split_source_id(item: ScrollItem, label: str) -> tuple[str, str]:
    """A `<host>/<id>` source id split into its two halves.

    The host (or Bluesky actor) is a single dotted hostname, handle, or DID,
    and the id an opaque token (a Mastodon snowflake, a GoToSocial ULID, a
    Misskey `aid`, an all-digits Lemmy/Discourse id) with no slash of its own,
    so one rsplit on the last slash is exact — Mastodon's rule (ADR 0049),
    followed by Misskey, Lemmy and Discourse (ADR 0051, 0052, 0054).

    Args:
        item: The detected item whose `source_id` is split.
        label: What the id names, for the error: `"mastodon post"`,
            `"discourse topic"`, ...

    Returns:
        The `(host, id)` pair.

    Raises:
        FetchError: When the source id is missing or lacks either half.
    """
    source_id = item.source_id or ""
    if "/" not in source_id:
        raise FetchError(f"cannot determine {label} for item {item.id!r}")
    host, ident = source_id.rsplit("/", 1)
    if not host or not ident:
        raise FetchError(f"cannot determine {label} for item {item.id!r}")
    return host, ident


def plural(count: int, singular: str, plural: str | None = None) -> str:
    """`singular` for a count of one, else `plural` (default: `singular` + "s")."""
    if count == 1:
        return singular
    return plural if plural is not None else singular + "s"


def engagement(label: str, *pairs: tuple[Any, ...]) -> str | None:
    """The metadata-only summary a post with no prose falls back to.

    A link or image post has nothing of its own to summarize, so its honest
    summary is the engagement status the platform itself shows. A count the
    API did not report is shown as 0, but when *none* were reported there is
    nothing honest to say and the summary is None (the honestly-empty posture,
    ADR 0004).

    Args:
        label: The sentence lead, e.g. `"Lobsters discussion"`.
        *pairs: One `(count, singular)` or `(count, singular, plural)` tuple
            per figure, in display order; `count` may be None.

    Returns:
        `"<label>: 3 points, 1 comment."`, or None when every count is None.
    """
    if all(count is None for count, *_ in pairs):
        return None
    parts = []
    for count, *nouns in pairs:
        n = 0 if count is None else count
        parts.append(f"{n} {plural(n, *nouns)}")
    return f"{label}: {', '.join(parts)}."


def image_alts(media: tuple) -> str:
    """A post's image alt texts joined, so an image-only post is searchable by content."""
    alts = [ref["alt"] for ref in media if isinstance(ref, dict) and ref.get("alt")]
    return "\n\n".join(alts)


def body(text: str | None, warning: Any, media: tuple) -> str | None:
    """A Fediverse post's searchable body: content warning, post text, else image alts.

    A content warning (Mastodon's `spoiler_text`, ADR 0049; Misskey's `cw`)
    leads the body so the text it hides stays honest and searchable; a post
    with no text of its own falls back to its images' alt text (Bluesky's
    image-only rule, ADR 0048).

    Args:
        text: The post's already-normalised text, or None.
        warning: The raw content-warning value; anything but a non-blank
            string is ignored.
        media: The post's media refs, whose alt texts are the fallback.

    Returns:
        The joined body, or None when there is nothing at all.
    """
    cw = clean(warning)
    parts = [f"CW: {cw}" if cw else None, text or image_alts(media)]
    return "\n\n".join(p for p in parts if p) or None


def title(name: str | None, platform: str, lead: str | None) -> str:
    """A searchable title for a titleless social post: byline plus its lead line.

    Social posts have no title field, so one is synthesized the way a feed UI
    labels a post: the author name and the opening of the text. That keeps it
    searchable and gives the scroll file a meaningful slug. An image- or
    link-only post (no text) falls back to a bare byline.

    Args:
        name: The author's display name, or None for "someone".
        platform: The network's name, for the textless fallback.
        lead: The opening of the post text (Bluesky passes all of it,
            Mastodon and Misskey their first paragraph); falsy when textless.

    Returns:
        `"<name>: <lead, collapsed and capped>"` or `"Post by <name> on <platform>"`.
    """
    name = name or "someone"
    if not lead:
        return f"Post by {name} on {platform}"
    snippet = " ".join(lead.split())
    if len(snippet) > _TITLE_SNIPPET:
        snippet = snippet[:_TITLE_SNIPPET].rstrip() + "…"
    return f"{name}: {snippet}"
