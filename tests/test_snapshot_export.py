"""The phone snapshot (ADR 0121): format, parity with the CLI, and atomic writes.

The heart of this file is parity. The snapshot stores custody columns the phone
never re-derives, so each one is checked against what `scrolls list`, `facets`,
and `search` print for the same library, and FTS search over the snapshot (the
contract's `MATCH` + `bm25` SQL) is checked against `scrolls search`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pytest

from scrolls import snapshot_export
from scrolls.cli import main
from scrolls.custody import (
    SAVED_UPSTREAM_STATUS,
    CustodyEvent,
    conflict_event,
    record_events,
    resolution_event,
)
from scrolls.db import SCHEMA_VERSION
from scrolls.doctor import run_doctor
from scrolls.items import ScrollItem, get_fidelity, insert_item
from scrolls.maintain import custody_snapshot
from scrolls.paths import get_paths
from scrolls.render import render_markdown
from scrolls.snapshot_export import (
    SNAPSHOT_APPLICATION_ID,
    SNAPSHOT_FORMAT_VERSION,
    SnapshotError,
    is_snapshot,
    write_snapshot,
)

STAMP = "2026-01-02T03:04:05+00:00"
SAVED = "2026-06-12T00:00:00+00:00"
GENERATOR = Path(__file__).resolve().parent.parent / "ios/scripts/make_fixture_snapshot.py"
FIXTURE = (
    Path(__file__).resolve().parent.parent
    / "ios/ScrollsCore/Tests/ScrollsCoreTests/Fixtures/fixture.scrollsnap"
)


def _item(item_id: str, **fields) -> ScrollItem:
    base = dict(
        id=item_id,
        source=item_id.split(":")[0],
        url=f"https://example.com/{item_id.replace(':', '/')}",
        saved_at=SAVED,
        stage="fetched",
    )
    base.update(fields)
    return ScrollItem(**base)


def _seed(db: Path) -> list[ScrollItem]:
    """A library covering every custody shape the snapshot stores."""
    pdf_ref = {
        "type": "pdf",
        "url": "https://example.com/report.pdf",
        "path": "media/web/report.pdf",
        "text": "quantum chromodynamics on the lattice",
        "text_method": "pypdf",
    }
    items = [
        _item(
            "wikipedia:en:Graph",
            source_id="en:Graph",
            title="Graph theory",
            author="Ada Author",
            published_at="2024-03-04T00:00:00+00:00",
            canonical_url="https://en.wikipedia.org/wiki/Graph_theory",
            domain="mathematics",
            summary="Graphs model pairwise relations.",
            raw_text="<html>raw</html>",
            extracted_text="A graph has vertices. Euler: $$e^{i\\pi}+1=0$$ and $x^2$ "
            "cost \\$5. caf\u00e9 \u65e5\u672c\u8a9e.",
            content_hash="sha256:same",
            category="reference",
            tags=("MIT", "python"),
            concepts=("Graph Theory", "graph-theory"),
            links=("https://example.com/a$$b", "https://example.com/c"),
            provenance={
                "classified_by": "rules-v1",
                "classified_basis": "curated-source",
                "classified_ruleset": "abc",
            },
            stage="rendered",
            saved_at="2026-06-10T00:00:00+00:00",
        ),
        _item(
            "web:mirror",
            title="Graph theory mirror",
            extracted_text="The same bytes under another id.",
            content_hash="sha256:same",
            category="reference",
            tags=("mit",),
            concepts=("Graph Theory",),
        ),
        _item(
            "x:partial",
            source_id="1",
            title="A post about templates",
            summary="C++ \"templates\" & AND OR things",
            tags=("Python",),
            category=None,
        ),
        _item("x:reference", source_id="2", stage="detected", url="https://x.com/2"),
        _item("x:reference2", source_id="3", stage="detected", url="https://x.com/3"),
        _item(
            "web:held-pdf",
            title="Lattice report",
            author="Rae Reporter",
            published_at="2025-01-02T03:04:05+00:00",
            canonical_url="https://example.com/canonical/report",
            domain="physics",
            extracted_text="A report with an attached document.",
            content_hash="sha256:pdf",
            category="paper",
            media=(pdf_ref, "https://example.com/legacy.png", {"url": "https://e.com/i.png"}),
            concepts=("Lattice",),
        ),
        _item(
            "web:drifted",
            title="Drifted page graph",
            extracted_text="graph graph graph content",
            content_hash="sha256:d",
            category="blog",
        ),
        _item(
            "web:rotted",
            title="Rotted page",
            extracted_text="gone",
            content_hash="sha256:r",
        ),
        _item(
            "web:error",
            title="Error page",
            extracted_text="oops",
            content_hash="sha256:e",
        ),
        _item(
            "web:verified",
            title="Verified page",
            extracted_text="graph unchanged",
            content_hash="sha256:v",
        ),
        _item(
            "web:conflicted",
            title="Conflicted page",
            extracted_text="verified, then a peer disagreed",
            content_hash="sha256:c",
        ),
        _item(
            "web:member",
            title="Membership page",
            extracted_text="drifted, then a membership row",
            content_hash="sha256:m",
        ),
        _item(
            "web:resolved",
            title="Resolved page",
            extracted_text="conflict resolved",
            content_hash="sha256:z",
        ),
        _item("web:same-time-b", title="Tie b", extracted_text="tie", saved_at=SAVED),
        _item("web:same-time-a", title="Tie a", extracted_text="tie", saved_at=SAVED),
    ]
    for item in items:
        assert insert_item(db, item)
    t = lambda n: f"2026-07-0{n}T00:00:00+00:00"  # noqa: E731
    record_events(
        db,
        [
            CustodyEvent("web:drifted", t(1), "unchanged", "sha256:d", "sha256:d"),
            CustodyEvent("web:drifted", t(2), "drifted", "sha256:d", "sha256:d2"),
            CustodyEvent("web:rotted", t(1), "rotted", "sha256:r", None, "404 gone"),
            CustodyEvent("web:error", t(1), "error", "sha256:e", None, "timeout"),
            CustodyEvent("web:verified", t(1), "unchanged", "sha256:v", "sha256:v"),
            CustodyEvent("web:conflicted", t(1), "unchanged", "sha256:c", "sha256:c"),
            conflict_event(
                "web:conflicted", held_hash="sha256:c", incoming_hash="sha256:other", now=t(2)
            ),
            CustodyEvent("web:member", t(1), "drifted", "sha256:m", "sha256:m2"),
            CustodyEvent(
                "web:member", t(2), SAVED_UPSTREAM_STATUS, None, None, "x/bookmarks"
            ),
            conflict_event(
                "web:resolved", held_hash="sha256:z", incoming_hash="sha256:zz", now=t(1)
            ),
            resolution_event(
                "web:resolved", held_hash="sha256:z", incoming_hash="sha256:zz", now=t(2)
            ),
        ],
    )
    return items


@pytest.fixture
def library(scrolls_home):
    """A seeded library; returns its paths."""
    main(["init"])
    paths = get_paths()
    _seed(paths.db_path)
    return paths


@pytest.fixture
def scrolls_home(monkeypatch, tmp_path):
    root = tmp_path / "scrolls-home"
    monkeypatch.setenv("SCROLLS_HOME", str(root))
    return root


@pytest.fixture
def snap(library, tmp_path):
    """The seeded library written as a snapshot; returns an open connection."""
    dest = tmp_path / "out" / "lib.scrollsnap"
    dest.parent.mkdir()
    write_snapshot(library, dest, exported_at=STAMP)
    conn = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


def _cli(capsys, *argv):
    capsys.readouterr()
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _json(capsys, *argv):
    code, out, err = _cli(capsys, *argv)
    assert code == 0, err
    return json.loads(out)


# --- schema ---------------------------------------------------------------

# (name, declared type, notnull) per `PRAGMA table_info`. A WITHOUT ROWID primary
# key is reported NOT NULL; a rowid table's TEXT/INTEGER primary key (`items.id`,
# `events.seq`) is not, so those two read 0.
EXPECTED_COLUMNS = {
    "meta": [("key", "TEXT", 1), ("value", "TEXT", 1)],
    "items": [
        ("id", "TEXT", 0),
        ("source", "TEXT", 1),
        ("source_id", "TEXT", 0),
        ("url", "TEXT", 1),
        ("canonical_url", "TEXT", 0),
        ("title", "TEXT", 0),
        ("author", "TEXT", 0),
        ("published_at", "TEXT", 0),
        ("saved_at", "TEXT", 1),
        ("summary", "TEXT", 0),
        ("extracted_text", "TEXT", 0),
        ("document_text", "TEXT", 0),
        ("category", "TEXT", 0),
        ("domain", "TEXT", 0),
        ("tags", "TEXT", 1),
        ("concepts", "TEXT", 1),
        ("media", "TEXT", 1),
        ("link_count", "INTEGER", 1),
        ("content_hash", "TEXT", 0),
        ("provenance", "TEXT", 0),
        ("stage", "TEXT", 1),
        ("fidelity", "TEXT", 1),
        ("drift", "TEXT", 1),
        ("last_checked", "TEXT", 0),
        ("conflict", "INTEGER", 1),
        ("method", "TEXT", 1),
        ("content_duplicate", "INTEGER", 1),
        ("scroll", "TEXT", 1),
    ],
    "tags": [("tag", "TEXT", 1), ("display", "TEXT", 1)],
    "item_tags": [("tag", "TEXT", 1), ("item_id", "TEXT", 1)],
    "concepts": [("slug", "TEXT", 1), ("display", "TEXT", 1)],
    "item_concepts": [("slug", "TEXT", 1), ("item_id", "TEXT", 1)],
    "events": [
        ("seq", "INTEGER", 0),
        ("item_id", "TEXT", 1),
        ("checked_at", "TEXT", 1),
        ("status", "TEXT", 1),
        ("prior_hash", "TEXT", 0),
        ("observed_hash", "TEXT", 0),
        ("detail", "TEXT", 0),
    ],
}


def test_constants_match_the_contract():
    assert SNAPSHOT_FORMAT_VERSION == 1
    assert SNAPSHOT_APPLICATION_ID == 1396920908 == int.from_bytes(b"SCRL", "big")


def test_pragmas_and_journal_mode(snap):
    assert snap.execute("PRAGMA application_id").fetchone()[0] == 1396920908
    assert snap.execute("PRAGMA user_version").fetchone()[0] == SNAPSHOT_FORMAT_VERSION
    assert snap.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


@pytest.mark.parametrize("table", sorted(EXPECTED_COLUMNS))
def test_table_columns(snap, table):
    got = [
        (row["name"], row["type"], row["notnull"])
        for row in snap.execute(f"PRAGMA table_info({table})")
    ]
    assert got == EXPECTED_COLUMNS[table]


def test_primary_keys_and_without_rowid(snap):
    pks = {
        table: [r["name"] for r in snap.execute(f"PRAGMA table_info({table})") if r["pk"]]
        for table in EXPECTED_COLUMNS
    }
    assert pks == {
        "meta": ["key"],
        "items": ["id"],
        "tags": ["tag"],
        "item_tags": ["tag", "item_id"],
        "concepts": ["slug"],
        "item_concepts": ["slug", "item_id"],
        "events": ["seq"],
    }
    sql = {
        row["name"]: row["sql"]
        for row in snap.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
    }
    for table in ("meta", "tags", "item_tags", "concepts", "item_concepts"):
        assert "WITHOUT ROWID" in sql[table]
    assert "WITHOUT ROWID" not in sql["items"]
    assert "WITHOUT ROWID" not in sql["events"]


def test_indexes(snap):
    def columns(index):
        return [r["name"] for r in snap.execute(f"PRAGMA index_info({index})")]

    assert columns("items_saved") == ["saved_at", "id"]
    assert columns("items_source") == ["source"]
    assert columns("events_item") == ["item_id", "seq"]


def test_fts_columns_and_content_table(snap):
    names = [r["name"] for r in snap.execute("PRAGMA table_info(items_fts)")]
    assert names == ["title", "summary", "extracted_text", "document_text"]
    sql = snap.execute("SELECT sql FROM sqlite_master WHERE name='items_fts'").fetchone()[0]
    assert "content='items'" in sql
    assert snap.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'").fetchone()[0] == 0
    # the index was built, not left empty
    assert snap.execute(
        "SELECT COUNT(*) FROM items_fts WHERE items_fts MATCH '\"chromodynamics\"'"
    ).fetchone()[0] == 1


def test_meta_keys_are_text_and_well_formed(snap, capsys):
    meta = {r["key"]: r["value"] for r in snap.execute("SELECT key, value FROM meta")}
    assert set(meta) == {
        "kind", "format_version", "generator", "library_schema_version", "exported_at",
        "item_count", "event_count", "omits", "custody", "headline", "by_source",
    }
    assert all(isinstance(v, str) for v in meta.values())
    assert meta["kind"] == "view"
    assert meta["format_version"] == "1"
    assert re.fullmatch(r"scrolls \S+", meta["generator"])
    assert meta["library_schema_version"] == str(SCHEMA_VERSION)
    assert meta["exported_at"] == STAMP
    assert meta["item_count"] == str(snap.execute("SELECT COUNT(*) FROM items").fetchone()[0])
    assert meta["event_count"] == str(snap.execute("SELECT COUNT(*) FROM events").fetchone()[0])
    assert json.loads(meta["omits"]) == ["raw_text", "links", "media_files"]
    # custody, headline, and by_source are exactly what `scrolls status` prints
    status = _json(capsys, "status")
    assert json.loads(meta["custody"]) == status["custody"]
    assert meta["headline"] == status["headline"]
    assert json.loads(meta["by_source"]) == status["by_source"]


def test_library_schema_version_is_the_stored_one(library, tmp_path):
    older = SCHEMA_VERSION - 1
    conn = sqlite3.connect(library.db_path)
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(older),))
    conn.commit()
    conn.close()
    dest = tmp_path / "old.scrollsnap"
    write_snapshot(library, dest, exported_at=STAMP)
    conn = sqlite3.connect(dest)
    stored = conn.execute("SELECT value FROM meta WHERE key='library_schema_version'")
    assert stored.fetchone()[0] == str(older)
    conn.close()


def test_library_without_a_schema_stamp_is_refused(library, tmp_path):
    conn = sqlite3.connect(library.db_path)
    conn.execute("DELETE FROM meta WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    dest = tmp_path / "x.scrollsnap"
    with pytest.raises(SnapshotError, match="schema version"):
        write_snapshot(library, dest, exported_at=STAMP)
    assert not dest.exists()


def test_default_exported_at_is_utc_seconds(library, tmp_path):
    summary = write_snapshot(library, tmp_path / "a.scrollsnap")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", summary["exported_at"])


# --- parity with list / facets / search ----------------------------------------


def test_items_are_in_list_order_with_matching_custody(snap, library, capsys):
    listed = _json(capsys, "list")
    rows = snap.execute("SELECT * FROM items ORDER BY rowid").fetchall()
    assert [r["id"] for r in rows] == [row["id"] for row in listed]
    for row, listed_row in zip(rows, listed):
        assert row["fidelity"] == listed_row["fidelity"], row["id"]
        assert row["drift"] == listed_row["drift"], row["id"]
        assert row["last_checked"] == listed_row["last_checked"], row["id"]
        assert row["source"] == listed_row["source"]
        assert row["title"] == listed_row["title"]
        assert row["category"] == listed_row["category"]
        assert row["stage"] == listed_row["stage"]
        assert row["saved_at"] == listed_row["saved_at"]


SCALAR_COLUMNS = (
    "id", "source", "source_id", "url", "canonical_url", "title", "author",
    "published_at", "saved_at", "summary", "extracted_text", "category", "domain",
    "content_hash", "stage",
)


def test_every_scalar_column_is_the_items_own_value(snap, library):
    from scrolls.items import list_items

    items = {item.id: item for item in list_items(library.db_path)}
    rows = {r["id"]: r for r in snap.execute("SELECT * FROM items")}
    assert set(rows) == set(items)
    for item_id, item in items.items():
        for column in SCALAR_COLUMNS:
            assert rows[item_id][column] == getattr(item, column), (item_id, column)
        assert rows[item_id]["link_count"] == len(item.links), item_id
    # the seed exercises every column, so a swapped or shifted column cannot hide
    for column in SCALAR_COLUMNS:
        values = [rows[i][column] for i in rows if rows[i][column] is not None]
        assert values, f"seed never sets {column}"
        assert len(set(values)) > 1 or column == "stage", column
    # distinct values per column: a column mapped from another one would differ
    graph = rows["wikipedia:en:Graph"]
    assert graph["author"] == "Ada Author"
    assert graph["published_at"] == "2024-03-04T00:00:00+00:00"
    assert graph["canonical_url"] == "https://en.wikipedia.org/wiki/Graph_theory"
    assert graph["domain"] == "mathematics"
    assert graph["source_id"] == "en:Graph"


def test_seeded_custody_values_cover_every_shape(snap):
    drift = {r["id"]: r["drift"] for r in snap.execute("SELECT id, drift FROM items")}
    assert drift["web:drifted"] == "drifted"
    assert drift["web:rotted"] == "rotted"
    assert drift["web:error"] == "error"
    assert drift["web:verified"] == "verified"
    assert drift["x:reference"] == "unverified"
    # newest ledger row is a conflict / membership row: the verify axis wins
    assert drift["web:conflicted"] == "verified"
    assert drift["web:member"] == "drifted"
    last = {r["id"]: r["last_checked"] for r in snap.execute("SELECT id, last_checked FROM items")}
    assert last["web:conflicted"] == "2026-07-01T00:00:00+00:00"
    assert last["web:member"] == "2026-07-01T00:00:00+00:00"
    assert last["web:resolved"] is None
    fidelity = {r["id"]: r["fidelity"] for r in snap.execute("SELECT id, fidelity FROM items")}
    assert {"full", "partial", "reference"} <= set(fidelity.values())


def test_conflict_flag_matches_doctor(snap, library):
    report = run_doctor(library)
    open_ids = {event["id"] for event in report["custody"]["conflicts"]["events"]}
    assert open_ids == {"web:conflicted"}
    flagged = {r["id"] for r in snap.execute("SELECT id FROM items WHERE conflict = 1")}
    assert flagged == open_ids


def _ranked(entries):
    return sorted(entries, key=lambda e: (-e["count"], e["value"]))


def test_facet_groupings_match_facets(snap, capsys):
    facets = _json(capsys, "facets", "--limit", "1000")["facets"]

    def counts(sql, with_slug=False):
        entries = []
        for r in snap.execute(sql):
            entry = {"value": r[0], "count": r[1]}
            if with_slug:
                entry["slug"] = r[2]
            entries.append(entry)
        return _ranked(entries)

    assert counts("SELECT source, COUNT(*) FROM items GROUP BY source") == facets["sources"]
    assert counts(
        "SELECT COALESCE(category, ''), COUNT(*) FROM items GROUP BY category"
    ) == facets["categories"]
    assert counts(
        "SELECT t.display, COUNT(*) FROM item_tags it JOIN tags t ON t.tag = it.tag "
        "GROUP BY t.tag"
    ) == facets["tags"]
    assert counts(
        "SELECT c.display, COUNT(*), c.slug FROM item_concepts ic "
        "JOIN concepts c ON c.slug = ic.slug GROUP BY c.slug",
        with_slug=True,
    ) == facets["concepts"]
    assert counts("SELECT fidelity, COUNT(*) FROM items GROUP BY fidelity") == facets["fidelity"]
    assert counts("SELECT drift, COUNT(*) FROM items GROUP BY drift") == facets["drift"]
    assert counts("SELECT method, COUNT(*) FROM items GROUP BY method") == facets["method"]
    assert counts(
        "SELECT CASE content_duplicate WHEN 1 THEN 'duplicate' ELSE 'unique' END, COUNT(*) "
        "FROM items GROUP BY content_duplicate"
    ) == facets["content-duplicate"]


def test_tags_are_grouped_case_insensitively(snap):
    assert [tuple(r) for r in snap.execute("SELECT tag, display FROM tags ORDER BY tag")] == [
        ("mit", "MIT"),
        ("python", "Python"),
    ]
    members = {
        r[0]: r[1].split(",")
        for r in snap.execute(
            "SELECT tag, group_concat(item_id) FROM (SELECT * FROM item_tags ORDER BY item_id) "
            "GROUP BY tag"
        )
    }
    assert members["mit"] == ["web:mirror", "wikipedia:en:Graph"]
    assert [tuple(r) for r in snap.execute("SELECT slug, display FROM concepts ORDER BY slug")] == [
        ("graph-theory", "Graph Theory"),
        ("lattice", "Lattice"),
    ]


def test_content_duplicate_and_method(snap):
    dup = {r["id"] for r in snap.execute("SELECT id FROM items WHERE content_duplicate = 1")}
    assert dup == {"wikipedia:en:Graph", "web:mirror"}
    methods = {r["id"]: r["method"] for r in snap.execute("SELECT id, method FROM items")}
    assert methods["wikipedia:en:Graph"] == "rules-v1"
    assert methods["web:held-pdf"] == "user-set"
    assert methods["x:partial"] == "unclassified"


def test_filter_parity_with_list(snap, capsys):
    """The contract's filter SQL selects the ids `scrolls list <filter>` selects."""
    cases = [
        (("--source", "web"), "source = ?", ("web",)),
        (("--category", "reference"), "category = ?", ("reference",)),
        (("--category", ""), "category IS NULL", ()),
        (("--fidelity", "reference"), "fidelity = ?", ("reference",)),
        (("--drift", "drifted"), "drift = ?", ("drifted",)),
        (("--drift", "unverified"), "drift = ?", ("unverified",)),
        (("--content-duplicate",), "content_duplicate = 1", ()),
    ]
    for argv, clause, params in cases:
        expected = [row["id"] for row in _json(capsys, "list", *argv)]
        got = [
            r[0]
            for r in snap.execute(
                f"SELECT id FROM items WHERE {clause} ORDER BY saved_at, id", params
            )
        ]
        assert got == expected, argv
    # tag (lowercased key) and concept (slug) filters
    for tag in ("MIT", "python"):
        expected = [row["id"] for row in _json(capsys, "list", "--tag", tag)]
        got = [
            r[0]
            for r in snap.execute(
                "SELECT i.id FROM items i JOIN item_tags t ON t.item_id = i.id "
                "WHERE t.tag = ? ORDER BY i.saved_at, i.id",
                (tag.lower(),),
            )
        ]
        assert got == expected
    expected = [row["id"] for row in _json(capsys, "list", "--concept", "Graph Theory")]
    got = [
        r[0]
        for r in snap.execute(
            "SELECT i.id FROM items i JOIN item_concepts c ON c.item_id = i.id "
            "WHERE c.slug = ? ORDER BY i.saved_at, i.id",
            ("graph-theory",),
        )
    ]
    assert got == expected


