"""The small helpers the scholarly-metadata adapters used to copy.

Crossref, DataCite, Zenodo, the CSL content-negotiation fallback, bioRxiv,
PubMed, and the RFC Editor all describe a work the same way: an HTML/JATS
abstract reduced to plain text, an author byline cut to a readable head, and
a few list/whitespace guards over loosely-typed JSON. They live here once so
each adapter holds only the field mapping that is particular to its source.
"""

from __future__ import annotations

import html
import re
from typing import Any

from scrolls.sources.common import clean

# Papers in some fields carry hundreds of authors (genomics and consortium
# preprints, biomedical work, DataCite creator lists); the `author` field is a
# display string, so a long list is truncated to a readable head + "et al." —
# the Crossref rule (ADR 0037), shared with PubMed and bioRxiv (ADR 0065).
MAX_AUTHORS = 10

_TAG_RE = re.compile(r"<[^>]+>")
_LEAD_LABEL_RE = re.compile(r"^\s*(abstract|summary)\b[:.\s]*", re.IGNORECASE)


def plain_text(value: Any) -> str | None:
    """A string reduced to plain text: tags stripped, entities unescaped.

    Crossref's JATS cleaning (ADR 0037), which DataCite, Zenodo and the CSL
    fallback mirror (ADR 0045). Tags become a space so block boundaries
    don't glue words together; whitespace collapses, and the space an
    *inline* tag leaves before following punctuation is removed, so
    `propose <i>node2vec</i>, a` reads `node2vec, a`.

    Args:
        value: The raw JATS/HTML/plain field; anything but a string is None.

    Returns:
        The cleaned text, or None when absent or empty.
    """
    if not isinstance(value, str):
        return None
    text = html.unescape(_TAG_RE.sub(" ", value))
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?)])", r"\1", text)
    return text or None


def abstract_text(value: Any) -> str | None:
    """`plain_text` with a leading "Abstract"/"Summary" label dropped.

    Crossref and CSL abstracts arrive as JATS, often led by a
    `<jats:title>Abstract</jats:title>` that survives tag stripping as a label.

    Args:
        value: The raw abstract field.

    Returns:
        The cleaned abstract, or None when absent or empty.
    """
    text = plain_text(value)
    if text is None:
        return None
    return _LEAD_LABEL_RE.sub("", text, count=1).strip() or None


def join_authors(names: list[str]) -> str | None:
    """Join author display names, truncating past `MAX_AUTHORS` with "et al.".

    Args:
        names: Already-formatted, non-empty names, in order.

    Returns:
        The comma-joined byline, or None when there are no names.
    """
    if not names:
        return None
    if len(names) > MAX_AUTHORS:
        names = names[:MAX_AUTHORS] + ["et al."]
    return ", ".join(names)


def str_list(value: Any) -> list[str]:
    """Non-empty trimmed strings from a list-valued field, in order."""
    if not isinstance(value, list):
        return []
    return [s for s in (clean(v) for v in value) if s]


def as_list(value: Any) -> list[Any]:
    """`value` when it is a list, else an empty list."""
    return value if isinstance(value, list) else []


def clean_text(value: Any) -> str | None:
    """A whitespace-collapsed string, or None for absent/whitespace-only text."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    return text or None
