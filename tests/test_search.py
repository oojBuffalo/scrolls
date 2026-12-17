"""Tests for SQLite FTS5 search (IDEAS.md §14 Pass 3)."""

import dataclasses
import json
import sqlite3

import pytest

from scrolls.db import MIGRATIONS, init_db
from scrolls.items import ScrollItem, insert_item, update_item
from scrolls.search import count_matches, hit_payload, search_items


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "db.sqlite"
    init_db(path)
    return path


def make_item(item_id, title, extracted_text, **overrides):
    base = dict(
        id=item_id,
        source="wikipedia",
        url=f"https://example.org/{item_id}",
        saved_at="2026-06-12T00:00:00+00:00",
        title=title,
        extracted_text=extracted_text,
        summary=extracted_text.split(".")[0],
        stage="fetched",
    )
    base.update(overrides)
    return ScrollItem(**base)


def test_search_finds_items_by_content(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine with full-text search support.",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Pelican", "Pelican",
        "Pelicans are large water birds with throat pouches.",
    ))

    hits = search_items(db_path, "database engine")
    assert [hit.id for hit in hits] == ["wikipedia:en:SQLite"]
    assert hits[0].title == "SQLite"
    assert hits[0].source == "wikipedia"
    assert hits[0].url == "https://example.org/wikipedia:en:SQLite"
    assert hits[0].stage == "fetched"
    assert isinstance(hits[0].score, float)
    assert "database" in hits[0].snippet


@pytest.mark.parametrize("insertion_order", ["cba", "abc"])
def test_equal_scores_use_portable_ids_before_the_limit(db_path, insertion_order):
    # Importing in saved order can change rowids. A cap through a tie must
    # return the same items, including when a facet removes the first one.
    for letter in insertion_order:
        insert_item(db_path, make_item(
            f"web:{letter}", "Okapi", "Forest.", source="web",
            tags=("forest",) if letter != "a" else (),
        ))

    hits = search_items(db_path, "okapi")
    assert len({h.score for h in hits}) == 1
    assert [h.id for h in hits] == ["web:a", "web:b", "web:c"]
    assert [h.id for h in search_items(db_path, "okapi", limit=2)] == ["web:a", "web:b"]
    filtered = search_items(db_path, "okapi", tag="forest", limit=1)
    assert [h.id for h in filtered] == ["web:b"]


def test_search_ranks_title_matches_for_relevance(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:BM25", "Okapi BM25",
        "BM25 is a ranking function used by search engines.",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Search", "Search engine",
        "A search engine may use ranking functions such as BM25 internally "
        "but this page is mostly about crawling.",
    ))

    hits = search_items(db_path, "BM25 ranking")
    assert hits[0].id == "wikipedia:en:BM25"
    assert len(hits) == 2


def test_search_hits_carry_their_custody_fidelity(db_path):
    # the tier travels with a ranked hit exactly as it does with `scrolls list`,
    # derived from content presence + stage. `make_item`'s default — extracted
    # text and a summary but no content_hash, at the fetched stage — is itself a
    # partial capture (a body that can't be re-derived without a hash to diff).
    insert_item(db_path, make_item(
        "wikipedia:en:Full", "Full database engine",
        "A database engine held in full.",
        raw_text="A database engine held in full.", content_hash="sha256:f",
        stage="rendered",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Partial", "Partial database engine",
        "A database engine, summary only.",
    ))
    # a reference-only item: no body, no summary, only a title to match on
    insert_item(db_path, ScrollItem(
        id="wikipedia:en:Ref", source="wikipedia",
        url="https://example.org/ref", saved_at="2026-06-12T00:00:00+00:00",
        title="Reference database engine", stage="detected",
    ))

    by_id = {hit.id: hit for hit in search_items(db_path, "database engine")}
    assert by_id["wikipedia:en:Full"].fidelity == "full"
    assert by_id["wikipedia:en:Partial"].fidelity == "partial"
    assert by_id["wikipedia:en:Ref"].fidelity == "reference"


def test_search_fidelity_matches_get_fidelity(db_path):
    # the search row derives the same tier `get_fidelity` would from the item —
    # one rule, whether read off presence flags in SQL or off a whole item.
    from scrolls.items import get_fidelity, get_item

    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.",
        raw_text="SQLite is a database engine.", content_hash="sha256:x",
        stage="rendered",
    ))
    (hit,) = search_items(db_path, "database")
    assert hit.fidelity == get_fidelity(get_item(db_path, "wikipedia:en:SQLite"))


def test_search_hits_carry_their_custody_drift_posture(db_path):
    # the second custody axis travels with a ranked hit (H58): whether the
    # source has moved (drift), read from the verify ledger — the same posture
    # `scrolls list` rows, `related` hits, and `graph` nodes carry.
    from scrolls.custody import CustodyEvent, record_events

    insert_item(db_path, make_item(
        "wikipedia:en:Drifted", "Drifted database engine",
        "A database engine whose source moved.",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Checked", "Checked database engine",
        "A database engine re-checked unchanged.",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Never", "Never-checked database engine",
        "A database engine never re-checked.",
    ))
    record_events(db_path, [
        CustodyEvent("wikipedia:en:Drifted", "t", "drifted", "h", "x", None),
        CustodyEvent("wikipedia:en:Checked", "t", "unchanged", "h", "h", None),
        # wikipedia:en:Never left with no verdict
    ])

    by_id = {hit.id: hit for hit in search_items(db_path, "database engine")}
    assert by_id["wikipedia:en:Drifted"].drift == "drifted"
    assert by_id["wikipedia:en:Checked"].drift == "verified"  # unchanged → verified
    assert by_id["wikipedia:en:Never"].drift == "unverified"  # honest default


