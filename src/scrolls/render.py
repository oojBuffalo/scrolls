"""Markdown scroll rendering (IDEAS.md §2-3, §14 Pass 2).

A scroll is the durable, human- and agent-readable artifact: frontmatter
plus the extracted content, written to `scrolls/<source>/<slug>.md`.
Frontmatter lines are `key: <JSON value>` — JSON scalars, arrays, and
objects are valid YAML (YAML 1.2 is a JSON superset), so files stay
parseable by standard tooling with zero dependencies. SQLite remains the
index; scrolls can always be rebuilt from it (IDEAS.md §3).

The body is a *view* of the captured text, not a second copy of it: math
is normalized to KaTeX `$`/`$$` delimiters on the way out (see
`scrolls.mathtext`) while SQLite keeps the capture verbatim, so a
re-render never moves a `content_hash`. URLs in the `## Links` section are
written as CommonMark autolinks (`<url>`) for the same reason: 12 captured
URLs contain a `$`, one of them a `$$` that would otherwise open a display
math block, and an autolink keeps the URL exact and out of math scope.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from dataclasses import replace

from scrolls import documents
from scrolls.items import ScrollItem
from scrolls.mathtext import normalize_math
from scrolls.paths import LibraryPaths, alias_key, artifact_path, write_artifact_bytes

_FRONTMATTER_FIELDS = (
    "id",
    "source",
    "source_id",
    "url",
    "canonical_url",
    "title",
    "author",
    "published_at",
    "saved_at",
    "category",
    "domain",
    "tags",
    "concepts",
    "links",
    "media",
    "content_hash",
    "provenance",
)

_MAX_SLUG_LENGTH = 80


def render_markdown(item: ScrollItem) -> str:
    """Render one item as a Markdown scroll: frontmatter + body sections."""
    lines = ["---"]
    for name in _FRONTMATTER_FIELDS:
        value = getattr(item, name)
        if value is None or value == ():
            continue
        if name == "media":  # document text renders in the body, not here
            value = tuple(documents.frontmatter_ref(ref) for ref in value)
        if isinstance(value, tuple):
            value = list(value)
        lines.append(f"{name}: {json.dumps(value, ensure_ascii=False)}")
    lines.append("---")

    sections = [f"# {item.title or item.id}"]
    if item.summary:
        sections += ["## Summary", normalize_math(item.summary)]
    if item.extracted_text:
        sections += ["## Extracted Content", normalize_math(item.extracted_text)]
    held_documents = documents.sections(item)
    if held_documents:
        sections.append("## Documents")
        for heading, body in held_documents:
            sections += [f"### {heading}", normalize_math(body)]
    links = [f"- Source: <{item.url}>"]
    if item.canonical_url and item.canonical_url != item.url:
        links.append(f"- Canonical: <{item.canonical_url}>")
    links += [f"- <{link}>" for link in item.links]
    sections += ["## Links", "\n".join(links)]

    return "\n".join(lines) + "\n\n" + "\n\n".join(sections) + "\n"


def write_scroll(
    paths: LibraryPaths, item: ScrollItem, *, replacing_ids: tuple[str, ...] = ()
) -> ScrollItem:
    """Write the item's scroll file; return the item at stage 'rendered'.

    A stored `markdown_path` is reused so re-renders keep a stable path
    even when the title changes; otherwise the path is slugged from the
    title with an id-derived suffix on collision.
    """
    rendered, _ = _render_to_disk(
        paths, item, only_if_changed=False, replacing_ids=replacing_ids
    )
    return rendered


def refresh_scroll(paths: LibraryPaths, item: ScrollItem) -> tuple[ScrollItem, bool]:
    """Re-render the item's scroll from the store, writing only on change.

    The render is compared byte-for-byte against the file already on disk,
    so a pass over an unchanged library is a total no-op. Only the scroll
    view moves; the stored capture and its custody hashes are never touched.

    Args:
        paths: The library layout to render into.
        item: The held item, at any stage with fetched content.

    Returns:
        A tuple of the item at stage 'rendered' and True when the scroll
        file was written, False when the render matched the file on disk.
    """
    return _render_to_disk(paths, item, only_if_changed=True)


def _render_to_disk(
    paths: LibraryPaths, item: ScrollItem, *, only_if_changed: bool,
    replacing_ids: tuple[str, ...] = (),
) -> tuple[ScrollItem, bool]:
    relpath = item.markdown_path or _new_relpath(paths, item)
    if owned_by_peer(paths, item, relpath, replacing_ids):
        relpath = _new_relpath(paths, item)
    rendered = replace(item, markdown_path=relpath, stage="rendered")
    target = artifact_path(paths, relpath, "scrolls")
    # Bytes, not text mode: no newline translation on write or on compare, so
    # a CRLF in the held text survives and Windows writes what doctor expects.
    content = render_markdown(rendered).encode("utf-8")
    if only_if_changed and target.is_file() and target.read_bytes() == content:
        return rendered, False
    target.parent.mkdir(parents=True, exist_ok=True)
    write_artifact_bytes(target, content)
    return rendered, True


def _new_relpath(paths: LibraryPaths, item: ScrollItem) -> str:
    slug = slugify(item.title or "") or slugify(item.id) or "item"
    source_dir = paths.scrolls_dir / item.source
    candidate = source_dir / f"{slug}.md"
    suffix = hashlib.sha256(item.id.encode("utf-8")).hexdigest()[:8]
    attempt = 0
    while True:
        relpath = candidate.relative_to(paths.root).as_posix()
        target = artifact_path(paths, relpath, "scrolls")
        if not target.exists() and not owned_by_peer(paths, item, relpath):
            return relpath
        attempt += 1
        tail = suffix if attempt == 1 else f"{suffix}-{attempt}"
        candidate = source_dir / f"{slug}-{tail}.md"


def owned_by_peer(
    paths: LibraryPaths, item: ScrollItem, relpath: str,
    replacing_ids: tuple[str, ...] = (),
) -> bool:
    """Whether a row other than `item` (or `replacing_ids`) names this scroll.

    Paths are compared by `alias_key`, so a peer that spells the same file in
    another case still owns it.
    """
    if not paths.db_path.exists():
        return False
    key = alias_key(relpath)
    # ponytail: folds every row's path in Python, O(rows) per render. Narrow it
    # in SQL (COLLATE NOCASE for ASCII) if bulk re-render gets slow at scale.
    with sqlite3.connect(paths.db_path) as conn:
        owners = conn.execute(
            "SELECT id, markdown_path FROM items"
            " WHERE id != ? AND markdown_path IS NOT NULL",
            (item.id,),
        )
        return any(
            owner not in replacing_ids and alias_key(path) == key
            for owner, path in owners
        )


def slugify(text: str) -> str:
    """Filesystem-safe ascii slug; shared by scroll paths and KB page names."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return cleaned[:_MAX_SLUG_LENGTH].rstrip("-")
