# Scrolls Library Format

*Amended: 2026-07-27 — prose restructured for readability; pinned examples unchanged.*

What is inside the files Scrolls writes. This is the contract for
anything that reads a library directly off disk — an agent following a
scroll path out of a context bundle, a skill walking `library/`, or a
human in an editor.

Companion references:

- `docs/cli.md` — command *output* (JSON keys, exit codes).
- `docs/architecture.md` — the system that produces these files.

This document cannot drift silently — `tests/test_docs.py` pins it to
the code:

- The pinned examples below are regenerated from the real renderer and
  compiler (`test_library_format_example_scroll_is_render_output`,
  `test_library_format_kb_index_example_matches_compiler_output`).
- The frontmatter key table is diffed against the renderer's field list
  (`test_library_format_frontmatter_table_matches_render_fields`).
- If the format drifts, the suite fails before this document lies.

## What a library holds

A library holds four kinds of generated artifact, all under the root
(`~/.scrolls`, or `$SCROLLS_HOME`):

- **Scroll files** — `scrolls/<source>/<slug>.md`, one per item: the
  durable content artifact (written by `src/scrolls/render.py`).
- **Compiled library pages** — `library/index.md` plus group pages: the
  navigation layer (written by `src/scrolls/kb.py`).
- **Agent instruction files** — `agents/<tool>/…`: ready-made usage
  docs for coding agents (written by `src/scrolls/agents.py`).
- **Captured media files** — `media/<source>/…`: downloaded copies of
  items' media references (written by `src/scrolls/media.py`).

The SQLite database stays the canonical index (IDEAS.md §3): every file
here can be rebuilt from it, and nothing should be inferred from a
scroll that `scrolls show <id>` answers authoritatively.

## Scroll files: `scrolls/<source>/<slug>.md`

### Path and slug rules

- **One directory per source; the filename is the slugified title** —
  NFKD-folded to ascii, lowercased, runs of non-alphanumerics collapsed
  to `-`, capped at 80 characters (`slugify` in `src/scrolls/render.py`).
- **An unusable title falls back** to the slugified item id
  (`test_write_scroll_slug_falls_back_to_id_when_title_unusable`).
- **Collisions get a suffix.** If another item already owns that
  filename, an 8-hex-char suffix derived from the item id is appended
  (`test_write_scroll_disambiguates_slug_collisions`).
- **Paths are stable.** Once written, the item's `markdown_path` is
  reused on every re-render even if the title changes, so links from KB
  pages and agent transcripts don't break
  (`test_write_scroll_reuses_stored_path_even_when_title_changes`).
- **Paths name owned files.** Imported paths must be relative to `scrolls/`
  for scrolls and `media/` for media. Absolute paths, traversal, backslashes,
  and symlink aliases are rejected. Controlled paths inside `library/` and
  `agents/` also reject symlinks before reads or regeneration. The four
  artifact trees refuse writes to files with multiple hard links. Unlinking
  an owned name remains safe. A symlink for
  `SCROLLS_HOME` itself can still relocate the library. If a scroll path belongs to
  another item, rendering allocates a distinct filename. Removal and duplicate
  cleanup preserve files still referenced by another item. Two spellings that
  differ only in case or Unicode form count as one path, since they are one
  file on macOS and Windows (`tests/test_artifact_paths.py`).
- **Views are checked against the held record.** `doctor` reports missing
  and stale scrolls; `doctor --fix` regenerates them. This includes a scroll
  left over after adopting or restoring another capture (ADR 0120).

### Frontmatter

Delimited by `---` lines. Every line is `key: <JSON value>`:

- JSON scalars, arrays, and objects are valid YAML (YAML 1.2 is a JSON
  superset), so standard YAML parsers read it.
- So does a zero-dependency line parser: split each line on the first
  `: ` and `json.loads` the remainder
  (`test_render_markdown_frontmatter_round_trips_fields`).

Keys appear in the fixed order below. **A key whose value is null or an
empty list is omitted entirely**
(`test_render_markdown_omits_empty_fields`), so consumers must treat
every key as optional — only `id`, `source`, `url`, and `saved_at` are
always present, because the model cannot represent an item without them.

<!-- pinned: frontmatter-keys -->
| Key | Present | JSON type | Meaning |
| --- | --- | --- | --- |
| `id` | always | string | stable item id: `source:source_id`, else `source:` + 12-hex URL hash |
| `source` | always | string | adapter name: `wikipedia`, `web`, `youtube`, `github`, `arxiv`, `x`, `pdf` |
| `source_id` | when the source has local ids | string | platform-local identifier, e.g. `en:SQLite`, a tweet id |
| `url` | always | string | the URL the item was saved as, normalized at registration (ADR 0023) |
| `canonical_url` | when an adapter resolved one | string | platform-canonical form of the URL |
| `title` | once fetched | string | item title from the platform |
| `author` | when the platform exposes one | string | author or channel display name |
| `published_at` | when known | string | UTC ISO 8601 publication time, one shape from every writer (ADR 0024) |
| `saved_at` | always | string | ISO 8601 time the item entered the library |
| `category` | once classified | string | classification from the rules engine or an import join |
| `domain` | once assigned | string | finer topic area; set by `classify --engine llm` or by hand with `scrolls set` |
| `tags` | when non-empty | array of strings | e.g. arXiv taxonomy codes (`cs.CL`) |
| `concepts` | when non-empty | array of strings | e.g. GitHub repo topics, Wikipedia page categories, arXiv taxonomy names |
| `links` | when non-empty | array of strings | outbound URLs found in the item, resolved into edges by `scrolls graph` |
| `media` | when non-empty | array of objects | media refs: `type` and `url` from the adapter, plus a root-relative `path` once `scrolls media` captured the file, or `oversize`/`bytes` when the file was declined for exceeding its size limit; a held PDF gains `text_method` once read (ADR 0114), and its `text` — null when there was none to extract — stays in the index, rendered in the body rather than here |
| `content_hash` | once fetched | string | `sha256:<hex>` over the fetched content |
| `provenance` | once fetched | object | `adapter`, `fetched_at`, `extraction_method` |

### Body

In order (`test_render_markdown_body_sections`):