def test_search_hit_drift_matches_the_drift_posture_primitive(db_path):
    # the hit derives the same posture `custody.drift_posture` would from the
    # item's latest verdict — one rule across every browse surface (H58).
    from scrolls.custody import (
        CustodyEvent,
        drift_posture,
        latest_events,
        record_events,
    )

    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite", "SQLite is a database engine.",
    ))
    record_events(db_path, [
        CustodyEvent("wikipedia:en:SQLite", "t", "drifted", "h", "x", None),
    ])
    (hit,) = search_items(db_path, "database")
    verdicts = latest_events(db_path)
    assert hit.drift == drift_posture(verdicts.get("wikipedia:en:SQLite"))
    assert hit.drift == "drifted"


def test_search_hits_carry_their_last_checked_timestamp(db_path):
    # the time axis of the custody picture travels with a hit (H84): when the
    # latest verdict was taken, or None when never re-checked — from the same
    # ledger read as `drift`, matching the `custody.last_checked` primitive.
    from scrolls.custody import (
        CustodyEvent,
        last_checked,
        latest_events,
        record_events,
    )

    insert_item(db_path, make_item(
        "wikipedia:en:Checked", "Checked database engine",
        "A database engine re-checked at a known time.",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Never", "Never-checked database engine",
        "A database engine never re-checked.",
    ))
    record_events(db_path, [
        CustodyEvent("wikipedia:en:Checked", "2026-06-14T09:30:00+00:00",
                     "unchanged", "h", "h", None),
        # wikipedia:en:Never left with no verdict
    ])

    by_id = {hit.id: hit for hit in search_items(db_path, "database engine")}
    verdicts = latest_events(db_path)
    assert by_id["wikipedia:en:Checked"].last_checked == "2026-06-14T09:30:00+00:00"
    assert by_id["wikipedia:en:Checked"].last_checked == last_checked(
        verdicts.get("wikipedia:en:Checked")
    )
    assert by_id["wikipedia:en:Never"].last_checked is None  # honest absence


def test_search_hits_carry_the_work_they_represent(db_path):
    # two hits that are the same scholarly work — an arXiv preprint and its
    # published Crossref record — each carry the work they represent (ADR 0101),
    # so an agent sees the two top hits are one work, not two unrelated results.
    insert_item(db_path, make_item(
        "arxiv:1706.03762", "Attention Is All You Need",
        "We propose the Transformer, a model based on attention mechanisms.",
        source="arxiv", url="https://arxiv.org/abs/1706.03762",
        links=("https://doi.org/10.5555/3295222",),
    ))
    insert_item(db_path, make_item(
        "crossref:10.5555/3295222", "Attention Is All You Need",
        "We propose the Transformer, a model based on attention mechanisms.",
        source="crossref", source_id="10.5555/3295222",
        url="https://doi.org/10.5555/3295222",
    ))

    by_id = {hit.id: hit for hit in search_items(db_path, "attention transformer")}
    assert set(by_id) == {"arxiv:1706.03762", "crossref:10.5555/3295222"}
    (preprint_work,) = by_id["arxiv:1706.03762"].works
    assert preprint_work.doi == "10.5555/3295222"
    assert preprint_work.representations == 2
    # the published record is canonical; the preprint hit points at it
    assert preprint_work.canonical == "crossref:10.5555/3295222"
    assert preprint_work.is_canonical is False
    assert by_id["crossref:10.5555/3295222"].works[0].is_canonical is True


def test_search_hit_for_a_lone_item_carries_no_work(db_path):
    # a hit that is not one of several saved forms of one work carries an empty
    # works list — the common case, no false "duplicate of" signal
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine with full-text search support.",
    ))
    (hit,) = search_items(db_path, "database engine")
    assert hit.works == ()


def test_search_hits_carry_the_classification_view(db_path):
    # how a hit's category was produced travels with the ranked result (H26),
    # at parity with `list`/`show` — the same derived view, the same keys.
    from scrolls.classify import RULESET_FINGERPRINT, classify_item
    from scrolls.items import classification_provenance

    item = classify_item(make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine with full-text search support.",
    ))
    insert_item(db_path, item)

    (hit,) = search_items(db_path, "database engine")
    assert hit.classification == {
        "by": "rules-v1",
        "basis": "curated-source",
        "ruleset": RULESET_FINGERPRINT,
        # the derived confidence marker (H21) rides the hit too: a rules match is
        # deterministic, and current because it ran under the live ruleset
        "confidence": {"level": "deterministic", "freshness": "current"},
    }
    # identical to what the inspect surfaces derive from the stored item
    assert hit.classification == classification_provenance(item)


def test_search_hit_for_an_unclassified_item_carries_no_classification(db_path):
    # honest absence: an item no engine classified carries no derived view, and
    # the JSON payload omits the key entirely (the stable-row-shape parity `list`
    # keeps for unclassified items)
    from scrolls.search import hit_payload

    insert_item(db_path, make_item(
        "web:plain", "An ordinary post",
        "Some plain prose about a database engine.",
        source="web", url="https://ex.com/plain",
    ))
    (hit,) = search_items(db_path, "database engine")
    assert hit.classification is None
    payload = hit_payload(hit)
    assert "classification" not in payload


def test_search_payload_carries_the_classification_view_for_a_classified_hit(db_path):
    # the complement: a classified hit keeps the key in its payload
    from scrolls.classify import classify_item
    from scrolls.search import hit_payload

    insert_item(db_path, classify_item(make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.",
    )))
    (hit,) = search_items(db_path, "database")
    assert hit_payload(hit)["classification"]["by"] == "rules-v1"


