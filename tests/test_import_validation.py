"""Malformed backups must fail before mutating a healthy library."""

import json
import sqlite3
from dataclasses import asdict

import pytest

from scrolls.cli import main
from scrolls.generated import fence
from scrolls.items import ScrollItem, get_item, insert_item, item_from_dict
from scrolls.pipeline import ensure_library
from scrolls.paths import get_paths
from scrolls.media import capture_media
from scrolls.items_export import dump_items_export, load_items_export


def row(**changes):
    return {**asdict(ScrollItem("web:a", "web", "https://example.com/a", "2026-01-01")), **changes}


def test_declined_media_with_unknown_size_still_round_trips(tmp_path, monkeypatch):
    monkeypatch.setattr("scrolls.media._download", lambda *args, **kwargs: (None, None))
    original = item_from_dict(row(media=[{"url": "https://example.com/large.mp4", "type": "video"}]))
    declined, _ = capture_media(get_paths(tmp_path), original, limit_for=lambda _: 10, delay=0)
    assert declined.media[0]["bytes"] is None
    backup = tmp_path / "items.jsonl"
    backup.write_text(dump_items_export([declined]))
    restored, _ = load_items_export(backup)
    assert restored == [declined]


def bundle(*blocks):
    return "\n".join(fence("```jsonl\n" + "\n".join(json.dumps(r) for r in rows) + "\n```", "export bundle") for rows in blocks)


@pytest.mark.parametrize("field,value", [
    ("id", 123), ("source", ["web"]), ("url", True), ("saved_at", {}),
    ("title", []), ("content_hash", 42), ("stage", "invalid"),
    ("tags", None), ("concepts", "abc"), ("links", [None]),
    ("media", [123]), ("provenance", []),
])
@pytest.mark.parametrize("transport", ["items", "bundle"])
def test_invalid_item_field_rejects_whole_import_before_writing(tmp_path, monkeypatch, capsys, field, value, transport):
    home = tmp_path / "library"
    monkeypatch.setenv("SCROLLS_HOME", str(home))
    records = [row(id="web:good"), row(**{field: value})]
    path = tmp_path / "input"
    path.write_text(bundle(records) if transport == "bundle" else "\n".join(json.dumps(r) for r in records))
    assert main(["import", transport, str(path)]) == 1
    captured = capsys.readouterr()
    assert field in json.loads(captured.err)["error"]
    assert captured.out == ""
    assert not (home / "db.sqlite").exists()


@pytest.mark.parametrize("snapshot", ["invalid", {"id": "web:b"}, row(id="web:b"), row(tags=None)])
@pytest.mark.parametrize("transport", ["archive", "bundle"])
def test_archive_snapshot_is_validated_before_import(tmp_path, monkeypatch, capsys, snapshot, transport):
    home = tmp_path / "library"
    monkeypatch.setenv("SCROLLS_HOME", str(home))
    record = {"item_id": "web:a", "archived_at": "2026-01-01", "prior_hash": "old", "superseded_by": "new", "snapshot": snapshot}
    path = tmp_path / "input"
    path.write_text(bundle([], [], [record]) if transport == "bundle" else json.dumps(record))
    assert main(["import", transport, str(path)]) == 1
    assert "snapshot" in json.loads(capsys.readouterr().err)["error"]
    assert not (home / "db.sqlite").exists()


@pytest.mark.parametrize("transport", ["items", "events", "archive", "bundle"])
def test_invalid_utf8_backup_is_a_structured_error(tmp_path, monkeypatch, capsys, transport):
    monkeypatch.setenv("SCROLLS_HOME", str(tmp_path / "library"))
    path = tmp_path / "input"
    path.write_bytes(b"\xff")
    assert main(["import", transport, str(path)]) == 1
    assert "error" in json.loads(capsys.readouterr().err)


@pytest.mark.parametrize("field,value", [("item_id", []), ("checked_at", 123), ("status", "invalid"), ("detail", {})])
@pytest.mark.parametrize("transport", ["events", "bundle"])
def test_invalid_event_is_rejected_before_writing(tmp_path, monkeypatch, capsys, field, value, transport):
    monkeypatch.setenv("SCROLLS_HOME", str(tmp_path / "library"))
    record = {"item_id": "web:a", "checked_at": "2026-01-01", "status": "unchanged", field: value}
    path = tmp_path / "input"
    path.write_text(bundle([], [record]) if transport == "bundle" else json.dumps(record))
    assert main(["import", transport, str(path)]) == 1
    assert field in json.loads(capsys.readouterr().err)["error"]
    assert not (tmp_path / "library" / "db.sqlite").exists()