1. An H1 — the title, falling back to the item id.
2. `## Summary` — the stored summary (an arXiv abstract, a tweet's
   classified gist). Omitted when there is none.
3. `## Extracted Content` — the extracted full text (article body,
   transcript, PDF text). Omitted when there is none.
4. `## Documents` — the text of each held PDF the item's adapter did not
   already read into the body (ADR 0114), one `### <file name>` per
   document. A document with no extractable text, or not read yet, says so
   instead. Omitted when the item holds no such PDF.
5. `## Links` — always present. Every URL is written as a CommonMark
   autolink, angle brackets included, so that a `$` inside a URL cannot
   act as a KaTeX delimiter (12 captured URLs contain one, and one
   contains `$$`):
   - The first line is `- Source: ` plus the autolinked `url`.
   - A `- Canonical: ` line plus the autolinked `canonical_url` follows
     only when it differs from the source URL
     (`test_render_markdown_shows_canonical_link_only_when_different`).
   - Then one autolinked line per link extracted from the content
     (`test_render_markdown_lists_item_links_in_links_section`).

### Math in a body

Scroll bodies carry math in KaTeX delimiters, so a formula reads as a
formula in any Markdown viewer that renders math and as plain TeX
everywhere else.

- **`$$…$$`** — a formula that stood alone as its own paragraph.
- **`$…$`** — a formula that sat inside a sentence. The sentence is
  rejoined onto one line around it.
- **`\$`** — a literal dollar in prose. Every one is escaped, so the only
  live delimiters in a body are the ones the renderer emitted.

The source of this is `scrolls.mathtext.normalize_math`, applied to the
summary and the extracted text on the way out. It runs at render time,
not fetch time: the index keeps the captured text verbatim, which is what
`content_hash` covers and `verify` re-checks, so re-rendering a scroll
never moves a custody hash.

Wikipedia is the case that forced it. MediaWiki's `explaintext` extract
cannot render a `<math>` tag, so it emits the MathML fallback — one symbol
per indented line — followed by the real TeX in a `{\displaystyle …}`
wrapper. The fallback is dropped and the TeX is kept. Nothing in the
normalizer is Wikipedia-specific; any source using the same convention
gets the same treatment, and text with no formula is returned unchanged.

Not in a scroll, by design — ask `scrolls show <id>` when you need
these:

- `raw_text` — the verbatim platform payload stays in the index: render
  the extraction, keep the receipt.
- `stage` — pipeline bookkeeping.
- `markdown_path` — it is the file's own location.

### Example

An illustrative arXiv item with every populated field, rendered by the
real renderer (`test_library_format_example_scroll_is_render_output`
regenerates it from the fixture in `tests/test_docs.py`). Note what the
omission rule did: the item has no `domain` and no `concepts`, so those
keys simply aren't there.

<!-- pinned: example-scroll -->
```markdown
---
id: "arxiv:1706.03762"
source: "arxiv"
source_id: "1706.03762"
url: "https://arxiv.org/abs/1706.03762"
canonical_url: "http://arxiv.org/abs/1706.03762v7"
title: "Attention Is All You Need"
author: "Ashish Vaswani et al."
published_at: "2017-06-12T17:57:34+00:00"
saved_at: "2026-06-12T08:00:00+00:00"
category: "paper"
tags: ["cs.CL", "cs.LG"]
links: ["https://arxiv.org/pdf/1706.03762"]
media: [{"type": "pdf", "url": "https://arxiv.org/pdf/1706.03762", "path": "media/arxiv/1706-03762-1.pdf"}]
content_hash: "sha256:6d2e1066c2f3aae40f4ea846cebee5ee5cdc77a2f9bb582a0f5a526f70b48aaa"
provenance: {"adapter": "arxiv", "fetched_at": "2026-06-12T08:00:05+00:00", "extraction_method": "arxiv-atom+pypdf"}
---

# Attention Is All You Need

## Summary

We propose the Transformer, a model architecture relying entirely on attention.

## Extracted Content

The dominant sequence transduction models are based on complex recurrent or convolutional neural networks…

## Links

- Source: <https://arxiv.org/abs/1706.03762>
- Canonical: <http://arxiv.org/abs/1706.03762v7>
- <https://arxiv.org/pdf/1706.03762>
```

## Compiled library pages: `library/`

`scrolls kb` (ADR [0005](adr/0005-deterministic-kb-compiler.md))
rebuilds a generated tree on every run — `library/index.md`,
`library/graph.md`, `library/works.md`, `library/sources/`,
`library/categories/`, `library/concepts/`, `library/tags/` — so a
stale group page can't linger.

- **Anything *else* under `library/` is preserved**, so hand-written
  notes can live alongside in their own file
  (`test_kb_recompile_removes_stale_pages_but_keeps_user_files`).
- **Only rendered items appear.** KB pages link to scroll files, and an
  unrendered item has nothing to link to.
- **All links are relative to the page's own location** (group pages
  link scrolls as `../../scrolls/<source>/<slug>.md`), so a library
  tree can be moved, mounted, or committed wholesale without breaking
  navigation.

### Refresh-safe regeneration (the sentinel fence)

Each generated page wraps its content in a **sentinel fence** (ADR
[0102](adr/0102-obsidian-second-brain-inspiration-and-refresh-safe-artifacts.md)):
an `@generated` begin marker and an `@end` marker, both HTML comments
(so they're invisible in rendered Markdown).

A re-compile replaces only the fenced region and is **authoritative**
over it — stale generated content can never linger — while anything
*outside* the fence is preserved byte-for-byte, including mixed line
endings. So a human or agent can
annotate a generated page in place (a `@user` note as a prefix or
suffix) and the next `scrolls kb` keeps the note while refreshing the
generated region
(`test_kb_recompile_preserves_a_user_annotation_outside_the_fence`):

<!-- pinned: example-sentinel-fence -->
```markdown
<!-- @user -->
My note: start with the full-text-search concept page.

<!-- @generated scrolls — regenerated by `scrolls kb`; edits inside this block are replaced. Annotate outside the markers (or in a separate file) to keep notes. -->
# Scrolls Library

3 scrolls from 2 sources.
<!-- @end scrolls -->
```

Rules a consumer can rely on
(`test_library_format_sentinel_fence_example_matches_helper`):

- **Match the marker prefix, not the whole line.** The begin marker
  line starts with `<!-- @generated scrolls`; the end marker is
  `<!-- @end scrolls -->`. The begin marker's trailing prose (which
  command regenerates it) is presentational.