def test_search_classification_view_records_the_llm_model(db_path):
    # the LLM engine's `model` rides the same view on a search hit, as on `show`
    from scrolls.items import classification_provenance

    item = make_item(
        "web:llm", "A classified web post",
        "Some prose about a database engine, classified by a model.",
        source="web", url="https://ex.com/llm",
        category="reference",
        provenance={"classified_by": "llm-v1", "classified_model": "claude-x"},
    )
    insert_item(db_path, item)
    (hit,) = search_items(db_path, "database engine")
    # the LLM engine is `inferred`, and carries no freshness — there is no ruleset
    # to compare it against, so none is claimed (honest absence, H21)
    assert hit.classification == {
        "by": "llm-v1",
        "model": "claude-x",
        "confidence": {"level": "inferred"},
    }
    assert hit.classification == classification_provenance(item)


def test_search_work_membership_spans_beyond_the_matched_rows(db_path):
    # the sibling representation need not match the query: membership is a
    # whole-library property, so a hit knows its work even when its sibling
    # ranks nowhere in (or is absent from) the matched rows
    insert_item(db_path, make_item(
        "arxiv:1706.03762", "Attention Is All You Need",
        "We propose the Transformer, a model based on attention.",
        source="arxiv", url="https://arxiv.org/abs/1706.03762",
        links=("https://doi.org/10.5555/3295222",),
    ))
    # the sibling has no overlapping search terms with "transformer"
    insert_item(db_path, make_item(
        "crossref:10.5555/3295222", "A published record",
        "Wholly unrelated prose about migratory waterfowl.",
        source="crossref", source_id="10.5555/3295222",
        url="https://doi.org/10.5555/3295222",
    ))
    (hit,) = search_items(db_path, "transformer")
    assert hit.id == "arxiv:1706.03762"
    assert hit.works[0].representations == 2  # the unmatched sibling still counts


# --- Explainable ranking: which fields a query landed in, and how strong ---
# A hit's BM25 `score` is opaque (a negative float whose magnitude depends on the
# query and corpus): it tells an agent the *order* but not *why*. `matched_fields`
# names the indexed fields the query terms actually landed in, and `match_strength`
# distils that into the qualitative confidence the BM25 column weights imply (title
# 5× > summary 2× > body 1×), so a hit explains its own rank.


def test_search_hit_explains_a_title_match(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:Transformer", "Transformer architecture",
        "A neural sequence model. It learns from data.",
    ))
    (hit,) = search_items(db_path, "Transformer")
    # the token lands only in the title (not the summary/body), so the hit is a
    # strong match: it ranks for the highest-weighted field
    assert hit.matched_fields == ("title",)
    assert hit.match_strength == "strong"


def test_search_hit_explains_a_body_only_match(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:Cooking", "Cooking pasta",
        "A short opener. Then photosynthesis appears late in the body.",
    ))
    # the summary is the first sentence ("A short opener") — so "photosynthesis"
    # lives only in the body, the lowest-weighted field
    (hit,) = search_items(db_path, "photosynthesis")
    assert hit.matched_fields == ("extracted_text",)
    assert hit.match_strength == "weak"


def test_search_hit_explains_a_summary_match_as_moderate(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:Pelican", "Pelican",
        "Pelicans have a distinctive throat pouch. They are large birds.",
    ))
    # "pouch" is in the first sentence (the summary, and therefore the body) but
    # not the title — the highest-weighted field it landed in is the summary
    (hit,) = search_items(db_path, "pouch")
    assert "title" not in hit.matched_fields
    assert "summary" in hit.matched_fields
    assert hit.match_strength == "moderate"


def test_search_matched_fields_are_in_bm25_weight_order(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite database",
        "SQLite is a database engine. It embeds a database in the app.",
    ))
    # the token lands in all three indexed fields; the explanation lists them in
    # BM25-weight order (title, summary, extracted_text), strongest first
    (hit,) = search_items(db_path, "database")
    assert hit.matched_fields == ("title", "summary", "extracted_text")
    assert hit.match_strength == "strong"


def test_search_explains_a_match_split_across_columns(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:NN", "Neural foundations",
        "An opener sentence. The networks emerge later in the discussion.",
    ))
    # "neural" lands only in the title, "networks" only in the body — the hit
    # matched (both tokens present, AND-ed across columns) and the explanation
    # names *both* fields it landed in, never an empty set (the OR-per-field
    # semantics, not all-tokens-in-one-field)
    (hit,) = search_items(db_path, "neural networks")
    assert hit.matched_fields == ("title", "extracted_text")
    assert hit.match_strength == "strong"


def test_search_payload_carries_the_match_explanation(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite database",
        "SQLite is a database engine.",
    ))
    (hit,) = search_items(db_path, "database")
    # the JSON-ready form (shared by `scrolls search` + MCP `search_scrolls`)
    # carries both keys; the agent receives `matched_fields` as a JSON array
    payload = json.loads(json.dumps(hit_payload(hit)))
    assert payload["matched_fields"] == ["title", "summary", "extracted_text"]
    assert payload["match_strength"] == "strong"


def test_search_reflects_updates(db_path):
    item = make_item("wikipedia:en:SQLite", "SQLite", "Original text about databases.")
    insert_item(db_path, item)
    update_item(db_path, dataclasses.replace(
        item,
        extracted_text="Now this page discusses pelicans instead.",
        summary="Now this page discusses pelicans instead",
    ))

    assert search_items(db_path, "pelicans") != []
    assert search_items(db_path, "databases") == []


def test_search_survives_fts_special_syntax(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:Cpp", "C++",
        "C++ is a programming language.",
    ))
    # none of these may raise an FTS5 syntax error
    assert search_items(db_path, 'C++') != []
    assert search_items(db_path, 'C++ language') != []
    assert search_items(db_path, 'language AND "unbalanced') == []  # no 'unbalanced' token
    assert search_items(db_path, "NEAR(") == []


def test_search_rejects_blank_query(db_path):
    with pytest.raises(ValueError):
        search_items(db_path, '   "" ')