@pytest.mark.parametrize("command", [["archive", "restore", "web:a"], ["archive", "restore", "web:a", "--dry-run"], ["archive", "diff", "web:a"], ["archive", "show", "web:a"], ["archive", "show", "web:a", "--all"]])
def test_legacy_archive_identity_mismatch_never_restores_another_item(tmp_path, monkeypatch, capsys, command):
    monkeypatch.setenv("SCROLLS_HOME", str(tmp_path / "library"))
    paths = get_paths()
    ensure_library(paths)
    a = item_from_dict(row(content_hash="a"))
    b = item_from_dict(row(id="web:b", content_hash="b"))
    insert_item(paths.db_path, a)
    insert_item(paths.db_path, b)
    with sqlite3.connect(paths.db_path) as conn:
        conn.execute("INSERT INTO item_archive (item_id, archived_at, prior_hash, superseded_by, snapshot) VALUES (?, ?, ?, ?, ?)", (a.id, "2026-01-01", "old", "a", json.dumps(row(id="web:b", content_hash="old"))))
    before = paths.db_path.read_bytes()
    assert main(command) == 1
    assert "snapshot" in json.loads(capsys.readouterr().err)["error"]
    assert get_item(paths.db_path, a.id) == a
    assert get_item(paths.db_path, b.id) == b
    assert paths.db_path.read_bytes() == before


@pytest.mark.parametrize("changes", [
    {"source": "../outside"}, {"source": ".."}, {"source": "nested/source"},
    {"source": "bad\\source"}, {"source": "bad\x00source"},
    {"markdown_path": "../outside.md"}, {"markdown_path": "db.sqlite"},
    {"markdown_path": "/scrolls/outside.md"},
    {"media": [{"path": "../outside.bin"}]},
    {"media": [{"path": "credentials.json"}]},
    {"media": [{"path": "media/../db.sqlite"}]},
])
@pytest.mark.parametrize("transport", ["items", "archive", "bundle", "bundle-archive"])
def test_unsafe_paths_reject_backups_before_any_writes(tmp_path, monkeypatch, capsys, changes, transport):
    home = tmp_path / "library"
    monkeypatch.setenv("SCROLLS_HOME", str(home))
    record = row(**changes)
    if transport in ("archive", "bundle-archive"):
        record = {"item_id": "web:a", "archived_at": "2026-01-01", "snapshot": record}
    path = tmp_path / "input"
    if transport == "bundle":
        content = bundle([record])
    elif transport == "bundle-archive":
        content = bundle([], [], [record])
    else:
        content = json.dumps(record)
    path.write_text(content)
    assert main(["import", "bundle" if transport.startswith("bundle") else transport, str(path)]) == 1
    assert "error" in json.loads(capsys.readouterr().err)
    assert not (home / "db.sqlite").exists()


def test_legacy_string_media_refs_still_round_trip():
    record = row(media=["legacy reference"])
    assert item_from_dict(record).media == ("legacy reference",)


@pytest.mark.parametrize("ref", [
    {"url": ["https://example.com/image.png"]},
    {"text": ["invalid document text"]},
    {"bytes": {"invalid": 1}},
    {"oversize": -1},
])
@pytest.mark.parametrize("transport", ["items", "bundle"])
def test_malformed_known_media_fields_are_rejected_before_writing(
    tmp_path, monkeypatch, capsys, ref, transport
):
    home = tmp_path / "library"
    monkeypatch.setenv("SCROLLS_HOME", str(home))
    record = row(media=[ref])
    path = tmp_path / "input"
    path.write_text(bundle([record]) if transport == "bundle" else json.dumps(record))
    assert main(["import", transport, str(path)]) == 1
    assert "media" in json.loads(capsys.readouterr().err)["error"]
    assert not (home / "db.sqlite").exists()