- **The owned region is exactly the text between the two markers.**
  Everything before the begin marker and after the end marker is yours
  and survives untouched.
- **No fence, no preserved region.** A page that carries **no** fence —
  a pre-sentinel file, or one you wrote by hand — has no region to
  preserve, so a re-compile overwrites it wholesale. The compiler
  always writes the fence, so any annotation you add *after* a compile
  is safe.
- **A vanished group tombstones an annotated page instead of dropping
  it.** If a generated page's group later vanishes (a reclassified
  category, a dropped concept) the page is removed — **unless** it
  carries an annotation, in which case the file is kept with its
  generated region replaced by a short tombstone, so your note is never
  silently dropped
  (`test_kb_stale_annotated_page_is_kept_with_a_tombstone`).

The per-kind examples below show the **generated region** (what lives
inside the fence); on disk each page is wrapped as above.

### Group pages

`sources/<slug>.md`, `categories/<slug>.md`, `concepts/<slug>.md`, and
`tags/<slug>.md` share one shape
(`test_kb_compiles_index_source_and_category_pages`):

```markdown
# Source: wikipedia

1 scroll.

_Custody: 1 scroll(s) · fidelity full 1 · drift unverified 1._

- [SQLite](../../scrolls/wikipedia/sqlite.md) — reference · full · unverified · never checked
```

The H1 is `Source: <name>`, `Category: <name>`,
`Concept: <display spelling>`, or `Tag: <display spelling>`.

#### The scope custody headline

Under the count line sits a **scope custody headline** — `_Custody: N
scroll(s) · fidelity <tier counts> · drift <posture counts>._` —
summarising how custody stands across *this page's* members (roadmap
H95).

- **Byte-identical across surfaces.** It is the human-readable
  counterpart of the bundle briefing (H45) and `scrolls context` (H47)
  scope headlines, emitted through the same shared
  `custody.custody_headline`.
- **Its totals agree with the rows by construction.** The tier/posture
  totals equal the page's per-row markers, because every scroll has one
  fidelity tier and one drift posture.
- **Only the non-zero tiers/postures show**, in canonical order; an
  empty page is the honest `_Custody: 0 scroll(s)._`
- **A derived read, never a stored field.** Like the row markers it
  lives inside the `@generated` fence, refreshed each compile.
- **Scoped to the four group list pages.** `graph`/`works` carry no
  custody headline, and the landing `index.md` carries its own
  *whole-library* one (over the rendered library, the compiled
  counterpart of `scrolls status`, the separate roadmap H96) rather
  than this page-scoped tally.

(`test_kb_group_pages_carry_a_scope_custody_headline`,
`test_kb_graph_and_works_pages_omit_the_scope_custody_headline`,
`test_kb_index_carries_a_library_wide_custody_headline`.)

#### The `_By source:_` breakdown

When the page's members span **more than one source**, a `_By source:_`
breakdown follows the headline (roadmap H152): one bullet per source
naming that source's fidelity tiers, drift postures, and recheck
coverage (`` - `<source>` — N scroll(s) · fidelity … · drift … · coverage V/T ``).
A reader browsing a multi-source group page (a `ml` category over
`arxiv` + `web`, a tag across sources) sees *which* source on it is
weakest and *least checked*.

- **`coverage V/T` is the readable counterpart of the JSON
  `by_source[S].coverage`** (roadmap H158): of that source's verifiable
  (hash-bearing) held items, how many carry a ledger verdict. It is
  always shown (even `coverage 0/0` for an all-reference source) so the
  section is positionally stable, while the whole-scope `_Custody:_`
  headline stays coverage-free.
- **Byte-identical across surfaces.** It is the same shared
  `custody.render_custody_by_source` the landing `index.md` (H145),
  the `export bundle` briefing (H141), and the `scrolls context` bundle
  (H149) render. Its bullets sum to this page's headline by
  construction and equal `doctor`'s `custody.by_source` for the page's
  scope.
