"""SQLite index bootstrap and migrations (IDEAS.md §3: SQLite as the canonical index).

The `meta` table carries the schema version. `MIGRATIONS[n]` holds the
statements that move a version n-1 database to version n; `init_db` walks
any gap in a single transaction, so fresh and existing libraries both land
on SCHEMA_VERSION. List-valued item fields are stored as JSON text.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

SCHEMA_VERSION = 9

_ITEMS_TABLE = """\
CREATE TABLE items (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT,
    url TEXT NOT NULL,
    canonical_url TEXT,
    title TEXT,
    author TEXT,
    published_at TEXT,
    saved_at TEXT NOT NULL,
    raw_text TEXT,
    extracted_text TEXT,
    summary TEXT,
    category TEXT,
    domain TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    concepts TEXT NOT NULL DEFAULT '[]',
    links TEXT NOT NULL DEFAULT '[]',
    media TEXT NOT NULL DEFAULT '[]',
    content_hash TEXT,
    markdown_path TEXT,
    provenance TEXT,
    stage TEXT NOT NULL DEFAULT 'detected'
)
"""

# External-content FTS5 index over items, kept in sync by triggers so no
# Python write path can forget it (IDEAS.md §14 Pass 3). The final INSERT
# backfills rows that predate the index.
_ITEMS_FTS = (
    """\
CREATE VIRTUAL TABLE items_fts USING fts5(
    title, summary, extracted_text,
    content='items', content_rowid='rowid'
)""",
    """\
CREATE TRIGGER items_fts_insert AFTER INSERT ON items BEGIN
    INSERT INTO items_fts(rowid, title, summary, extracted_text)
    VALUES (new.rowid, new.title, new.summary, new.extracted_text);
END""",
    """\
CREATE TRIGGER items_fts_delete AFTER DELETE ON items BEGIN
    INSERT INTO items_fts(items_fts, rowid, title, summary, extracted_text)
    VALUES ('delete', old.rowid, old.title, old.summary, old.extracted_text);
END""",
    """\
CREATE TRIGGER items_fts_update AFTER UPDATE ON items BEGIN
    INSERT INTO items_fts(items_fts, rowid, title, summary, extracted_text)
    VALUES ('delete', old.rowid, old.title, old.summary, old.extracted_text);
    INSERT INTO items_fts(rowid, title, summary, extracted_text)
    VALUES (new.rowid, new.title, new.summary, new.extracted_text);
END""",
    """\
INSERT INTO items_fts(rowid, title, summary, extracted_text)
SELECT rowid, title, summary, extracted_text FROM items""",
)

# Feed subscriptions for `scrolls follow`/`scrolls sync` (ADR 0017).
# Sync state lives here, not in config.toml (IDEAS.md §3).
_SUBSCRIPTIONS_TABLE = """\
CREATE TABLE subscriptions (
    id TEXT PRIMARY KEY,
    feed_url TEXT NOT NULL UNIQUE,
    title TEXT,
    added_at TEXT NOT NULL,
    last_synced_at TEXT
)
"""

# HTTP cache validators for conditional feed polling (ADR 0019). Stored
# only by a successful 200 sync — never by follow, which registers no
# entries and so must not suppress the first sync with a 304.
_SUBSCRIPTION_VALIDATORS = (
    "ALTER TABLE subscriptions ADD COLUMN etag TEXT",
    "ALTER TABLE subscriptions ADD COLUMN last_modified TEXT",
)

# Synthesized concept-page summaries (ADR 0025). The LLM concept engine
# writes them; the deterministic KB compiler only reads them, so a plain
# `scrolls kb` stays keyless and offline. `members_hash` fingerprints the
# member scrolls the summary was written from, making regeneration
# incremental: an unchanged concept costs nothing on the next run.
_CONCEPT_SUMMARIES_TABLE = """\
CREATE TABLE concept_summaries (
    slug TEXT PRIMARY KEY,
    display TEXT NOT NULL,
    summary TEXT NOT NULL,
    members_hash TEXT NOT NULL,
    engine TEXT NOT NULL,
    model TEXT NOT NULL,
    generated_at TEXT NOT NULL
)
"""

# Custody event ledger for drift/rot detection (ADR 0098). `scrolls verify`
# re-captures a rendered item and appends one row here — prior vs observed
# content hash and a verdict — *without* clobbering the original capture, so
# the library can always answer "what changed or rotted since I saved it?".
# Append-only by design; the monotonic `id` orders events and breaks
# same-second `checked_at` ties when reading the latest verdict per item.
_CUSTODY_EVENTS_TABLE = (
    """\