def test_search_missing_db_finds_nothing_but_still_validates(tmp_path):
    missing = tmp_path / "absent.sqlite"
    assert search_items(missing, "anything") == []
    with pytest.raises(ValueError):
        search_items(missing, "   ")
    assert not missing.exists()  # searching never creates a library


def test_search_respects_limit(db_path):
    for index in range(5):
        insert_item(db_path, make_item(
            f"wikipedia:en:Page_{index}", f"Page {index}",
            "Every page mentions databases.",
        ))
    assert len(search_items(db_path, "databases", limit=3)) == 3


def test_search_filters_by_source(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.", source="wikipedia",
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.", source="arxiv",
    ))

    hits = search_items(db_path, "database", source="arxiv")
    assert [hit.id for hit in hits] == ["arxiv:2401.0001"]
    # the unfiltered search still returns both, best-first
    assert {hit.id for hit in search_items(db_path, "database")} == {
        "wikipedia:en:SQLite", "arxiv:2401.0001"
    }


def test_search_filters_by_category(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.", category="reference",
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.", category="paper",
    ))

    hits = search_items(db_path, "database", category="paper")
    assert [hit.id for hit in hits] == ["arxiv:2401.0001"]


def test_search_empty_category_selects_unclassified(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.", category="reference",
    ))
    insert_item(db_path, make_item(
        "web:abc", "A database blog post",
        "Some database thoughts.", source="web", category=None,
    ))

    hits = search_items(db_path, "database", category="")
    assert [hit.id for hit in hits] == ["web:abc"]


def test_search_filters_by_stage(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite database",
        "SQLite is a database engine.", stage="rendered",
    ))
    insert_item(db_path, make_item(
        "web:abc", "Another database page",
        "More database notes.", source="web", stage="fetched",
    ))

    hits = search_items(db_path, "database", stage="rendered")
    assert [hit.id for hit in hits] == ["wikipedia:en:SQLite"]


def test_search_filters_combine_with_and(db_path):
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.",
        source="arxiv", category="paper",
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0002", "Another database paper",
        "Another database study.",
        source="arxiv", category="reference",
    ))
    insert_item(db_path, make_item(
        "web:abc", "A database blog post",
        "Some database thoughts.", source="web", category="paper",
    ))

    hits = search_items(db_path, "database", source="arxiv", category="paper")
    assert [hit.id for hit in hits] == ["arxiv:2401.0001"]


def test_search_filters_can_exclude_every_hit(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.", source="wikipedia",
    ))
    assert search_items(db_path, "database", source="arxiv") == []


def test_search_filters_compose_with_limit(db_path):
    for index in range(5):
        insert_item(db_path, make_item(
            f"arxiv:2401.000{index}", f"Paper {index}",
            "Every paper mentions databases.", source="arxiv",
        ))
    insert_item(db_path, make_item(
        "web:abc", "A database blog post",
        "Databases everywhere.", source="web",
    ))
    hits = search_items(db_path, "databases", source="arxiv", limit=3)
    assert len(hits) == 3
    assert all(hit.source == "arxiv" for hit in hits)


def test_search_filters_by_tag(db_path):
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.",
        source="arxiv", tags=("cs.DB", "cs.LG"),
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0002", "Another database paper",
        "Another database study.",
        source="arxiv", tags=("cs.CL",),
    ))
    # tag membership is case-insensitive, mirroring `scrolls related`
    hits = search_items(db_path, "database", tag="CS.db")
    assert [hit.id for hit in hits] == ["arxiv:2401.0001"]


def test_search_filters_by_concept(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.",
        concepts=("Full-text search", "Embedded databases"),
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Pelican", "Pelican database",
        "A database of birds.",
        concepts=("Birds",),
    ))
    # concept membership is by slug, so spelling/case/punctuation vary freely
    hits = search_items(db_path, "database", concept="full text search")
    assert [hit.id for hit in hits] == ["wikipedia:en:SQLite"]


def test_search_tag_and_concept_combine_with_other_facets(db_path):
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.",
        source="arxiv", category="paper",
        tags=("cs.DB",), concepts=("Full-text search",),
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0002", "Another database paper",
        "Another database study.",
        source="arxiv", category="paper",
        tags=("cs.DB",), concepts=("Birds",),
    ))
    hits = search_items(
        db_path, "database",
        source="arxiv", category="paper", tag="cs.db", concept="full-text-search",
    )
    assert [hit.id for hit in hits] == ["arxiv:2401.0001"]


def test_search_tag_filter_excludes_items_without_the_tag(db_path):
    insert_item(db_path, make_item(
        "web:abc", "A database blog post",
        "Some database thoughts.", source="web",  # no tags
    ))
    assert search_items(db_path, "database", tag="python") == []


def test_search_blank_query_still_rejected_with_filters(db_path):
    with pytest.raises(ValueError):
        search_items(db_path, "   ", source="arxiv")


# --- the holdings-axis filter: search --fidelity (the search twin of list --fidelity) ---


def _seed_mixed_fidelity(db_path):
    """Three matches for "database", one per fidelity tier (full/partial/reference)."""
    insert_item(db_path, make_item(
        "wikipedia:en:Full", "Full database engine",
        "A database engine held in full.",
        raw_text="A database engine held in full.", content_hash="sha256:f",
        stage="rendered",
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Partial", "Partial database engine",
        "A database engine, summary only.",  # extracted+summary, no hash -> partial
    ))
    insert_item(db_path, ScrollItem(
        id="wikipedia:en:Ref", source="wikipedia",
        url="https://example.org/ref", saved_at="2026-06-12T00:00:00+00:00",
        title="Reference database engine", stage="detected",  # title-only -> reference
    ))


