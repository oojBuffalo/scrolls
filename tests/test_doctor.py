"""Tests for `scrolls doctor`: library integrity diagnosis and repair (ADR 0026).

The doctor engine (`run_doctor`) finds drift between the SQLite index
and the file tree — duplicate items left behind by pre-normalization
URLs (ADR 0023's deferred debt), rendered scrolls missing on disk,
captured media files gone, orphan scroll files, and an FTS index out of
sync with the items table. `--fix` repairs only what is safe offline:
merges duplicates into the canonical id, rewrites missing scrolls from
the index, rebuilds the FTS index. Missing media (network) and orphan
files (not provably tool-owned) are report-only.
"""

import hashlib
import json
import shutil
import sqlite3
from dataclasses import replace

import pytest

from scrolls.cli import main
from scrolls.custody import conflict_event, CustodyEvent, record_events
from scrolls.db import init_db
from scrolls.doctor import run_doctor
from scrolls.items import (
    adopt_incoming,
    insert_item,
    list_items,
    make_item_id,
    prune_archive,
    ScrollItem,
)
from scrolls.paths import get_paths
from scrolls.render import write_scroll
from scrolls.search import search_items


@pytest.fixture
def scrolls_home(monkeypatch, tmp_path):
    """Point the library root at a temp dir so tests never touch ~/.scrolls."""
    root = tmp_path / "scrolls-home"
    monkeypatch.setenv("SCROLLS_HOME", str(root))
    return root


@pytest.fixture
def paths(scrolls_home):
    library = get_paths()
    library.root.mkdir(parents=True)
    init_db(library.db_path)
    return library


def _web_item(url, *, fetched=False, **overrides):
    """A url-hash-identity item, the kind ADR 0023 duplicates affect."""
    fields = {
        "id": make_item_id("web", None, url),
        "source": "web",
        "source_id": None,
        "url": url,
        "saved_at": "2026-06-12T08:00:00+00:00",
    }
    if fetched:
        fields.update(
            title="A Post",
            extracted_text="body text",
            summary="a post about things",
            content_hash="sha256:abc",
            stage="fetched",
        )
    fields.update(overrides)
    return ScrollItem(**fields)


def _rendered(paths, item):
    """Write the item's scroll and store the rendered row, like `scrolls md`."""
    rendered = write_scroll(paths, item)
    insert_item(paths.db_path, rendered)
    return rendered


def insert_and_id(paths, url):
    """Insert a fetched web item for `url` and return its id (for drift tests)."""
    item = _web_item(url, fetched=True)
    insert_item(paths.db_path, item)
    return item.id


# --- clean and empty libraries ---


def test_clean_library_reports_no_issues(paths):
    _rendered(paths, _web_item("https://example.com/post", fetched=True))
    report = run_doctor(paths)
    assert report["issues"] == 0
    assert report["fixed"] == 0
    assert report["duplicates"] == []
    assert report["missing_scrolls"] == []
    assert report["missing_media"] == []
    assert report["orphan_scrolls"] == []
    assert report["fts"] == {"in_sync": True, "status": "ok"}


def test_uninitialized_library_reports_empty(scrolls_home):
    report = run_doctor(get_paths())
    assert report["issues"] == 0
    assert report["fts"] == {"in_sync": None, "status": "skipped"}


# --- duplicate items (ADR 0023's deferred debt) ---


def test_finds_pre_normalization_duplicates(paths):
    junk = "https://example.com/post?utm_source=newsletter&fbclid=IwAR0"
    insert_item(paths.db_path, _web_item(junk, fetched=True))
    insert_item(paths.db_path, _web_item("https://example.com/post"))

    report = run_doctor(paths)

    assert report["issues"] == 1
    [group] = report["duplicates"]
    assert group["source"] == "web"
    assert group["url"] == "https://example.com/post"
    assert sorted(group["ids"]) == sorted(
        [make_item_id("web", None, junk), make_item_id("web", None, "https://example.com/post")]
    )
    assert group["status"] == "found"
    assert len(list_items(paths.db_path)) == 2  # report mode never mutates


def test_items_with_source_ids_never_count_as_duplicates(paths):
    # identity comes from the source-local id, not the URL, so a shared
    # URL spelling is not doctor's business
    insert_item(paths.db_path, ScrollItem(
        id="wikipedia:en:SQLite", source="wikipedia", source_id="en:SQLite",
        url="https://en.wikipedia.org/wiki/SQLite", saved_at="2026-06-12T08:00:00+00:00"))
    insert_item(paths.db_path, ScrollItem(
        id="wikipedia:en:Sqlite", source="wikipedia", source_id="en:Sqlite",
        url="https://en.wikipedia.org/wiki/SQLite", saved_at="2026-06-12T08:01:00+00:00"))
    assert run_doctor(paths)["duplicates"] == []


def test_fix_merges_duplicates_into_canonical_id(paths):
    junk = "https://example.com/post?utm_source=newsletter"
    clean = "https://example.com/post"
    # the junk-url item is the one with content: fetched, rendered, classified
    junk_item = _rendered(paths, _web_item(
        junk, fetched=True, category="opinion", tags=("essays",),
        saved_at="2026-06-10T08:00:00+00:00"))
    insert_item(paths.db_path, _web_item(clean, saved_at="2026-06-12T08:00:00+00:00"))

    report = run_doctor(paths, fix=True)

    assert report["issues"] == 1
    assert report["fixed"] == 1
    [group] = report["duplicates"]
    assert group["status"] == "merged"
    assert group["merged_id"] == make_item_id("web", None, clean)

    [survivor] = list_items(paths.db_path)
    assert survivor.id == make_item_id("web", None, clean)
    assert survivor.url == clean
    assert survivor.title == "A Post"  # content came from the rendered donor
    assert survivor.category == "opinion"
    assert survivor.saved_at == "2026-06-10T08:00:00+00:00"  # earliest save wins
    assert survivor.stage == "rendered"
    # the survivor's scroll was re-rendered under the donor's stable path
    # with merged identity in the frontmatter
    assert survivor.markdown_path == junk_item.markdown_path
    scroll = (paths.root / survivor.markdown_path).read_text(encoding="utf-8")
    assert f'id: "{survivor.id}"' in scroll
    assert f'url: "{clean}"' in scroll


@pytest.mark.parametrize("change", [
    {"content_hash": "sha256:other"},
    {"raw_text": "a different original"},
    {"extracted_text": "different text despite an equal recorded hash"},
    {"media": ({"url": "https://example.com/drawing.png"},)},
    {"links": ("https://example.com/extra",)},
    {"provenance": {"capture": {"method": "other"}}},
])
def test_fix_refuses_to_discard_duplicate_capture(paths, change):
    clean = "https://example.com/post"
    _rendered(paths, _web_item(clean + "?utm_source=x", fetched=True))
    _rendered(paths, _web_item(
        clean, fetched=True, saved_at="2026-06-14T08:00:00+00:00", **change))
    before = list_items(paths.db_path)
    files = [paths.root / item.markdown_path for item in before]
    contents = [p.read_bytes() for p in files]

    report = run_doctor(paths, fix=True)

    [group] = report["duplicates"]
    assert group["status"] == "failed" and "capture" in group["error"]
    assert report["fixed"] == 0
    assert list_items(paths.db_path) == before
    assert [p.read_bytes() for p in files] == contents


@pytest.mark.parametrize("history", ["event", "archive", "destination"])
def test_fix_refuses_to_orphan_or_reattach_duplicate_history(paths, history):
    clean = "https://example.com/post"
    old = clean + "?utm_source=x"
    if history == "archive":
        _seed_archived_prior(paths, old)
    else:
        insert_item(paths.db_path, _web_item(old, fetched=True))
        _record(paths, _web_item(clean if history == "destination" else old).id, "drifted")
    insert_item(paths.db_path, _web_item(clean))
    before = list_items(paths.db_path)

    [group] = run_doctor(paths, fix=True)["duplicates"]

    assert group["status"] == "failed" and "history" in group["error"]
    assert list_items(paths.db_path) == before


def test_fix_preserves_history_when_canonical_capture_stays_put(paths):
    clean = "https://example.com/post"
    held = insert_and_id(paths, clean)
    _record(paths, held, "drifted")
    insert_item(paths.db_path, _web_item(clean + "?utm_source=x"))

    report = run_doctor(paths, fix=True)

    assert report["duplicates"][0]["status"] == "merged"
    assert report["custody"]["drift"]["drifted"] == 1


def test_fix_refuses_a_canonical_id_owned_outside_the_group(paths):
    clean = "https://example.com/post"
    insert_item(paths.db_path, _web_item(clean + "?utm_source=x"))
    insert_item(paths.db_path, _web_item(clean + "?utm_source=y"))
    insert_item(paths.db_path, _web_item("https://example.org/other", id=_web_item(clean).id))
    before = list_items(paths.db_path)

    [group] = run_doctor(paths, fix=True)["duplicates"]

    assert group["status"] == "failed" and "already" in group["error"]
    assert list_items(paths.db_path) == before


def test_fix_merges_classification_across_members(paths):
    junk = "https://example.com/post?utm_campaign=x"
    clean = "https://example.com/post"
    # donor (most advanced) has no category; the detected loser carries
    # user classification that must survive the merge
    insert_item(paths.db_path, _web_item(junk, fetched=True, tags=("a",)))
    insert_item(paths.db_path, _web_item(
        clean, category="tool", domain="databases", tags=("b", "a")))

    run_doctor(paths, fix=True)

    [survivor] = list_items(paths.db_path)
    assert survivor.category == "tool"
    assert survivor.domain == "databases"
    assert survivor.tags == ("a", "b")  # union, donor's order first


def test_fix_deletes_the_losing_duplicates_scroll_file(paths):
    junk = "https://example.com/post?utm_source=x"
    clean = "https://example.com/post"
    junk_item = _rendered(paths, _web_item(junk, fetched=True))
    clean_item = _rendered(paths, _web_item(
        clean, fetched=True, title="A Post Again",
        saved_at="2026-06-12T09:00:00+00:00"))

    run_doctor(paths, fix=True)

    [survivor] = list_items(paths.db_path)
    # both were rendered: the donor (earlier saved) wins, the loser's file goes
    assert survivor.markdown_path == junk_item.markdown_path
    assert (paths.root / junk_item.markdown_path).exists()
    assert not (paths.root / clean_item.markdown_path).exists()


def test_merged_duplicates_do_not_recur(paths):
    junk = "https://example.com/post?utm_source=x"
    insert_item(paths.db_path, _web_item(junk, fetched=True))
    insert_item(paths.db_path, _web_item("https://example.com/post"))

    run_doctor(paths, fix=True)
    assert run_doctor(paths)["issues"] == 0

    # the canonical id is what a future clean `scrolls add` mints, so
    # re-adding the URL dedupes instead of re-creating the duplicate
    exit_code = main(["add", "https://example.com/post"])
    assert exit_code == 0


def test_fix_reports_a_merge_it_cannot_complete(paths):
    _rendered(paths, _web_item("https://example.com/post?utm_source=x", fetched=True))
    insert_item(paths.db_path, _web_item("https://example.com/post"))
    # block the survivor's scroll rewrite: a file squats where its dir must be
    shutil.rmtree(paths.scrolls_dir / "web")
    (paths.scrolls_dir / "web").write_text("not a directory", encoding="utf-8")

    report = run_doctor(paths, fix=True)

    [group] = report["duplicates"]
    assert group["status"] == "failed"
    assert group["error"]
    assert len(list_items(paths.db_path)) == 2  # a failed merge mutates nothing


def test_merged_item_stays_searchable(paths):
    junk = "https://example.com/post?utm_source=x"
    insert_item(paths.db_path, _web_item(junk, fetched=True))
    insert_item(paths.db_path, _web_item("https://example.com/post"))

    run_doctor(paths, fix=True)

    hits = search_items(paths.db_path, "post things")
    assert [hit.id for hit in hits] == [make_item_id("web", None, "https://example.com/post")]


# --- missing scroll files ---


def test_finds_missing_scroll_file(paths):
    rendered = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    (paths.root / rendered.markdown_path).unlink()

    report = run_doctor(paths)

    assert report["issues"] == 1
    assert report["missing_scrolls"] == [
        {"id": rendered.id, "path": rendered.markdown_path, "status": "found"}
    ]


def test_fix_rewrites_missing_scroll_from_the_index(paths):
    rendered = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    (paths.root / rendered.markdown_path).unlink()

    report = run_doctor(paths, fix=True)

    assert report["fixed"] == 1
    assert report["missing_scrolls"][0]["status"] == "rewritten"
    assert (paths.root / rendered.markdown_path).exists()
    assert run_doctor(paths)["issues"] == 0


def test_fix_reports_a_scroll_it_cannot_rewrite(paths):
    rendered = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    (paths.root / rendered.markdown_path).unlink()
    # block the rewrite: a file squats where the scroll's directory must be
    shutil.rmtree(paths.scrolls_dir / "web")
    (paths.scrolls_dir / "web").write_text("not a directory", encoding="utf-8")

    report = run_doctor(paths, fix=True)

    [entry] = report["missing_scrolls"]
    assert entry["status"] == "failed"
    assert entry["error"]
    assert report["issues"] == 1
    assert report["fixed"] == 0


# --- missing media files ---


def test_finds_missing_captured_media_file(paths):
    item = _web_item(
        "https://example.com/post", fetched=True,
        media=({"type": "photo", "url": "https://example.com/p.jpg",
                "path": "media/web/p-1.jpg"},))
    insert_item(paths.db_path, item)

    report = run_doctor(paths)

    assert report["missing_media"] == [
        {"id": item.id, "path": "media/web/p-1.jpg",
         "url": "https://example.com/p.jpg", "status": "found"}
    ]
    assert report["issues"] == 1


def test_uncaptured_media_refs_are_not_drift(paths):
    # a ref without a recorded path was never captured; that is normal
    # pipeline state for `scrolls media` to handle, not drift
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        media=({"type": "photo", "url": "https://example.com/p.jpg"},)))
    assert run_doctor(paths)["missing_media"] == []


def test_fix_leaves_missing_media_to_scrolls_media(paths):
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        media=({"type": "photo", "url": "https://example.com/p.jpg",
                "path": "media/web/p-1.jpg"},)))

    report = run_doctor(paths, fix=True)

    assert report["missing_media"][0]["status"] == "found"  # not touched
    assert report["issues"] == 1
    assert report["fixed"] == 0


# --- orphan scroll files ---


def test_finds_orphan_scroll_files(paths):
    _rendered(paths, _web_item("https://example.com/post", fetched=True))
    stray = paths.scrolls_dir / "web" / "deleted-item.md"
    stray.write_text("# leftover\n", encoding="utf-8")

    report = run_doctor(paths)

    assert report["orphan_scrolls"] == [
        {"path": "scrolls/web/deleted-item.md", "status": "found"}
    ]
    assert report["issues"] == 1


def test_fix_never_deletes_orphan_scrolls(paths):
    stray = paths.scrolls_dir / "web" / "deleted-item.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("# leftover\n", encoding="utf-8")

    report = run_doctor(paths, fix=True)

    assert stray.exists()
    assert report["orphan_scrolls"][0]["status"] == "found"
    assert report["fixed"] == 0


# --- FTS index drift ---


def _corrupt_fts(db_path):
    """Plant a phantom index entry with no items row behind it."""
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO items_fts(rowid, title, summary, extracted_text) "
                "VALUES (999, 'ghost', '', '')"
            )
    finally:
        conn.close()


def test_finds_fts_drift(paths):
    insert_item(paths.db_path, _web_item("https://example.com/post", fetched=True))
    _corrupt_fts(paths.db_path)

    report = run_doctor(paths)

    assert report["fts"] == {"in_sync": False, "status": "found"}
    assert report["issues"] == 1


def test_fix_rebuilds_drifted_fts(paths):
    insert_item(paths.db_path, _web_item("https://example.com/post", fetched=True))
    _corrupt_fts(paths.db_path)

    report = run_doctor(paths, fix=True)

    assert report["fts"] == {"in_sync": True, "status": "rebuilt"}
    assert report["fixed"] == 1
    assert run_doctor(paths)["issues"] == 0