CREATE TABLE custody_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    status TEXT NOT NULL,
    prior_hash TEXT,
    observed_hash TEXT,
    detail TEXT
)""",
    "CREATE INDEX custody_events_item ON custody_events(item_id)",
)

# Prior-content archive for the accept-incoming reconcile resolution (ADR 0106).
# `scrolls import … --accept-incoming` adopts a peer's diverging capture of an
# already-held id, but raw is sacred (custody §2.4): before the held row is
# replaced, its model-complete snapshot is appended here, so the superseded
# capture stays recoverable (`scrolls archive show <id>` re-emits it as a
# re-importable JSONL line). Append-only, like the custody ledger — every prior
# capture an adoption replaced is retained, the monotonic `id` orders them. The
# `snapshot` is `json.dumps(item_to_dict(prior))`, so recovery round-trips through
# the same `import items` path the library already trusts.
_ITEM_ARCHIVE_TABLE = (
    """\
CREATE TABLE item_archive (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    archived_at TEXT NOT NULL,
    prior_hash TEXT,
    superseded_by TEXT,
    snapshot TEXT NOT NULL
)""",
    "CREATE INDEX item_archive_item ON item_archive(item_id)",
)

# Held document text joins the search index (ADR 0119). `items.document_text`
# is derived, never modelled: each Python write sets it from the media refs'
# read text (`items.document_text`), and this migration backfills it in SQL. It
# is a real column, not a computed view, because FTS5 reads its external
# content back for `rebuild`/`integrity-check` and cannot read `json_each`
# through a view. The index is rebuilt with a fourth column over it.
_MEDIA_TEXT_AT = "json_extract(items.media, '$[' || m.key || '].text')"
_DOCUMENT_TEXT_BACKFILL = f"""\
UPDATE items SET document_text = (
    SELECT group_concat({_MEDIA_TEXT_AT}, char(10))
    FROM json_each(
        CASE WHEN json_valid(items.media) AND json_type(items.media) = 'array'
             THEN items.media ELSE '[]' END
    ) AS m
    WHERE json_type(items.media, '$[' || m.key || '].text') = 'text'
      AND {_MEDIA_TEXT_AT} != ''
)"""
_FTS_COLUMNS = "title, summary, extracted_text, document_text"
_DOCUMENT_SEARCH = (
    "DROP TRIGGER items_fts_insert",
    "DROP TRIGGER items_fts_delete",
    "DROP TRIGGER items_fts_update",
    "DROP TABLE items_fts",
    "ALTER TABLE items ADD COLUMN document_text TEXT",
    _DOCUMENT_TEXT_BACKFILL,
    f"""\
CREATE VIRTUAL TABLE items_fts USING fts5(
    {_FTS_COLUMNS},
    content='items', content_rowid='rowid'
)""",
    f"""\
CREATE TRIGGER items_fts_insert AFTER INSERT ON items BEGIN
    INSERT INTO items_fts(rowid, {_FTS_COLUMNS})
    VALUES (new.rowid, new.title, new.summary, new.extracted_text, new.document_text);
END""",
    f"""\
CREATE TRIGGER items_fts_delete AFTER DELETE ON items BEGIN
    INSERT INTO items_fts(items_fts, rowid, {_FTS_COLUMNS})
    VALUES ('delete', old.rowid, old.title, old.summary, old.extracted_text,
            old.document_text);
END""",
    f"""\
CREATE TRIGGER items_fts_update AFTER UPDATE ON items BEGIN
    INSERT INTO items_fts(items_fts, rowid, {_FTS_COLUMNS})
    VALUES ('delete', old.rowid, old.title, old.summary, old.extracted_text,
            old.document_text);
    INSERT INTO items_fts(rowid, {_FTS_COLUMNS})
    VALUES (new.rowid, new.title, new.summary, new.extracted_text, new.document_text);
END""",
    f"""\
