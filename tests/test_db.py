"""Tests for the SQLite index bootstrap and migrations (IDEAS.md §3).

v1 pinned the `meta` table with a schema version; v2 adds the `items`
table (Pass 2 storage); v3 the FTS index; v4 the `subscriptions` table
(feed sync, ADR 0017); v5 its HTTP cache validator columns (ADR 0019);
v6 the `concept_summaries` table (LLM concept engine, ADR 0025); v7 the
`custody_events` ledger (drift detection, ADR 0098); v8 the `item_archive`
prior-content store (accept-incoming reconcile, ADR 0106).
`init_db` must bring both fresh and older databases to SCHEMA_VERSION.
"""

import sqlite3

import pytest

from scrolls.db import MIGRATIONS, SCHEMA_VERSION, init_db, preview_db, read_schema_version


def _table_columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def test_init_db_creates_file_with_schema_version(tmp_path):
    db_path = tmp_path / "db.sqlite"
    init_db(db_path)
    assert db_path.exists()
    assert read_schema_version(db_path) == SCHEMA_VERSION


def test_init_db_is_idempotent(tmp_path):
    db_path = tmp_path / "db.sqlite"
    init_db(db_path)
    init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION


def test_init_db_creates_items_table(tmp_path):
    db_path = tmp_path / "db.sqlite"
    init_db(db_path)
    assert {"id", "source", "source_id", "url", "saved_at", "stage"} <= _table_columns(
        db_path, "items"
    )


def test_init_db_creates_subscriptions_table(tmp_path):
    db_path = tmp_path / "db.sqlite"
    init_db(db_path)
    assert {
        "id",
        "feed_url",
        "title",
        "added_at",
        "last_synced_at",
        "etag",
        "last_modified",
    } <= _table_columns(db_path, "subscriptions")


def test_init_db_creates_concept_summaries_table(tmp_path):
    db_path = tmp_path / "db.sqlite"
    init_db(db_path)
    assert {
        "slug",
        "display",
        "summary",
        "members_hash",
        "engine",
        "model",
        "generated_at",
    } <= _table_columns(db_path, "concept_summaries")


def test_init_db_creates_item_archive_table(tmp_path):
    db_path = tmp_path / "db.sqlite"
    init_db(db_path)
    assert {
        "id",
        "item_id",
        "archived_at",
        "prior_hash",
        "superseded_by",
        "snapshot",
    } <= _table_columns(db_path, "item_archive")


def test_init_db_migrates_v7_database(tmp_path):
    """A pre-archive library gains item_archive without losing custody events."""
    db_path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for version in (1, 2, 3, 4, 5, 6, 7):
            for statement in MIGRATIONS[version]:
                conn.execute(statement)
        conn.execute(
            "INSERT INTO custody_events (item_id, checked_at, status, prior_hash, "
            "observed_hash, detail) VALUES ('web:a', '2026-06-22T00:00:00+00:00', "
            "'conflict', 'h', 'h2', 'import conflict')"
        )
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '7')")
    conn.close()

    init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION
    assert "snapshot" in _table_columns(db_path, "item_archive")
    conn = sqlite3.connect(db_path)
    try:
        # the existing ledger row survives the migration untouched
        count = conn.execute("SELECT COUNT(*) FROM custody_events").fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_init_db_migrates_v5_database(tmp_path):
    """A pre-summaries library gains the concept_summaries table (ADR 0025)."""
    db_path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for version in (1, 2, 3, 4, 5):
            for statement in MIGRATIONS[version]:
                conn.execute(statement)
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '5')")
    conn.close()

    init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION
    assert "members_hash" in _table_columns(db_path, "concept_summaries")
    assert "id" in _table_columns(db_path, "items")


def test_init_db_migrates_v4_database(tmp_path):
    """A pre-caching library's subscriptions table gains the validator columns."""
    db_path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for version in (1, 2, 3, 4):
            for statement in MIGRATIONS[version]:
                conn.execute(statement)
        conn.execute(
            "INSERT INTO subscriptions (id, feed_url, added_at) VALUES ('abc', 'https://e.com/f', '2026-06-12')"
        )
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '4')")
    conn.close()

    init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION
    assert {"etag", "last_modified"} <= _table_columns(db_path, "subscriptions")
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT etag, last_modified FROM subscriptions").fetchone()
    conn.close()
    assert row == (None, None)  # existing rows survive with empty validators