def test_fts_check_degrades_on_old_sqlite(paths, monkeypatch):
    # before SQLite 3.42 'integrity-check' cannot verify the index
    # against the content table; doctor says so instead of guessing
    monkeypatch.setattr("scrolls.doctor.sqlite3.sqlite_version_info", (3, 41, 0))
    insert_item(paths.db_path, _web_item("https://example.com/post", fetched=True))

    report = run_doctor(paths)

    assert report["fts"] == {"in_sync": None, "status": "unsupported"}
    assert report["issues"] == 0



@pytest.mark.parametrize("fix", [False, True])
def test_read_only_database_leaves_fts_unchecked_not_out_of_sync(paths, fix):
    # the integrity check is an INSERT; SQLITE_READONLY says nothing about
    # the index, so it must not be reported (or "repaired") as drift
    insert_item(paths.db_path, _web_item("https://example.com/post", fetched=True))
    paths.db_path.chmod(0o444)
    try:
        report = run_doctor(paths, fix=fix)
    finally:
        paths.db_path.chmod(0o644)

    assert report["fts"] == {"in_sync": None, "status": "unavailable"}
    assert report["issues"] == 0
    assert run_doctor(paths)["fts"] == {"in_sync": True, "status": "ok"}

@pytest.mark.parametrize("fix", [False, True])
def test_fts_writer_lock_is_not_corruption(paths, monkeypatch, fix):
    # A concurrent writer admits readers but blocks the integrity-check INSERT.
    connect = sqlite3.connect
    writer = connect(paths.db_path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **{**kw, "timeout": 0}))
        report = run_doctor(paths, fix=fix)
        assert report["fts"] == {"in_sync": None, "status": "unavailable"}
        assert report["issues"] == report["fixed"] == 0
    finally:
        writer.close()
    assert run_doctor(paths)["fts"]["status"] == "ok"


@pytest.mark.parametrize("result", [False, None])
def test_unverified_fts_rebuild_does_not_claim_a_repair(paths, monkeypatch, capsys, result):
    _corrupt_fts(paths.db_path)
    checks = iter([False, result])
    with monkeypatch.context() as patch:
        patch.setattr("scrolls.doctor._fts_in_sync", lambda conn: next(checks))
        assert main(["doctor", "--fix"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["issues"] == 1
    assert report["fixed"] == 0
    assert report["fts"] == {"in_sync": result, "status": "rebuild_failed"}
    # A failed verification must roll the repair transaction back.
    assert run_doctor(paths)["fts"]["status"] == "found"


def test_missing_fts_table_is_a_failed_check_not_a_rebuild(paths, capsys):
    with sqlite3.connect(paths.db_path) as conn:
        conn.execute("DROP TABLE items_fts")
    conn.close()
    assert main(["doctor", "--fix"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["fts"]["status"] == "check_failed"
    assert report["fts"]["in_sync"] is None
    assert "items_fts" in report["fts"]["error"]
    assert report["issues"] == 1 and report["fixed"] == 0


# --- CLI ---


def test_doctor_clean_library_exits_zero(paths, capsys):
    _rendered(paths, _web_item("https://example.com/post", fetched=True))
    exit_code = main(["doctor"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["issues"] == 0


def test_doctor_before_init_exits_zero(scrolls_home, capsys):
    exit_code = main(["doctor"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["issues"] == 0
    assert not scrolls_home.exists()  # doctor never creates a library


def test_doctor_reports_issues_and_exits_one(paths, capsys):
    insert_item(paths.db_path, _web_item("https://example.com/post?utm_source=x"))
    insert_item(paths.db_path, _web_item("https://example.com/post"))

    exit_code = main(["doctor"])

    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["issues"] == 1
    assert payload["fixed"] == 0
    assert len(list_items(paths.db_path)) == 2  # report mode never mutates


def test_doctor_fix_repairs_everything_fixable_and_exits_zero(paths, capsys):
    insert_item(paths.db_path, _web_item("https://example.com/post?utm_source=x", fetched=True))
    insert_item(paths.db_path, _web_item("https://example.com/post"))
    rendered = _rendered(paths, _web_item("https://example.com/other", fetched=True,
                                          title="Other"))
    (paths.root / rendered.markdown_path).unlink()
    _corrupt_fts(paths.db_path)

    exit_code = main(["doctor", "--fix"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["issues"] == 3
    assert payload["fixed"] == 3


def test_doctor_fix_exits_one_when_unfixable_drift_remains(paths, capsys):
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        media=({"type": "photo", "url": "https://example.com/p.jpg",
                "path": "media/web/p-1.jpg"},)))

    exit_code = main(["doctor", "--fix"])

    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["issues"] == 1
    assert payload["fixed"] == 0


# --- custody integrity audit (ADR 0097) ---


def test_clean_library_scores_full_custody(paths):
    _rendered(paths, _web_item("https://example.com/post", fetched=True,
                               extracted_text="full body", content_hash="sha256:123"))
    custody = run_doctor(paths)["custody"]
    assert custody["score"] == 100
    assert custody["issues"] == 0
    assert custody["findings"] == []
    assert custody["tiers"]["full"] == 1


def test_empty_library_scores_full_custody(paths):
    custody = run_doctor(paths)["custody"]
    assert custody["score"] == 100
    assert custody["tiers"] == {"full": 0, "partial": 0, "reference": 0}


def test_custody_report_counts_each_fidelity_tier(paths):
    insert_item(paths.db_path, _web_item(
        "https://example.com/full", fetched=True,
        extracted_text="full body", content_hash="sha256:123"))
    insert_item(paths.db_path, _web_item(
        "https://example.com/partial", extracted_text="partial", content_hash=None))
    insert_item(paths.db_path, _web_item("https://example.com/ref"))

    tiers = run_doctor(paths)["custody"]["tiers"]
    assert tiers == {"full": 1, "partial": 1, "reference": 1}


def test_custody_by_source_is_empty_for_an_empty_library(paths):
    # no held items → no sources → the honest empty map (a stable shape, never None)
    assert run_doctor(paths)["custody"]["by_source"] == {}


def test_custody_by_source_groups_each_source(paths):
    # the audit names which source's custody is weakest: a per-source split of
    # the same fidelity/drift aggregate (roadmap H104), source keys sorted.
    insert_item(paths.db_path, _web_item(
        "https://example.com/full", fetched=True,
        extracted_text="full body", content_hash="sha256:123"))
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference
    insert_item(paths.db_path, ScrollItem(
        id="arxiv:1", source="arxiv", source_id="1",
        url="https://arxiv.org/abs/1", saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="paper body", content_hash="sha256:abc", stage="fetched"))

    by_source = run_doctor(paths)["custody"]["by_source"]
    assert list(by_source) == ["arxiv", "web"]  # sorted keys
    assert by_source["arxiv"]["tiers"] == {"full": 1, "partial": 0, "reference": 0}
    assert by_source["web"]["tiers"] == {"full": 1, "partial": 0, "reference": 1}
    # never verified → both sources' items are unverified
    assert by_source["arxiv"]["drift"]["unverified"] == 1
    assert by_source["web"]["drift"]["unverified"] == 2


def test_custody_by_source_carries_the_drift_posture_per_source(paths):
    # a drifted web item and an unchanged arxiv one: each source reports its own
    # posture, read from the same ledger the whole-library drift block aggregates.
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        extracted_text="body", content_hash="sha256:old"))
    insert_item(paths.db_path, ScrollItem(
        id="arxiv:1", source="arxiv", source_id="1",
        url="https://arxiv.org/abs/1", saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="paper", content_hash="sha256:p", stage="fetched"))
    web_id = _web_item("https://example.com/post").id
    record_events(paths.db_path, [
        CustodyEvent(web_id, "2026-06-15T00:00:00+00:00", "drifted",
                     "sha256:old", "sha256:new", None),
        CustodyEvent("arxiv:1", "2026-06-15T00:00:00+00:00", "unchanged",
                     "sha256:p", "sha256:p", None),
    ])

    by_source = run_doctor(paths)["custody"]["by_source"]
    assert by_source["web"]["drift"]["drifted"] == 1
    assert by_source["arxiv"]["drift"]["verified"] == 1


def test_custody_by_source_tallies_sum_to_the_whole_library_block(paths):
    # the load-bearing convergence (H50, per source): summing the per-source
    # tallies re-counts the whole library, so by_source can never disagree with
    # the custody block it splits.
    insert_item(paths.db_path, _web_item(
        "https://example.com/full", fetched=True,
        extracted_text="full body", content_hash="sha256:1"))
    insert_item(paths.db_path, _web_item(
        "https://example.com/partial", extracted_text="partial", content_hash=None))
    insert_item(paths.db_path, ScrollItem(
        id="arxiv:1", source="arxiv", source_id="1",
        url="https://arxiv.org/abs/1", saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="paper", content_hash="sha256:p", stage="fetched"))

    custody = run_doctor(paths)["custody"]
    by_source = custody["by_source"]
    # tiers sum to the whole-library `tiers`
    summed_tiers = {tier: 0 for tier in ("full", "partial", "reference")}
    for counts in by_source.values():
        for tier, n in counts["tiers"].items():
            summed_tiers[tier] += n
    assert summed_tiers == custody["tiers"]
    # drift postures sum to the whole-library drift block (verified ≡ unchanged)
    summed_drift = {p: 0 for p in ("verified", "unverified", "drifted", "rotted", "error")}
    for counts in by_source.values():
        for posture, n in counts["drift"].items():
            summed_drift[posture] += n
    drift = custody["drift"]
    assert summed_drift == {
        "verified": drift["unchanged"], "unverified": drift["unverified"],
        "drifted": drift["drifted"], "rotted": drift["rotted"], "error": drift["error"],
    }


def test_custody_by_source_never_feeds_issues_or_the_exit_code(paths):
    # report-only like the rest of the custody block: a weak per-source custody
    # picture is a view, never a structural issue.
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference-only
    report = run_doctor(paths)
    assert report["custody"]["by_source"]["web"]["tiers"]["reference"] == 1
    assert report["issues"] == 0


def test_custody_by_source_carries_per_source_coverage(paths):
    # roadmap H121: each by_source entry carries its own coverage {verified, total}
    # over that source's verifiable (hash-bearing) held items — so the audit names
    # which source is least *covered* (most never-checked), not just most drifted.
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        extracted_text="body", content_hash="sha256:old"))
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference-only
    insert_item(paths.db_path, ScrollItem(
        id="arxiv:1", source="arxiv", source_id="1",
        url="https://arxiv.org/abs/1", saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="paper", content_hash="sha256:p", stage="fetched"))
    record_events(paths.db_path, [
        CustodyEvent(_web_item("https://example.com/post").id,
                     "2026-06-15T00:00:00+00:00", "unchanged",
                     "sha256:old", "sha256:old", None),
    ])

    by_source = run_doctor(paths)["custody"]["by_source"]
    # web: one hash-bearing item verified, the reference-only one excluded → 1 of 1
    assert by_source["web"]["coverage"] == {"verified": 1, "total": 1}
    # arxiv: one hash-bearing item, never verified → 0 of 1
    assert by_source["arxiv"]["coverage"] == {"verified": 0, "total": 1}


def test_custody_by_source_coverage_sums_to_the_whole_drift_coverage(paths):
    # the coverage-axis convergence (the H121 sibling of the tiers/drift
    # sum-to-whole): summing the per-source coverage re-counts the whole-library
    # drift.coverage, so by_source can never disagree with it.
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        extracted_text="body", content_hash="sha256:w"))
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference-only
    insert_item(paths.db_path, ScrollItem(
        id="arxiv:1", source="arxiv", source_id="1",
        url="https://arxiv.org/abs/1", saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="paper", content_hash="sha256:p", stage="fetched"))
    record_events(paths.db_path, [
        CustodyEvent(_web_item("https://example.com/post").id,
                     "2026-06-15T00:00:00+00:00", "unchanged",
                     "sha256:w", "sha256:w", None),
    ])

    custody = run_doctor(paths)["custody"]
    summed = {"verified": 0, "total": 0}
    for counts in custody["by_source"].values():
        summed["verified"] += counts["coverage"]["verified"]
        summed["total"] += counts["coverage"]["total"]
    assert summed == custody["drift"]["coverage"]


def test_custody_by_source_coverage_excludes_reference_only(paths):
    # a source holding only reference-only items has no verifiable items, so its
    # coverage denominator is 0 (can reach full, never stuck below 100%).
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference-only
    by_source = run_doctor(paths)["custody"]["by_source"]
    assert by_source["web"]["coverage"] == {"verified": 0, "total": 0}


# --- at-risk works: the consolidation custody alarm (roadmap H263) ---
# A work is *at risk* when NO representation is safely held (the H261
# `safely_held == False` set) — every copy degraded or moved, no unmoved full form
# anywhere. The work-level analogue of the per-source weakest-source flag.


def _rep(item_id, doi, tier, **overrides):
    """A representation of the work `doi` at the given fidelity tier (links to doi.org)."""
    fields = dict(
        id=item_id, source=item_id.split(":")[0],
        source_id=item_id.split(":", 1)[1] if ":" in item_id else None,
        url=f"https://example.org/{item_id}", saved_at="2026-06-12T08:00:00+00:00",
        links=(f"https://doi.org/{doi}",), stage="rendered",
    )
    if tier == "full":
        fields.update(extracted_text="body", content_hash=f"sha256:{item_id}")
    elif tier == "partial":
        fields.update(summary="a summary")
    fields.update(overrides)
    return ScrollItem(**fields)


def _seed_works_custody_mix(paths):
    """Three 2-rep works: X at risk (full+drifted, ref), Y safely held (full+verified,
    partial), Z most at risk (all reference). Returns nothing — seeds the library."""
    for item in [
        _rep("arxiv:x", "10.1000/x", "full"),
        _rep("crossref:cx", "10.1000/x", "reference"),
        _rep("biorxiv:y", "10.2000/y", "full"),
        _rep("pubmed:y", "10.2000/y", "partial"),
        _rep("arxiv:z", "10.3000/z", "reference"),
        _rep("crossref:cz", "10.3000/z", "reference"),
    ]:
        insert_item(paths.db_path, item)
    record_events(paths.db_path, [
        CustodyEvent(item_id="arxiv:x", checked_at="2026-06-14T00:00:00+00:00",
                     status="drifted", prior_hash="sha256:a", observed_hash="sha256:b"),
        CustodyEvent(item_id="biorxiv:y", checked_at="2026-06-14T00:00:00+00:00",
                     status="unchanged", prior_hash="sha256:c", observed_hash="sha256:c"),
    ])


def test_custody_works_flags_the_at_risk_works(paths):
    # 2 of 3 works at risk (X holds a full-but-drifted copy; Z holds nothing
    # re-derivable); Y is safely held by its full+verified preprint, so excluded.
    _seed_works_custody_mix(paths)
    works = run_doctor(paths)["custody"]["works"]
    assert works["status"] == "ok"
    assert works["total"] == 3
    assert works["at_risk"] == 2


def test_custody_works_names_the_lowest_ceiling_work_as_most_at_risk(paths):
    # Z (all-reference: no content held anywhere) outranks X (still holds a full,
    # only-drifted copy) — worst fidelity ceiling wins.
    _seed_works_custody_mix(paths)
    most = run_doctor(paths)["custody"]["works"]["most_at_risk"]
    assert most["doi"] == "10.3000/z"
    assert most["url"] == "https://doi.org/10.3000/z"
    assert most["canonical"] == "crossref:cz"  # crossref outranks arxiv
    assert most["representations"] == 2
    assert most["custody"] == {
        "best_fidelity": "reference", "safest_drift": "unverified", "safely_held": False,
    }
    assert most["reason"] == (
        "no representation is both full and unmoved "
        "(best held reference, safest drift unverified)"
    )


def test_custody_works_never_feeds_issues_or_the_exit_code(paths):
    # at-risk works are a custody *report*, like drift — doctor cannot repair an
    # upstream move, so they never bump the structural issue count or the exit code.
    _seed_works_custody_mix(paths)
    report = run_doctor(paths)
    assert report["custody"]["works"]["at_risk"] == 2
    assert report["issues"] == 0
    assert main(["doctor"]) == 0  # healthy exit despite the consolidation loss


def test_custody_works_is_ok_and_empty_when_every_work_is_safely_held(paths):
    # two works, each with a full+unverified rep (never checked, so safely held) →
    # computed (status ok), none at risk, no work named.
    for item in [
        _rep("arxiv:a", "10.1000/a", "full"),
        _rep("crossref:ca", "10.1000/a", "reference"),
        _rep("biorxiv:b", "10.2000/b", "full"),
        _rep("crossref:cb", "10.2000/b", "reference"),
    ]:
        insert_item(paths.db_path, item)
    works = run_doctor(paths)["custody"]["works"]
    assert works == {"status": "ok", "total": 2, "at_risk": 0, "most_at_risk": None}


def test_custody_works_on_an_empty_library_is_ok_with_no_works(paths):
    # an initialized but empty library computes the signal (status ok): 0 works.
    works = run_doctor(paths)["custody"]["works"]
    assert works == {"status": "ok", "total": 0, "at_risk": 0, "most_at_risk": None}


def test_custody_works_on_an_uninitialized_library_is_skipped(scrolls_home):
    # no database → the early return leaves the honest skipped default, never a
    # fabricated "0 at risk" the audit never computed.
    works = run_doctor(get_paths())["custody"]["works"]
    assert works == {
        "status": "skipped", "total": 0, "at_risk": 0, "most_at_risk": None,
    }


# --- per-source scoped audit (roadmap H162) ---


def _arxiv_item(suffix, **overrides):
    """A source_id-identity arxiv item (a second source for scope tests)."""
    fields = dict(
        id=f"arxiv:{suffix}", source="arxiv", source_id=suffix,
        url=f"https://arxiv.org/abs/{suffix}", saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="paper body", content_hash=f"sha256:{suffix}", stage="fetched",
    )
    fields.update(overrides)
    return ScrollItem(**fields)


def _seed_two_sources(paths):
    """One full web item, one reference-only web item, one full arxiv item."""
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", fetched=True,
        extracted_text="body", raw_text="<raw>body</raw>", content_hash="sha256:w"))
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference-only
    insert_item(paths.db_path, _arxiv_item("1"))


