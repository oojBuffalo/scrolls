"""The pieces every fetch adapter used to copy.

Each adapter ends the same way — hash what was captured, stamp provenance,
move the item to `fetched` — and starts the same way, mapping a transport
failure onto `FetchError`. Those two shapes and the two field normalisers
live here once so an adapter holds only what is particular to its source.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, TypeVar

from scrolls.items import ScrollItem
from scrolls.sources import FetchError

T = TypeVar("T")


def fetched(
    item: ScrollItem,
    *,
    adapter: str,
    method: str,
    hashed: str | bytes,
    extra: dict[str, Any] | None = None,
    **fields: Any,
) -> ScrollItem:
    """A copy of `item` at stage `fetched`, hashed and provenance-stamped.

    Args:
        item: The detected item; never mutated.
        adapter: The adapter name recorded in provenance.
        method: The `extraction_method` recorded in provenance.
        hashed: What `content_hash` covers; text is hashed as UTF-8.
        extra: Further provenance keys, written after the standard three.
        **fields: Every other `ScrollItem` field the adapter filled in.

    Returns:
        The fetched item.
    """
    data = hashed.encode("utf-8") if isinstance(hashed, str) else hashed
    return replace(
        item,
        content_hash="sha256:" + hashlib.sha256(data).hexdigest(),
        provenance={
            "adapter": adapter,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "extraction_method": method,
            **(extra or {}),
        },
        stage="fetched",
        **fields,
    )


def request(fn: Callable[..., T], label: str, *args: Any, **kwargs: Any) -> T:
    """Call a transport function, turning its failure into `FetchError`.

    The original exception stays chained as the cause: `custody._is_gone`
    reads an HTTP status off it to tell rot from an ordinary error.

    Args:
        fn: The getter to call (`get_json`, `get_text`, `get_bytes`, ...).
        label: What was being requested, e.g. `"github API request"`.
        *args: Passed to `fn`.
        **kwargs: Passed to `fn`.

    Returns:
        Whatever `fn` returned.

    Raises:
        FetchError: `"<label> failed: <exc>"` on `OSError` or `ValueError`.
    """
    try:
        return fn(*args, **kwargs)
    except (OSError, ValueError) as exc:
        raise FetchError(f"{label} failed: {exc}") from exc


def clean(value: Any) -> str | None:
    """A non-empty trimmed string, or None."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def dedupe(values: Iterable[Any]) -> tuple[str, ...]:
    """Non-empty trimmed strings, order-preserving and deduped."""
    return tuple(dict.fromkeys(v for v in map(clean, values) if v))