_COLUMN_BAND = {
    "title": "strong",
    "summary": "moderate",
    "extracted_text": "weak",
    "document_text": "weak",
}


def _tokens(query):
    return [f'"{t.replace(chr(34), "")}"' for t in query.split() if t.replace('"', "")]


def _snap_search(snap, query):
    tokens = _tokens(query)
    rows = snap.execute(
        "SELECT items.id AS id, items_fts.rowid AS rowid, "
        "bm25(items_fts, 5.0, 2.0, 1.0, 1.0) AS score "
        "FROM items_fts JOIN items ON items.rowid = items_fts.rowid "
        "WHERE items_fts MATCH ? "
        "ORDER BY bm25(items_fts, 5.0, 2.0, 1.0, 1.0), items.id",
        (" ".join(tokens),),
    ).fetchall()
    any_token = " OR ".join(tokens)
    out = []
    for row in rows:
        strength = "weak"
        for column in ("title", "summary", "extracted_text", "document_text"):
            hit = snap.execute(
                "SELECT 1 FROM items_fts WHERE items_fts MATCH ? AND rowid = ?",
                (f"{column} : ({any_token})", row["rowid"]),
            ).fetchone()
            if hit:
                strength = _COLUMN_BAND[column]
                break
        out.append((row["id"], round(row["score"], 9), strength))
    return out