def test_search_filters_by_fidelity(db_path):
    # the holdings-axis companion of --source/--stage: keep only the matches the
    # library holds at one custody-fidelity tier, derived from the same presence
    # flags the per-hit `fidelity` is read off (ADR 0097).
    _seed_mixed_fidelity(db_path)
    assert [h.id for h in search_items(db_path, "database", fidelity="full")] == [
        "wikipedia:en:Full"
    ]
    assert [h.id for h in search_items(db_path, "database", fidelity="partial")] == [
        "wikipedia:en:Partial"
    ]
    assert [h.id for h in search_items(db_path, "database", fidelity="reference")] == [
        "wikipedia:en:Ref"
    ]


def test_search_fidelity_filter_agrees_with_the_per_hit_tier(db_path):
    # every hit the filter returns carries exactly that tier — the holdings-axis
    # twin of list's row-shows-≡-filter: the filter and the row never disagree.
    _seed_mixed_fidelity(db_path)
    for tier in ("full", "partial", "reference"):
        hits = search_items(db_path, "database", fidelity=tier)
        assert hits  # non-vacuous: the seed has one match per tier
        assert all(hit.fidelity == tier for hit in hits)


def test_search_fidelity_partitions_the_query_matches(db_path):
    # drill-from-count over the *query* scope: the three tiers partition the
    # matches, so their per-tier totals sum to the unfiltered match total.
    _seed_mixed_fidelity(db_path)
    whole = count_matches(db_path, "database")
    by_tier = {
        tier: count_matches(db_path, "database", fidelity=tier)
        for tier in ("full", "partial", "reference")
    }
    assert by_tier == {"full": 1, "partial": 1, "reference": 1}
    assert sum(by_tier.values()) == whole == 3


def test_search_fidelity_ands_with_other_facets(db_path):
    # --fidelity composes with --source: only the full-fidelity arxiv match.
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.",
        raw_text="This paper studies database engines.", content_hash="sha256:a",
        source="arxiv", stage="rendered",
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0002", "Another database paper",
        "Another database study.", source="arxiv",  # partial
    ))
    insert_item(db_path, make_item(
        "web:abc", "A database blog post",
        "Some database thoughts.",
        raw_text="Some database thoughts.", content_hash="sha256:w",
        source="web", stage="rendered",  # full, but wrong source
    ))
    hits = search_items(db_path, "database", source="arxiv", fidelity="full")
    assert [h.id for h in hits] == ["arxiv:2401.0001"]


def test_search_fidelity_applies_before_the_limit(db_path):
    # the filter is part of the ranked selection, not a post-cap sieve: asking
    # for the top-2 full matches returns 2 full hits even though partials
    # outrank some of them, not "the full ones among the top 2".
    for index in range(3):
        insert_item(db_path, make_item(
            f"wikipedia:en:Partial_{index}", f"Partial database {index}",
            "Every page is about databases.",  # partial: no raw/hash
        ))
    for index in range(3):
        insert_item(db_path, make_item(
            f"wikipedia:en:Full_{index}", f"Full database {index}",
            "Every page is about databases.",
            raw_text="Every page is about databases.", content_hash=f"sha256:{index}",
            stage="rendered",
        ))
    hits = search_items(db_path, "databases", fidelity="full", limit=2)
    assert len(hits) == 2
    assert all(hit.fidelity == "full" for hit in hits)


def test_search_unknown_fidelity_tier_raises(db_path):
    # a closed vocabulary, like list_items — never a silent empty selection.
    _seed_mixed_fidelity(db_path)
    with pytest.raises(ValueError):
        search_items(db_path, "database", fidelity="bogus")


def test_search_unknown_fidelity_raises_even_on_a_missing_db(tmp_path):
    # the closed-vocabulary error never depends on library state.
    missing = tmp_path / "absent.sqlite"
    with pytest.raises(ValueError):
        search_items(missing, "database", fidelity="bogus")
    assert not missing.exists()


# --- the drift filter: the ledger-claim-axis twin of --fidelity (H253) -------


def _seed_mixed_drift(db_path):
    """Four matches for "database", one per drift posture, via the verify ledger.

    Unlike fidelity (a content-column fact), a posture is recorded in the
    custody ledger: an `unchanged` re-check reads as `verified`, a `drifted`/
    `rotted` verdict keeps its name, and a never-verified item is `unverified`.
    """
    from scrolls.custody import CustodyEvent, record_events

    for ident, title in (
        ("wikipedia:en:Verified", "Verified database engine"),
        ("wikipedia:en:Drifted", "Drifted database engine"),
        ("wikipedia:en:Rotted", "Rotted database engine"),
        ("wikipedia:en:Never", "Never-checked database engine"),
    ):
        insert_item(db_path, make_item(ident, title, "A database engine.",
                                       raw_text="A database engine.",
                                       content_hash="sha256:" + ident[-3:],
                                       stage="rendered"))
    record_events(db_path, [
        CustodyEvent("wikipedia:en:Verified", "t", "unchanged", "h", "h", None),
        CustodyEvent("wikipedia:en:Drifted", "t", "drifted", "h", "x", None),
        CustodyEvent("wikipedia:en:Rotted", "t", "rotted", "h", None, "gone"),
        # wikipedia:en:Never is left with no verdict -> unverified
    ])


def test_search_filters_by_drift(db_path):
    # the ledger-claim-axis companion of --fidelity: keep only the matches whose
    # latest verify verdict reads at one drift posture (H58), read from the same
    # ledger the per-hit `drift` is.
    _seed_mixed_drift(db_path)
    assert [h.id for h in search_items(db_path, "database", drift="verified")] == [
        "wikipedia:en:Verified"
    ]
    assert [h.id for h in search_items(db_path, "database", drift="drifted")] == [
        "wikipedia:en:Drifted"
    ]
    assert [h.id for h in search_items(db_path, "database", drift="rotted")] == [
        "wikipedia:en:Rotted"
    ]
    assert [h.id for h in search_items(db_path, "database", drift="unverified")] == [
        "wikipedia:en:Never"
    ]