INSERT INTO items_fts(rowid, {_FTS_COLUMNS})
SELECT rowid, {_FTS_COLUMNS} FROM items""",
)

MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (),  # baseline: the meta table itself
    2: (_ITEMS_TABLE,),
    3: _ITEMS_FTS,
    4: (_SUBSCRIPTIONS_TABLE,),
    5: _SUBSCRIPTION_VALIDATORS,
    6: (_CONCEPT_SUMMARIES_TABLE,),
    7: _CUSTODY_EVENTS_TABLE,
    8: _ITEM_ARCHIVE_TABLE,
    9: _DOCUMENT_SEARCH,
}


def init_db(db_path: Path) -> None:
    """Create the database if needed and migrate it to SCHEMA_VERSION.

    Raises ValueError if the database was written by a newer scrolls than
    this one; refusing beats silently downgrading the stamp.

    The whole walk is one explicit transaction. Python's `sqlite3` opens no
    implicit transaction before DDL, so `with conn:` alone would commit each
    `DROP`/`ALTER` as it ran, and a migration that died halfway (migration 9
    drops the search index before rebuilding it) would strand the library
    between schemas. SQLite's DDL is transactional, so a failure now rolls
    every step back and the stamp still names the schema the file holds.
    """
    conn = sqlite3.connect(db_path, isolation_level=None)  # we BEGIN/COMMIT
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            current = int(row[0]) if row else 0
            if current > SCHEMA_VERSION:
                raise ValueError(
                    f"database schema version {current} is newer than supported {SCHEMA_VERSION}"
                )
            for version in range(current + 1, SCHEMA_VERSION + 1):
                for statement in MIGRATIONS[version]:
                    conn.execute(statement)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


class DatabaseChangedError(ValueError):
    """The database or its write-ahead log changed during a private copy."""


def _copy_wal_for_preview(db: Path, wal: Path, scratch: Path) -> None:
    """Let SQLite reconstruct the committed state only inside the preview.

    Opening the last connection to a WAL database can checkpoint it on
    close. Even a read-only open can create shared memory. Copy the files
    before the first schema query and let SQLite rebuild its own WAL index.
    """

    def stamp(path: Path) -> tuple[int, ...] | None:
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    before = stamp(db), stamp(wal)
    try:
        shutil.copyfile(db, scratch)
        if before[1] is not None:
            shutil.copyfile(wal, scratch.with_name(scratch.name + "-wal"))
    except FileNotFoundError as exc:
        raise DatabaseChangedError("library changed during preview") from exc
    if before != (stamp(db), stamp(wal)):
        raise DatabaseChangedError("library changed during preview, retry with a stable copy")


@contextmanager
def preview_db(db_path: Path, *, migrate: bool = True) -> Iterator[Path]:
    """Read the library without creating, migrating or checkpointing the source.

    Dry runs need the schema a real write would see. Phone snapshots pass
    migrate=False to read the original schema, including older libraries.
    """
    db = db_path.resolve()
    wal = db.with_name(db.name + "-wal")
    journal = db.with_name(db.name + "-journal")
    wal_mode = False
    if db.exists():
        # WAL mode persists in the SQLite file header even without a log.
        with db.open("rb") as header:
            wal_mode = header.read(20)[18:20] == b"\x02\x02" or wal.exists()
        if not wal_mode and not journal.exists():
            if not migrate or read_schema_version(db) == SCHEMA_VERSION:
                yield db_path
                return
    elif not migrate:
        raise FileNotFoundError(db_path)

    with tempfile.TemporaryDirectory(prefix="scrolls-preview-") as directory:
        scratch = Path(directory) / "db.sqlite"
        if wal_mode:
            _copy_wal_for_preview(db, wal, scratch)
        elif db.exists():
            # Let SQLite handle rollback journals under a read-only connection.
            uri = db.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source:
                with closing(sqlite3.connect(scratch)) as dest:
                    source.backup(dest)
        if migrate:
            init_db(scratch)
        yield scratch


def upgrade_db(db_path: Path) -> bool:
    """Migrate an existing database that is older than this code; else do nothing.

    The CLI skips this for maintenance history, snapshot export and dry runs.
    This ensures item writers have the `document_text` column (ADR 0119).
    A missing database is left missing, a current one is not written,
    and a newer one is left for the command to report, as before.

    Args:
        db_path: The library database.

    Returns:
        Whether a migration ran. An unreadable file is not migrated here; the
        command that opens it reports the problem itself.
    """
    try:
        version = read_schema_version(db_path)
    except sqlite3.DatabaseError:
        return False
    if version is None or version >= SCHEMA_VERSION:
        return False
    init_db(db_path)
    return True


def read_schema_version(db_path: Path) -> int | None:
    """Return the stored schema version, or None if the db or stamp is absent."""
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.OperationalError:  # no meta table
        return None
    finally:
        conn.close()
    return int(row[0]) if row else None


def missing_legacy_table(
    db_path: Path, error: sqlite3.OperationalError, table: str, introduced: int
) -> bool:
    """Only an older schema can legitimately have no ledger or archive yet."""
    return (
        str(error) == f"no such table: {table}"
        and (read_schema_version(db_path) or 0) < introduced
    )