- **The rule is uniform — ≥2 sources ⟹ a split** — so a `sources/*.md`
  page (always one source) and any single-source category/tag omits it
  (the helper's no-op).
- **Refresh-safe.** It renders inside the `@generated` fence, so a
  recompile refreshes it after a re-verify.

(`test_kb_multi_source_group_page_carries_a_per_source_breakdown`,
`test_kb_source_page_omits_the_per_source_breakdown`,
`test_kb_group_page_per_source_breakdown_is_refresh_safe`.)

#### Member bullets

- **One bullet per member** — the title as a Markdown link to its
  scroll file — sorted by case-folded title with the item id as
  tiebreak.
- **The ` — note` suffix** is the item's category on source pages, and
  its source on category, concept, and tag pages.

#### Per-item custody markers

Each bullet ends with a **custody marker** — `· <fidelity> · <drift> ·
<when>` — carrying the same per-item custody picture an agent reads
from `scrolls list`/`search`:

- **the fidelity tier** (`full`/`partial`/`reference`),
- **the drift posture**
  (`verified`/`unverified`/`drifted`/`rotted`/`error`) from the item's
  latest `verify` (`unverified` when never re-checked, never silently
  "clean"),
- **and *when* that verdict was taken** — `checked <ISO timestamp>`
  (the verbatim ledger time) or `never checked` for an item with no
  verdict (roadmap H93).

The timestamp is the stored value verbatim (not a wall-clock-relative
"x ago"), matching the bundle briefing's `as of <checked_at>` and
`context`'s `last seen <checked_at>` — so a human auditing staleness
can pick a `verify --stale-before <ISO>` boundary by inspection.

The marker is a derived read refreshed on each compile from one
verify-ledger read — inside the `@generated` fence, so a recompile
updates it without touching annotations, and never a stored or mutated
field (roadmap H89/H93;
`test_kb_list_pages_carry_per_item_custody_markers`,
`test_kb_list_page_marker_reflects_the_drift_ledger`,
`test_kb_list_page_marker_carries_last_checked_timestamp`).

#### Merged spellings on concept and tag pages

- **Concept pages merge spellings that slugify identically** (`RAG` and
  `rag` are one page) and display the lexically smallest spelling
  (`test_kb_groups_concepts_across_spellings`).
- **Tag pages merge case-insensitively** — the `--tag` facet's rule
  (ADR [0059](adr/0059-tag-concept-facets.md)), not concepts' coarser
  slug merge — so `MIT` and `mit` are one page while `C++` and `C#`
  stay distinct, even though both slugify to `c`.
- **Group filenames retain their identity.** Source, category, and tag
  pages reuse the path whose generated heading names that group. New
  groups take an unused slug or numeric suffix (`c.md`, `c-2.md`),
  reserving existing paths so a colliding group cannot inherit another
  group's annotations. An annotated tombstone retains its heading so
  the original group can reclaim its page when it returns
  (`tests/test_v1_kb_identity.py`).
- **Merged spellings count each item once.** An item carrying both
  `MIT` and `mit`, or both `RAG` and `rag`, contributes one member to
  the merged page and facet count.

#### Optional concept- and tag-page sections

A concept page *may* lead with a **synthesized summary paragraph**
between the H1 and the count line, when the LLM concept engine
(ADR [0025](adr/0025-llm-concept-summaries.md)) has stored one for that
slug (`test_kb_concept_page_leads_with_stored_summary`). Consumers must
treat the paragraph as optional: it appears only for concepts with 2+
scrolls whose owner has run `scrolls kb --engine llm`, and a plain
recompile preserves it.

A concept page *may* end with a **`## Related Concepts` section**
(ADR [0063](adr/0063-kb-related-concepts.md)) — the concepts that
**co-occur** on its member scrolls, the deterministic concept-graph
complement to the link-graph page. Each bullet links a co-occurring
concept's sibling page (a bare `<slug>.md`) and notes how many scrolls
carry both, strongest first:

  ```markdown
  ## Related Concepts

  - [Full-text search](full-text-search.md) — 2 shared scrolls
  - [SQLite](sqlite.md) — 1 shared scroll
  ```

The section is omitted when no other concept shares a scroll, and the
list is capped at the 10 strongest co-occurrences, so consumers must
treat it as optional and non-exhaustive
(`test_kb_concept_page_lists_related_concepts`,
`test_kb_concept_page_without_co_occurrence_omits_related_section`).

A tag page likewise *may* end with a **`## Related Tags` section**
(ADR [0064](adr/0064-kb-tag-pages.md)) — the tags that **co-occur** on
its member scrolls, the same co-occurrence rollup as Related Concepts,
capped and omit-when-empty the same way. Each bullet links the
co-occurring tag's sibling page (the bare collision-free `<name>.md`)
and notes how many scrolls carry both
(`test_kb_tag_page_lists_related_tags`,
`test_kb_tag_page_without_co_occurrence_omits_related_section`).

#### Consolidated works on category pages

A **category page** is the one group page where a scholarly work's
near-duplicate representations co-occur: an arXiv preprint, its
published Crossref article, and a PubMed record all classify as
`paper`, so a flat list would show the same work several times.

So a category page collapses each multi-representation work
(ADR [0071](adr/0071-kb-category-work-consolidation.md)) into one
consolidated entry — a **bold work heading** carrying the `doi.org`
resolver link and a representation count, then each representation as a
**nested** bullet linking to its own scroll:

<!-- pinned: example-category-consolidation -->
```markdown
# Category: paper

2 scrolls.

_Custody: 2 scroll(s) · fidelity reference 2 · drift unverified 2._

_By source:_

- `arxiv` — 1 scroll(s) · fidelity reference 1 · drift unverified 1 · coverage 0/0
- `crossref` — 1 scroll(s) · fidelity reference 1 · drift unverified 1 · coverage 0/0

- **Attention Is All You Need** — 2 representations ([doi.org/10.5555/3295222](https://doi.org/10.5555/3295222))
  - [Attention Is All You Need](../../scrolls/arxiv/attention-is-all-you-need.md) — arxiv · reference · unverified · never checked
  - [Attention Is All You Need](../../scrolls/crossref/attention-is-all-you-need.md) — crossref · reference · unverified · never checked
```

Each item bullet (here the nested representations; on `sources/`,
`categories/`, `concepts/`, and `tags/` list pages the top-level
bullets too) trails a compact **custody marker** — `· <fidelity> ·
<drift> · <when>` — so a human browsing the compiled library reads the
same per-item custody picture an agent reads from
`scrolls list`/`search`:

- **the fidelity tier** (`full`/`partial`/`reference`, how much we
  still hold),
- **the drift posture**
  (`verified`/`unverified`/`drifted`/`rotted`/`error`, whether the
  source has moved at its last `verify`),
- **and *as of when* that verdict was taken** —
  `checked <ISO timestamp>` or `never checked` (roadmap H93, the time
  axis).

A never-checked item is honestly `unverified` / `never checked`, never
silently "clean" or a faked time.

The marker is a derived read; it never mutates a stored field (roadmap
H89/H93):

- **Refreshed on each `scrolls kb`** from one verify-ledger read.
- **Rendered inside the `@generated` fence**, so a recompile updates it
  (after a re-verify moves the posture *or* its timestamp) without
  disturbing a hand annotation outside the block.
- **The bold work heading and the index/`graph`/`works` rollup rows
  carry no marker** — they are not per-item rows.

(`test_kb_list_pages_carry_per_item_custody_markers`,
`test_kb_list_page_marker_reflects_the_drift_ledger`,
`test_kb_custody_markers_are_refresh_safe`.)

The clustering is `works.works_over` over *this page's* members — the
same DOI identity `scrolls works` (ADR [0069](adr/0069-works-by-doi.md))
and `library/works.md` (ADR [0070](adr/0070-kb-works-page.md)) use:

- **A work consolidates only when two or more** of its representations
  are rendered **in this category**; a lone representation on the page
  stays an ordinary bullet.
- **The heading's title is the work's *canonical* representation** (the
  published record outranks the preprint), and consolidated works
  interleave with ordinary bullets in the same case-folded title order.
- **The count line still counts scrolls** (every representation is
  one), not entries, so it can exceed the number of top-level bullets.
- **The other group pages — `sources/`, `concepts/`, `tags/` — are not
  consolidated**: a source page is single-source, so a work's
  cross-source representations never co-occur there.

(`test_kb_category_page_consolidates_work_representations`,
`test_kb_category_page_uses_canonical_title_and_interleaves`,
`test_kb_source_pages_do_not_consolidate`.)

### The index

`library/index.md` is the entry point. In order:

1. A count line.
2. One-line links to the link-graph page (`graph.md`) and the works
   page (`works.md`), each summarising what it holds.
3. A **library-wide custody headline** — `_Custody: N scroll(s) ·
   fidelity <tier counts> · drift <posture counts>._` (roadmap H96) —
   summarising how custody stands across the whole compiled library.
4. When the library spans **more than one source**, a `_By source:_`
   breakdown (roadmap H145).
5. `## Sources`, `## Categories`, `## Concepts`, and `## Tags` lists
   linking to group pages; the categories list ends with an unlinked
   `- unclassified — N scrolls` line when any rendered item lacks a
   category (`test_kb_counts_unclassified_items_in_index`).
6. `## Recent`, linking the 10 newest scrolls, newest first
   (`test_kb_index_links_recent_scrolls_newest_first`).

The custody headline is the landing-page counterpart of `scrolls
status` — the same shared `custody.custody_headline`, so the line reads
identically to `status` and the group-page scope headlines (H95). It is
scoped to the *rendered* library the index heads — the same items its
count line counts — so its `N` never disagrees with the page it
summarises, and it equals `status`/`doctor`'s custody aggregate when
every held item is rendered.

The `_By source:_` breakdown is one bullet per source naming that
source's fidelity tiers, drift postures, and recheck coverage
(`· coverage V/T`, roadmap H158). It is the compiled-surface
counterpart of the `export bundle` briefing (H141) and JSON `status`
(H133), through the same shared `custody.render_custody_by_source`.
Its per-source bullets sum to the headline by construction (every
scroll lands in one source group) and equal `doctor`'s
`custody.by_source` over the rendered scope. A single-source library
omits the split (the whole-library headline already says everything).

Sections with nothing to list are omitted. The custody headline always
shows — an empty library is the honest `_Custody: 0 scroll(s)._`
(`test_kb_index_carries_a_library_wide_custody_headline`).

The example below is compiled from the example item above (its
`cs.CL`/`cs.LG` taxonomy codes are `tags`) plus one rendered Wikipedia
item (title `SQLite`, category `reference`, concept `Database
software` — the second fixture in `tests/test_docs.py`,
`test_library_format_kb_index_example_matches_compiler_output`).
Neither links to the other and neither carries a DOI, so the graph and
works lines both report nothing held:

<!-- pinned: example-kb-index -->
```markdown
# Scrolls Library

2 scrolls from 2 sources.
[Link graph](graph.md) — no linked scrolls yet.
[Works](works.md) — no works held in multiple representations yet.
_Custody: 2 scroll(s) · fidelity full 1, reference 1 · drift unverified 2._

_By source:_

- `arxiv` — 1 scroll(s) · fidelity full 1 · drift unverified 1 · coverage 0/1
- `wikipedia` — 1 scroll(s) · fidelity reference 1 · drift unverified 1 · coverage 0/0

## Sources

- [arxiv](sources/arxiv.md) — 1 scroll
- [wikipedia](sources/wikipedia.md) — 1 scroll

## Categories

- [paper](categories/paper.md) — 1 scroll
- [reference](categories/reference.md) — 1 scroll

## Concepts

- [Database software](concepts/database-software.md) — 1 scroll

## Tags

- [cs.CL](tags/cs-cl.md) — 1 scroll
- [cs.LG](tags/cs-lg.md) — 1 scroll

## Recent

- [SQLite](../scrolls/wikipedia/sqlite.md)
- [Attention Is All You Need](../scrolls/arxiv/attention-is-all-you-need.md)
```

### The link graph

`library/graph.md` is the browsable, human- and agent-readable form of
`scrolls graph`'s JSON (ADR [0044](adr/0044-link-graph-command.md),
ADR [0062](adr/0062-kb-link-graph-page.md)): the cross-source
connective tissue the adapters build — a model wired to its paper, a
package to its repo, a preprint to its published DOI — laid out as
clusters.

