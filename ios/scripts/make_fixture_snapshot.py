"""Write the synthetic fixture snapshot the iOS tests read (ADR 0121).

Seeds a throwaway library (never `~/.scrolls`) with a dozen obviously fake items
covering the custody shapes the app must render, then writes it with the real
exporter and a fixed `exported_at`, so re-running produces the same snapshot.

Usage:
    PYTHONPATH=src python ios/scripts/make_fixture_snapshot.py <out.scrollsnap>
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from scrolls.custody import (
    SAVED_UPSTREAM_STATUS,
    CustodyEvent,
    conflict_event,
    record_events,
)
from scrolls.items import ScrollItem, insert_item
from scrolls.paths import get_paths
from scrolls.pipeline import ensure_library
from scrolls.snapshot_export import write_snapshot

EXPORTED_AT = "2026-01-02T03:04:05+00:00"
SAVED = "2025-12-01T00:00:00+00:00"


def _item(item_id: str, **fields) -> ScrollItem:
    """Build a fixture item with sensible defaults.

    Args:
        item_id: The item id, `<source>:<rest>`.
        **fields: ScrollItem fields overriding the defaults.

    Returns:
        The item.
    """
    source = item_id.split(":")[0]
    base = dict(
        id=item_id,
        source=source,
        url=f"https://fixture.invalid/{item_id.replace(':', '/')}",
        saved_at=SAVED,
        stage="rendered",
    )
    base.update(fields)
    return ScrollItem(**base)


def fixture_items() -> list[ScrollItem]:
    """The synthetic items: two sources, every fidelity and custody shape.

    Returns:
        The items to insert, in no particular order.
    """
    report_pdf = {
        "type": "pdf",
        "url": "https://fixture.invalid/files/report.pdf",
        "path": "media/web/report.pdf",
        "text": "Fixture report. Chromodynamics is discussed on page two.",
        "text_method": "pypdf",
    }
    return [
        _item(
            "wikipedia:en:Fixture_Graph",
            source_id="en:Fixture_Graph",
            title="Fixture graph",
            author="Fixture Author",
            published_at="2024-03-04T00:00:00+00:00",
            summary="A made-up article about graphs.",
            raw_text="<html>fixture raw</html>",
            extracted_text=(
                "== Overview ==\n"
                "A fixture graph has vertices and edges.\n\n"
                "== Formula ==\n"
                "Inline math $x^2 + y^2$ and display math:\n\n"
                "$$\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}$$\n\n"
                "The price was \\$5, not math. Caf\u00e9 \u65e5\u672c\u8a9e.\n"
            ),
            content_hash="sha256:fixture-graph",
            category="reference",
            domain="mathematics",
            tags=("Fixture", "graphs"),
            concepts=("Graph Theory",),
            links=("https://fixture.invalid/see-also", "https://fixture.invalid/a$$b"),
            provenance={
                "classified_by": "rules-v1",
                "classified_basis": "curated-source",
                "classified_ruleset": "fixture",
            },
        ),
        _item(
            "wikipedia:en:Fixture_Mirror",
            source_id="en:Fixture_Mirror",
            title="Fixture graph (mirror)",
            summary="Same bytes as the fixture graph, held under another id.",
            extracted_text="A fixture graph has vertices and edges.",
            content_hash="sha256:fixture-graph",
            category="reference",
            tags=("fixture",),
            concepts=("Graph Theory",),
        ),
        _item(
            "wikipedia:en:Fixture_Drifted",
            source_id="en:Fixture_Drifted",
            title="Fixture drifted article",
            extracted_text="== History ==\nThis page changed after it was saved.\n",
            content_hash="sha256:fixture-drifted",
            category="reference",
            tags=("Fixture",),
        ),
        _item(
            "wikipedia:en:Fixture_Rotted",
            source_id="en:Fixture_Rotted",
            title="Fixture rotted article",
            extracted_text="The live page is gone.",
            content_hash="sha256:fixture-rotted",
            category="reference",
        ),
        _item(
            "x:1001",
            source_id="1001",
            title="Fixture post about templates",
            author="@fixture",
            summary="A post with \"quoted\" words & C++ punctuation.",
            stage="fetched",
            tags=("fixture", "social"),
            concepts=("Templates",),
            category=None,
        ),
        _item(
            "x:1002",
            source_id="1002",
            title="Fixture post held in full",
            author="@fixture",
            extracted_text="A short post held in full, with an open conflict.",
            content_hash="sha256:fixture-x-1002",
            stage="fetched",
            category="social",
            tags=("social",),
        ),
        _item(
            "x:1003",
            source_id="1003",
            title="Fixture post, bookmark removed upstream",
            author="@fixture",
            extracted_text="Verified once, then the bookmark was seen upstream again.",
            content_hash="sha256:fixture-x-1003",
            stage="fetched",
            category="social",
            media=(
                {"type": "image", "url": "https://fixture.invalid/img/1.png"},
                {
                    "type": "image",
                    "url": "https://fixture.invalid/img/2.png",
                    "path": "media/x/2.png",
                },
            ),
        ),
        _item(
            "x:1004",
            source_id="1004",
            url="https://fixture.invalid/x/1004",
            stage="detected",
        ),
        _item(
            "x:1005",
            source_id="1005",
            title="Fixture post with an error verdict",
            extracted_text="The last re-check failed with a network error.",
            content_hash="sha256:fixture-x-1005",
            stage="fetched",
            category="social",
        ),
        _item(
            "x:1006",
            source_id="1006",
            title="Fixture verified post",
            extracted_text="Re-checked and unchanged.",
            content_hash="sha256:fixture-x-1006",
            stage="fetched",
            category="social",
        ),
        _item(
            "x:1007",
            source_id="1007",
            title="Fixture thread with an attached document",
            extracted_text="See the attached report.",
            content_hash="sha256:fixture-x-1007",
            stage="fetched",
            category="paper",
            media=(report_pdf,),
        ),
        _item(
            "x:1008",
            source_id="1008",
            title="Fixture summary-only post",
            summary="Only a summary survives of this one.",
            stage="fetched",
            category="social",
            saved_at="2025-12-02T00:00:00+00:00",
        ),
    ]


def fixture_events() -> list[CustodyEvent]:
    """The ledger rows: every verify verdict, a conflict, and a membership row.

    Returns:
        The events in append order.
    """

    def day(n: int) -> str:
        return f"2025-12-{n:02d}T12:00:00+00:00"

    return [
        CustodyEvent(
            "wikipedia:en:Fixture_Drifted", day(10), "unchanged",
            "sha256:fixture-drifted", "sha256:fixture-drifted",
        ),
        CustodyEvent(
            "wikipedia:en:Fixture_Drifted", day(11), "drifted",
            "sha256:fixture-drifted", "sha256:fixture-drifted-v2",
        ),
        CustodyEvent(
            "wikipedia:en:Fixture_Rotted", day(11), "rotted",
            "sha256:fixture-rotted", None, "HTTP 404",
        ),
        CustodyEvent(
            "x:1005", day(12), "error", "sha256:fixture-x-1005", None, "timed out",
        ),
        CustodyEvent(
            "x:1006", day(12), "unchanged", "sha256:fixture-x-1006", "sha256:fixture-x-1006",
        ),
        CustodyEvent(
            "x:1002", day(12), "unchanged", "sha256:fixture-x-1002", "sha256:fixture-x-1002",
        ),
        conflict_event(
            "x:1002", held_hash="sha256:fixture-x-1002",
            incoming_hash="sha256:fixture-x-1002-peer", now=day(13),
        ),
        CustodyEvent(
            "x:1003", day(12), "unchanged", "sha256:fixture-x-1003", "sha256:fixture-x-1003",
        ),
        CustodyEvent(
            "x:1003", day(14), SAVED_UPSTREAM_STATUS, None, None, "x/bookmarks",
        ),
    ]


def build(dest: Path) -> dict:
    """Seed a temporary library and write its snapshot.

    Args:
        dest: Where to write the snapshot.

    Returns:
        The exporter's summary.
    """
    with tempfile.TemporaryDirectory(prefix="scrolls-fixture-") as tmp:
        paths = get_paths(Path(tmp) / "library")  # explicit root: never ~/.scrolls
        ensure_library(paths)
        for item in fixture_items():
            insert_item(paths.db_path, item)
        record_events(paths.db_path, fixture_events())
        return write_snapshot(paths, dest, exported_at=EXPORTED_AT)


def main(argv: list[str] | None = None) -> int:
    """Write the fixture snapshot named on the command line.

    Args:
        argv: Arguments; defaults to `sys.argv[1:]`.

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="snapshot file to write")
    args = parser.parse_args(argv)
    summary = build(args.out)
    print(f"wrote {summary['path']}: {summary['items']} items, {summary['events']} events")
    return 0


if __name__ == "__main__":
    sys.exit(main())