def test_doctor_source_scopes_the_custody_view_to_one_source(paths):
    # --source narrows the whole audit to that source's held items: tiers/drift
    # count only web, and by_source collapses to the singleton {web: ...}.
    _seed_two_sources(paths)
    custody = run_doctor(paths, source="web")["custody"]
    # web holds one full + one reference (the arxiv full item is excluded)
    assert custody["tiers"] == {"full": 1, "partial": 0, "reference": 1}
    assert list(custody["by_source"]) == ["web"]  # present-and-singleton
    assert custody["by_source"]["web"]["tiers"] == {"full": 1, "partial": 0, "reference": 1}
    # only web's two items are counted as unverified (arxiv's is not in scope)
    assert custody["drift"]["unverified"] == 2


def test_doctor_source_audit_equals_the_whole_library_by_source_slice(paths):
    # the load-bearing convergence (pinned cross-surface in
    # test_custody_convergence.py): a --source S audit's tiers/drift/coverage
    # equals the whole-library audit's by_source[S] — same held subset, same tally.
    _seed_two_sources(paths)
    record_events(paths.db_path, [
        CustodyEvent(_web_item("https://example.com/post").id,
                     "2026-06-15T00:00:00+00:00", "unchanged",
                     "sha256:w", "sha256:w", None),
    ])
    whole = run_doctor(paths)["custody"]["by_source"]["web"]
    scoped = run_doctor(paths, source="web")["custody"]
    assert scoped["tiers"] == whole["tiers"]
    assert scoped["by_source"]["web"]["drift"] == whole["drift"]
    assert scoped["drift"]["coverage"] == whole["coverage"] == {"verified": 1, "total": 1}


def test_doctor_source_narrows_the_drift_events_to_that_source(paths):
    # the offending-id lists narrow too, not just the counts: a drifted web item
    # and a drifted arxiv item, scoped to web → only web's event is listed.
    _seed_two_sources(paths)
    web_id = _web_item("https://example.com/post").id
    record_events(paths.db_path, [
        CustodyEvent(web_id, "2026-06-15T00:00:00+00:00", "drifted",
                     "sha256:w", "sha256:new", None),
        CustodyEvent("arxiv:1", "2026-06-15T00:00:00+00:00", "drifted",
                     "sha256:1", "sha256:new", None),
    ])
    scoped = run_doctor(paths, source="web")["custody"]["drift"]
    assert scoped["drifted"] == 1
    assert [e["id"] for e in scoped["events"]] == [web_id]


def test_doctor_source_narrows_enrichment_stale_to_that_source(paths):
    # the enrichment offending-id list + count narrow to the scoped source, and
    # equal the whole-library enrichment.by_source[S] entry by construction.
    from scrolls.classify import RULESET_FINGERPRINT

    def _classified(item, ruleset):
        return replace(item, category="tutorial", provenance={
            "classified_by": "rules-v1", "classified_basis": "weak-source",
            "classified_ruleset": ruleset})

    insert_item(paths.db_path, _classified(
        _web_item("https://example.com/post", fetched=True), "deadbeef0000"))
    insert_item(paths.db_path, _classified(_arxiv_item("1"), "cafe00000000"))
    whole = run_doctor(paths)["custody"]["enrichment"]
    assert whole["by_source"] == {"arxiv": 1, "web": 1}

    scoped = run_doctor(paths, source="web")["custody"]["enrichment"]
    assert scoped["stale"] == whole["by_source"]["web"] == 1
    assert [entry["id"] for entry in scoped["items"]] == [
        _web_item("https://example.com/post").id]
    assert scoped["by_source"] == {"web": 1}  # the singleton offenders map


def test_doctor_unknown_source_is_the_honest_empty_audit(paths):
    # an unknown source holds nothing → the empty audit (score 100, zeroed
    # counts, empty by_source), never an error.
    _seed_two_sources(paths)
    report = run_doctor(paths, source="ghost")
    custody = report["custody"]
    assert custody["score"] == 100  # empty is healthy
    assert custody["tiers"] == {"full": 0, "partial": 0, "reference": 0}
    assert custody["by_source"] == {}
    assert custody["drift"]["checked"] == 0 and custody["drift"]["unverified"] == 0
    assert report["issues"] == 0
    assert main(["doctor", "--source", "ghost"]) == 0


def test_doctor_source_skips_orphan_and_fts_checks(paths):
    # the two non-source-attributable checks are skipped under --source: another
    # source's owned scroll is never an orphan, a genuine stray .md is left to the
    # whole-library audit, and the single FTS index reports its skipped default.
    rendered_arxiv = _rendered(paths, _arxiv_item("1"))
    assert rendered_arxiv.markdown_path  # arxiv's scroll is on disk, owned by arxiv
    stray = paths.scrolls_dir / "stray.md"
    stray.write_text("orphaned, owned by no item")

    scoped = run_doctor(paths, source="web")
    assert scoped["orphan_scrolls"] == []  # arxiv's scroll + the stray are not web's
    assert scoped["fts"] == {"in_sync": None, "status": "skipped"}
    assert scoped["issues"] == 0  # nothing web-attributable

    # sanity: the whole-library audit *does* flag the stray orphan
    whole = run_doctor(paths)
    assert [o["path"] for o in whole["orphan_scrolls"]] == [str(stray.relative_to(paths.root))]


def test_doctor_source_skips_the_at_risk_works_alarm(paths):
    # a work spans sources (arxiv preprint + crossref record), so a --source-scoped
    # item set fragments works: the at-risk-works alarm is whole-library only, the
    # third non-source-attributable check. Scoped → the honest skipped default.
    _seed_works_custody_mix(paths)
    scoped = run_doctor(paths, source="arxiv")["custody"]["works"]
    assert scoped == {
        "status": "skipped", "total": 0, "at_risk": 0, "most_at_risk": None,
    }
    # sanity: the unscoped audit *does* see the at-risk works
    assert run_doctor(paths)["custody"]["works"]["at_risk"] == 2


def test_doctor_source_reports_only_that_sources_missing_scrolls(paths):
    # a missing scroll for each source: scoped to web, only web's is a finding and
    # only it drives the exit code (whole-audit semantics, scoped to the source).
    web = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    arxiv = _rendered(paths, _arxiv_item("1"))
    (paths.root / web.markdown_path).unlink()
    (paths.root / arxiv.markdown_path).unlink()

    scoped = run_doctor(paths, source="web")
    assert [m["id"] for m in scoped["missing_scrolls"]] == [web.id]
    assert scoped["issues"] == 1
    assert main(["doctor", "--source", "web"]) == 1  # web's drift fails the exit code


def test_doctor_source_fix_repairs_only_that_source(paths):
    # --source composes with --fix on the attributable repairs: it rewrites web's
    # missing scroll and leaves arxiv's gone (a whole-library --fix repairs both).
    web = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    arxiv = _rendered(paths, _arxiv_item("1"))
    (paths.root / web.markdown_path).unlink()
    (paths.root / arxiv.markdown_path).unlink()

    report = run_doctor(paths, source="web", fix=True)
    assert report["fixed"] == 1
    assert (paths.root / web.markdown_path).exists()  # web's scroll rebuilt
    assert not (paths.root / arxiv.markdown_path).exists()  # arxiv's left for later
    # the whole-library audit now sees only arxiv's scroll still missing
    whole = run_doctor(paths)
    assert [m["id"] for m in whole["missing_scrolls"]] == [arxiv.id]


def test_custody_flags_a_rendered_scroll_gone_from_disk(paths):
    rendered = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    (paths.root / rendered.markdown_path).unlink()

    custody = run_doctor(paths)["custody"]
    [finding] = custody["findings"]
    assert finding == {
        "id": rendered.id, "tier": "full", "issues": ["missing_scroll"],
        "status": "found",
    }
    assert custody["issues"] == 1


def test_custody_missing_scroll_does_not_double_count_structural_issues(paths):
    # a deleted scroll is one drift, surfaced by the structural check (which
    # repairs it and drives the exit code) and mirrored in the custody view —
    # it must never be counted twice in the headline `issues`.
    rendered = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    (paths.root / rendered.markdown_path).unlink()

    report = run_doctor(paths)
    assert report["issues"] == 1  # structural only, not inflated by custody
    assert report["custody"]["issues"] == 1


def test_custody_flags_a_hash_with_no_body_to_reproduce(paths):
    # we kept a fingerprint but lost the content it fingerprints: we can no
    # longer reproduce or verify what we claim to hold
    insert_item(paths.db_path, _web_item(
        "https://example.com/post", content_hash="sha256:orphan", stage="fetched"))

    custody = run_doctor(paths)["custody"]
    [finding] = custody["findings"]
    assert finding["issues"] == ["unrederivable_hash"]
    assert custody["issues"] == 1


def test_custody_flags_held_content_with_no_provenance(paths):
    # content is held but nothing records where it came from
    insert_item(paths.db_path, ScrollItem(
        id="web:orphan", source="web", source_id=None, url="",
        saved_at="2026-06-12T08:00:00+00:00",
        extracted_text="body with no origin", stage="fetched"))

    custody = run_doctor(paths)["custody"]
    [finding] = custody["findings"]
    assert finding["issues"] == ["missing_provenance"]


def test_custody_reference_only_item_is_honest_not_a_finding(paths):
    # a pointer we deliberately hold by reference is complete custody, so it
    # carries no finding and does not lower the score
    insert_item(paths.db_path, _web_item("https://example.com/ref"))
    custody = run_doctor(paths)["custody"]
    assert custody["findings"] == []
    assert custody["score"] == 100


def test_custody_score_is_percent_of_items_free_of_findings(paths):
    # three honest items, one with an unrederivable hash -> 75% clean
    insert_item(paths.db_path, _web_item(
        "https://example.com/a", fetched=True, extracted_text="a", content_hash="sha256:a"))
    insert_item(paths.db_path, _web_item("https://example.com/b", extracted_text="b"))
    insert_item(paths.db_path, _web_item("https://example.com/c"))
    insert_item(paths.db_path, _web_item(
        "https://example.com/d", content_hash="sha256:orphan", stage="fetched"))

    custody = run_doctor(paths)["custody"]
    assert custody["issues"] == 1
    assert custody["score"] == 75


def test_doctor_cli_emits_the_custody_report(paths, capsys):
    insert_item(paths.db_path, _web_item(
        "https://example.com/full", fetched=True,
        extracted_text="full body", content_hash="sha256:123"))

    main(["doctor"])
    custody = json.loads(capsys.readouterr().out)["custody"]
    from scrolls.classify import RULESET_FINGERPRINT
    assert custody == {
        "score": 100, "issues": 0,
        "tiers": {"full": 1, "partial": 0, "reference": 0},
        "by_source": {
            # one held web item, full fidelity, never verified — one verifiable
            # (hash-bearing) item, 0 of 1 covered (H121)
            "web": {
                "tiers": {"full": 1, "partial": 0, "reference": 0},
                "drift": {"verified": 0, "unverified": 1, "drifted": 0,
                          "rotted": 0, "error": 0},
                "coverage": {"verified": 0, "total": 1},
            },
        },
        "findings": [],
        "drift": {
            "basis": "last_verify", "as_of": None,
            "checked": 0, "unverified": 1,
            "unchanged": 0, "drifted": 0, "rotted": 0,
            "error": 0,
            "coverage": {"verified": 0, "total": 1},
            "events": [],
        },
        "conflicts": {
            # no recorded import conflict — the honest all-zero aggregate, the
            # read-aggregate sibling of the drift block (H275, ADR 0104)
            "basis": "import_ledger", "as_of": None, "items": 0, "events": [],
        },
        "enrichment": {
            # the seeded item carries no engine classification, so nothing to
            # measure for ruleset staleness — an honest, all-zero block
            "basis": "ruleset_fingerprint", "current_ruleset": RULESET_FINGERPRINT,
            "classified": 0, "current": 0, "stale": 0, "unfingerprinted": 0,
            "items": [], "by_source": {},
        },
        "summaries": {
            # one item, so no ≥2-member concept is eligible for a summary —
            # the all-zero block (the summary-axis counterpart of enrichment)
            "basis": "members_hash",
            "eligible": 0, "summarized": 0, "current": 0, "stale": 0, "never": 0,
            "items": [], "by_source": {},
        },
        "works": {
            # one item with no DOI → no multi-representation work, so the
            # at-risk-works alarm is computed (status ok) and names none (H263)
            "status": "ok", "total": 0, "at_risk": 0, "most_at_risk": None,
        },
        "archive": {
            # no accept-incoming adoption has archived a prior, so the integrity
            # check is computed (status ok) and finds nothing to verify (H293)
            "status": "ok", "checked": 0, "mismatched": 0, "events": [],
        },
        "content_duplicates": {
            # one item → no content_hash is shared across ids, so the redundancy
            # report is computed (status ok) and flags no group (H325)
            "status": "ok", "groups": [], "total_groups": 0, "total_items": 0,
        },
        "posture": {
            # every block above is clean → the whole-library custody verdict is
            # sound, no contributing reasons (custody-vision §3.1, H369)
            "verdict": "sound", "reasons": [],
        },
    }


# --- custody drift/rot aggregation (ADR 0098) ---


def _record(paths, item_id, status, *, prior="sha256:old", observed="sha256:old",
            detail=None):
    record_events(paths.db_path, [
        CustodyEvent(item_id, "2026-06-15T00:00:00+00:00", status, prior, observed, detail),
    ])


def test_drift_report_is_empty_without_any_verification(paths):
    insert_item(paths.db_path, _web_item("https://example.com/a", fetched=True))
    drift = run_doctor(paths)["custody"]["drift"]
    assert drift == {
        # the held item has never been verified: it is unverified, not clean,
        # and the block names its basis as the ledger, not a live re-check
        "basis": "last_verify", "as_of": None,
        "checked": 0, "unverified": 1,
        "unchanged": 0, "drifted": 0, "rotted": 0,
        "error": 0, "events": [],
        # one hash-bearing held item, never verified → 0 of 1 covered (H113)
        "coverage": {"verified": 0, "total": 1},
    }