def test_init_db_migrates_v3_database(tmp_path):
    """A pre-subscriptions library gains the table without losing anything."""
    db_path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for version in (1, 2, 3):
            for statement in MIGRATIONS[version]:
                conn.execute(statement)
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '3')")
    conn.close()

    init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION
    assert "feed_url" in _table_columns(db_path, "subscriptions")
    assert "id" in _table_columns(db_path, "items")


def test_init_db_migrates_v1_database(tmp_path):
    db_path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '1')")
    conn.close()

    init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION
    assert "id" in _table_columns(db_path, "items")


def test_preview_reads_committed_wal_rows_without_upgrading_the_source(tmp_path):
    db = tmp_path / "library #1.sqlite"
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        with conn:
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '1')")
            conn.execute("INSERT INTO meta (key, value) VALUES ('marker', 'committed')")
        conn.execute("UPDATE meta SET value = 'pending' WHERE key = 'marker'")
        before = db.read_bytes()
        with preview_db(db) as scratch:
            assert scratch != db and read_schema_version(scratch) == SCHEMA_VERSION
            copy = sqlite3.connect(scratch)
            try:
                assert copy.execute("SELECT value FROM meta WHERE key = 'marker'").fetchone() == (
                    "committed",
                )
            finally:
                copy.close()
        assert not scratch.parent.exists()
        assert db.read_bytes() == before and read_schema_version(db) == 1
    finally:
        conn.close()


def test_preview_keeps_quiet_wal_database_free_of_sidecars(tmp_path):
    db = tmp_path / "quiet.sqlite"
    init_db(db)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    finally:
        conn.close()
    before = db.read_bytes()
    assert list(tmp_path.iterdir()) == [db]
    with preview_db(db) as scratch:
        assert read_schema_version(scratch) == SCHEMA_VERSION
        assert list(tmp_path.iterdir()) == [db]
        assert scratch != db
    assert list(tmp_path.iterdir()) == [db]
    assert db.read_bytes() == before


def test_preview_rejects_a_wal_change_during_copy(tmp_path, monkeypatch):
    import shutil

    db = tmp_path / "library.sqlite"
    init_db(db)
    conn = sqlite3.connect(db)
    original = shutil.copyfile

    def commit_during_copy(source, dest):
        result = original(source, dest)
        if source == db.resolve():
            with conn:
                conn.execute("INSERT INTO meta VALUES ('marker', 'new')")
        return result

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        monkeypatch.setattr(shutil, "copyfile", commit_during_copy)
        with pytest.raises(ValueError, match="library changed during preview"):
            with preview_db(db):
                pytest.fail("a changing file set reached the preview")
    finally:
        conn.close()


def test_preview_reads_committed_state_with_a_rollback_journal(tmp_path):
    db = tmp_path / "rollback.sqlite"
    init_db(db)
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("INSERT INTO meta VALUES ('marker', 'pending')")
        journal = db.with_name(db.name + "-journal")
        before = db.read_bytes(), journal.read_bytes()
        with preview_db(db) as scratch:
            copy = sqlite3.connect(scratch)
            try:
                assert copy.execute("SELECT value FROM meta WHERE key = 'marker'").fetchone() is None
            finally:
                copy.close()
        assert conn.in_transaction
        assert (db.read_bytes(), journal.read_bytes()) == before
    finally:
        conn.close()


def test_init_db_rejects_newer_schema_version(tmp_path):
    db_path = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION + 1),),
        )
    conn.close()

    with pytest.raises(ValueError, match="newer"):
        init_db(db_path)
    assert read_schema_version(db_path) == SCHEMA_VERSION + 1  # no downgrade


def test_read_schema_version_missing_db_returns_none(tmp_path):
    assert read_schema_version(tmp_path / "missing.sqlite") is None


def test_read_schema_version_db_without_meta_returns_none(tmp_path):
    db_path = tmp_path / "other.sqlite"
    sqlite3.connect(db_path).close()
    assert read_schema_version(db_path) is None