def test_search_drift_filter_agrees_with_the_per_hit_posture(db_path):
    # every hit the filter returns carries exactly that posture — the ledger-axis
    # twin of the fidelity row-shows-≡-filter: the SQL clause and the per-hit
    # `drift` (both via posture_from_status) never disagree.
    _seed_mixed_drift(db_path)
    for posture in ("verified", "drifted", "rotted", "unverified"):
        hits = search_items(db_path, "database", drift=posture)
        assert hits  # non-vacuous: the seed has one match per posture
        assert all(hit.drift == posture for hit in hits)


def test_search_drift_partitions_the_query_matches(db_path):
    # drill-from-count over the *query* scope: the postures partition the matches
    # (every match has exactly one, `unverified` included), so the per-posture
    # totals sum to the unfiltered match total.
    _seed_mixed_drift(db_path)
    whole = count_matches(db_path, "database")
    by_posture = {
        posture: count_matches(db_path, "database", drift=posture)
        for posture in ("verified", "unverified", "drifted", "rotted", "error")
    }
    assert by_posture == {
        "verified": 1, "unverified": 1, "drifted": 1, "rotted": 1, "error": 0
    }
    assert sum(by_posture.values()) == whole == 4


def test_search_drift_ands_with_other_facets(db_path):
    # --drift composes with --source: only the drifted arxiv match.
    from scrolls.custody import CustodyEvent, record_events

    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper", "This paper studies databases.",
        source="arxiv", raw_text="This paper studies databases.",
        content_hash="sha256:a", stage="rendered",
    ))
    insert_item(db_path, make_item(
        "web:abc", "A database blog post", "Some database thoughts.",
        source="web", raw_text="Some database thoughts.",
        content_hash="sha256:w", stage="rendered",  # drifted, but wrong source
    ))
    record_events(db_path, [
        CustodyEvent("arxiv:2401.0001", "t", "drifted", "h", "x", None),
        CustodyEvent("web:abc", "t", "drifted", "h", "x", None),
    ])
    hits = search_items(db_path, "database", source="arxiv", drift="drifted")
    assert [h.id for h in hits] == ["arxiv:2401.0001"]


def test_search_drift_applies_before_the_limit(db_path):
    # the filter is part of the ranked selection, not a post-cap sieve: asking for
    # the top-2 verified matches returns 2 verified hits even though drifted ones
    # tie them in rank, not "the verified ones among the top 2". This is the key
    # design point vs. list --drift (which sieves loaded rows, no cap).
    from scrolls.custody import CustodyEvent, record_events

    events = []
    for index in range(3):
        ident = f"wikipedia:en:Drifted_{index}"
        insert_item(db_path, make_item(
            ident, f"Drifted database {index}", "Every page is about databases.",
            raw_text="Every page is about databases.",
            content_hash=f"sha256:d{index}", stage="rendered",
        ))
        events.append(CustodyEvent(ident, "t", "drifted", "h", "x", None))
    for index in range(3):
        ident = f"wikipedia:en:Verified_{index}"
        insert_item(db_path, make_item(
            ident, f"Verified database {index}", "Every page is about databases.",
            raw_text="Every page is about databases.",
            content_hash=f"sha256:v{index}", stage="rendered",
        ))
        events.append(CustodyEvent(ident, "t", "unchanged", "h", "h", None))
    record_events(db_path, events)
    hits = search_items(db_path, "databases", drift="verified", limit=2)
    assert len(hits) == 2
    assert all(hit.drift == "verified" for hit in hits)


def test_search_unknown_drift_posture_raises(db_path):
    # a closed vocabulary, like the fidelity filter — never a silent empty.
    _seed_mixed_drift(db_path)
    with pytest.raises(ValueError):
        search_items(db_path, "database", drift="bogus")


def test_search_unknown_drift_raises_even_on_a_missing_db(tmp_path):
    # the closed-vocabulary error never depends on library state.
    missing = tmp_path / "absent.sqlite"
    with pytest.raises(ValueError):
        search_items(missing, "database", drift="bogus")
    assert not missing.exists()


def test_search_drift_composes_with_fidelity(db_path):
    # the two custody axes AND independently: holdings (fidelity) and ledger
    # (drift) scope the same ranked match together.
    from scrolls.custody import CustodyEvent, record_events

    # full + drifted
    insert_item(db_path, make_item(
        "wikipedia:en:A", "Full drifted database", "A database engine.",
        raw_text="A database engine.", content_hash="sha256:a", stage="rendered",
    ))
    # full + verified
    insert_item(db_path, make_item(
        "wikipedia:en:B", "Full verified database", "A database engine.",
        raw_text="A database engine.", content_hash="sha256:b", stage="rendered",
    ))
    # partial + drifted (no hash -> partial)
    insert_item(db_path, make_item(
        "wikipedia:en:C", "Partial drifted database", "A database engine.",
    ))
    record_events(db_path, [
        CustodyEvent("wikipedia:en:A", "t", "drifted", "h", "x", None),
        CustodyEvent("wikipedia:en:B", "t", "unchanged", "h", "h", None),
        CustodyEvent("wikipedia:en:C", "t", "drifted", None, "x", None),
    ])
    hits = search_items(db_path, "database", fidelity="full", drift="drifted")
    assert [h.id for h in hits] == ["wikipedia:en:A"]


# --- The rank axis: the strength tally (H313) and the --strength filter (H314) ---
# Each hit's `match_strength` is the band of the highest-weighted field its query
# landed in (H312). `tally_strength` folds those into a `{strong, moderate, weak}`
# histogram (the rank-axis analogue of `tally_custody`), and `--strength` keeps only
# the matches at or above a band — the rank-axis sibling of `--fidelity`/`--drift`.