@pytest.mark.parametrize(
    "query",
    [
        "graph",
        "graphs",
        "chromodynamics",  # only in a held document's text
        "lattice report",
        "caf\u00e9",
        "\u65e5\u672c\u8a9e",
        '"templates" C++',  # stray quotes and punctuation
        "AND OR",
        'C++ "templates" &',
        "x^2",
        "e^{i\\pi}",
        "tie",
        "graph theory mirror",
        "zzznothingmatches",
    ],
)
def test_search_parity(snap, capsys, query):
    code, out, err = _cli(capsys, "search", query, "--limit", "1000")
    assert code == 0, err
    hits = json.loads(out)
    ranked = [(h["id"], round(h["score"], 9), h["match_strength"]) for h in hits]
    assert ranked == _snap_search(snap, query)


def test_search_parity_has_real_hits_including_a_document_hit(snap):
    assert [r[0] for r in _snap_search(snap, "chromodynamics")] == ["web:held-pdf"]
    assert len(_snap_search(snap, "graph")) >= 3


def test_search_with_no_tokens_is_detectable(snap):
    assert _tokens('"" "') == []


# --- scroll, media, links ----------------------------------------------------


def test_scroll_is_byte_exact_render_markdown(snap, library):
    from scrolls.items import list_items

    for item in list_items(library.db_path):
        row = snap.execute("SELECT scroll FROM items WHERE id = ?", (item.id,)).fetchone()
        assert row["scroll"].encode("utf-8") == render_markdown(item).encode("utf-8"), item.id