def test_drift_report_counts_each_verdict(paths):
    a = insert_and_id(paths, "https://example.com/a")
    b = insert_and_id(paths, "https://example.com/b")
    c = insert_and_id(paths, "https://example.com/c")
    _record(paths, a, "unchanged")
    _record(paths, b, "drifted", observed="sha256:new")
    _record(paths, c, "rotted", observed=None, detail="gone")

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["checked"] == 3
    assert drift["unverified"] == 0  # every held item has a ledger verdict
    assert (drift["unchanged"], drift["drifted"], drift["rotted"], drift["error"]) == (
        1, 1, 1, 0,
    )
    # only the actionable losses (drift + rot) are itemized, sorted by id
    assert [e["id"] for e in drift["events"]] == sorted([b, c])
    assert {e["status"] for e in drift["events"]} == {"drifted", "rotted"}


def test_drift_names_held_items_never_verified_as_unverified(paths):
    # one item verified, two never checked: the two are unverified, NOT folded
    # into "unchanged" — "not in the drift counts" must never read as "clean"
    a = insert_and_id(paths, "https://example.com/a")
    insert_and_id(paths, "https://example.com/b")
    insert_and_id(paths, "https://example.com/c")
    _record(paths, a, "unchanged")

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["checked"] == 1
    assert drift["unverified"] == 2
    assert drift["unchanged"] == 1  # only the verified item, not the other two


def test_drift_states_its_verdicts_are_as_of_the_last_verify(paths):
    # the block is honest that its verdicts come from the ledger (the last
    # `scrolls verify`), not a live re-check this run, and how fresh that is
    a = insert_and_id(paths, "https://example.com/a")
    record_events(paths.db_path, [
        CustodyEvent(a, "2026-06-10T00:00:00+00:00", "unchanged",
                     "sha256:old", "sha256:old", None),
        CustodyEvent(a, "2026-06-14T12:00:00+00:00", "unchanged",
                     "sha256:old", "sha256:old", None),
    ])

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["basis"] == "last_verify"
    # as_of is the freshest verdict the picture rests on, not "now"
    assert drift["as_of"] == "2026-06-14T12:00:00+00:00"


def test_drift_report_uses_only_the_latest_event_per_item(paths):
    a = insert_and_id(paths, "https://example.com/a")
    _record(paths, a, "drifted", observed="sha256:new")
    _record(paths, a, "unchanged")  # a later re-verify found it back in sync

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["checked"] == 1
    assert drift["unchanged"] == 1
    assert drift["drifted"] == 0
    assert drift["events"] == []


def test_drift_report_ignores_events_for_deleted_items(paths):
    # a verdict for an item no longer in the library is not this library's drift
    _record(paths, "web:ghost", "rotted", observed=None, detail="gone")
    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["checked"] == 0
    assert drift["events"] == []


def test_drift_ignores_events_for_deleted_items_keeps_unverified_honest(paths):
    # the ghost's verdict is dropped (not this library's drift), and the one
    # held item — which has no verdict of its own — is named unverified
    insert_item(paths.db_path, _web_item("https://example.com/a", fetched=True))
    _record(paths, "web:ghost", "rotted", observed=None, detail="gone")
    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["checked"] == 0
    assert drift["unverified"] == 1


@pytest.mark.parametrize("table,command", [
    ("custody_events", ["doctor"]),
    ("item_archive", ["doctor"]),
    ("custody_events", ["export", "events"]),
    ("item_archive", ["export", "archive"]),
])
def test_missing_history_in_modern_library_is_an_error(paths, capsys, table, command):
    insert_and_id(paths, "https://example.com/a")
    conn = sqlite3.connect(paths.db_path)
    with conn:
        conn.execute(f"DROP TABLE {table}")
    conn.close()

    assert main(command) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert table in json.loads(captured.err)["error"]


def test_doctor_survives_a_library_without_the_ledger_table(paths):
    # a v6 library never migrated to v7 has no custody_events table; doctor's
    # drift aggregation must read it as empty, not crash
    insert_item(paths.db_path, _web_item("https://example.com/a", fetched=True))
    conn = sqlite3.connect(paths.db_path)
    with conn:
        conn.execute("DROP TABLE custody_events")
        conn.execute("UPDATE meta SET value = '6' WHERE key = 'schema_version'")
    conn.close()

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["checked"] == 0
    assert drift["events"] == []
    # no ledger at all, so the held item is unverified, not silently clean
    assert drift["unverified"] == 1
    assert drift["basis"] == "last_verify"
    # no ledger ⇒ 0 of the 1 verifiable held item carries a verdict (H113)
    assert drift["coverage"] == {"verified": 0, "total": 1}


# --- recheck coverage on the drift block (cap 1, roadmap H113) ---


def test_drift_report_carries_recheck_coverage(paths):
    # of the verifiable (hash-bearing) held items, how many carry a verdict —
    # the coverage fraction the standalone audit now reports at parity with
    # `scrolls maintain`'s recheck block (H109)
    a = insert_and_id(paths, "https://example.com/a")
    b = insert_and_id(paths, "https://example.com/b")
    insert_and_id(paths, "https://example.com/c")  # held, never verified
    _record(paths, a, "unchanged")
    _record(paths, b, "drifted", observed="sha256:new")

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["coverage"] == {"verified": 2, "total": 3}


def test_drift_coverage_verified_equals_the_checked_count(paths):
    # `coverage.verified` ≡ `drift.checked` by construction: every verdict-bearing
    # held item is hash-bearing (verify never runs on a reference-only item, which
    # has no baseline hash to diff), so the coverage numerator equals the block's
    # own `checked` count — the within-block convergence H113 pins.
    a = insert_and_id(paths, "https://example.com/a")
    insert_and_id(paths, "https://example.com/b")  # never verified
    _record(paths, a, "unchanged")

    drift = run_doctor(paths)["custody"]["drift"]
    assert drift["coverage"]["verified"] == drift["checked"] == 1


def test_drift_coverage_denominator_excludes_reference_only(paths):
    # a reference-only capture has no baseline hash to diff a re-fetch against, so
    # it is unverifiable and excluded from the coverage denominator — coverage
    # measures progress over what *can* be covered, and so can reach full (100%)
    # even while the honest `unverified` count still names the unverifiable item.
    a = insert_and_id(paths, "https://example.com/a")  # hash-bearing
    insert_item(paths.db_path, _web_item("https://example.com/ref"))  # reference-only
    _record(paths, a, "unchanged")

    drift = run_doctor(paths)["custody"]["drift"]
    # the one verifiable item is verified → full coverage; the reference-only
    # item is not in the denominator (and stays in the `unverified` count)
    assert drift["coverage"] == {"verified": 1, "total": 1}
    assert drift["unverified"] == 1  # the reference-only item, never verifiable


