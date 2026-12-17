"""The phone snapshot: one SQLite file a reader app opens read-only (ADR 0121).

`scrolls export snapshot <path>` writes every item, its rendered scroll, the
custody ledger, and a search index into a single SQLite file. The Mac stays the
only custodian; the file is a **view**, never a backup, and says so in its
`meta` table (`omits`).

This module owns the format. Every derived column is computed here by calling
the canonical function the CLI surfaces already use (`get_fidelity`,
`drift_posture`, `unresolved_conflicts`, `method_bucket`, `render_markdown`,
...), so the phone never re-derives custody and cannot disagree with `list`,
`facets`, or `search`. The snapshot's FTS5 table has the library's four columns
in the library's order over the same raw text, so a `MATCH` built the way
`scrolls search` builds it ranks identically.

The format version is this module's own constant (`SNAPSHOT_FORMAT_VERSION`),
stored in `PRAGMA user_version`; it is never the library's `db.SCHEMA_VERSION`.
The export only reads the library: it never upgrades, repairs, or writes it.

Two honesty rules guard the file. A read that was overtaken by a custody write
is redone (`_read_library`), so the per-item verdicts, the ledger, and the
`meta` custody block describe one moment; and a library that is not there (a
mistyped or unmounted `SCROLLS_HOME`) is an error, never an empty snapshot that
would replace the phone's only good copy. The `events` table is the ledger of
the items the library holds, every axis, the same scope `scrolls export events`
and the doctor audit use; rows left behind by a removed item are not its
custody and do not travel.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scrolls import __version__
from scrolls.custody import (
    CONFLICT_AXIS_STATUSES,
    CUSTODY_STATUSES,
    CustodyEvent,
    drift_posture,
    events_for_items,
    last_checked,
    unresolved_conflicts,
)
from scrolls.db import DatabaseChangedError, preview_db, read_schema_version
from scrolls.doctor import run_doctor
from scrolls.documents import frontmatter_ref
from scrolls.facets import method_bucket
from scrolls.items import (
    ScrollItem,
    content_duplicate_index,
    document_text,
    get_fidelity,
    list_items,
)
from scrolls.kb import group_concepts, group_tags
from scrolls.maintain import custody_snapshot, report_by_source, snapshot_headline
from scrolls.paths import LibraryPaths
from scrolls.render import render_markdown

SNAPSHOT_FORMAT_VERSION = 1
"""The snapshot format version, stored in `PRAGMA user_version`."""

SNAPSHOT_APPLICATION_ID = 0x5343524C
"""`PRAGMA application_id`: ASCII 'SCRL', how a file is recognised as a snapshot."""

SNAPSHOT_KIND = "view"
SNAPSHOT_OMITS = ("raw_text", "links", "media_files")

_SQLITE_MAGIC = b"SQLite format 3\x00"
_APPLICATION_ID_OFFSET = 68  # big-endian 4-byte header field

_SCHEMA = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    """\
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
    summary TEXT,
    extracted_text TEXT,
    document_text TEXT,
    category TEXT,
    domain TEXT,
    tags TEXT NOT NULL,
    concepts TEXT NOT NULL,
    media TEXT NOT NULL,
    link_count INTEGER NOT NULL,
    content_hash TEXT,
    provenance TEXT,
    stage TEXT NOT NULL,
    fidelity TEXT NOT NULL,
    drift TEXT NOT NULL,
    last_checked TEXT,
    conflict INTEGER NOT NULL,
    method TEXT NOT NULL,
    content_duplicate INTEGER NOT NULL,
    scroll TEXT NOT NULL
)""",
    "CREATE INDEX items_saved ON items(saved_at, id)",
    "CREATE INDEX items_source ON items(source)",
    "CREATE TABLE tags (tag TEXT PRIMARY KEY, display TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE item_tags (tag TEXT NOT NULL, item_id TEXT NOT NULL, "
    "PRIMARY KEY (tag, item_id)) WITHOUT ROWID",
    "CREATE TABLE concepts (slug TEXT PRIMARY KEY, display TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE item_concepts (slug TEXT NOT NULL, item_id TEXT NOT NULL, "
    "PRIMARY KEY (slug, item_id)) WITHOUT ROWID",
    """\