def test_stored_text_is_raw_library_text(snap, library):
    row = snap.execute("SELECT * FROM items WHERE id = 'wikipedia:en:Graph'").fetchone()
    assert "$$e^{i\\pi}+1=0$$" in row["extracted_text"]  # not normalized
    assert "\\$5" in row["extracted_text"]
    assert "caf\u00e9 \u65e5\u672c\u8a9e" in row["extracted_text"]
    doc = snap.execute("SELECT document_text FROM items WHERE id = 'web:held-pdf'").fetchone()
    assert doc[0] == "quantum chromodynamics on the lattice"
    assert snap.execute(
        "SELECT document_text FROM items WHERE id = 'x:partial'"
    ).fetchone()[0] is None


def test_media_json_has_no_text_and_normalizes_legacy_refs(snap):
    media = json.loads(
        snap.execute("SELECT media FROM items WHERE id = 'web:held-pdf'").fetchone()[0]
    )
    assert media == [
        {
            "type": "pdf",
            "url": "https://example.com/report.pdf",
            "path": "media/web/report.pdf",
            "text_method": "pypdf",
        },
        {"url": "https://example.com/legacy.png"},
        {"url": "https://e.com/i.png"},
    ]
    assert all("text" not in ref for ref in media)
    assert json.loads(snap.execute("SELECT media FROM items WHERE id='x:partial'").fetchone()[0]) == []