def test_drift_does_not_affect_issues_or_exit_code(paths, capsys):
    a = insert_and_id(paths, "https://example.com/a")
    _record(paths, a, "drifted", observed="sha256:new")
    _record(paths, insert_and_id(paths, "https://example.com/b"), "rotted",
            observed=None, detail="gone")

    exit_code = main(["doctor"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0  # drift/rot are reported, not repairable drift
    assert report["issues"] == 0
    assert report["custody"]["drift"]["drifted"] == 1
    assert report["custody"]["drift"]["rotted"] == 1


# --- enrichment re-derivability: stale-ruleset signal (cap 8, H20→H25) ---
#
# `scrolls classify` stamps `classified_ruleset` = the ruleset fingerprint that
# produced a category (roadmap H20). Doctor reports rules-classified items
# whose stored fingerprint no longer matches the live `RULESET_FINGERPRINT` —
# classified under a *superseded* ruleset. Like the drift block, this is
# report-only: a stale fingerprint means the ruleset changed, not that the
# category is wrong, so it never feeds `issues`/the exit code and doctor never
# auto-reclassifies (custody §2.4 — regenerate on request, never silent
# overwrite).


def _classified_item(url, *, ruleset, by="rules-v1", basis="title-pattern"):
    """A rules-classified web item carrying a given ruleset fingerprint."""
    provenance = {"adapter": "web", "fetched_at": "2026-06-12T08:00:00+00:00",
                  "classified_by": by, "classified_basis": basis}
    if ruleset is not None:
        provenance["classified_ruleset"] = ruleset
    return _web_item(url, fetched=True, category="tutorial", provenance=provenance)


def test_enrichment_counts_an_item_classified_under_the_current_ruleset_as_current(paths):
    from scrolls.classify import RULESET_FINGERPRINT
    insert_item(paths.db_path, _classified_item(
        "https://example.com/a", ruleset=RULESET_FINGERPRINT))
    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["classified"] == 1
    assert enrichment["current"] == 1
    assert enrichment["stale"] == 0
    assert enrichment["items"] == []


def test_enrichment_flags_an_item_classified_under_a_superseded_ruleset_as_stale(paths):
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old", ruleset="deadbeef0000"))
    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["classified"] == 1
    assert enrichment["stale"] == 1
    assert enrichment["current"] == 0
    # the stale item is named so a reader can target a re-classify
    assert enrichment["items"] == [
        {"id": make_item_id("web", None, "https://example.com/old"),
         "ruleset": "deadbeef0000"}
    ]


def test_enrichment_names_a_pre_fingerprint_classification_as_unfingerprinted(paths):
    # classified before H20: an engine stamp but no ruleset fingerprint — we
    # cannot tell if a re-classify would differ, so it is unknown, not current
    insert_item(paths.db_path, _classified_item(
        "https://example.com/legacy", ruleset=None))
    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["classified"] == 1
    assert enrichment["unfingerprinted"] == 1
    assert enrichment["current"] == 0
    assert enrichment["stale"] == 0


def test_enrichment_ignores_non_rules_classifications(paths):
    # the ruleset fingerprint is a rules-engine concept; an LLM-classified item
    # (a different re-derivability axis) is out of scope, not counted stale
    insert_item(paths.db_path, _classified_item(
        "https://example.com/llm", ruleset=None, by="llm-v1"))
    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["classified"] == 0
    assert enrichment["unfingerprinted"] == 0


# --- per-source enrichment staleness (cap 8 + cap 1, roadmap H135) ---
#
# H104/H121 split the *custody* picture per source (`custody.by_source` →
# tiers/drift/coverage). H135 adds the re-derivability counterpart on the
# classification axis: a `by_source` sub-map under `custody.enrichment` naming
# how much stale-ruleset debt each source carries, so an operator can target a
# `classify --stale` at the source with the most. (The summary axis gets its own
# `summaries.by_source` in H171 — but attributed per contributing source and not
# summing to the whole, since a concept summary spans a cluster; see the
# `summaries` docstring and the per-source tests below.)


def _classified_arxiv(source_id, *, ruleset):
    """A rules-classified arxiv item carrying a given ruleset fingerprint."""
    return ScrollItem(
        id=f"arxiv:{source_id}", source="arxiv", source_id=source_id,
        url=f"https://arxiv.org/abs/{source_id}",
        saved_at="2026-06-12T08:00:00+00:00",
        category="tutorial", stage="fetched",
        extracted_text="paper", content_hash=f"sha256:{source_id}",
        provenance={"adapter": "arxiv", "fetched_at": "2026-06-12T08:00:00+00:00",
                    "classified_by": "rules-v1", "classified_basis": "weak-source",
                    "classified_ruleset": ruleset})


def test_enrichment_by_source_is_empty_when_no_stale_classifications(paths):
    from scrolls.classify import RULESET_FINGERPRINT
    # one current classification — no stale debt → the honest empty map
    insert_item(paths.db_path, _classified_item(
        "https://example.com/a", ruleset=RULESET_FINGERPRINT))
    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["stale"] == 0
    assert enrichment["by_source"] == {}


def test_enrichment_by_source_is_empty_for_an_empty_library(paths):
    # no held items → nothing classified → the honest empty map (stable, never None)
    assert run_doctor(paths)["custody"]["enrichment"]["by_source"] == {}


def test_enrichment_by_source_groups_stale_classifications_per_source(paths):
    # two stale web items + one stale arxiv item, classified under a superseded
    # ruleset: the breakdown names which source carries the most stale debt.
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old1", ruleset="deadbeef0000"))
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old2", ruleset="deadbeef0000"))
    insert_item(paths.db_path, _classified_arxiv("1", ruleset="deadbeef0000"))

    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["stale"] == 3
    # sorted keys, the stale count per source
    assert enrichment["by_source"] == {"arxiv": 1, "web": 2}
    assert list(enrichment["by_source"]) == ["arxiv", "web"]


def test_enrichment_by_source_sums_to_the_whole_enrichment_stale(paths):
    # the load-bearing convergence (H104/H121 posture, on the enrichment axis):
    # every stale item lands in exactly one source group, so summing the groups
    # re-counts the whole-library `stale`.
    from scrolls.classify import RULESET_FINGERPRINT
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old", ruleset="deadbeef0000"))
    insert_item(paths.db_path, _classified_item(  # current — not stale
        "https://example.com/cur", ruleset=RULESET_FINGERPRINT))
    insert_item(paths.db_path, _classified_arxiv("1", ruleset="cafe00000000"))

    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert sum(enrichment["by_source"].values()) == enrichment["stale"] == 2


def test_enrichment_by_source_omits_a_source_with_no_stale_classifications(paths):
    from scrolls.classify import RULESET_FINGERPRINT
    # arxiv is current (not stale); only web carries stale debt → arxiv omitted
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old", ruleset="deadbeef0000"))
    insert_item(paths.db_path, _classified_arxiv("1", ruleset=RULESET_FINGERPRINT))

    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert enrichment["by_source"] == {"web": 1}  # arxiv (clean) omitted


def test_enrichment_by_source_never_feeds_issues_or_the_exit_code(paths):
    # report-only like the rest of the custody block: a stale-debt source is a
    # view, never a structural issue.
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old", ruleset="deadbeef0000"))
    report = run_doctor(paths)
    assert report["custody"]["enrichment"]["by_source"] == {"web": 1}
    assert report["issues"] == 0


def test_per_item_confidence_marker_converges_with_the_doctor_aggregate(paths):
    # the recency an agent reads on each item (`classification.confidence.freshness`,
    # H21) and the count doctor aggregates (`custody.enrichment`) share one
    # `classification_freshness` derivation, so they can never disagree: doctor's
    # stale/current/unfingerprinted counts equal the rollup of the per-item markers
    from collections import Counter

    from scrolls.classify import RULESET_FINGERPRINT
    from scrolls.items import classification_provenance, list_items

    insert_item(paths.db_path, _classified_item(
        "https://example.com/fresh", ruleset=RULESET_FINGERPRINT))
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old", ruleset="deadbeef0000"))
    insert_item(paths.db_path, _classified_item(
        "https://example.com/legacy", ruleset=None))
    insert_item(paths.db_path, _classified_item(
        "https://example.com/llm", ruleset=None, by="llm-v1"))

    # roll up the freshness each held item's own marker reports
    rolled = Counter()
    for item in list_items(paths.db_path):
        view = classification_provenance(item)
        if view and view["by"] == "rules-v1":
            rolled[view["confidence"].get("freshness")] += 1

    enrichment = run_doctor(paths)["custody"]["enrichment"]
    assert rolled["current"] == enrichment["current"] == 1
    assert rolled["stale"] == enrichment["stale"] == 1
    assert rolled["unknown"] == enrichment["unfingerprinted"] == 1  # doctor's name
    assert enrichment["classified"] == 3  # the LLM item is a different axis


def test_stale_ruleset_does_not_affect_issues_or_exit_code(paths, capsys):
    # report-only: a stale ruleset is not repairable drift, and doctor never
    # silently re-classifies — the stored category and provenance are untouched
    insert_item(paths.db_path, _classified_item(
        "https://example.com/old", ruleset="deadbeef0000"))
    exit_code = main(["doctor"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["issues"] == 0
    assert report["custody"]["enrichment"]["stale"] == 1
    # the item was not rewritten: its old fingerprint and category still stand
    stored = list_items(paths.db_path)[0]
    assert stored.provenance["classified_ruleset"] == "deadbeef0000"
    assert stored.category == "tutorial"


# --- enrichment re-derivability: stale-summary signal (cap 8, H29) -------
#
# `scrolls kb --engine llm` stores each concept summary with a `members_hash`
# fingerprint of the scrolls it synthesized (`kb_llm.members_hash`). Doctor
# reports summary-eligible concepts (≥ MIN_MEMBERS rendered members) whose
# stored summary's fingerprint no longer matches the live members — the
# membership changed since synthesis, so the summary is regenerable. The
# summary-axis counterpart of the stale-ruleset enrichment block; like it,
# report-only: a stale summary means the members moved, not that the synthesis
# is wrong, so it never feeds `issues`/the exit code and doctor never
# auto-regenerates (the refresh is `kb --stale`, H31).


def _concept_item(item_id, concept, *, content_hash, source="web"):
    """An item carrying one concept and full custody (so it is clean).

    Provenance + a body + a hash keep it free of custody findings; it is
    written to disk by `_seed_eligible_concept` so it has a real scroll file
    and joins its concept group. `source` defaults to ``web`` (the single-source
    callers); the per-source `by_source` tests pass it to seed a cluster whose
    members span sources.
    """
    return ScrollItem(
        id=item_id, source=source, url=f"https://{source}.example.org/{item_id}",
        saved_at="2026-06-01T00:00:00+00:00", title=item_id,
        extracted_text="body", raw_text="body", concepts=(concept,),
        content_hash=content_hash, provenance={"fetched_at": "2026-06-01T00:00:00+00:00"})


def _seed_eligible_concept(paths, concept="BM25", hashes=("h1", "h2")):
    """Two rendered items sharing one concept; returns the live members digest.

    Scrolls are written to disk (via `write_scroll`) so the library stays
    structurally clean — the audit measures summary freshness, not drift.
    """
    from scrolls.kb_llm import members_hash

    rendered = []
    for n, h in enumerate(hashes):
        item = _concept_item(f"web:{concept.lower()}-{n}", concept, content_hash=h)
        rendered.append(_rendered(paths, item))
    return members_hash(rendered)


def _seed_multi_source_concept(paths, concept, members):
    """A rendered concept whose members span sources; returns the live digest.

    `members` is a sequence of ``(source, content_hash)`` pairs — one rendered
    item per pair — so the per-source `by_source` tests can build a cluster
    drawing on more than one source.
    """
    from scrolls.kb_llm import members_hash

    rendered = []
    for n, (source, h) in enumerate(members):
        item = _concept_item(
            f"{source}:{concept.lower()}-{n}", concept, content_hash=h, source=source)
        rendered.append(_rendered(paths, item))
    return members_hash(rendered)


def _store_summary(paths, slug, members_hash, *, engine="kb-llm-v1"):
    from scrolls.kb import ConceptSummary, save_concept_summary

    save_concept_summary(paths.db_path, ConceptSummary(
        slug=slug, display=slug.upper(), summary="How it shows up.",
        members_hash=members_hash, engine=engine, model="claude-opus-4-8",
        generated_at="2026-06-16T00:00:00+00:00"))


def test_summaries_counts_a_summary_over_current_members_as_current(paths):
    live = _seed_eligible_concept(paths)
    _store_summary(paths, "bm25", live)
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["eligible"] == 1
    assert summaries["summarized"] == 1
    assert summaries["current"] == 1
    assert summaries["stale"] == 0
    assert summaries["never"] == 0
    assert summaries["items"] == []


def test_summaries_flags_a_summary_whose_members_changed_as_stale(paths):
    live = _seed_eligible_concept(paths)
    _store_summary(paths, "bm25", "stale-old-digest")
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["eligible"] == 1
    assert summaries["summarized"] == 1
    assert summaries["stale"] == 1
    assert summaries["current"] == 0
    # the stale concept is named with both fingerprints so a re-synthesis can
    # be targeted and verified (the enrichment block's `items` posture)
    assert summaries["items"] == [
        {"slug": "bm25", "members_hash": "stale-old-digest", "live_hash": live}
    ]


def test_summaries_names_an_eligible_concept_with_no_summary_as_never(paths):
    _seed_eligible_concept(paths)
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["eligible"] == 1
    assert summaries["summarized"] == 0
    assert summaries["never"] == 1
    assert summaries["current"] == 0
    assert summaries["stale"] == 0
    assert summaries["items"] == []


def test_summaries_treats_a_superseded_engine_as_stale(paths):
    # a summary from another engine is regenerated even with unchanged members
    # (the generators' `prior.engine == ENGINE` skip condition), so it is stale
    live = _seed_eligible_concept(paths)
    _store_summary(paths, "bm25", live, engine="kb-llm-v0")
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["stale"] == 1
    assert summaries["current"] == 0


def test_summaries_block_is_empty_when_no_concept_is_summary_eligible(paths):
    # a single rendered item forms no ≥2-member concept — honest all-zero block
    insert_item(paths.db_path, _concept_item("web:solo", "Loner", content_hash="h1"))
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["eligible"] == 0
    assert summaries["summarized"] == 0
    assert summaries["items"] == []


def test_summaries_invariant_eligible_equals_summarized_plus_never(paths):
    # the buckets partition the eligible concepts cleanly: a fresh + a stale +
    # a never-summarized concept sum to eligible, and summarized = current+stale
    fresh = _seed_eligible_concept(paths, concept="Fresh", hashes=("a", "b"))
    _seed_eligible_concept(paths, concept="Stale", hashes=("c", "d"))
    _seed_eligible_concept(paths, concept="New", hashes=("e", "f"))
    _store_summary(paths, "fresh", fresh)
    _store_summary(paths, "stale", "old-digest")
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["eligible"] == 3
    assert summaries["current"] == 1
    assert summaries["stale"] == 1
    assert summaries["never"] == 1
    assert summaries["summarized"] == summaries["current"] + summaries["stale"]
    assert summaries["eligible"] == summaries["summarized"] + summaries["never"]


def test_stale_summary_does_not_affect_issues_or_exit_code(paths, capsys):
    # report-only: a stale summary is not repairable drift, and doctor never
    # silently re-synthesizes — the stored summary and its fingerprint stand
    from scrolls.kb import load_concept_summaries

    _seed_eligible_concept(paths)
    _store_summary(paths, "bm25", "stale-old-digest")
    exit_code = main(["doctor"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["issues"] == 0
    assert report["custody"]["summaries"]["stale"] == 1
    # the summary was not rewritten: its old fingerprint still stands
    assert load_concept_summaries(paths.db_path)["bm25"].members_hash == "stale-old-digest"


def test_summaries_aggregate_converges_with_the_per_concept_view(paths):
    # the per-concept `summary_provenance` view a reader builds and the count
    # doctor aggregates share one `summary_freshness` derivation, so they can
    # never disagree — the H21 convergence, on the summary axis
    from collections import Counter

    from scrolls.kb import load_concept_summaries
    from scrolls.kb_llm import (
        eligible_concepts, members_hash, summary_provenance,
    )

    fresh = _seed_eligible_concept(paths, concept="Fresh", hashes=("a", "b"))
    _seed_eligible_concept(paths, concept="Stale", hashes=("c", "d"))
    _seed_eligible_concept(paths, concept="New", hashes=("e", "f"))
    _store_summary(paths, "fresh", fresh)
    _store_summary(paths, "stale", "old-digest")

    # roll up the freshness each eligible concept's own view reports
    stored = load_concept_summaries(paths.db_path)
    eligible = eligible_concepts(list_items(paths.db_path))
    rolled = Counter()
    for slug, entry in eligible.items():
        view = summary_provenance(stored.get(slug), members_hash(entry["items"]))
        rolled[view["freshness"] if view else "never"] += 1

    summaries = run_doctor(paths)["custody"]["summaries"]
    assert rolled["current"] == summaries["current"] == 1
    assert rolled["stale"] == summaries["stale"] == 1
    assert rolled["never"] == summaries["never"] == 1


# --- per-source stale-summary debt (roadmap H171) ---
# `custody.summaries.by_source` splits the stale-summary count per source — the
# summary-axis counterpart of `enrichment.by_source` (H135). A concept summary
# spans a *cluster* whose members can come from several sources, and the stored
# fingerprint records only the digest, not which member moved — so a stale
# summary is attributed to *every* source among its live members. One stale
# multi-source concept therefore counts toward each contributing source, and the
# map need **not** sum to `summaries.stale` (unlike drift/enrichment, where each
# item has exactly one source). Offenders-only, sorted keys, the H135 posture.


def test_summaries_by_source_is_empty_when_no_summary_is_stale(paths):
    # a current concept + a never-summarized concept contribute no stale debt, so
    # no source appears (the offenders-only map, honest empty)
    fresh = _seed_eligible_concept(paths, concept="Fresh", hashes=("a", "b"))
    _seed_eligible_concept(paths, concept="New", hashes=("c", "d"))
    _store_summary(paths, "fresh", fresh)
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["stale"] == 0
    assert summaries["by_source"] == {}


def test_summaries_by_source_attributes_a_multi_source_stale_concept_to_each_source(paths):
    # a single stale concept whose members span web + arxiv counts toward *both*
    # sources — so by_source is {arxiv: 1, web: 1} while summaries.stale is 1, and
    # the per-source values sum to MORE than stale (the documented asymmetry).
    _seed_multi_source_concept(paths, "BM25", [("web", "h1"), ("arxiv", "h2")])
    _store_summary(paths, "bm25", "stale-old-digest")
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["stale"] == 1
    assert summaries["by_source"] == {"arxiv": 1, "web": 1}
    # the multi-source stale concept is double-attributed, so the map need not
    # sum to `stale` (the H171 decision, unlike the enrichment/drift maps)
    assert sum(summaries["by_source"].values()) == 2 > summaries["stale"]


def test_summaries_by_source_omits_clean_sources_and_counts_offenders_only(paths):
    # web drives two stale concepts, arxiv one; reddit only participates in a
    # *current* concept, so it is omitted. Keys are sorted; a single-source stale
    # concept attributes to exactly its one source.
    _seed_multi_source_concept(paths, "Stale1", [("web", "a"), ("arxiv", "b")])
    _seed_multi_source_concept(paths, "Stale2", [("web", "c"), ("web", "d")])
    clean = _seed_multi_source_concept(paths, "Clean", [("reddit", "e"), ("web", "f")])
    _store_summary(paths, "stale1", "old-1")
    _store_summary(paths, "stale2", "old-2")
    _store_summary(paths, "clean", clean)
    summaries = run_doctor(paths)["custody"]["summaries"]
    assert summaries["stale"] == 2
    # web: in both stale concepts; arxiv: in one. reddit only touches the current
    # concept, so it carries no stale debt and is omitted.
    assert summaries["by_source"] == {"arxiv": 1, "web": 2}
    assert list(summaries["by_source"]) == ["arxiv", "web"]  # sorted keys
    assert "reddit" not in summaries["by_source"]


def test_summaries_by_source_never_feeds_issues_or_the_exit_code(paths, capsys):
    # report-only like the whole summaries block: a per-source stale count is a
    # refresh signal, not repairable drift
    _seed_multi_source_concept(paths, "BM25", [("web", "h1"), ("arxiv", "h2")])
    _store_summary(paths, "bm25", "stale-old-digest")
    exit_code = main(["doctor"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["issues"] == 0
    assert report["custody"]["summaries"]["by_source"] == {"arxiv": 1, "web": 1}


# --- archive integrity: prior_hash ≡ snapshot.content_hash (roadmap H293) ---
#
# Every archived prior records `prior_hash` (the advertised fingerprint
# `archive list`/`archive restore --hash` key on) *separately* from its `snapshot`
# body (which carries its own `content_hash`). At archival time `adopt_incoming`
# writes `prior.content_hash` to both, so they agree by construction — but a
# corrupt/hand-edited bundle or a bad `import archive` could land a row where they
# diverge, and then `archive restore --hash <prior_hash>` silently adopts content
# with a *different* hash than advertised. The check folds over `archived_records`
# and flags any divergence, report-only (never `issues`/`fixed`/the exit code: the
# archive is a recovery convenience, not the root of trust — ADR 0106).


def _seed_archived_prior(
    paths,
    url="https://example.com/post",
    *,
    held_hash="sha256:held",
    archived_at="2026-06-22T00:00:00+00:00",
):
    """Hold an item, then adopt a divergent capture so one prior is archived.

    Leaves the held copy carrying the incoming content and one recoverable prior
    in `item_archive` whose `prior_hash` equals its snapshot's `content_hash` (the
    honest-by-construction shape). `archived_at` stamps the prior's `archived_at`
    column so callers can place it on either side of an `export archive --since`
    window. Returns the archived prior's item id.
    """
    held = _web_item(url, fetched=True, content_hash=held_hash)
    insert_item(paths.db_path, held)
    incoming = replace(
        held, extracted_text="a later capture", content_hash="sha256:moved"
    )
    adopt_incoming(paths.db_path, incoming, archived_at=archived_at)
    return held.id


def _tamper_archive(db_path, item_id, **columns):
    """Out-of-band rewrite of one archive row — a corrupt/hand-edited store."""
    assignments = ", ".join(f"{name} = ?" for name in columns)
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute(
            f"UPDATE item_archive SET {assignments} WHERE item_id = ?",
            tuple(columns.values()) + (item_id,),
        )
    conn.close()


def test_clean_archive_reports_no_mismatch(paths):
    # a well-formed prior (prior_hash == snapshot.content_hash) is honest custody
    _seed_archived_prior(paths)
    archive = run_doctor(paths)["custody"]["archive"]
    assert archive == {"status": "ok", "checked": 1, "mismatched": 0, "events": []}


def test_empty_archive_reports_ok_with_zero_checked(paths):
    # an un-superseded library has no archived priors — the honest empty audit,
    # `status: "ok"` (the table was read), not the skipped default
    _rendered(paths, _web_item("https://example.com/post", fetched=True))
    archive = run_doctor(paths)["custody"]["archive"]
    assert archive == {"status": "ok", "checked": 0, "mismatched": 0, "events": []}


def test_uninitialized_library_leaves_archive_skipped(scrolls_home):
    # no db → run_doctor returns early; the archive block stays at its honest
    # skipped default (never a fabricated "0 mismatched")
    archive = run_doctor(get_paths())["custody"]["archive"]
    assert archive["status"] == "skipped"
    assert archive["mismatched"] == 0
    assert archive["events"] == []


def test_archive_integrity_flags_a_prior_hash_snapshot_hash_divergence(paths):
    item_id = _seed_archived_prior(paths)
    # corrupt the advertised fingerprint so it no longer matches the snapshot body
    _tamper_archive(paths.db_path, item_id, prior_hash="sha256:tampered")
    archive = run_doctor(paths)["custody"]["archive"]
    assert archive["status"] == "ok"
    assert archive["checked"] == 1
    assert archive["mismatched"] == 1
    assert archive["events"] == [
        {
            "item_id": item_id,
            "prior_hash": "sha256:tampered",
            "snapshot_hash": "sha256:held",
        }
    ]


def test_archive_mismatch_never_feeds_issues_or_the_exit_code(paths, capsys):
    # report-only like drift/conflicts/works: a tampered archive is a custody-honesty
    # signal, not repairable structural drift — doctor must not auto-rewrite the store
    item_id = _seed_archived_prior(paths)
    _tamper_archive(paths.db_path, item_id, prior_hash="sha256:tampered")
    exit_code = main(["doctor"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["issues"] == 0
    assert report["fixed"] == 0
    assert report["custody"]["archive"]["mismatched"] == 1
    # no fabricated repair command on the offending event (no auto-rewrite — the
    # suggested-block orphan discipline; the event carries only the three fields)
    assert set(report["custody"]["archive"]["events"][0]) == {
        "item_id",
        "prior_hash",
        "snapshot_hash",
    }


def test_null_prior_hash_archive_row_is_not_a_defect(paths):
    # a NULL `prior_hash` is vacuously skipped (the `import_archive` NULL-safe
    # precedent): there is no advertised fingerprint to verify, so the row is
    # neither checked nor mismatched — even when the snapshot still carries a hash
    item_id = _seed_archived_prior(paths)
    _tamper_archive(paths.db_path, item_id, prior_hash=None)
    archive = run_doctor(paths)["custody"]["archive"]
    assert archive["checked"] == 0
    assert archive["mismatched"] == 0
    assert archive["events"] == []


def test_archive_integrity_flags_only_the_corrupt_row(paths):
    # two priors, one tampered: the clean row is checked-and-clean, the corrupt one
    # is named once with its diverging hashes
    clean = _seed_archived_prior(paths, "https://example.com/a", held_hash="sha256:a")
    bad = _seed_archived_prior(paths, "https://example.com/b", held_hash="sha256:b")
    _tamper_archive(paths.db_path, bad, prior_hash="sha256:wrong")
    archive = run_doctor(paths)["custody"]["archive"]
    assert archive["checked"] == 2
    assert archive["mismatched"] == 1
    assert [e["item_id"] for e in archive["events"]] == [bad]
    assert clean not in {e["item_id"] for e in archive["events"]}


def test_archive_check_skipped_under_a_source_scope(paths):
    # the archive is a single whole-library recovery store (like fts/orphan_scrolls),
    # not source-attributable — a `--source` audit leaves it at the skipped default
    # rather than reading a scope-induced "0 mismatched" over a partial store
    item_id = _seed_archived_prior(paths)
    _tamper_archive(paths.db_path, item_id, prior_hash="sha256:tampered")
    archive = run_doctor(paths, source="web")["custody"]["archive"]
    assert archive == {"status": "skipped", "checked": 0, "mismatched": 0, "events": []}


def test_archive_events_are_ordered_by_item_then_hash(paths):
    # deterministic ordering so the report is a stable line for diffs/dogfood reads
    a = _seed_archived_prior(paths, "https://example.com/a", held_hash="sha256:a")
    b = _seed_archived_prior(paths, "https://example.com/b", held_hash="sha256:b")
    _tamper_archive(paths.db_path, a, prior_hash="sha256:x")
    _tamper_archive(paths.db_path, b, prior_hash="sha256:y")
    archive = run_doctor(paths)["custody"]["archive"]
    assert [e["item_id"] for e in archive["events"]] == sorted([a, b])


# --- archive integrity survives the JSONL-backup round-trip (roadmap H295) ---
#
# H293 (above) added the report-only archive-integrity check; H294
# (`tests/test_cli.py`) pins that the *clean* recovery read-family survives an
# `export items` + `export archive` → `import items` + `import archive` round
# trip. The untested guarantee these tie together: a *corruption* (an archived
# prior whose advertised `prior_hash` diverges from its snapshot's
# `content_hash`) must NOT be laundered by the JSONL backup — it has to trip the
# alarm *identically* on a library rebuilt from the backup, never read clean
# (vision §2.4 — provenance/fidelity travel with every result; a backup may not
# silently repair a corruption it cannot actually fix). Correct-by-construction:
# `import_archive` stores the snapshot verbatim and dedups by
# `(item_id, prior_hash)`, never re-deriving `prior_hash` — so a regression
# guard, mutation-checked by *repairing* the backup row before import (the alarm
# then clears on the rebuild, proving the tie is load-bearing).


def _export_jsonl_backup(tmp_path, capsys):
    """Back up the *current* library to two JSONL files — `export items` +
    `export archive`, the whole-library backup (no bundle). Returns the two file
    paths. Reads `get_paths()` from the env, so call it before switching
    `SCROLLS_HOME` to the rebuild target."""
    capsys.readouterr()  # clear anything buffered
    assert main(["export", "items"]) == 0
    items_path = tmp_path / "library.jsonl"
    items_path.write_text(capsys.readouterr().out, encoding="utf-8")
    assert main(["export", "archive"]) == 0
    archive_path = tmp_path / "archive.jsonl"
    archive_path.write_text(capsys.readouterr().out, encoding="utf-8")
    return items_path, archive_path


def _rebuild_from_backup(root, monkeypatch, items_path, archive_path):
    """Rebuild a fresh library at `root` from the two JSONL backups (held rows
    then their archived priors) and return its `Paths`. Switches `SCROLLS_HOME`,
    so the source library's `run_doctor(paths)` must be read *before* this call."""
    monkeypatch.setenv("SCROLLS_HOME", str(root))
    assert main(["init"]) == 0
    assert main(["import", "items", str(items_path)]) == 0
    assert main(["import", "archive", str(archive_path)]) == 0
    return get_paths()


def _repair_archive_backup(jsonl_text):
    """Rewrite an `export archive` JSONL so every prior's advertised `prior_hash`
    matches its snapshot's `content_hash` again — the honest store a clean
    library would have exported, the inverse of `_tamper_archive` on the backup
    wire. Used to prove the alarm-on-the-rebuild is load-bearing (repairing the
    backup must clear it)."""
    out = []
    for line in jsonl_text.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("prior_hash") is not None:
            row["prior_hash"] = row["snapshot"].get("content_hash")
        out.append(json.dumps(row))
    return "".join(s + "\n" for s in out)


def _seed_corrupt_plus_clean_archive(paths):
    """Seed `paths` with two archived priors — one clean, one whose `prior_hash`
    was tampered to diverge from its snapshot's `content_hash`. Returns the
    corrupt prior's item id (the one the integrity alarm must name)."""
    _seed_archived_prior(paths, "https://example.com/clean", held_hash="sha256:clean")
    corrupt = _seed_archived_prior(
        paths, "https://example.com/corrupt", held_hash="sha256:held"
    )
    _tamper_archive(paths.db_path, corrupt, prior_hash="sha256:tampered")
    return corrupt


def test_archive_integrity_alarm_survives_the_jsonl_backup_round_trip(
    paths, tmp_path, monkeypatch, capsys
):
    # A corrupt archived prior carried through `export archive` → `import archive`
    # is flagged *identically* by `doctor`'s `custody.archive` on the rebuilt
    # library — the backup does not launder the corruption (H293 × H294 tie).
    corrupt = _seed_corrupt_plus_clean_archive(paths)

    archive_a = run_doctor(paths)["custody"]["archive"]
    # sanity: A names exactly the corrupt row, the clean prior passes — a genuine
    # mismatch travels (a vacuous all-clean read would pass the A==B tie falsely)
    assert archive_a["status"] == "ok"
    assert archive_a["checked"] == 2
    assert archive_a["mismatched"] == 1
    assert archive_a["events"] == [
        {
            "item_id": corrupt,
            "prior_hash": "sha256:tampered",
            "snapshot_hash": "sha256:held",
        }
    ]

    items_path, archive_path = _export_jsonl_backup(tmp_path, capsys)
    paths_b = _rebuild_from_backup(
        tmp_path / "library-b", monkeypatch, items_path, archive_path
    )

    # the rebuilt library holds the whole archive (both priors travelled) and trips
    # the alarm on the same offending event set with the same checked/mismatched —
    # byte-for-byte the report A read, never read clean
    archive_b = run_doctor(paths_b)["custody"]["archive"]
    assert archive_b == archive_a


def test_repairing_the_archive_backup_clears_the_alarm_on_the_rebuilt_library(
    paths, tmp_path, monkeypatch, capsys
):
    # Mutation guard: the alarm-on-the-rebuild is load-bearing. If the divergence is
    # *repaired* in the backup before import, the rebuilt library reads clean — so
    # the flag on B genuinely tracks the backup's content, not a phantom.
    _seed_corrupt_plus_clean_archive(paths)
    assert run_doctor(paths)["custody"]["archive"]["mismatched"] == 1  # A is dirty

    items_path, archive_path = _export_jsonl_backup(tmp_path, capsys)
    archive_path.write_text(
        _repair_archive_backup(archive_path.read_text(encoding="utf-8")),
        encoding="utf-8",
    )

    paths_b = _rebuild_from_backup(
        tmp_path / "library-b", monkeypatch, items_path, archive_path
    )
    archive_b = run_doctor(paths_b)["custody"]["archive"]
    assert archive_b == {"status": "ok", "checked": 2, "mismatched": 0, "events": []}


# --- archive integrity survives the *incremental*-backup round-trip (roadmap H309) ---
#
# H295 (above) pins the alarm un-launderable across the whole-library JSONL backup;
# H296 across the portable bundle. The `export archive --since` increment is a third
# transport — a *windowed subset* of the JSONL backup (H303) — and nothing pins that
# a corrupt prior riding *only in the increment* is flagged identically on a peer
# rebuilt from an earlier full backup + that increment. It is correct-by-construction
# for the same reason the JSONL round-trip is: `import_archive` stores the snapshot
# verbatim and dedups by `(item_id, prior_hash)`, never re-deriving `prior_hash` — so
# the windowed transport cannot silently repair a corruption it cannot actually fix
# (vision §2.4 — fidelity/provenance travel with every result). The split below makes
# the increment genuinely load-bearing: the clean prior is archived *before* the full
# backup is taken (so it rides only the full), the corrupt prior *after* (so it rides
# only the `--since` increment). Mutation-checked by *repairing* the increment before
# import — the alarm then clears on the rebuild, proving the flag tracks the
# increment's content, not a phantom.

# the increment boundary: the clean prior is archived strictly before it (rides the
# earlier full backup), the corrupt prior at/after it (rides only the increment).
_INC_FULL_AT = "2026-06-20T00:00:00+00:00"
_INC_SINCE = "2026-06-21T00:00:00+00:00"
_INC_CORRUPT_AT = "2026-06-22T00:00:00+00:00"


def _seed_split_archive_backups(paths, tmp_path, capsys):
    """Seed A so a clean prior rides an *earlier full* `export archive` and a corrupt
    prior rides *only* a later `export archive --since` increment, then return the
    backup files that split them across transports — `(items, full_archive,
    increment, corrupt_item_id)`.

    The full archive is exported *before* the corrupt prior exists, so it cannot
    carry it; the increment windows on `archived_at >= _INC_SINCE`, so it carries the
    corrupt prior and not the clean one. The latest holdings (both items) are
    re-snapshot for the peer, exactly as the H306 incremental-backup dogfood does.
    """
    # 1. clean prior on A, archived early — then take the *earlier full backup* now,
    #    before the corrupt prior is born, so the full backup cannot launder it later.
    _seed_archived_prior(
        paths,
        "https://example.com/clean",
        held_hash="sha256:clean",
        archived_at=_INC_FULL_AT,
    )
    capsys.readouterr()  # clear anything buffered
    assert main(["export", "archive"]) == 0
    full_archive = tmp_path / "archive-full.jsonl"
    full_archive.write_text(capsys.readouterr().out, encoding="utf-8")

    # 2. a corrupt prior is archived *after* the full backup, and tampered so its
    #    advertised `prior_hash` diverges from its snapshot's `content_hash`.
    corrupt = _seed_archived_prior(
        paths,
        "https://example.com/corrupt",
        held_hash="sha256:held",
        archived_at=_INC_CORRUPT_AT,
    )
    _tamper_archive(paths.db_path, corrupt, prior_hash="sha256:tampered")

    # 3. the cheap increment: re-snapshot the latest holdings (both items) for the
    #    peer, then `export archive --since` the boundary — carrying only the corrupt
    #    prior (archived at/after `_INC_SINCE`), not the clean one (before it).
    assert main(["export", "items"]) == 0
    items_path = tmp_path / "library.jsonl"
    items_path.write_text(capsys.readouterr().out, encoding="utf-8")
    assert main(["export", "archive", "--since", _INC_SINCE]) == 0
    increment = tmp_path / "archive-increment.jsonl"
    increment.write_text(capsys.readouterr().out, encoding="utf-8")

    # the split is genuine: the corrupt prior rides *only* the increment, the clean
    # prior *only* the full backup — so the corrupt prior reaches B solely by the
    # incremental transport (a vacuous overlap would let the full backup carry it).
    inc_rows = [json.loads(l) for l in increment.read_text().splitlines() if l.strip()]
    assert [r["prior_hash"] for r in inc_rows] == ["sha256:tampered"]
    assert [r["snapshot"]["content_hash"] for r in inc_rows] == ["sha256:held"]
    full_rows = [
        json.loads(l) for l in full_archive.read_text().splitlines() if l.strip()
    ]
    assert [r["prior_hash"] for r in full_rows] == ["sha256:clean"]

    return items_path, full_archive, increment, corrupt


def _rebuild_from_increment(root, monkeypatch, items_path, full_archive, increment):
    """Rebuild a fresh peer at `root` from the latest holdings, an earlier full
    `export archive`, and a later `--since` increment, and return its `Paths`. The
    corrupt prior rides only the increment, so importing it last is what carries the
    corruption onto the peer. Switches `SCROLLS_HOME`, so read the source library's
    `run_doctor(paths)` before this call."""
    monkeypatch.setenv("SCROLLS_HOME", str(root))
    assert main(["init"]) == 0
    assert main(["import", "items", str(items_path)]) == 0
    assert main(["import", "archive", str(full_archive)]) == 0
    assert main(["import", "archive", str(increment)]) == 0
    return get_paths()


def test_archive_integrity_alarm_survives_the_incremental_backup_round_trip(
    paths, tmp_path, monkeypatch, capsys
):
    # A corrupt archived prior carried *only* in an `export archive --since`
    # increment is flagged *identically* by `doctor`'s `custody.archive` on a peer
    # rebuilt from an earlier full backup + that increment — the incremental
    # transport laundered nothing (the H295/H296 twin on the `--since` path).
    items_path, full_archive, increment, corrupt = _seed_split_archive_backups(
        paths, tmp_path, capsys
    )

    archive_a = run_doctor(paths)["custody"]["archive"]
    # sanity: A names exactly the corrupt row, the clean prior passes — a genuine
    # mismatch travels (a vacuous all-clean read would pass the A==B tie falsely)
    assert archive_a["status"] == "ok"
    assert archive_a["checked"] == 2
    assert archive_a["mismatched"] == 1
    assert archive_a["events"] == [
        {
            "item_id": corrupt,
            "prior_hash": "sha256:tampered",
            "snapshot_hash": "sha256:held",
        }
    ]

    paths_b = _rebuild_from_increment(
        tmp_path / "library-b", monkeypatch, items_path, full_archive, increment
    )

    # the corrupt prior — carried to B solely by the increment — trips the alarm on
    # the rebuild byte-for-byte as it did on A, never read clean.
    archive_b = run_doctor(paths_b)["custody"]["archive"]
    assert archive_b == archive_a


def test_repairing_the_increment_clears_the_alarm_on_the_rebuilt_peer(
    paths, tmp_path, monkeypatch, capsys
):
    # Mutation guard: the alarm-on-the-rebuild is load-bearing and tracks the
    # *increment's* content. If the divergence is repaired in the increment before
    # import, the rebuilt peer reads clean (both priors honest) — so the flag on B
    # genuinely follows what the incremental transport carries, not a phantom.
    items_path, full_archive, increment, _ = _seed_split_archive_backups(
        paths, tmp_path, capsys
    )
    assert run_doctor(paths)["custody"]["archive"]["mismatched"] == 1  # A is dirty

    increment.write_text(
        _repair_archive_backup(increment.read_text(encoding="utf-8")),
        encoding="utf-8",
    )

    paths_b = _rebuild_from_increment(
        tmp_path / "library-b", monkeypatch, items_path, full_archive, increment
    )
    archive_b = run_doctor(paths_b)["custody"]["archive"]
    assert archive_b == {"status": "ok", "checked": 2, "mismatched": 0, "events": []}


# --- the archive-integrity alarm is un-launderable by a local repair pass (roadmap H310) ---
#
# H295/H296/H309 prove the alarm un-launderable across the three recovery
# *transports* (the whole-library JSONL backup, the portable bundle, the `--since`
# increment). The untested sibling is the local *act* surface — `doctor --fix`,
# which repairs FTS/orphans/duplicates/missing-scrolls. A corrupt archived prior
# (`prior_hash ≠ snapshot.content_hash`) is something `--fix` cannot honestly
# repair: it would have to *invent* the lost body or rewrite the advertised
# fingerprint, and either is a silent overwrite of a recovery row (custody §2.4 —
# corruption is a *recorded* event, never an overwrite). So `--fix` must leave the
# recovery store alone and let the alarm keep firing. Correct-by-construction:
# `_check_archive_integrity` is report-only (no `fix` arg) and the `--fix` writers
# never touch `item_archive` (ADR 0106: the archive is a recovery convenience, not
# the root of trust). The guard below is load-bearing — a corrupt-plus-clean seed
# (so a vacuous all-clean read could not pass falsely) plus a byte-for-byte check
# of the corrupt `item_archive` row across the fix pass.


def _raw_archive_rows(db_path, item_id):
    """Every `item_archive` row for `item_id`, column-for-column (the persisted
    bytes the alarm reads), so a test can assert a write path left the recovery
    store untouched. Ordered by archive id for a stable compare."""
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT id, item_id, archived_at, prior_hash, superseded_by, snapshot "
            "FROM item_archive WHERE item_id = ? ORDER BY id",
            (item_id,),
        ).fetchall()
    finally:
        conn.close()


def test_doctor_fix_does_not_launder_the_archive_integrity_alarm(paths):
    # `doctor --fix` over a corrupt-plus-clean store leaves the alarm firing
    # *identically* (same checked/mismatched/events as the report-only read) and the
    # corrupt `item_archive` row byte-unchanged — the repair pass never touches the
    # recovery store it cannot honestly fix (custody §2.4).
    corrupt = _seed_corrupt_plus_clean_archive(paths)

    # the report-only read: the alarm names exactly the corrupt row (the load-bearing
    # sanity — a vacuous all-clean store would pass the fix==report tie falsely).
    report_only = run_doctor(paths)["custody"]["archive"]
    assert report_only == {
        "status": "ok",
        "checked": 2,
        "mismatched": 1,
        "events": [
            {
                "item_id": corrupt,
                "prior_hash": "sha256:tampered",
                "snapshot_hash": "sha256:held",
            }
        ],
    }

    before = _raw_archive_rows(paths.db_path, corrupt)
    fixed = run_doctor(paths, fix=True)["custody"]["archive"]
    after = _raw_archive_rows(paths.db_path, corrupt)

    # the alarm fired identically across the fix pass, and the fix left the corrupt
    # archive row byte-for-byte as it found it — `--fix` repaired what it can offline
    # without ever rewriting a recovery row.
    assert fixed == report_only
    assert after == before


# --- the archive-integrity alarm composes honestly with `archive prune` (roadmap H311) ---
#
# `archive prune --apply` (H282) is the only retention-*removal* path on the
# recovery store; nothing pinned its interaction with the H293 integrity check. The
# alarm folds over `archived_records`, which `prune --apply` shrinks — so the count
# must track the *remaining* store: pruning *other* priors leaves the corrupt one's
# alarm firing identically (the prune hides nothing), and pruning the corrupt prior
# *itself* clears it (the operator deleted the row — the one honest way it goes
# away, never a launder; custody §2.4). The two directions below are each other's
# mutation guard — they invert which prior the `--before` window drops. Each prior
# is stamped with a distinct `archived_at` so a single `--before` boundary selects
# exactly one (the H308 split-by-`archived_at` precedent).

_PRUNE_EARLY = "2026-06-20T00:00:00+00:00"
_PRUNE_BOUNDARY = "2026-06-21T00:00:00+00:00"
_PRUNE_LATE = "2026-06-22T00:00:00+00:00"


def test_pruning_other_priors_leaves_the_archive_alarm_firing_identically(paths):
    # The corrupt prior is archived *after* the boundary, a clean prior *before* it,
    # so an `archive prune --before` drops only the clean prior. The alarm then names
    # the corrupt row byte-for-byte as before, count tracking the shrunk store.
    _seed_archived_prior(
        paths, "https://example.com/clean", held_hash="sha256:clean",
        archived_at=_PRUNE_EARLY,
    )
    corrupt = _seed_archived_prior(
        paths, "https://example.com/corrupt", held_hash="sha256:held",
        archived_at=_PRUNE_LATE,
    )
    _tamper_archive(paths.db_path, corrupt, prior_hash="sha256:tampered")

    before = run_doctor(paths)["custody"]["archive"]
    corrupt_event = {
        "item_id": corrupt,
        "prior_hash": "sha256:tampered",
        "snapshot_hash": "sha256:held",
    }
    assert before == {
        "status": "ok", "checked": 2, "mismatched": 1, "events": [corrupt_event],
    }

    # prune drops only the clean prior (archived before the boundary); the corrupt
    # one (archived after it) survives.
    dropped = prune_archive(paths.db_path, before=_PRUNE_BOUNDARY)
    assert [e.prior_hash for e in dropped] == ["sha256:clean"]

    # the alarm still names exactly the corrupt row (event byte-identical); the count
    # tracks the remaining store (checked falls 2→1, the clean row is gone), so the
    # prune neither hid nor fabricated a mismatch.
    after = run_doctor(paths)["custody"]["archive"]
    assert after == {
        "status": "ok", "checked": 1, "mismatched": 1, "events": [corrupt_event],
    }


def test_pruning_the_corrupt_prior_itself_clears_the_archive_alarm(paths):
    # The inversion: the corrupt prior is archived *before* the boundary, a clean
    # prior *after* it, so the same `--before` window drops the corrupt one — and
    # deleting the offending row is the one honest way the alarm clears.
    _seed_archived_prior(
        paths, "https://example.com/clean", held_hash="sha256:clean",
        archived_at=_PRUNE_LATE,
    )
    corrupt = _seed_archived_prior(
        paths, "https://example.com/corrupt", held_hash="sha256:held",
        archived_at=_PRUNE_EARLY,
    )
    _tamper_archive(paths.db_path, corrupt, prior_hash="sha256:tampered")
    assert run_doctor(paths)["custody"]["archive"]["mismatched"] == 1  # dirty first

    # prune drops the corrupt prior (archived before the boundary); the clean one
    # (archived after it) survives.
    dropped = prune_archive(paths.db_path, before=_PRUNE_BOUNDARY)
    assert [e.prior_hash for e in dropped] == ["sha256:tampered"]

    # the alarm clears — the offending row is gone, only the clean prior remains, and
    # the count never fabricates a mismatch over a store that no longer holds one.
    after = run_doctor(paths)["custody"]["archive"]
    assert after == {"status": "ok", "checked": 1, "mismatched": 0, "events": []}


# --- content-identity redundancy: items sharing a content_hash across ids (roadmap H325) ---


def _content_pair(paths, hash_value="sha256:dup"):
    """Two distinct held web items carrying the *same* content_hash (byte-identical
    content saved from two URLs — a mirror or cross-post). Returns their two ids."""
    a = _web_item(
        "https://example.com/a", fetched=True, extracted_text="same body",
        content_hash=hash_value,
    )
    b = _web_item(
        "https://example.com/b", fetched=True, extracted_text="same body",
        content_hash=hash_value,
    )
    insert_item(paths.db_path, a)
    insert_item(paths.db_path, b)
    return sorted([a.id, b.id])


def test_content_duplicates_flags_a_two_id_group_sharing_a_content_hash(paths):
    # two distinct ids holding byte-identical content (same content_hash) are a
    # content-identity group — a new custody shape, distinct from URL-spelling dupes.
    ids = _content_pair(paths)
    dup = run_doctor(paths)["custody"]["content_duplicates"]
    assert dup == {
        "status": "ok",
        "groups": [{"content_hash": "sha256:dup", "ids": ids}],
        "total_groups": 1,
        "total_items": 2,
    }


def test_content_duplicates_does_not_flag_a_singleton_hash(paths):
    # one item per content_hash is the normal case — never a redundancy group.
    _rendered(paths, _web_item(
        "https://example.com/solo", fetched=True, content_hash="sha256:solo"))
    dup = run_doctor(paths)["custody"]["content_duplicates"]
    assert dup == {
        "status": "ok", "groups": [], "total_groups": 0, "total_items": 0,
    }


def test_content_duplicates_skips_null_content_hash_items(paths):
    # reference-only items hold no captured content (content_hash NULL): two of them
    # are not byte-identical holdings — a NULL hash fingerprints nothing to dedup on.
    insert_item(paths.db_path, _web_item("https://example.com/ref-a"))  # no hash
    insert_item(paths.db_path, _web_item("https://example.com/ref-b"))  # no hash
    dup = run_doctor(paths)["custody"]["content_duplicates"]
    assert dup == {
        "status": "ok", "groups": [], "total_groups": 0, "total_items": 0,
    }


def test_content_duplicates_groups_across_sources(paths):
    # the same content can be held under two *different* sources (a web save and an
    # arxiv mirror of the same bytes) — a content group spans sources, so the whole
    # cross-source set is one group, total_items counts every member.
    web = _web_item(
        "https://example.com/mirror", fetched=True, content_hash="sha256:cross")
    arxiv = _arxiv_item("mir", content_hash="sha256:cross")
    insert_item(paths.db_path, web)
    insert_item(paths.db_path, arxiv)
    dup = run_doctor(paths)["custody"]["content_duplicates"]
    assert dup["total_groups"] == 1
    assert dup["groups"][0]["content_hash"] == "sha256:cross"
    assert dup["groups"][0]["ids"] == sorted([web.id, arxiv.id])
    assert dup["total_items"] == 2


def test_content_duplicates_never_feeds_issues_or_the_exit_code(paths, capsys):
    # a redundancy report, NOT a defect: holding two faithful copies is custody an
    # operator may want — never the repairable issues/fixed counts or the exit code,
    # and never auto-merged (raw is sacred; content-identity is custody-distinct).
    _content_pair(paths)
    exit_code = main(["doctor"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["issues"] == 0
    assert report["fixed"] == 0
    assert report["custody"]["content_duplicates"]["total_groups"] == 1
    # the URL-spelling duplicates list (ADR 0023, the auto-mergeable one) is a
    # *separate* surface and stays empty — these ids differ, not URL spellings.
    assert report["duplicates"] == []


def test_content_duplicates_skipped_under_a_source_scope(paths):
    # a content group spans sources, so a --source-scoped item set fragments groups
    # (the cross-source mirror drops below the 2-id floor and vanishes): the report
    # is whole-library only, like the at-risk-works/archive checks. Scoped → skipped.
    web = _web_item(
        "https://example.com/mirror", fetched=True, content_hash="sha256:cross")
    arxiv = _arxiv_item("mir", content_hash="sha256:cross")
    insert_item(paths.db_path, web)
    insert_item(paths.db_path, arxiv)
    scoped = run_doctor(paths, source="web")["custody"]["content_duplicates"]
    assert scoped == {
        "status": "skipped", "groups": [], "total_groups": 0, "total_items": 0,
    }
    # sanity: the unscoped audit *does* see the cross-source content group
    assert run_doctor(paths)["custody"]["content_duplicates"]["total_groups"] == 1


def test_content_duplicates_on_an_empty_library_is_ok_with_no_groups(paths):
    # an initialized but empty library computes the fold (status ok): no groups.
    dup = run_doctor(paths)["custody"]["content_duplicates"]
    assert dup == {
        "status": "ok", "groups": [], "total_groups": 0, "total_items": 0,
    }


def test_content_duplicates_on_an_uninitialized_library_is_skipped(scrolls_home):
    # no database → the early return leaves the honest skipped default, never a
    # fabricated "0 groups" the audit never computed (the works/archive precedent).
    dup = run_doctor(get_paths())["custody"]["content_duplicates"]
    assert dup == {
        "status": "skipped", "groups": [], "total_groups": 0, "total_items": 0,
    }


def test_content_duplicates_groups_are_ordered_by_content_hash(paths):
    # two independent content groups → deterministic order by content_hash, ids
    # sorted within each (a stable diff line, the archive-events ordering precedent).
    insert_item(paths.db_path, _web_item(
        "https://example.com/z1", fetched=True, content_hash="sha256:zzz"))
    insert_item(paths.db_path, _web_item(
        "https://example.com/z2", fetched=True, content_hash="sha256:zzz"))
    insert_item(paths.db_path, _web_item(
        "https://example.com/a1", fetched=True, content_hash="sha256:aaa"))
    insert_item(paths.db_path, _web_item(
        "https://example.com/a2", fetched=True, content_hash="sha256:aaa"))
    dup = run_doctor(paths)["custody"]["content_duplicates"]
    assert [g["content_hash"] for g in dup["groups"]] == ["sha256:aaa", "sha256:zzz"]
    assert dup["total_groups"] == 2
    assert dup["total_items"] == 4


def test_fix_never_merges_a_content_identity_duplicate(paths):
    # roadmap H337: `doctor --fix` auto-merges URL-spelling duplicates (ADR 0023 —
    # the *one* identity doctor may collapse) but must NEVER touch a content-identity
    # duplicate (byte-identical content under different ids, H325): two faithful
    # copies are custody-distinct provenance, a redundancy fact an operator may want,
    # never a defect to merge (raw is sacred). The claim lives in the
    # `content_duplicate_groups` docstring but was never pinned executably — a future
    # `--fix` extension could silently start collapsing content groups. This is that
    # executable guard, seeding *both* identities so the `--fix` is non-trivially
    # active on one while leaving the other entirely alone.
    junk = "https://example.com/post?utm_source=newsletter"
    clean = "https://example.com/post"
    # the URL-spelling pair (same normalized url, distinct content → auto-mergeable)
    _rendered(paths, _web_item(junk, fetched=True, saved_at="2026-06-10T08:00:00+00:00"))
    insert_item(paths.db_path, _web_item(clean, saved_at="2026-06-12T08:00:00+00:00"))
    # the content-identity pair (different urls, same content_hash → report-only)
    content_ids = _content_pair(paths)

    # before the fix: the URL pair is a *found* (pending) merge, the content pair a
    # *report-only* content-identity group — two genuinely different surfaces.
    before = run_doctor(paths)
    [pending] = before["duplicates"]
    assert pending["status"] == "found"
    before_content = before["custody"]["content_duplicates"]
    assert before_content["total_groups"] == 1
    assert before_content["groups"][0]["ids"] == content_ids

    # run the repair
    report = run_doctor(paths, fix=True)

    # the URL-spelling pair merged into the canonical id (the ADR 0023 behavior)
    [merged] = report["duplicates"]
    assert merged["status"] == "merged"
    assert merged["merged_id"] == make_item_id("web", None, clean)

    # the content pair is UNTOUCHED — both ids still held (the merge collapsed only
    # the URL pair, leaving 3 items: the URL survivor + the two content copies)
    held = {item.id for item in list_items(paths.db_path)}
    assert set(content_ids) <= held
    assert make_item_id("web", None, clean) in held
    assert len(held) == 3

    # still flagged, and the group set is byte-identical before and after the --fix
    # (the mutation guard: a `--fix` that silently merged it would shrink the group)
    after_content = report["custody"]["content_duplicates"]
    assert after_content["groups"] == before_content["groups"]
    assert after_content["total_groups"] == 1
    assert after_content["total_items"] == 2

    # the merge counted exactly the URL pair — the content pair never fed the
    # repairable issues/fixed tallies or the exit code (H325 report-only discipline)
    assert report["issues"] == 1
    assert report["fixed"] == 1


# --- whole-library custody posture verdict (custody-vision §3.1, roadmap H369) ---
#
# `custody.posture` distils the already-computed custody sub-blocks into one
# whole-library verdict — `sound` / `attention` / `at_risk` — plus the contributing
# `reasons`, so an agent reads "is the library in good custody?" in a single field
# instead of cross-referencing seven blocks. A deterministic fold over the report
# `run_doctor` already produced (no network, no new judgment): the severity bands are
# grounded in the codebase's own distinctions — a HARD loss (an integrity finding, an
# at-risk work, an archive-integrity mismatch) is `at_risk`; a SOFT concern needing a
# decision (an open import conflict, source drift) is `attention`; otherwise `sound`.


def test_clean_library_posture_is_sound(paths):
    # a single full-fidelity, re-derivable holding with no losses anywhere → sound,
    # the empty reasons list (nothing contributes).
    _rendered(paths, _web_item("https://example.com/post", fetched=True,
                               extracted_text="full body", content_hash="sha256:123"))
    posture = run_doctor(paths)["custody"]["posture"]
    assert posture == {"verdict": "sound", "reasons": []}


def test_empty_library_posture_is_sound(paths):
    # an initialized but empty library holds nothing to lose → the honest sound verdict
    posture = run_doctor(paths)["custody"]["posture"]
    assert posture == {"verdict": "sound", "reasons": []}


def test_uninitialized_library_posture_is_sound(scrolls_home):
    # no database → run_doctor returns early; the posture stays at its honest skeleton
    # default (a missing library is empty, hence healthy — the run_doctor contract)
    posture = run_doctor(get_paths())["custody"]["posture"]
    assert posture == {"verdict": "sound", "reasons": []}


def test_integrity_finding_makes_posture_at_risk(paths):
    # a stored content_hash with neither raw nor extracted text to reproduce it is a
    # hard custody loss (we hold a fingerprint of content we can no longer verify) —
    # `custody.issues > 0` drives the posture to at_risk with the integrity reason.
    insert_item(paths.db_path, _web_item(
        "https://example.com/ghost", content_hash="sha256:orphan"))
    custody = run_doctor(paths)["custody"]
    assert custody["issues"] == 1
    assert custody["posture"] == {"verdict": "at_risk", "reasons": ["custody_integrity"]}


def test_at_risk_works_make_posture_at_risk(paths):
    # a work no representation safely holds (every copy degraded or moved) is a
    # consolidation-level hard loss → at_risk. The seed also drifts one rep, so the
    # softer source_drift reason rides along beneath the hard at_risk_works one.
    _seed_works_custody_mix(paths)
    posture = run_doctor(paths)["custody"]["posture"]
    assert posture["verdict"] == "at_risk"
    assert "at_risk_works" in posture["reasons"]


def test_archive_mismatch_makes_posture_at_risk(paths):
    # a corrupt recovery row whose advertised prior_hash no longer equals its
    # snapshot body's content_hash is an un-launderable tamper alarm — a hard loss
    # (restore would adopt content under a different hash than advertised) → at_risk.
    item_id = _seed_archived_prior(paths)
    _tamper_archive(paths.db_path, item_id, prior_hash="sha256:tampered")
    custody = run_doctor(paths)["custody"]
    assert custody["archive"]["mismatched"] == 1
    assert custody["posture"] == {"verdict": "at_risk", "reasons": ["archive_integrity"]}


def test_open_conflict_makes_posture_attention(paths):
    # an unresolved import conflict (a peer's capture disagreed with the held copy) is
    # a soft concern needing a reconcile decision, not a custody loss — attention, and
    # it never lowers the integrity score (a peer disagreement is not our drift, M2).
    held = _web_item("https://example.com/post", fetched=True, content_hash="sha256:held")
    insert_item(paths.db_path, held)
    record_events(paths.db_path, [conflict_event(
        held.id, held_hash="sha256:held", incoming_hash="sha256:peer",
        now="2026-06-22T00:00:00+00:00")])
    custody = run_doctor(paths)["custody"]
    assert custody["conflicts"]["items"] == 1
    assert custody["score"] == 100  # the conflict is not an integrity defect
    assert custody["posture"] == {"verdict": "attention", "reasons": ["open_conflicts"]}


def test_source_drift_makes_posture_attention_not_the_integrity_score(paths):
    # the §3.8 dogfood invariant, lifted to the posture verdict: detecting that a
    # source drifted moves the *posture* (sound → attention, a recapture decision)
    # WITHOUT lowering the *integrity score* — raw is sacred, drift is a recorded
    # event, not a defect. Drift is a soft concern, never the hard at_risk band.
    held = _web_item("https://example.com/post", fetched=True,
                     extracted_text="body", content_hash="sha256:old")
    insert_item(paths.db_path, held)
    record_events(paths.db_path, [CustodyEvent(
        item_id=held.id, checked_at="2026-06-20T00:00:00+00:00",
        status="drifted", prior_hash="sha256:old", observed_hash="sha256:new")])
    custody = run_doctor(paths)["custody"]
    assert custody["drift"]["drifted"] == 1
    assert custody["score"] == 100  # drift moves posture, never the integrity score
    assert custody["posture"] == {"verdict": "attention", "reasons": ["source_drift"]}


def test_content_duplicates_alone_keep_posture_sound(paths):
    # byte-identical holdings under different ids are a redundancy *fact*, never a
    # defect (H325): holding two faithful copies is honest custody. They are excluded
    # from the posture entirely — a content-duplicate-only library stays sound.
    _content_pair(paths)
    custody = run_doctor(paths)["custody"]
    assert custody["content_duplicates"]["total_groups"] == 1
    assert custody["posture"] == {"verdict": "sound", "reasons": []}


def test_posture_lists_every_contributing_reason_worst_band_wins(paths):
    # a hard loss and a soft concern at once: the verdict is the worst band (at_risk),
    # but reasons names *both* contributors in fixed severity order (hard before soft),
    # so an agent triaging an at_risk library sees the whole picture, not just the worst.
    insert_item(paths.db_path, _web_item(
        "https://example.com/ghost", content_hash="sha256:orphan"))  # integrity finding
    drifted = _web_item("https://example.com/moved", fetched=True,
                        extracted_text="body", content_hash="sha256:old")
    insert_item(paths.db_path, drifted)
    record_events(paths.db_path, [CustodyEvent(
        item_id=drifted.id, checked_at="2026-06-20T00:00:00+00:00",
        status="drifted", prior_hash="sha256:old", observed_hash="sha256:new")])
    posture = run_doctor(paths)["custody"]["posture"]
    assert posture == {
        "verdict": "at_risk", "reasons": ["custody_integrity", "source_drift"]}


def test_posture_never_feeds_issues_or_the_exit_code(paths):
    # like every custody report block, the posture is a triage signal, never the
    # repairable structural issues or doctor's exit code — an at_risk posture from an
    # upstream loss doctor cannot fix still exits 0 (no structural drift to repair).
    insert_item(paths.db_path, _web_item(
        "https://example.com/ghost", content_hash="sha256:orphan"))
    report = run_doctor(paths)
    assert report["custody"]["posture"]["verdict"] == "at_risk"
    assert report["issues"] == 0
    assert main(["doctor"]) == 0


def test_scoped_posture_reflects_only_source_attributable_axes(paths):
    # under --source the whole-library alarms (at-risk works, archive integrity) are
    # skipped — not source-attributable — so a scoped posture reflects only the
    # source-attributable axes (integrity, drift, conflicts). A tampered archive (a
    # whole-library store) is invisible to a scoped audit, so the scoped posture over
    # an otherwise-clean source reads sound, the same scope honesty those blocks carry.
    item_id = _seed_archived_prior(paths)  # held under "web"
    _tamper_archive(paths.db_path, item_id, prior_hash="sha256:tampered")
    insert_item(paths.db_path, _arxiv_item("clean"))  # an unrelated, clean source

    whole = run_doctor(paths)["custody"]
    assert whole["posture"]["verdict"] == "at_risk"  # the archive alarm fires unscoped

    scoped = run_doctor(paths, source="arxiv")["custody"]
    assert scoped["archive"]["status"] == "skipped"  # whole-library store not in scope
    assert scoped["posture"] == {"verdict": "sound", "reasons": []}


# --- repair convergence: a second `--fix` is a total no-op (roadmap H365) ---


def _hash_scrolls_tree(paths):
    """Map every scroll file under `scrolls/` to its sha256 — a whole-tree
    fingerprint so a `--fix` that silently re-rendered a byte-identical scroll is
    caught, not just one that re-reports a finding (the H363 whole-tree-hash
    precedent on the repair axis)."""
    tree = {}
    for file in sorted(paths.scrolls_dir.rglob("*.md")):
        relpath = str(file.relative_to(paths.root))
        tree[relpath] = hashlib.sha256(file.read_bytes()).hexdigest()
    return tree


def test_fix_converges_second_pass_is_a_total_no_op(paths):
    # `doctor --fix` must *settle*: once a library is repaired, re-running `--fix`
    # over it with no intervening mutation finds nothing more (the report no-op) and
    # rewrites nothing on disk (the byte no-op). Every dogfood/round-trip restore step
    # (H336/H360) leans on this convergence, but the single-pass `--fix` tests only
    # *imply* it — a regression that re-rewrote an unchanged scroll (a render-
    # nondeterminism leak), re-reported a cleared finding, or oscillated would pass
    # them yet break the settle assumption. Pin both axes. A held byte-identical
    # content pair rides along: `--fix` never merges it (H337), so it stays a
    # non-finding on both passes, left held by both.
    rendered = _rendered(paths, _web_item("https://example.com/post", fetched=True))
    (paths.root / rendered.markdown_path).unlink()   # → missing_scrolls (rewritable)
    _corrupt_fts(paths.db_path)                       # → fts desync (rebuildable)
    dup_ids = _content_pair(paths)                    # held byte-identical, never merged

    first = run_doctor(paths, fix=True)
    assert first["fixed"] == 2                        # scroll rewritten + fts rebuilt
    assert first["missing_scrolls"][0]["status"] == "rewritten"
    assert first["fts"] == {"in_sync": True, "status": "rebuilt"}
    assert first["custody"]["content_duplicates"]["groups"] == [
        {"content_hash": "sha256:dup", "ids": dup_ids}
    ]

    settled = _hash_scrolls_tree(paths)               # the repaired, settled file tree

    second = run_doctor(paths, fix=True)              # no intervening mutation

    # report-level no-op: nothing re-found, nothing re-fixed, every finding list empty
    assert second["issues"] == 0
    assert second["fixed"] == 0
    assert second["missing_scrolls"] == []
    assert second["missing_media"] == []
    assert second["orphan_scrolls"] == []
    assert second["duplicates"] == []
    assert second["fts"] == {"in_sync": True, "status": "ok"}
    # disk-level no-op: not one scroll silently re-rendered between passes
    assert _hash_scrolls_tree(paths) == settled
    # the content pair stays held by both passes — `--fix` never merges it (H337)
    assert second["custody"]["content_duplicates"]["groups"] == [
        {"content_hash": "sha256:dup", "ids": dup_ids}
    ]


# --- `doctor` whole-report determinism (roadmap H375) ----------------------
#
# `run_doctor` is the custody/structural **trust root**: `scrolls status`,
# `scrolls maintain`, and MCP `get_library_health` all fold the report it produces
# (H367 pinned `status.custody` ≡ `doctor.custody` field-for-field). So its
# *reproducibility* is load-bearing — an operator runs `scrolls doctor` across two
# machines (or two runs on one machine) and `diff`s the JSON to read custody
# movement — yet that property is only *implied*. A set/dict-iteration leak (an
# unsorted `custody.by_source` map, a `content_duplicates.groups` list ordered by
# dict iteration, an unsorted `archive`/`conflicts`/`drift` event list, a
# `works.at_risk` fold over a `set`) would pass every per-block doctor test yet make
# two audits of one *unchanged* library disagree byte-for-byte, breaking that diff.
#
# This is the eighth forward-hardening cell (after H363's `kb` compile determinism,
# H364's MCP immutability, H365's repair convergence, H366's read-budget nesting,
# H367's status↔doctor convergence, H368's bundle determinism, H374's import
# idempotency) — a distinct reproducibility axis (the audit trust root), and
# deliberately *not* another content-identity guard. The decisive choice is to hash
# the *whole* report (every sub-block, not one) and include the
# cross-`PYTHONHASHSEED` subprocess pair: a same-process pass alone misses a
# set-iteration leak (a `set` iterates the same way twice under one fixed seed), the
# leak only surfaces across two processes seeded differently — the `kb` H363
# precedent (`test_kb.py::test_kb_compile_is_deterministic_across_hash_seeds`)
# lifted to the audit axis.


def _seed_doctor_determinism_mix(paths):
    """A held mix where every order-sensitive doctor sub-block is non-vacuous, so the
    byte-identity guards below are real claims (an all-empty report would pass a leak
    too):

    - **three sources** (web, arxiv, crossref) → a multi-key `custody.by_source` map;
    - a **byte-identical content pair** under two ids → `content_duplicates.groups`;
    - a **drifted** full item that *also* carries an unresolved import **conflict**
      (disjoint ledger axes) → `drift.events` + `conflicts.events`;
    - a **tampered archived prior** → `archive.events` (one mismatched recovery row);
    - an **all-reference work** (two reference reps of one DOI) → `works.most_at_risk`.

    Every one of those is a list or map a set/dict-iteration leak would re-order
    between two reads — exactly what the cross-`PYTHONHASHSEED` pair catches. The
    fixture is structurally clean (`issues == 0`, FTS in sync, no missing/orphan
    scrolls, no URL-spelling duplicates), so `scrolls doctor` exits 0.
    """
    # a multi-source all-reference at-risk work (custody.works.most_at_risk) — also
    # the second and third sources that make `by_source` a multi-key map
    insert_item(paths.db_path, _rep("arxiv:z", "10.3000/z", "reference"))
    insert_item(paths.db_path, _rep("crossref:cz", "10.3000/z", "reference"))
    # a byte-identical content pair under two ids (content_duplicates.groups)
    _content_pair(paths)
    # a drifted full item that also carries an unresolved import conflict (the two
    # disjoint ledger axes — drift.events and conflicts.events both non-empty)
    drift = _web_item(
        "https://example.com/drift", fetched=True, content_hash="sha256:wd"
    )
    insert_item(paths.db_path, drift)
    record_events(paths.db_path, [
        CustodyEvent(item_id=drift.id, checked_at="2026-06-14T00:00:00+00:00",
                     status="drifted", prior_hash="sha256:wd",
                     observed_hash="sha256:changed"),
        conflict_event(drift.id, held_hash="sha256:wd",
                       incoming_hash="sha256:incoming",
                       now="2026-06-15T00:00:00+00:00"),
    ])
    # a tampered archived prior (archive.events: one mismatched recovery row)
    archived = _seed_archived_prior(
        paths, "https://example.com/archived", held_hash="sha256:held"
    )
    _tamper_archive(paths.db_path, archived, prior_hash="sha256:tampered")


def test_doctor_report_is_byte_identical_across_two_same_process_reads(paths):
    # roadmap H375: two `run_doctor` reads of one unchanged library serialize to
    # byte-identical JSON — the audit is a reproducible artifact, not a per-run
    # snapshot (no wall-clock / run-counter leaks into the report). This is the
    # same-process face; the cross-seed pair below catches the set-iteration leak
    # this one — under a single fixed hash seed — structurally cannot.
    _seed_doctor_determinism_mix(paths)

    first = run_doctor(paths)
    second = run_doctor(paths)

    custody = first["custody"]
    # non-vacuity: every order-sensitive sub-block is populated, so the identity
    # below is a real claim (an all-empty report would pass a mis-ordered fold too).
    assert sorted(custody["by_source"]) == ["arxiv", "crossref", "web"]
    assert custody["content_duplicates"]["groups"]      # the byte-identical pair
    assert custody["drift"]["events"]                   # the drifted item
    assert custody["conflicts"]["events"]               # the unresolved conflict
    assert custody["archive"]["events"]                 # the tampered prior
    assert custody["works"]["most_at_risk"] is not None  # the all-reference work
    # the audit carries no structural drift — it exits 0, so the cross-seed
    # subprocess pair below can assert a clean return code.
    assert first["issues"] == 0

    assert json.dumps(first) == json.dumps(second)


def test_doctor_report_is_deterministic_across_hash_seeds(scrolls_home, tmp_path):
    # roadmap H375: `scrolls doctor` emits byte-identical JSON across two processes
    # with *different* `PYTHONHASHSEED`s — the cross-process face the same-process
    # pair structurally cannot see. This is the decisive half of the guard: a `set`
    # leaking into any sub-block fold (an unsorted by_source / conflicts / archive /
    # drift / works ordering) iterates the *same* way twice under one fixed seed, so
    # the same-process read above stays green over it; only two processes seeded
    # differently surface the divergence (verified by the sabotage check on the
    # by-source fold — it fails *here* while the same-process read passes). The `kb`
    # H363 cross-seed precedent lifted to the audit trust-root axis.
    import os
    import subprocess
    import sys

    main(["init"])
    _seed_doctor_determinism_mix(get_paths())

    # two homes with the same seeded DB — each subprocess audits its own copy under
    # its own hash seed (the H363 `kb` copytree precedent)
    home_a = tmp_path / "home-a"
    home_b = tmp_path / "home-b"
    shutil.copytree(scrolls_home, home_a)
    shutil.copytree(scrolls_home, home_b)

    def _doctor(home, seed):
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys; from scrolls.cli import main; sys.exit(main(['doctor']))"],
            env={**os.environ, "SCROLLS_HOME": str(home), "PYTHONHASHSEED": seed},
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    out_a = _doctor(home_a, "0")  # hash randomization off
    out_b = _doctor(home_b, "1")  # a different fixed seed

    # non-vacuity: the subprocess really produced the populated audit (not an early
    # skipped/empty return), so the byte-identity is a real claim.
    report = json.loads(out_a)
    assert sorted(report["custody"]["by_source"]) == ["arxiv", "crossref", "web"]
    assert report["custody"]["works"]["most_at_risk"] is not None
    assert report["custody"]["archive"]["events"]

    assert out_a == out_b
