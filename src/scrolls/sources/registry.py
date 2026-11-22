"""The pieces the package-registry adapters used to copy between them.

npm, PyPI, crates.io, Packagist, RubyGems, Go, Maven, NuGet, Hackage, Hex
and pub.dev each turn one registry document into a scroll the same way:
the declared URLs become deduped `links` (the canonical page dropped, the
repository normalised so `scrolls related` can join a package to the
github repo it ships from), two of them pull a README out of a capped
tarball, and the two XML registries match elements by local name. Those
shapes live here once; each adapter keeps its own candidate lists, member
regexes and URL derivation.
"""

from __future__ import annotations

import io
import re
import tarfile
import xml.etree.ElementTree as ET
from typing import Any, Callable, Iterable

from scrolls.sources.common import clean

# The published tarball carries the README when the registry's metadata
# doesn't (true for high-traffic npm packages — express, react — whose
# top-level `readme` is empty, and for every crate: the crates.io JSON has
# no README at all). Cap the download so a package that bundles large files
# degrades to metadata-only instead of buffering tens of MB (ADR 0035).
MAX_TARBALL_BYTES = 8 * 1024 * 1024


def dedupe_links(
    candidates: Iterable[Any], canonical: str | None, *, strip: bool = True
) -> tuple[str, ...]:
    """Declared URLs as deduped http(s) links, the canonical page dropped.

    Each candidate is trimmed (unless `strip` is off); anything that is not
    an http(s) URL is skipped, as is the registry's own page (`canonical`)
    and any repeat. Trailing-slash variants collapse to the first spelling
    seen.

    Args:
        candidates: Candidate URLs in link order; `None`s and blanks are
            skipped.
        canonical: The scroll's canonical URL, never repeated as a link.
        strip: Trim each candidate. Maven, NuGet and Hackage pass False:
            their candidates already went through `clean_repo`, and a
            space left behind by the `.git` fold stays in the link.

    Returns:
        The surviving links in candidate order.
    """
    canonical_key = (canonical or "").rstrip("/")
    seen: set[str] = set()
    links: list[str] = []
    for url in candidates:
        url = url or ""
        if strip:
            url = url.strip()
        if not url.lower().startswith(("http://", "https://")):
            continue
        key = url.rstrip("/")
        if key == canonical_key or key in seen:
            continue
        seen.add(key)
        links.append(url)
    return tuple(links)


def repo_url(value: Any) -> str | None:
    """A repository URL with `git+` and `.git` dropped, or None.

    Registries store the author's git URL verbatim — usually a clean https
    URL, sometimes with a `git+` prefix or a trailing `.git` (Composer's
    often has one; Hex's link values are usually already clean, so the fold
    is defensive there). Folding both is what lets `detect_source` read a
    clean `owner/repo` off it; it is the one rule crates, Packagist,
    RubyGems, Hex and pub call directly, and `clean_repo` applies it for
    Maven, NuGet and Hackage (ADR 0035, 0036, 0040, 0089). npm keeps its own
    `_repo_url`. No scheme check: the caller's `dedupe_links` trims and keeps
    http(s) only.

    Args:
        value: The raw URL; anything but a non-blank string yields None.

    Returns:
        The folded URL, or None when nothing is left.
    """
    url = clean(value)
    if not url:
        return None
    if url.startswith("git+"):
        url = url[len("git+"):]
    if url.endswith(".git"):
        url = url[: -len(".git")]
    return url or None


def clean_repo(value: Any) -> str | None:
    """`repo_url`, but None unless the result is an http(s) URL.

    For the adapters (Maven, NuGet, Hackage) that check the scheme here
    and never re-trim afterwards (`dedupe_links(..., strip=False)`).

    Args:
        value: The raw URL; anything but a non-blank string yields None.

    Returns:
        The normalised http(s) URL, or None.
    """
    url = repo_url(value)
    if url is None or not url.lower().startswith(("http://", "https://")):
        return None
    return url


def readme_from_tarball(
    url: str,
    get_bytes: Callable[..., bytes],
    root_re: str,
    max_bytes: int = MAX_TARBALL_BYTES,
) -> str | None:
    """The root README extracted from a gzipped package tarball, or None.

    The download is capped and every failure mode — an oversized or
    unreachable download, a corrupt archive, no root README — degrades to
    None so the scroll is metadata-only rather than broken (the
    graceful-degradation rule, ADR 0002).

    Args:
        url: The tarball URL.
        get_bytes: The capped getter, called as `get_bytes(url, max_bytes=...)`.
        root_re: Full-match pattern for a member path at the package root
            (`package/[^/]+` for npm, `[^/]+/[^/]+` for a `.crate`), so a
            nested `docs/README` never masks the real one.
        max_bytes: The download cap.

    Returns:
        The README text, trimmed, or None.
    """
    try:
        blob = get_bytes(url, max_bytes=max_bytes)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
            member = _pick_readme_member(archive.getmembers(), root_re)
            if member is None:
                return None
            extracted = archive.extractfile(member)
            if extracted is None:
                return None
            text = extracted.read().decode("utf-8", errors="replace")
    except (OSError, ValueError, tarfile.TarError, EOFError):
        return None
    return clean(text)


def _pick_readme_member(
    members: list[tarfile.TarInfo], root_re: str
) -> tarfile.TarInfo | None:
    """The best root README among tar members, `.md` first.

    Among candidates a Markdown README wins, then a `.markdown`, then
    anything else, ties broken by path for determinism.
    """
    candidates = [
        m
        for m in members
        if m.isfile() and re.fullmatch(root_re, m.name)
        and m.name.rsplit("/", 1)[1].lower().startswith("readme")
    ]
    if not candidates:
        return None

    def rank(member: tarfile.TarInfo) -> tuple[int, str]:
        lower = member.name.lower()
        ext = 0 if lower.endswith(".md") else 1 if lower.endswith(".markdown") else 2
        return ext, member.name

    return min(candidates, key=rank)


def local_name(tag: str) -> str:
    """An element tag's local name, stripped of any `{namespace}` prefix."""
    return tag.rsplit("}", 1)[-1]


def find_child(parent: ET.Element, name: str) -> ET.Element | None:
    """The first direct child with the given local name, or None."""
    for child in parent:
        if local_name(child.tag) == name:
            return child
    return None


def child_text(parent: ET.Element, name: str) -> str | None:
    """A child element's trimmed text, or None if absent/empty."""
    child = find_child(parent, name)
    if child is None or child.text is None:
        return None
    return child.text.strip() or None