def test_link_count_and_json_columns(snap):
    row = snap.execute("SELECT * FROM items WHERE id = 'wikipedia:en:Graph'").fetchone()
    assert row["link_count"] == 2
    assert json.loads(row["tags"]) == ["MIT", "python"]
    assert json.loads(row["concepts"]) == ["Graph Theory", "graph-theory"]
    assert json.loads(row["provenance"])["classified_by"] == "rules-v1"
    assert snap.execute(
        "SELECT provenance FROM items WHERE id = 'x:partial'"
    ).fetchone()[0] is None
    assert snap.execute("SELECT COUNT(*) FROM items WHERE link_count > 0").fetchone()[0] == 1


def test_fidelity_uses_the_library_rule(snap, library):
    from scrolls.items import list_items

    stored = {r["id"]: r["fidelity"] for r in snap.execute("SELECT id, fidelity FROM items")}
    assert stored == {i.id: get_fidelity(i) for i in list_items(library.db_path)}


# --- events -------------------------------------------------------------------


def test_events_are_the_whole_ledger_in_library_order(snap, library):
    conn = sqlite3.connect(library.db_path)
    ledger = conn.execute(
        "SELECT item_id, checked_at, status, prior_hash, observed_hash, detail "
        "FROM custody_events ORDER BY id"
    ).fetchall()
    conn.close()
    got = snap.execute(
        "SELECT seq, item_id, checked_at, status, prior_hash, observed_hash, detail "
        "FROM events ORDER BY seq"
    ).fetchall()
    assert [r["seq"] for r in got] == list(range(1, len(ledger) + 1))
    assert [tuple(r)[1:] for r in got] == ledger
    # every axis travels
    assert {r["status"] for r in got} >= {
        "unchanged", "drifted", "rotted", "error", "conflict", "resolved", SAVED_UPSTREAM_STATUS,
    }
    assert {r["detail"] for r in got if r["status"] == SAVED_UPSTREAM_STATUS} == {"x/bookmarks"}


def test_events_of_a_removed_item_are_not_exported(library, tmp_path):
    """The ledger travels for held items only, like `export events` and doctor."""
    from scrolls.items import delete_item

    assert delete_item(library.db_path, "web:member")
    conn = sqlite3.connect(library.db_path)
    ledger = conn.execute(
        "SELECT item_id, checked_at, status, prior_hash, observed_hash, detail "
        "FROM custody_events ORDER BY id"
    ).fetchall()
    conn.close()
    assert any(row[0] == "web:member" for row in ledger)  # the orphan rows remain
    dest = tmp_path / "lib.scrollsnap"
    summary = write_snapshot(library, dest, exported_at=STAMP)
    conn = sqlite3.connect(dest)
    got = conn.execute(
        "SELECT seq, item_id, checked_at, status, prior_hash, observed_hash, detail "
        "FROM events ORDER BY seq"
    ).fetchall()
    event_count = conn.execute("SELECT value FROM meta WHERE key='event_count'").fetchone()[0]
    conn.close()
    held = [row for row in ledger if row[0] != "web:member"]
    assert [row[1:] for row in got] == held
    assert [row[0] for row in got] == list(range(1, len(held) + 1))
    assert event_count == str(len(held)) == str(summary["events"])