def test_a_mismatched_archive_row_does_not_block_restoring_a_valid_prior(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SCROLLS_HOME", str(tmp_path / "library"))
    paths = get_paths()
    ensure_library(paths)
    insert_item(paths.db_path, item_from_dict(row(content_hash="held")))
    with sqlite3.connect(paths.db_path) as conn:
        for prior_hash, snapshot_id in [("good", "web:a"), ("bad", "web:b")]:
            conn.execute(
                "INSERT INTO item_archive (item_id, archived_at, prior_hash, superseded_by, snapshot)"
                " VALUES (?, ?, ?, ?, ?)",
                ("web:a", "2026-01-01", prior_hash, "held",
                 json.dumps(row(id=snapshot_id, content_hash=prior_hash))),
            )
    assert main(["archive", "restore", "web:a", "--hash", "bad"]) == 1
    assert "snapshot" in json.loads(capsys.readouterr().err)["error"]
    assert main(["archive", "restore", "web:a", "--hash", "good"]) == 0
    assert get_item(paths.db_path, "web:a").content_hash == "good"


@pytest.mark.parametrize("extra", [[], ["--dry-run"]])
@pytest.mark.parametrize("block", ["events", "archive"])
@pytest.mark.parametrize("damage", ["mid-row", "no-end", "partial-end", "no-begin"])
def test_incomplete_bundle_fails_before_restore(tmp_path, capsys, extra, block, damage):
    event = {"item_id": "web:a", "checked_at": "2026-01-02", "status": "unchanged"}
    prior = {"item_id": "web:a", "archived_at": "2026-01-02", "snapshot": row()}
    blocks = [[row()], [event]]
    if block == "archive":
        blocks.append([prior])
    start, marker, tail = bundle(*blocks).rpartition("<!-- @generated scrolls")
    if damage == "mid-row":
        text = start + marker + tail[:tail.rindex("{") + 5]
    elif damage == "no-begin":
        text = start + tail.split("\n", 1)[1]
    else:
        text = start + marker + tail.rsplit("<!-- @end scrolls", 1)[0]
        if damage == "partial-end":
            text += "<!-- @end scrolls --"
    path = tmp_path / "incomplete.md"
    path.write_text(text)

    assert main(["import", "bundle", str(path), *extra]) == 1
    assert "marker" in json.loads(capsys.readouterr().err)["error"]
    assert not get_paths().db_path.exists()


@pytest.mark.parametrize("transport", ["items", "events", "archive", "bundle"])
def test_unpaired_surrogate_fails_before_first_write(tmp_path, capsys, transport):
    records = [row(id="web:good"), row(title="\ud800")]
    if transport == "events":
        records = [{"item_id": "web:a", "checked_at": "2026-01-02",
                    "status": "unchanged", "detail": "\udfff"}]
    elif transport == "archive":
        records = [{"item_id": "web:a", "archived_at": "2026-01-02",
                    "snapshot": row(provenance={"via": "\ud800"})}]
    path = tmp_path / "bad-utf8"
    path.write_text(bundle(records) if transport == "bundle" else "\n".join(map(json.dumps, records)))

    assert main(["import", transport, str(path)]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "utf-8" in error.lower()
    assert ("record 2" if transport == "bundle" else f"line {len(records)}") in error
    assert not get_paths().db_path.exists()


def test_bundle_accepts_paired_surrogates_and_json_marker_text(tmp_path):
    title = "📚 <!-- @end scrolls -->"
    path = tmp_path / "library.md"
    path.write_text(bundle([row(title=title)]))
    assert "\\ud83d\\udcda" in path.read_text()
    assert main(["import", "bundle", str(path)]) == 0
    assert get_item(get_paths().db_path, "web:a").title == title


@pytest.mark.parametrize("bundled", [False, True])
@pytest.mark.parametrize("kind,marker,duplicate", [
    ("items", '"id": "web:b"', r'"id": "web:b", "\u0069d": "web:a"'),
    ("events", '"status": "unchanged"', '"status": "gone", "status": "unchanged"'),
    ("archive", '"title": "prior"', '"title": "discarded", "title": "prior"'),
])
def test_duplicate_backup_fields_cannot_hide_an_item_or_change_history(
    tmp_path, capsys, bundled, kind, marker, duplicate,
):
    items = [row(), row(id="web:b")]
    events = [{"item_id": "web:a", "checked_at": "2026-01-02", "status": "unchanged"}]
    priors = [{"item_id": "web:a", "archived_at": "2026-01-02", "snapshot": row(title="prior")}]
    rows = {"items": items, "events": events, "archive": priors}[kind]
    body = bundle(items, events, priors) if bundled else "\n".join(map(json.dumps, rows))
    assert body.count(marker) == 1
    path = tmp_path / "ambiguous"
    path.write_text(body.replace(marker, duplicate))
    args = ["import", "bundle" if bundled else kind, str(path)]
    for extra in ([["--dry-run"], []] if bundled else [[]]):
        assert main([*args, *extra]) == 1
        reason = json.loads(capsys.readouterr().err)["error"]
        assert "duplicate" in reason
        assert f"{'record' if bundled else 'line'} {len(rows)}" in reason
        assert not get_paths().db_path.exists()


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e9999"])
def test_nonfinite_provenance_fails_before_restore(tmp_path, capsys, token):
    path = tmp_path / "items.jsonl"
    text = json.dumps(row(provenance={"scale": 1.125}))
    path.write_text(json.dumps(row(id="web:good")) + "\n\n" + text.replace("1.125", token))
    assert main(["import", "items", str(path)]) == 1
    reason = json.loads(capsys.readouterr().err)["error"]
    assert "line 3" in reason and "finite" in reason
    assert not get_paths().db_path.exists()


def test_decoder_limit_names_the_bad_row_before_writing(tmp_path, capsys):
    import sys

    limit = sys.int_info.str_digits_check_threshold
    original = sys.get_int_max_str_digits()
    path = tmp_path / "items.jsonl"
    invalid = json.dumps(row(provenance={"n": "placeholder"})).replace(
        '"placeholder"', "1" * (limit + 1)
    )
    path.write_text(json.dumps(row(id="web:good")) + "\n" + invalid)
    try:
        sys.set_int_max_str_digits(limit)
        assert main(["import", "items", str(path)]) == 1
    finally:
        sys.set_int_max_str_digits(original)
    assert "line 2" in json.loads(capsys.readouterr().err)["error"]
    assert not get_paths().db_path.exists()


def test_damaged_code_fence_cannot_hide_a_record(tmp_path, capsys):
    path = tmp_path / "custody.md"
    # A missing line break joined the opening code fence to the first item.
    path.write_text(bundle([row(), row(id="web:b")]).replace("```jsonl\n", "```jsonl"))
    assert main(["import", "bundle", str(path)]) == 1
    assert "record 1" in json.loads(capsys.readouterr().err)["error"]
    assert not get_paths().db_path.exists()


@pytest.mark.parametrize("transport", ["items", "bundle"])
def test_utf8_line_separators_inside_fields_are_data(tmp_path, transport):
    title = "first\u0085second\u2028<!-- @end scrolls -->\u2029last"
    rows = [row(title=title), row(id="web:b", provenance={"scale": 1.125})]
    body = "\n".join(json.dumps(record, ensure_ascii=False) for record in rows)
    if transport == "bundle":
        body = fence("```jsonl\n" + body + "\n```", "export bundle")
    path = tmp_path / "unicode"
    path.write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
    assert main(["import", transport, str(path)]) == 0
    assert get_item(get_paths().db_path, "web:a").title == title
    assert get_item(get_paths().db_path, "web:b").provenance == {"scale": 1.125}


@pytest.mark.parametrize("transport", ["items", "bundle"])
def test_unrestorable_nesting_fails_before_any_write(tmp_path, capsys, transport):
    import sys

    original = sys.getrecursionlimit()
    path = tmp_path / "nested"
    rows = [row(), row(id="web:b", provenance={"via": "placeholder"})]
    body = bundle(rows) if transport == "bundle" else "\n".join(map(json.dumps, rows))
    # Some decoders can read deeper structures than the item writer can copy.
    path.write_text(body.replace('"placeholder"', "[" * 600 + "0" + "]" * 600))
    try:
        sys.setrecursionlimit(500)
        assert main(["import", transport, str(path)]) == 1
    finally:
        sys.setrecursionlimit(original)
    error = json.loads(capsys.readouterr().err)["error"]
    assert ("record 2" if transport == "bundle" else "line 2") in error
    assert not get_paths().db_path.exists()