CREATE TABLE events (
    seq INTEGER PRIMARY KEY,
    item_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    status TEXT NOT NULL,
    prior_hash TEXT,
    observed_hash TEXT,
    detail TEXT
)""",
    "CREATE INDEX events_item ON events(item_id, seq)",
    "CREATE VIRTUAL TABLE items_fts USING fts5("
    "title, summary, extracted_text, document_text, "
    "content='items', content_rowid='rowid')",
)

_READ_ATTEMPTS = 3
"""How many times a library read is redone when a write lands inside it."""

_ITEM_INSERT = "INSERT INTO items VALUES (" + ", ".join("?" for _ in range(28)) + ")"


class SnapshotError(Exception):
    """The snapshot could not be written, or the destination is not safe to replace."""


def write_snapshot(
    paths: LibraryPaths, dest: Path, *, exported_at: str | None = None
) -> dict[str, Any]:
    """Write the library as a phone snapshot, atomically.

    The finished file is published beside `dest` by hard link for a new
    snapshot or atomic rename for a verified replacement. Readers never
    see a partial snapshot. The library itself is only read.

    Args:
        paths: The library layout to read.
        dest: Where to write the snapshot (`.scrollsnap` by convention). Its
            parent directory must exist. An existing file is replaced only when
            it is itself a Scrolls snapshot.
        exported_at: ISO-8601 UTC timestamp to record; the current time when
            omitted. Injectable so tests and fixtures are reproducible.

    Returns:
        The summary `{"path", "format_version", "items", "events", "bytes",
        "exported_at"}`.

    Raises:
        SnapshotError: When the parent directory is missing, `dest` exists and
            is not a Scrolls snapshot, the library is missing or unstamped, or
            the library kept changing for the whole read.
        OSError: When the file system refuses the write.
    """
    requested = Path(dest)
    # a symlinked dest is written *through* the link: replacing the link itself
    # would strand the real file (a synced folder) on its old export
    dest = Path(os.path.realpath(requested))
    if not dest.parent.is_dir():
        raise SnapshotError(f"parent directory does not exist: {dest.parent}")
    original = _check_replaceable(dest)

    stamp = exported_at or _utc_now()
    data = _read_library(paths)

    # a short fixed prefix: embedding dest.name would push a legal long name
    # past NAME_MAX once the random part and suffix are added
    fd, tmp_name = tempfile.mkstemp(prefix=".scrollsnap-", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        _build(tmp, data, stamp)
        size = tmp.stat().st_size
        if Path(os.path.realpath(requested)) != dest:
            raise SnapshotError(f"{requested} changed during export; retry")
        if original is None:
            # Publish a new file atomically without replacing a late arrival.
            try:
                os.link(tmp, dest)
            except FileExistsError as exc:
                raise SnapshotError(f"{dest} changed during export; retry") from exc
            tmp.unlink()
        else:
            # Rendering a large library can take minutes. Revalidate against
            # the original file before replacing it, including in-place edits.
            if _check_replaceable(dest) != original:
                raise SnapshotError(f"{dest} changed during export; retry")
            os.replace(tmp, dest)
    except BaseException:
        _discard(tmp)
        raise
    return {
        "path": str(requested),
        "format_version": SNAPSHOT_FORMAT_VERSION,
        "items": len(data["items"]),
        "events": len(data["events"]),
        "bytes": size,
        "exported_at": stamp,
    }


def is_snapshot(path: Path) -> bool:
    """Whether `path` is a file carrying the Scrolls snapshot application id.

    Reads the SQLite header bytes only, so it never opens (or modifies) the file.

    Args:
        path: The file to inspect.

    Returns:
        True for a SQLite file whose `application_id` is `SNAPSHOT_APPLICATION_ID`.
    """
    try:
        with open(path, "rb") as handle:
            header = handle.read(_APPLICATION_ID_OFFSET + 4)
    except OSError:
        return False
    if len(header) < _APPLICATION_ID_OFFSET + 4 or not header.startswith(_SQLITE_MAGIC):
        return False
    found = int.from_bytes(
        header[_APPLICATION_ID_OFFSET : _APPLICATION_ID_OFFSET + 4], "big"
    )
    return found == SNAPSHOT_APPLICATION_ID


def _check_replaceable(dest: Path) -> tuple[int, ...] | None:
    """Return a regular snapshot's identity and change stamp, or None if absent.

    Args:
        dest: The requested destination.

    Raises:
        SnapshotError: When `dest` exists and is not a Scrolls snapshot.
    """
    try:
        info = dest.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(info.st_mode):
        raise SnapshotError(f"{dest} is a directory, not a snapshot file")
    if not stat.S_ISREG(info.st_mode) or not is_snapshot(dest):
        raise SnapshotError(
            f"{dest} exists and is not a Scrolls snapshot; refusing to overwrite it"
        )
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _discard(tmp: Path) -> None:
    for path in (tmp, tmp.with_name(tmp.name + "-journal")):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _read_library(paths: LibraryPaths) -> dict[str, Any]:
    """Read everything the snapshot holds from the library, never writing to it.

    The library is read through the canonical functions, each on its own
    connection, so the pass is not one transaction. It is made trustworthy by
    checking `_library_stamp` around it: a pass a custody write landed inside is
    thrown away and redone, and after `_READ_ATTEMPTS` the export fails rather
    than writing a file whose rows disagree with each other.

    Args:
        paths: The library layout.

    Returns:
        The items, ledger events, per-item custody maps, and the `meta` values
        derived from the audit `scrolls status` prints.

    Raises:
        SnapshotError: When there is no library at `paths`, it carries no schema
            version, or it changed during every attempt.
    """
    if not paths.db_path.exists():
        raise SnapshotError(
            f"no library at {paths.root} (is SCROLLS_HOME right and mounted?); "
            "run `scrolls init` to create one"
        )
    for _ in range(_READ_ATTEMPTS):
        before = _library_stamp(paths.db_path.resolve())
        try:
            with preview_db(paths.db_path, migrate=False) as db:
                data = _read_once(replace(paths, db_path=db))
        except DatabaseChangedError:
            continue
        if _library_stamp(paths.db_path.resolve()) == before:
            return data
    raise SnapshotError(
        "the library changed while it was being read (a verify or import is "
        "running?); re-run the export when it has finished"
    )


def _library_stamp(db_path: Path) -> tuple[Any, ...]:
    """A cheap fingerprint that changes whenever the library database is written.

    Combines SQLite's file change counter (header bytes 24-27, bumped by every
    committed write in rollback-journal mode) with the size and mtime of the
    database file and of its write-ahead log, which covers WAL mode too.

    Args:
        db_path: The library database.

    Returns:
        A comparable tuple; equal before and after a read means nothing was
        written in between.
    """
    parts: list[Any] = []
    for path in (db_path, db_path.with_name(db_path.name + "-wal")):
        try:
            stat = path.stat()
            with open(path, "rb") as handle:
                counter = handle.read(28)[24:28]
            parts.append((stat.st_size, stat.st_mtime_ns, counter))
        except OSError:
            parts.append(None)
    return tuple(parts)


def _latest_by_axis(
    events: Iterable[CustodyEvent], statuses: tuple[str, ...]
) -> dict[str, CustodyEvent]:
    """The most recent event per item over one ledger axis.

    The same fold `custody.latest_events` / `latest_conflict_events` run in SQL
    (`MAX(id)` per item over a status set), done over the one ledger read so the
    verdicts and the `events` table cannot disagree. The events arrive in
    ledger-id order, so the last one per item wins.

    Args:
        events: The ledger, oldest first.
        statuses: The axis: `CUSTODY_STATUSES` or `CONFLICT_AXIS_STATUSES`.

    Returns:
        The latest event per item id on that axis.
    """
    latest: dict[str, CustodyEvent] = {}
    for event in events:
        if event.status in statuses:
            latest[event.item_id] = event
    return latest


def _read_once(paths: LibraryPaths) -> dict[str, Any]:
    """One pass over the library, with every custody verdict from one ledger read.

    Args:
        paths: The library layout; its database exists.

    Returns:
        The same mapping as `_read_library`.

    Raises:
        SnapshotError: When the library has no stored schema version.
    """
    db_path = paths.db_path
    items = list_items(db_path)
    events = events_for_items(db_path, [item.id for item in items])
    verdicts = _latest_by_axis(events, tuple(CUSTODY_STATUSES))
    open_conflicts = unresolved_conflicts(
        items, _latest_by_axis(events, tuple(CONFLICT_AXIS_STATUSES))
    )
    duplicates = content_duplicate_index(items)

    report = run_doctor(paths)
    custody = custody_snapshot(report)
    schema_version = read_schema_version(db_path)
    if schema_version is None:
        raise SnapshotError(
            f"the library at {paths.root} has no stored schema version; "
            "refusing to guess one for the snapshot"
        )
    return {
        "items": items,
        "verdicts": verdicts,
        "open_conflicts": open_conflicts,
        "duplicates": duplicates,
        "events": events,
        "schema_version": schema_version,
        "custody": custody,
        "headline": snapshot_headline(custody),
        "by_source": report_by_source(report),
    }


def _build(tmp: Path, data: dict[str, Any], exported_at: str) -> None:
    """Create the snapshot database at `tmp` from the read library data.

    Args:
        tmp: An empty file to build into.
        data: The result of `_read_library`.
        exported_at: The timestamp to record in `meta`.
    """
    conn = sqlite3.connect(tmp, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute(f"PRAGMA application_id = {SNAPSHOT_APPLICATION_ID}")
        conn.execute(f"PRAGMA user_version = {SNAPSHOT_FORMAT_VERSION}")
        conn.execute("BEGIN")
        for statement in _SCHEMA:
            conn.execute(statement)
        items = data["items"]
        conn.executemany(_ITEM_INSERT, (_item_row(item, data) for item in items))
        _insert_groups(conn, "tags", "item_tags", "tag", group_tags(items))
        _insert_groups(conn, "concepts", "item_concepts", "slug", group_concepts(items))
        conn.executemany(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    seq,
                    event.item_id,
                    event.checked_at,
                    event.status,
                    event.prior_hash,
                    event.observed_hash,
                    event.detail,
                )
                for seq, event in enumerate(data["events"], start=1)
            ),
        )
        conn.execute("INSERT INTO items_fts(items_fts) VALUES ('rebuild')")
        conn.execute("INSERT INTO items_fts(items_fts) VALUES ('optimize')")
        conn.executemany(
            "INSERT INTO meta VALUES (?, ?)", _meta_rows(data, exported_at)
        )
        conn.execute("COMMIT")
    finally:
        conn.close()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _media_json(item: ScrollItem) -> str:
    """The item's media refs as the frontmatter shows them (no document text).

    Legacy plain-string refs become `{"url": ref}`.
    """
    refs = [
        frontmatter_ref({"url": ref} if isinstance(ref, str) else ref)
        for ref in item.media
    ]
    return _json(refs)


def _item_row(item: ScrollItem, data: dict[str, Any]) -> tuple[Any, ...]:
    """One `items` row: the stored text plus every derived custody column."""
    event = data["verdicts"].get(item.id)
    return (
        item.id,
        item.source,
        item.source_id,
        item.url,
        item.canonical_url,
        item.title,
        item.author,
        item.published_at,
        item.saved_at,
        item.summary,
        item.extracted_text,
        document_text(item.media),
        item.category,
        item.domain,
        _json(list(item.tags)),
        _json(list(item.concepts)),
        _media_json(item),
        len(item.links),
        item.content_hash,
        _json(item.provenance) if item.provenance is not None else None,
        item.stage,
        get_fidelity(item),
        drift_posture(event),
        last_checked(event),
        int(item.id in data["open_conflicts"]),
        method_bucket(item.category, item.provenance),
        int(item.id in data["duplicates"]),
        render_markdown(item),
    )


def _insert_groups(
    conn: sqlite3.Connection,
    vocab_table: str,
    member_table: str,
    key_column: str,
    groups: dict[str, dict],
) -> None:
    """Fill a vocabulary table and its membership table from a `kb` grouping.

    Args:
        conn: The open snapshot connection.
        vocab_table: `tags` or `concepts`.
        member_table: `item_tags` or `item_concepts`.
        key_column: `tag` or `slug`.
        groups: The result of `group_tags` / `group_concepts`.
    """
    conn.executemany(
        f"INSERT INTO {vocab_table} ({key_column}, display) VALUES (?, ?)",
        ((key, entry["display"]) for key, entry in groups.items()),
    )
    conn.executemany(
        f"INSERT INTO {member_table} ({key_column}, item_id) VALUES (?, ?)",
        (
            (key, member.id)
            for key, entry in groups.items()
            for member in entry["items"]
        ),
    )


def _meta_rows(data: dict[str, Any], exported_at: str) -> Iterable[tuple[str, str]]:
    """The `meta` key/value pairs; every value is text."""
    return (
        ("kind", SNAPSHOT_KIND),
        ("format_version", str(SNAPSHOT_FORMAT_VERSION)),
        ("generator", f"scrolls {__version__}"),
        ("library_schema_version", str(data["schema_version"])),
        ("exported_at", exported_at),
        ("item_count", str(len(data["items"]))),
        ("event_count", str(len(data["events"]))),
        ("omits", _json(list(SNAPSHOT_OMITS))),
        ("custody", _json(data["custody"])),
        ("headline", data["headline"]),
        ("by_source", _json(data["by_source"])),
    )