# --- the library is never written ---------------------------------------------


def _tree_state(root: Path):
    return {
        str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_export_never_writes_the_library(library, tmp_path):
    before = _tree_state(library.root)
    write_snapshot(library, tmp_path / "lib.scrollsnap", exported_at=STAMP)
    assert _tree_state(library.root) == before


def test_cli_export_leaves_the_library_unchanged(library, tmp_path, capsys):
    before = _tree_state(library.root)
    code, _, err = _cli(capsys, "export", "snapshot", str(tmp_path / "lib.scrollsnap"))
    assert code == 0, err
    assert _tree_state(library.root) == before


# --- one consistent read ---------------------------------------------------------


def _append_drift(db_path: Path) -> None:
    record_events(
        db_path,
        [CustodyEvent("web:verified", "2026-08-01T00:00:00+00:00", "drifted", "sha256:v", "sha256:v2")],
    )


def test_export_retries_a_changed_wal_before_reading_the_copy(library, tmp_path, monkeypatch):
    import shutil

    writer = sqlite3.connect(library.db_path)
    copies = []
    original = shutil.copyfile

    def race(source, dest):
        result = original(source, dest)
        if source == library.db_path.resolve():
            if not copies:
                _append_drift(library.db_path)
            copies.append(dest)
        return result

    try:
        writer.execute("PRAGMA journal_mode=WAL")
        monkeypatch.setattr(shutil, "copyfile", race)
        target = tmp_path / "phone.scrollsnap"
        write_snapshot(library, target, exported_at=STAMP)
        assert len(copies) == 2 and all(not path.exists() for path in copies)
        result = sqlite3.connect(target)
        try:
            assert result.execute(
                "SELECT drift FROM items WHERE id='web:verified'"
            ).fetchone() == ("drifted",)
        finally:
            result.close()
    finally:
        writer.close()


def test_a_write_during_the_read_is_not_baked_into_a_mixed_file(
    library, tmp_path, monkeypatch
):
    """A custody write landing mid-export must not leave drift and ledger disagreeing."""
    real = snapshot_export.events_for_items
    calls = []

    def racing(db_path, item_ids, **kwargs):
        if not calls:
            _append_drift(db_path)  # a `verify` lands between two library reads
        calls.append(1)
        return real(db_path, item_ids, **kwargs)

    monkeypatch.setattr(snapshot_export, "events_for_items", racing)
    dest = tmp_path / "lib.scrollsnap"
    write_snapshot(library, dest, exported_at=STAMP)
    assert len(calls) == 2  # the first read was seen to be stale and was redone
    conn = sqlite3.connect(dest)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT drift, last_checked FROM items WHERE id='web:verified'").fetchone()
    top = conn.execute(
        "SELECT status, checked_at FROM events WHERE item_id='web:verified' "
        "ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    custody = json.loads(conn.execute("SELECT value FROM meta WHERE key='custody'").fetchone()[0])
    conn.close()
    assert (row["drift"], row["last_checked"]) == ("drifted", top["checked_at"])
    assert top["status"] == "drifted"
    assert custody == custody_snapshot(run_doctor(library))


def test_a_library_that_never_settles_is_refused_and_keeps_the_old_snapshot(
    library, tmp_path, monkeypatch
):
    dest = tmp_path / "lib.scrollsnap"
    write_snapshot(library, dest, exported_at=STAMP)
    original = dest.read_bytes()
    real = snapshot_export.events_for_items

    def always_racing(db_path, item_ids, **kwargs):
        _append_drift(db_path)
        return real(db_path, item_ids, **kwargs)

    monkeypatch.setattr(snapshot_export, "events_for_items", always_racing)
    with pytest.raises(SnapshotError, match="changed while"):
        write_snapshot(library, dest, exported_at="2027-01-01T00:00:00+00:00")
    assert dest.read_bytes() == original
    assert _listing(tmp_path) == ["lib.scrollsnap", "scrolls-home"]


# --- atomicity and the overwrite rule --------------------------------------------


def _listing(directory: Path):
    return sorted(p.name for p in directory.iterdir())


@pytest.mark.parametrize("existing", [False, True])
def test_export_preserves_a_file_that_arrives_during_the_build(
    library, tmp_path, monkeypatch, existing
):
    dest = tmp_path / "lib.scrollsnap"
    if existing:
        write_snapshot(library, dest, exported_at=STAMP)
    build = snapshot_export._build

    def late_arrival(*args):
        build(*args)
        dest.write_text("notes saved while the export was running")

    monkeypatch.setattr(snapshot_export, "_build", late_arrival)
    with pytest.raises(SnapshotError, match="changed|overwrite"):
        write_snapshot(library, dest)
    assert dest.read_text() == "notes saved while the export was running"
    assert _listing(tmp_path) == ["lib.scrollsnap", "scrolls-home"]


@pytest.mark.parametrize("in_place", [False, True])
def test_export_preserves_a_newer_valid_snapshot(library, tmp_path, monkeypatch, in_place):
    dest = tmp_path / "lib.scrollsnap"
    replacement = tmp_path / "new.scrollsnap"
    write_snapshot(library, dest, exported_at="2020-01-01T00:00:00+00:00")
    write_snapshot(library, replacement, exported_at="2028-01-01T00:00:00+00:00")
    newer = replacement.read_bytes()
    build = snapshot_export._build

    def another_export(*args):
        build(*args)
        if in_place:
            dest.write_bytes(newer)
            replacement.unlink()
        else:
            replacement.replace(dest)

    monkeypatch.setattr(snapshot_export, "_build", another_export)
    with pytest.raises(SnapshotError, match="changed during export"):
        write_snapshot(library, dest, exported_at=STAMP)
    assert dest.read_bytes() == newer and is_snapshot(dest)
    assert _listing(tmp_path) == ["lib.scrollsnap", "scrolls-home"]


def test_no_leftovers_beside_the_snapshot(library, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    write_snapshot(library, out / "lib.scrollsnap", exported_at=STAMP)
    assert _listing(out) == ["lib.scrollsnap"]


def test_replaces_an_existing_snapshot(library, tmp_path):
    dest = tmp_path / "lib.scrollsnap"
    write_snapshot(library, dest, exported_at="2020-01-01T00:00:00+00:00")
    summary = write_snapshot(library, dest, exported_at=STAMP)
    conn = sqlite3.connect(dest)
    assert conn.execute("SELECT value FROM meta WHERE key='exported_at'").fetchone()[0] == STAMP
    conn.close()
    assert summary["bytes"] == dest.stat().st_size
    assert _listing(tmp_path) == ["lib.scrollsnap", "scrolls-home"]


@pytest.mark.parametrize(
    "make",
    [
        lambda p: p.write_text("precious notes\n"),
        lambda p: p.write_bytes(b""),
        lambda p: p.write_bytes(b"SQLite format 3\x00" + b"\x00" * 200),  # app id 0
        lambda p: sqlite3.connect(p).executescript("CREATE TABLE t (x); PRAGMA application_id=7;"),
    ],
    ids=["text", "empty", "sqlite-no-app-id", "sqlite-other-app-id"],
)
def test_refuses_a_file_that_is_not_a_snapshot(library, tmp_path, make):
    dest = tmp_path / "keep.scrollsnap"
    make(dest)
    original = dest.read_bytes()
    with pytest.raises(SnapshotError, match="not a Scrolls snapshot"):
        write_snapshot(library, dest, exported_at=STAMP)
    assert dest.read_bytes() == original
    assert _listing(tmp_path) == ["keep.scrollsnap", "scrolls-home"]


def test_refuses_the_library_database_itself(library):
    before = hashlib.sha256(library.db_path.read_bytes()).hexdigest()
    with pytest.raises(SnapshotError):
        write_snapshot(library, library.db_path)
    assert hashlib.sha256(library.db_path.read_bytes()).hexdigest() == before


def test_refuses_a_directory(library, tmp_path):
    with pytest.raises(SnapshotError, match="directory"):
        write_snapshot(library, tmp_path)


def test_missing_parent_directory_is_an_error_and_is_not_created(library, tmp_path):
    dest = tmp_path / "nope" / "lib.scrollsnap"
    with pytest.raises(SnapshotError, match="parent directory"):
        write_snapshot(library, dest)
    assert not (tmp_path / "nope").exists()


def test_failed_build_cleans_up_and_keeps_the_old_snapshot(library, tmp_path, monkeypatch):
    dest = tmp_path / "lib.scrollsnap"
    write_snapshot(library, dest, exported_at=STAMP)
    original = dest.read_bytes()

    def boom(tmp, data, exported_at):
        tmp.write_bytes(b"half written")
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(snapshot_export, "_build", boom)
    with pytest.raises(RuntimeError):
        write_snapshot(library, dest, exported_at=STAMP)
    assert dest.read_bytes() == original
    assert _listing(tmp_path) == ["lib.scrollsnap", "scrolls-home"]


def test_uninitialised_library_is_refused_and_creates_nothing(scrolls_home, tmp_path):
    paths = get_paths()
    assert not paths.db_path.exists()
    dest = tmp_path / "empty.scrollsnap"
    with pytest.raises(SnapshotError, match="no library"):
        write_snapshot(paths, dest, exported_at=STAMP)
    assert not dest.exists()
    assert not paths.db_path.exists()  # the export did not create a library


def test_wrong_root_does_not_replace_a_good_snapshot(library, tmp_path, monkeypatch, capsys):
    dest = tmp_path / "lib.scrollsnap"
    write_snapshot(library, dest, exported_at=STAMP)
    original = dest.read_bytes()
    monkeypatch.setenv("SCROLLS_HOME", str(tmp_path / "typo-or-unmounted"))
    code, out, err = _cli(capsys, "export", "snapshot", str(dest))
    assert code == 1 and out == ""
    assert "no library" in json.loads(err)["error"]
    assert dest.read_bytes() == original


def test_symlinked_destination_is_updated_through_the_link(library, tmp_path):
    real_dir = tmp_path / "sync"
    link_dir = tmp_path / "other"
    real_dir.mkdir()
    link_dir.mkdir()
    real = real_dir / "real.scrollsnap"
    write_snapshot(library, real, exported_at="2020-01-01T00:00:00+00:00")
    link = link_dir / "latest.scrollsnap"
    link.symlink_to(real)
    write_snapshot(library, link, exported_at=STAMP)
    assert link.is_symlink() and link.resolve() == real.resolve()
    conn = sqlite3.connect(real)
    assert conn.execute("SELECT value FROM meta WHERE key='exported_at'").fetchone()[0] == STAMP
    conn.close()
    assert _listing(link_dir) == ["latest.scrollsnap"]
    assert _listing(real_dir) == ["real.scrollsnap"]


@pytest.mark.parametrize("existing", [False, True])
def test_changed_link_does_not_publish_to_the_old_target(library, tmp_path, monkeypatch, existing):
    original = tmp_path / "old.scrollsnap"
    if existing:
        write_snapshot(library, original, exported_at=STAMP)
        before = original.read_bytes()
    latest = tmp_path / "latest.scrollsnap"
    latest.symlink_to(original)
    other = tmp_path / "notes.txt"
    other.write_text("user notes")
    build = snapshot_export._build

    def reroute(*args):
        build(*args)
        latest.unlink()
        latest.symlink_to(other)

    monkeypatch.setattr(snapshot_export, "_build", reroute)
    with pytest.raises(SnapshotError, match="changed during export"):
        write_snapshot(library, latest)
    assert latest.resolve() == other.resolve() and other.read_text() == "user notes"
    if existing:
        assert original.read_bytes() == before
    else:
        assert not original.exists()
    assert not list(tmp_path.glob(".scrollsnap-*.tmp*"))


def test_dangling_symlink_destination_is_created_at_its_target(library, tmp_path):
    target = tmp_path / "target.scrollsnap"
    link = tmp_path / "latest.scrollsnap"
    link.symlink_to(target)
    write_snapshot(library, link, exported_at=STAMP)
    assert link.is_symlink() and is_snapshot(target)


def test_symlink_to_a_foreign_file_is_refused(library, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("precious")
    link = tmp_path / "latest.scrollsnap"
    link.symlink_to(notes)
    with pytest.raises(SnapshotError, match="not a Scrolls snapshot"):
        write_snapshot(library, link, exported_at=STAMP)
    assert notes.read_text() == "precious" and link.is_symlink()


def test_a_long_valid_destination_name_works(library, tmp_path):
    dest = tmp_path / ("a" * 239 + ".scrollsnap")
    assert len(dest.name.encode()) == 250
    write_snapshot(library, dest, exported_at=STAMP)
    assert is_snapshot(dest)
    assert _listing(tmp_path) == sorted([dest.name, "scrolls-home"])


def test_empty_initialised_library(scrolls_home, tmp_path):
    main(["init"])
    summary = write_snapshot(get_paths(), tmp_path / "e.scrollsnap", exported_at=STAMP)
    assert summary["items"] == 0


def test_summary_shape(library, tmp_path):
    dest = tmp_path / "lib.scrollsnap"
    summary = write_snapshot(library, dest, exported_at=STAMP)
    assert summary == {
        "path": str(dest),
        "format_version": SNAPSHOT_FORMAT_VERSION,
        "items": 15,
        "events": 11,
        "bytes": dest.stat().st_size,
        "exported_at": STAMP,
    }


# --- CLI ----------------------------------------------------------------------


def test_cli_success_summary(library, tmp_path, capsys):
    dest = tmp_path / "cli.scrollsnap"
    code, out, err = _cli(capsys, "export", "snapshot", str(dest))
    assert code == 0 and err == ""
    summary = json.loads(out)
    assert set(summary) == {"path", "format_version", "items", "events", "bytes", "exported_at"}
    assert summary["path"] == str(dest)
    assert summary["format_version"] == 1
    assert summary["items"] == 15
    assert summary["bytes"] == dest.stat().st_size


def test_cli_error_envelope_for_missing_parent(library, tmp_path, capsys):
    code, out, err = _cli(capsys, "export", "snapshot", str(tmp_path / "nope" / "x.scrollsnap"))
    assert code == 1 and out == ""
    assert "parent directory" in json.loads(err)["error"]


def test_cli_error_envelope_for_foreign_file(library, tmp_path, capsys):
    dest = tmp_path / "notes.txt"
    dest.write_text("mine")
    code, out, err = _cli(capsys, "export", "snapshot", str(dest))
    assert code == 1 and out == ""
    assert "not a Scrolls snapshot" in json.loads(err)["error"]
    assert dest.read_text() == "mine"


# --- the committed fixture ------------------------------------------------------


def _load_fixture_generator():
    spec = importlib.util.spec_from_file_location("make_fixture_snapshot", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _logical_content(path: Path) -> dict:
    """Schema, meta (minus the generator version), and every table's rows."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        content = {
            "pragmas": (
                conn.execute("PRAGMA application_id").fetchone()[0],
                conn.execute("PRAGMA user_version").fetchone()[0],
            ),
            "schema": conn.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
            ).fetchall(),
            "meta": conn.execute(
                "SELECT key, value FROM meta WHERE key != 'generator' ORDER BY key"
            ).fetchall(),
        }
        for table, order in (
            ("items", "rowid"),
            ("events", "seq"),
            ("tags", "tag"),
            ("item_tags", "tag, item_id"),
            ("concepts", "slug"),
            ("item_concepts", "slug, item_id"),
        ):
            content[table] = conn.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()
        return content
    finally:
        conn.close()


def test_committed_fixture_is_what_the_generator_writes_today(tmp_path):
    """The Swift tests read this file; it must not go stale behind the exporter."""
    assert FIXTURE.exists(), (
        "the committed fixture snapshot is missing: generate it with "
        f"`PYTHONPATH=src python ios/scripts/make_fixture_snapshot.py {FIXTURE}`"
    )
    fresh = tmp_path / "fresh.scrollsnap"
    _load_fixture_generator().build(fresh)
    assert _logical_content(FIXTURE) == _logical_content(fresh), (
        "the exporter changed: regenerate the fixture with "
        f"`PYTHONPATH=src python ios/scripts/make_fixture_snapshot.py {FIXTURE}`"
    )
    assert _logical_content(FIXTURE)["pragmas"] == (
        SNAPSHOT_APPLICATION_ID,
        SNAPSHOT_FORMAT_VERSION,
    )


def test_the_phone_capture_file_imports_as_bookmarks() -> None:
    """The bookmark file the iOS capture queue writes is one `import bookmarks` reads.

    The golden file is asserted byte-for-byte against `BookmarkFile.render` by
    the Swift suite (`CrossLanguageTests`), so this pins the phone's real output.
    """
    golden = FIXTURE.parent / "captures-golden.html"
    if not golden.exists():
        pytest.skip("the Swift capture golden is not in this checkout")
    from scrolls.bookmarks import load_bookmark_export

    items, stats = load_bookmark_export(golden)

    assert stats["bookmarks"] == 2 and stats["ignored"] == {"not_http": 0, "no_url": 0}
    by_url = {item.url: item for item in items}
    first = by_url["https://example.com/a?x=1&y=2"]
    assert first.title == 'Ampersands & <angles> "quoted"'
    assert first.summary == "A note with <b>markup</b>"
    assert first.tags == ("phone", "to read")
    assert first.saved_at == "2026-05-28T20:26:40+00:00"
    assert first.stage == "detected"
    wiki = by_url["https://en.wikipedia.org/wiki/SQLite"]
    assert wiki.id == "wikipedia:en:SQLite"


def test_cli_refuses_a_missing_current_ledger_and_preserves_previous_export(library, tmp_path, capsys):
    dest = tmp_path / "lib.scrollsnap"
    write_snapshot(library, dest, exported_at=STAMP)
    before = dest.read_bytes()
    conn = sqlite3.connect(library.db_path)
    with conn:
        conn.execute("DROP TABLE custody_events")
    conn.close()

    code, out, err = _cli(capsys, "export", "snapshot", str(dest))

    assert code == 1 and not out
    assert "custody_events" in json.loads(err)["error"]
    assert dest.read_bytes() == before