- **Rendered items only.** The page is built over the rendered items
  only, so every link on it resolves to a scroll file.
- **Clusters, largest first.** Items that reach one another by
  following links (in either direction) are grouped into **clusters**.
- **Each cluster is an adjacency list**: every member as a bullet
  linking to its scroll, with its outbound edges nested beneath as
  `→ target`.
- **The page is always written**, like the index; a library whose
  rendered scrolls don't yet link to one another gets a single
  `No linked scrolls yet.` line, so the page is a stable entry point
  (`test_kb_graph_page_clusters_linked_scrolls`,
  `test_kb_graph_page_is_empty_when_no_scrolls_link`).

The example below is compiled from the example arXiv paper above plus a
rendered Hugging Face model whose card cites it
(`huggingface:model:google-bert/bert-base-uncased`, linking
`https://arxiv.org/abs/1706.03762` — the model↔paper edge of
ADR [0041](adr/0041-huggingface-hub-adapter.md); the third fixture in
`tests/test_docs.py`,
`test_library_format_graph_page_example_matches_compiler_output`):

<!-- pinned: example-graph-page -->
```markdown
# Scrolls Link Graph

2 scrolls connected across 1 cluster.

## Cluster 1

2 scrolls.

- [Attention Is All You Need](../scrolls/arxiv/attention-is-all-you-need.md) — arxiv
- [google-bert/bert-base-uncased](../scrolls/huggingface/google-bert-bert-base-uncased.md) — huggingface
  - → [Attention Is All You Need](../scrolls/arxiv/attention-is-all-you-need.md)
```

### The works page