def _seed_strength_mix(db_path):
    """Three `widget` matches, one landing in each band (strong/moderate/weak).

    `widget` in the title (strong), in the first sentence = summary (moderate), and
    only late in the body (weak), so the same token reads at each rank-strength
    band — the strength-axis analogue of `_seed_mixed_fidelity`.
    """
    insert_item(db_path, make_item(
        "wikipedia:en:Strong", "Widget overview",
        "An intro line. The body explains a widget in detail.",  # title -> strong
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Moderate", "Gadget notes",
        "A widget appears in the summary. More text about gadgets.",  # summary -> moderate
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:Weak", "Unrelated topic",
        "A first sentence. Much later the widget finally shows up.",  # body -> weak
    ))


def test_tally_strength_partitions_into_the_three_bands():
    # the rank-axis analogue of tally_custody: every band present in STRENGTH_BANDS
    # order with zeros, and each value counted into exactly one band.
    from scrolls.search import STRENGTH_BANDS, tally_strength

    assert STRENGTH_BANDS == ("strong", "moderate", "weak")
    counts = tally_strength(["strong", "weak", "strong", "moderate"])
    assert counts == {"strong": 2, "moderate": 1, "weak": 1}
    assert list(counts) == ["strong", "moderate", "weak"]  # canonical order
    assert tally_strength([]) == {"strong": 0, "moderate": 0, "weak": 0}


def test_render_strength_headline_distils_the_tally_to_one_line():
    # roadmap H315: the readable `_Strength:_` rank-confidence headline for the
    # context bundle — non-zero bands in STRENGTH_BANDS order, summing to N (the
    # `render_fidelity_holdings` precedent on the rank axis).
    from scrolls.search import render_strength_headline, tally_strength

    line = render_strength_headline(tally_strength(["strong", "weak", "strong"]))
    assert line == "_Strength: strong 2, weak 1 (of 3)._"
    # zero bands are dropped, the order is strongest-first
    assert render_strength_headline({"strong": 0, "moderate": 1, "weak": 0}) == (
        "_Strength: moderate 1 (of 1)._"
    )
    # the defensive empty form (the bundle returns early on no matches)
    assert render_strength_headline({"strong": 0, "moderate": 0, "weak": 0}) == (
        "_Strength: 0 scroll(s)._"
    )


def test_search_strength_strong_keeps_only_title_hits(db_path):
    # --strength strong keeps the matches whose query lands in the title.
    _seed_strength_mix(db_path)
    hits = search_items(db_path, "widget", strength="strong")
    assert [h.id for h in hits] == ["wikipedia:en:Strong"]


def test_search_strength_is_a_threshold_at_or_above_the_band(db_path):
    # the one real design choice: --strength is a *threshold* (at or above), not an
    # exact band — moderate keeps title-or-summary hits, weak keeps every match.
    _seed_strength_mix(db_path)
    assert {h.id for h in search_items(db_path, "widget", strength="moderate")} == {
        "wikipedia:en:Strong", "wikipedia:en:Moderate",
    }
    assert {h.id for h in search_items(db_path, "widget", strength="weak")} == {
        h.id for h in search_items(db_path, "widget")  # weak == unfiltered
    }


def test_search_strength_filter_agrees_with_the_per_hit_strength(db_path):
    # row-shows-≡-filter on the rank axis: every hit the filter returns reads at the
    # band or stronger (the threshold), so the filter and the hit never disagree.
    _seed_strength_mix(db_path)
    order = ["strong", "moderate", "weak"]
    for band in order:
        kept = set(order[: order.index(band) + 1])  # the band and everything above
        hits = search_items(db_path, "widget", strength=band)
        assert hits  # non-vacuous: the seed has a match at each band
        assert all(hit.match_strength in kept for hit in hits)


def test_search_strength_drills_from_the_tally(db_path):
    # the drill-from-strength tie (H313 is the drill surface for H314): the
    # --strength <band> count equals the sum of the tally bands at or above it.
    from scrolls.search import tally_strength

    _seed_strength_mix(db_path)
    tally = tally_strength(h.match_strength for h in search_items(db_path, "widget"))
    assert tally == {"strong": 1, "moderate": 1, "weak": 1}
    order = ["strong", "moderate", "weak"]
    for band in order:
        at_or_above = sum(tally[b] for b in order[: order.index(band) + 1])
        assert count_matches(db_path, "widget", strength=band) == at_or_above


def test_search_strength_applies_before_the_limit(db_path):
    # the filter scopes the *ranked* selection in SQL, so the cap returns the top-k
    # hits at that band and count_matches stays the honest uncapped denominator —
    # not a post-sieve of an already-capped page (which couldn't count past the cap).
    for index in range(3):
        insert_item(db_path, make_item(
            f"wikipedia:en:Title_{index}", f"Widget {index} reference",
            "An intro. The body mentions a gadget.",  # title -> strong
        ))
    for index in range(2):
        insert_item(db_path, make_item(
            f"wikipedia:en:Body_{index}", f"Topic {index}",
            "A first sentence. Later a widget appears in the body.",  # body -> weak
        ))
    hits = search_items(db_path, "widget", strength="strong", limit=2)
    assert len(hits) == 2  # capped to the top-2 strong hits
    assert all(hit.match_strength == "strong" for hit in hits)
    # the denominator counts every strong match in scope, past the cap
    assert count_matches(db_path, "widget", strength="strong") == 3