`library/works.md` is the browsable form of `scrolls works`'s JSON
(ADR [0069](adr/0069-works-by-doi.md),
ADR [0070](adr/0070-kb-works-page.md)): the library's scholarly works
that sit in it as more than one near-duplicate `paper` entry — an arXiv
preprint, its published Crossref article, a PubMed record, a
bioRxiv/medRxiv preprint — grouped by the **DOI that names the work**.

- **Rendered items only.** Like the graph page it is built over the
  rendered items only, so every representation links to a scroll file
  (a work whose rendered representations drop below two isn't shown).
- **Each work is a `## <doi>` section**: the `doi.org` resolver link
  and a representation count, a per-work custody marker, then every
  representation as a bullet linking to its scroll.
- **The page is always written**, like the index; a library with no DOI
  held in two-plus representations gets a single `No works held in
  multiple representations yet.` line, so the page is a stable entry
  point (`test_kb_works_page_clusters_representations_by_shared_doi`,
  `test_kb_works_page_is_empty_when_no_shared_doi`).

#### The per-work custody marker

Beneath each resolver line sits a **per-work `_Custody:_` marker**
(roadmap H270) — `_Custody: best held <tier>, safest drift <posture> —
safely held._` (or `— at risk._` when no representation is both `full`
and unmoved) — the work-level aggregate verdict, the works-page
analogue of the per-item `· <fidelity> · <drift>` marker on the list
pages.

It is the `render_work_custody_marker` distillation of the shared
`works.work_custody` fold
(ADR [0095](adr/0095-canonical-representation.md), roadmap H261) over
the work's representations and the custody ledger, so it reads the
*same* aggregate `custody` block
(`{best_fidelity, safest_drift, safely_held}`) an agent reads from
`scrolls works`:

- a human browsing the rollup sees which works are safely held vs. at
  risk without opening the JSON, and
- an at-risk section's marker agrees with whether `index.md`'s
  `_At-risk work:_` line / `doctor`'s `custody.works` names that work
  (`test_compiled_works_page_marker_converges_with_scrolls_works`).

Because the page scopes to *rendered* items while `scrolls works`
clusters over the whole library, the page's work count can be smaller
than the CLI's — the same rendered-only divergence the graph page has
from `scrolls graph`.

The example below is compiled from a rendered arXiv preprint that names
its published DOI as a link and the rendered Crossref record whose
`source_id` *is* that DOI — the preprint↔published edge of
ADR [0038](adr/0038-arxiv-published-doi-link.md). (They are the fourth
and fifth fixtures in `tests/test_docs.py`,
`test_library_format_works_page_example_matches_compiler_output`.) The
representation that stands for the whole work is marked `· canonical` —
the registered published record over the preprint, by `Work.canonical`
(ADR [0095](adr/0095-canonical-representation.md)):

<!-- pinned: example-works-page -->
```markdown
# Scrolls Works

1 work held as 2 representations.

## 10.5555/3295222

[doi.org/10.5555/3295222](https://doi.org/10.5555/3295222) — 2 representations.
_Custody: best held reference, safest drift unverified — at risk._

- [Attention Is All You Need](../scrolls/arxiv/attention-is-all-you-need.md) — arxiv
- [Attention Is All You Need](../scrolls/crossref/attention-is-all-you-need.md) — crossref · canonical
```

Both fixtures are bare references — neither carries a captured body —
and neither has been re-checked, so the work has no `full`-and-unmoved
form and its marker reads `— at risk._`. A captured, verified
representation would flip it to `— safely held._`.

## Captured media files: `media/`

`scrolls media` (ADR [0011](adr/0011-media-capture-command.md))
downloads items' media references — arXiv PDFs, youtube thumbnails, x
photos — to `media/<source>/<id-slug>-<n><ext>`
(`tests/test_media.py`):

- **`<n>`** is the ref's 1-based position in the item's `media` array,
  or the next free number when another ref or existing file holds that name — a
  re-fetch keeps a held ref's path (ADR 0114), so a ref inserted ahead of
  it must not take its file.
- **The extension** comes from the URL path, else from the ref's
  `type`.
- **Locations are recorded and stable.** The file's root-relative
  location is recorded back onto the ref as `path` (the frontmatter
  example above shows the result), and a recorded `path` is reused on
  re-capture, so locations are as stable as scroll paths.
- **Cache, not canon.** Files are plain downloads — no transformation —
  and can always be re-fetched from the recorded `url`.
- **PDFs are read.** A held PDF's text is recorded on its ref as `text`
  and `text_method` and rendered under the scroll's `## Documents`
  (ADR [0114](adr/0114-captured-pdfs-are-read-into-the-scroll.md)). A
  null `text` means read and empty; no `text` key means not read yet.

### Size limits

Capture is bounded, because the cost is wildly uneven: the first full
Wikipedia run put 4.1 GB into 23 of 5,416 files, one `.webm` alone
holding 2.5 GB — 43% of the library in a single file no agent can read.

The limits are configuration, not policy baked into the code:

```toml
[media]
max_bytes = 26214400        # 25 MB; 0 means no limit
max_image_width = 1600      # rasters wider than this capture as a thumbnail

[media.max_bytes_by_type]
pdf = 0                     # documents are text — size is a bad reason to drop one
```

- **`--max-bytes` beats the file**, the same way `--engine` beats
  `default_engine`. `0` captures every size.
- **A declined file is recorded, not lost.** The ref keeps its `type`,
  `url` and `title`, and gains `oversize` (the cap that rejected it) and
  `bytes` (its real size). Raising the limit and re-running captures it.
- **`scrolls media` treats a declined ref as settled**, so a bounded
  library is a clean no-op rather than a permanently pending one.
- **Size is read from `Content-Length` before the body**, so declining a
  2.5 GB file costs one set of response headers.

## Agent instruction files: `agents/`

`scrolls agent install` (ADR
[0006](adr/0006-agent-install-stays-in-library-root.md)) writes exactly
three files — `agents/claude/SKILL.md`, `agents/codex/AGENTS.md`,
`agents/hermes/SKILL.md` — one shared command-reference body, wrapped
in skill frontmatter for Claude Code and Hermes and left plain for
Codex (`test_skill_files_carry_frontmatter_and_commands`,
`test_codex_file_is_plain_markdown_without_frontmatter`).

They are regenerated templates, but — like the compiled `library/`
pages — **regeneration is refresh-safe** (`scrolls.generated`, ADR
[0102](adr/0102-obsidian-second-brain-inspiration-and-refresh-safe-artifacts.md)):

- **The shared body is the `@generated`…`@end` fenced region**, so a
  reinstall refreshes it while an annotation appended after the `@end`
  marker survives
  (`test_agent_install_preserves_annotation_outside_the_fence`).
- **The skill frontmatter is a regenerated header pinned at byte 0**
  (it has to be the first line to load as a skill), so for `SKILL.md`
  only a suffix annotation is kept; Codex's header-less `AGENTS.md`
  keeps a note on either side of the fence.
- **A fenceless file is overwritten wholesale.** A reinstall over a
  pre-sentinel or fully hand-rewritten file finds no fence to anchor on
  and overwrites it, restoring the template
  (`test_agent_install_regenerates_edited_files`).

Customize the copy you wire into your tool, or annotate after the
`@end` marker — not the body inside.
`test_library_format_names_every_generated_artifact` keeps this section
in sync with what the code actually writes.

## The phone snapshot: `.scrollsnap`

`scrolls export snapshot <path>` writes one SQLite file for the iOS
companion (ADR [0121](adr/0121-phone-companion-reads-a-snapshot.md),
`src/scrolls/snapshot_export.py`). Unlike the files above it is not
part of a library: it is a **view** of one, built whole on every export
and never edited after.

Everything here is a contract for a reader of the file. The writer is
pinned by `tests/test_snapshot_export.py`, and the committed fixture the
Swift tests read is checked against the generator
(`test_committed_fixture_is_what_the_generator_writes_today`).

### Pragmas and versioning

| Pragma | Value | Meaning |
| --- | --- | --- |
| `application_id` | `1396920908` (`0x5343524C`, ASCII `SCRL`) | Marks the file as a Scrolls snapshot. The exporter replaces an existing file only if it carries this id. |
| `user_version` | `1` | The snapshot **format version**. Its own constant, never the library's `db.SCHEMA_VERSION`. |
| `journal_mode` | `DELETE` | No `-wal` or `-shm` sidecar is left beside the file. |

(`test_pragmas_and_journal_mode`, `test_constants_match_the_contract`).

- **Versioning rule:** a reader checks `user_version` first and refuses a
  file whose version is newer than the one it was built for. Within one
  version the tables and columns below are not renamed or removed.
- **A newer format** may add columns, tables or `meta` keys. A reader
  built for version 1 never needs them, so it is told to refuse rather
  than guess.
- **The library's schema version** travels separately as
  `meta.library_schema_version`, for diagnosis only. A reader never
  branches on it.

### `meta`

`meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID`. Every
value is text (`test_meta_keys_are_text_and_well_formed`).

| Key | Value |
| --- | --- |
| `kind` | `view`. A snapshot is never a backup. |
| `format_version` | `1`, the same number as `user_version`. |
| `generator` | `scrolls <version>` of the exporting build. |
| `library_schema_version` | `db.SCHEMA_VERSION` of the library that was read. |
| `exported_at` | ISO-8601 UTC, seconds precision, `+00:00` suffix (`test_default_exported_at_is_utc_seconds`). |
| `item_count`, `event_count` | Decimal row counts of `items` and `events`. |
| `omits` | JSON array, `["raw_text","links","media_files"]`. |
| `custody` | JSON object: the `custody` block `scrolls status` prints. |
| `headline` | The `headline` string `scrolls status` prints. |
| `by_source` | JSON: the `by_source` value `scrolls status` prints. |

### `items`

One row per held item, inserted in `scrolls list` order (`saved_at`,
then `id`), so `rowid` order is list order
(`test_items_are_in_list_order_with_matching_custody`,
`test_table_columns`). Indexes: `items_saved(saved_at, id)` and
`items_source(source)`.

| Column | Type | Meaning and origin |
| --- | --- | --- |
| `id` | TEXT, primary key | The item id, `source:source_id` or `source:` plus a URL hash. |
| `source` | TEXT | The adapter name; the `--source` filter is exact equality. |
| `source_id` | TEXT | The source-local id, or NULL. |
| `url` | TEXT | The saved URL. |
| `canonical_url` | TEXT | The URL the source reports as canonical, or NULL. |
| `title`, `author` | TEXT | As captured, or NULL. |
| `published_at` | TEXT | The source's own date, or NULL. |
| `saved_at` | TEXT | When the item entered the library. |
| `summary` | TEXT | The held summary, or NULL. FTS column. |
| `extracted_text` | TEXT | The raw held body text, or NULL. FTS column. |
| `document_text` | TEXT | Text read from held PDFs (ADR 0119), or NULL. FTS column. |
| `category`, `domain` | TEXT | The classification, or NULL. The category filter is exact; the empty string selects NULL. |
| `tags` | TEXT | JSON array of strings, `ensure_ascii=False`. |
| `concepts` | TEXT | JSON array of strings. |
| `media` | TEXT | JSON array of media refs with the `text` key removed; a legacy plain-string ref becomes `{"url": s}` (`test_media_json_has_no_text_and_normalizes_legacy_refs`). |
| `link_count` | INTEGER | The number of links the item holds. The links themselves are in `scroll`. |
| `content_hash` | TEXT | The capture's content hash, or NULL. |
| `provenance` | TEXT | JSON object, or NULL. |
| `stage` | TEXT | `detected`, `fetched` or `rendered`. |
| `fidelity` | TEXT | `full`, `partial` or `reference`, from `items.get_fidelity`. |
| `drift` | TEXT | `verified`, `unverified`, `drifted`, `rotted` or `error`, from `custody.drift_posture` over the latest verify-axis event. |
| `last_checked` | TEXT | Timestamp of that latest verify event, or NULL when never checked. |
| `conflict` | INTEGER | `1` when an import conflict is open for the item, else `0`. |
| `method` | TEXT | The classification-method bucket `facets method` counts: an engine id, `user-set` or `unclassified`. |
| `content_duplicate` | INTEGER | `1` when another held item shares this item's non-empty `content_hash`, else `0`. |
| `scroll` | TEXT | `render_markdown(item)`, byte-exact: frontmatter and body. |

- **Raw text, not a rendering:** `summary`, `extracted_text` and
  `document_text` are the library's stored text, because they are the
  full-text index's content columns
  (`test_stored_text_is_raw_library_text`).
- **Custody is stored, never derived:** a reader displays `fidelity`,
  `drift`, `last_checked`, `conflict`, `method` and `content_duplicate`
  as written. They agree with `scrolls list` for the same library
  moment (`test_fidelity_uses_the_library_rule`,
  `test_conflict_flag_matches_doctor`).
- **`last_checked` is verify-axis only:** the newest ledger event of any
  axis is not necessarily a check.
- **The scroll is the portable form:** a reader renders `scroll` and may
  hand it on as a `.md` file; it is the same bytes `scrolls md` writes
  (`test_scroll_is_byte_exact_render_markdown`).

### Tags and concepts

| Table | Columns | Meaning |
| --- | --- | --- |
| `tags` | `tag` TEXT primary key, `display` TEXT | `tag` is the lowercased grouping key the tag filter uses. `display` is the library-wide display form `facets` reports. |
| `item_tags` | `tag`, `item_id`, primary key `(tag, item_id)` | Membership of an item in a tag. |
| `concepts` | `slug` TEXT primary key, `display` TEXT | `slug` is `render.slugify(concept)`. `display` is the form `facets` reports. |
| `item_concepts` | `slug`, `item_id`, primary key `(slug, item_id)` | Membership of an item in a concept. |

All four are `WITHOUT ROWID`. They are grouped by the code `facets` uses
(`test_facet_groupings_match_facets`,
`test_tags_are_grouped_case_insensitively`).

### `events`

`events (seq INTEGER PRIMARY KEY, item_id, checked_at, status,
prior_hash, observed_hash, detail)`, indexed by `events_item(item_id,
seq)`.

- **The whole ledger:** every axis (verify, conflict, membership), for
  the items the library holds. `seq` runs `1..n` in the library's
  `custody_events.id` order, so ascending is chronological
  (`test_events_are_the_whole_ledger_in_library_order`).
- **Removed items:** events left behind by a removed item are not its
  custody and are not exported
  (`test_events_of_a_removed_item_are_not_exported`).
- **Columns:** `checked_at` and `status` are never NULL. `prior_hash`,
  `observed_hash` and `detail` are NULL when the event has none.

### `items_fts`

`items_fts` is an FTS5 external-content table over `items`: columns
`title, summary, extracted_text, document_text`, in that order, with
`content='items'` and `content_rowid='rowid'`, the default tokenizer,
populated by `rebuild` then `optimize`. There are no triggers: the file
is never written again (`test_fts_columns_and_content_table`).

A reader reproduces `scrolls search` like this
(`test_search_parity`, `test_search_with_no_tokens_is_detectable`):

- **Match expression:** split the query on whitespace, remove every `"`
  from each token, wrap each token in double quotes, and join with single
  spaces (an implicit AND). No operators and no prefix `*`. Zero tokens
  means there is nothing to search.
- **Rank:** `bm25(items_fts, 5.0, 2.0, 1.0, 1.0)` ascending. The phone
  and the library both break ties by ascending `items.id` before the limit.
- **Match strength:** the band of the highest-weighted column any token
  matched: `title` is strong, `summary` is moderate, `extracted_text` and
  `document_text` are weak.

### Filters

A reader filters the way `scrolls list` does, and every filter ANDs
(`test_filter_parity_with_list`).

| Filter | Rule |
| --- | --- |
| `source` | Exact match on `items.source`. |
| `category` | Exact match; the empty string means `category IS NULL`. |
| `tag` | Lowercased key, joined through `item_tags`. |
| `concept` | The slug, joined through `item_concepts`. |
| `fidelity`, `drift` | Equality on the stored column. |

### Deliberately omitted

The `omits` key names what a snapshot does not carry.

- **`raw_text`:** the captured source bytes stay in the library.
- **`links`:** only `link_count` is stored. The links are readable in
  the `scroll` body.
- **`media_files`:** the `media` column lists refs but no file bytes.

Also absent are the clusterings and filters that need the live library:
works consolidation and the `stale_*` scopes. `scrolls export items`
stays the model-complete export (ADR 0121).

## What consumers may rely on

Stable — agents and scripts may depend on these:

- Frontmatter is line-oriented `key: <JSON value>` between `---`
  delimiters; any key present parses as JSON. Absent means unknown or
  empty, never `""` or `[]`.
- `id`, `source`, `url`, `saved_at` are always in frontmatter; the H1
  and the `## Links` section (starting with the `- Source:` line) are
  always in the body.
- A scroll's path never changes once written.
- After a `scrolls kb` run, `library/index.md`, `library/graph.md`, and
  `library/works.md` exist and every link in the generated tree resolves;
  non-generated files under `library/` survive recompiles.
- Every generated page is wrapped in the sentinel fence (`<!-- @generated
  scrolls … -->` … `<!-- @end scrolls -->`). A re-compile replaces only the
  fenced region; an annotation outside the fence survives (ADR 0102).
- Browse and audit surfaces are scope-honest and completeness-honest —
  the completeness contract (`docs/cli.md` → "The completeness
  contract"; PRD cap 7 / MVP M2), enforced by
  `tests/test_completeness.py`:
  - An empty result (`[]`, an empty works/`stats` payload, a `No
    matching scrolls.` bundle, a zero-finding doctor report) means
    *checked and nothing matched*, exit 0.
  - A result that *could not be checked* (bad input, unknown id) is an
    `error` envelope on stderr with exit ≠ 0 — never a silent empty
    success.
  - Nothing is fabricated for content the library does not hold.

Not stable — expect these to grow without notice:

- New frontmatter keys, new body sections, and new generated
  subtrees may appear as features land (parse by key and heading, not
  by position or count).
- Wording of count lines and note suffixes on KB pages is
  presentational, not data — parse scroll frontmatter or call the CLI
  (`docs/cli.md`) when you need structured answers.