def test_search_strength_ands_with_other_facets(db_path):
    # --strength composes with --source: only the strong arxiv match.
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "Widget paper", "An intro. Body about widgets.",
        source="arxiv",  # title -> strong
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0002", "A study", "A widget appears in the summary line.",
        source="arxiv",  # summary -> moderate
    ))
    insert_item(db_path, make_item(
        "web:abc", "Widget blog", "An intro. Body about widgets.",
        source="web",  # strong, but wrong source
    ))
    hits = search_items(db_path, "widget", source="arxiv", strength="strong")
    assert [h.id for h in hits] == ["arxiv:2401.0001"]


def test_search_strength_composes_with_fidelity(db_path):
    # the rank axis ANDs independently with the holdings axis.
    insert_item(db_path, make_item(
        "wikipedia:en:A", "Widget engine", "An intro. Body about a widget.",
        raw_text="An intro. Body about a widget.", content_hash="sha256:a",
        stage="rendered",  # title -> strong, full
    ))
    insert_item(db_path, make_item(
        "wikipedia:en:B", "Notes", "A widget appears in the summary line.",
        raw_text="x", content_hash="sha256:b", stage="rendered",  # moderate, full
    ))
    hits = search_items(db_path, "widget", strength="strong", fidelity="full")
    assert [h.id for h in hits] == ["wikipedia:en:A"]


def test_search_unknown_strength_band_raises(db_path):
    # a closed vocabulary, like --fidelity/--drift — never a silent empty selection.
    _seed_strength_mix(db_path)
    with pytest.raises(ValueError):
        search_items(db_path, "widget", strength="bogus")


def test_search_unknown_strength_raises_even_on_a_missing_db(tmp_path):
    # the closed-vocabulary error never depends on library state.
    missing = tmp_path / "absent.sqlite"
    with pytest.raises(ValueError):
        search_items(missing, "widget", strength="bogus")
    assert not missing.exists()


def test_count_matches_honors_the_strength_filter(db_path):
    # the denominator narrows with the rank filter, so a --strength --stats result
    # is never marked truncated by weaker-landing hits it never showed.
    _seed_strength_mix(db_path)
    assert count_matches(db_path, "widget") == 3
    assert count_matches(db_path, "widget", strength="strong") == 1
    assert count_matches(db_path, "widget", strength="weak") == 3


# --- count_matches: the honest denominator behind G2's truncation marker ----


def test_count_matches_counts_every_match_ignoring_the_cap(db_path):
    """`count_matches` is `search_items` without the LIMIT — the total in scope.

    A capped `search` cannot tell "all the matches" from "the top N of more";
    this is the count that resolves it (completeness contract G2).
    """
    for index in range(5):
        insert_item(db_path, make_item(
            f"wikipedia:en:Page_{index}", f"Page {index}",
            "Every page mentions databases.",
        ))
    # the cap hides two, but the count sees all five
    assert len(search_items(db_path, "databases", limit=3)) == 3
    assert count_matches(db_path, "databases") == 5


def test_count_matches_honors_the_same_facets_as_search(db_path):
    insert_item(db_path, make_item(
        "wikipedia:en:SQLite", "SQLite",
        "SQLite is a database engine.", source="wikipedia",
    ))
    insert_item(db_path, make_item(
        "arxiv:2401.0001", "A database paper",
        "This paper studies database engines.", source="arxiv",
    ))
    assert count_matches(db_path, "database") == 2
    assert count_matches(db_path, "database", source="arxiv") == 1
    # a scope that excludes everything counts zero — never an error
    assert count_matches(db_path, "database", source="github") == 0


def test_count_matches_honors_the_fidelity_filter(db_path):
    # the truncation denominator counts only the tier the search returns, so a
    # `--fidelity full --stats` result is never marked truncated by partials it
    # never showed.
    _seed_mixed_fidelity(db_path)
    assert count_matches(db_path, "database") == 3
    assert count_matches(db_path, "database", fidelity="full") == 1
    assert count_matches(db_path, "database", fidelity="reference") == 1
    # an unknown tier raises here too (closed vocabulary)
    with pytest.raises(ValueError):
        count_matches(db_path, "database", fidelity="bogus")


def test_count_matches_honors_the_drift_filter(db_path):
    # the truncation denominator counts only the posture the search returns, so a
    # `--drift verified --stats` result is never marked truncated by hits at other
    # postures it never showed (the ledger-axis twin of the fidelity count tie).
    _seed_mixed_drift(db_path)
    assert count_matches(db_path, "database") == 4
    assert count_matches(db_path, "database", drift="verified") == 1
    assert count_matches(db_path, "database", drift="unverified") == 1
    assert count_matches(db_path, "database", drift="error") == 0
    # an unknown posture raises here too (closed vocabulary)
    with pytest.raises(ValueError):
        count_matches(db_path, "database", drift="bogus")


def test_count_matches_validates_query_and_tolerates_missing_db(tmp_path):
    missing = tmp_path / "absent.sqlite"
    assert count_matches(missing, "anything") == 0
    with pytest.raises(ValueError):
        count_matches(missing, "   ")
    assert not missing.exists()  # counting never creates a library


def test_migration_backfills_fts_for_existing_rows(tmp_path):
    """A v2 library (items, no FTS) gains a searchable index on upgrade."""
    db_file = tmp_path / "db.sqlite"
    conn = sqlite3.connect(db_file)
    with conn:
        conn.execute(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        for statement in MIGRATIONS[2]:
            conn.execute(statement)
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '2')")
        # a row as a v2 scrolls wrote it: the v2 columns only
        conn.execute(
            "INSERT INTO items (id, source, url, saved_at, title, extracted_text, stage) "
            "VALUES ('wikipedia:en:SQLite', 'wikipedia', 'https://example.org/sqlite', "
            "'2026-06-12T00:00:00+00:00', 'SQLite', 'SQLite is a database engine.', "
            "'fetched')"
        )
    conn.close()

    init_db(db_file)  # migrate v2 -> current

    assert [hit.id for hit in search_items(db_file, "database")] == ["wikipedia:en:SQLite"]
