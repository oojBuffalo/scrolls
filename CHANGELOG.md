# Automation Changelog

Short, append-only reports from automation and agent-authored work on `work/scrolls-dev`.

Each autonomous run or agent slice should append one entry roughly the size of a git commit message:

```markdown
- YYYY-MM-DD — type: concise summary of the work; include blocker if no change landed.
```

## Entries

- 2026-06-18 — docs: add AGENTS.md and automation changelog reporting convention.
- 2026-06-18 — docs: grill and expand AGENTS.md with custody-first agent workflow.
- 2026-07-01 — test: add H420 truncation/scope-echo honesty contract and fix uv toolchain availability.
- 2026-07-01 — fix: align context custody briefing with live audit and add H421 convergence contract.
- 2026-07-03 — fix: add H422 live-act settle parity and suppress duplicate open-conflict ledger appends.
- 2026-07-05 — feat: add H423 archive-selector recovery convergence and versioned archive show selectors.
- 2026-07-05 — test: add H424 per-source scoped audit-drill convergence contract.
- 2026-07-05 — test: add H425 compiled group-page custody-marker convergence contract.
- 2026-07-26 — docs: consolidate inspiration into docs/inspiration/, merge the vision docs into a single docs/vision.md, scrub scattered lineage references to pointers, and restructure dev check-ins under docs/agents/progress/<YYMMDD>/.
- 2026-07-26 — docs: amend the ADRs to the consolidated doc paths and remove the transition stubs.
- 2026-07-26 — docs: realign the dev check-ins — backfill the reconstructed 2026-06-25 check-in and fold the accidental automation re-enable, ops stall, and release/dogfood pivot into the 2026-07-22 check-in.
- 2026-07-26 — docs: complete the inspiration moves as full cuts — the former IDEAS.md lineage portions now live only in docs/inspiration/, and CLAUDE.md/AGENTS.md no longer restate its ground rules or checkout paths.
- 2026-07-26 — docs: move the 2026-06-25 status snapshot and 3-day/week plans out of the roadmap into docs/agents/progress/260625/ as full cuts; retarget the roadmap's internal references.
- 2026-07-27 — docs: restructure the wall-of-text docs for human readability — per-adapter sections in adapters.md, bulleted prose in cli.md/dogfood.md/library-format.md, the roadmap queue folded to the one-line ledger (queue now empty), reconciliation.md de-accreted into a per-capability contract record; doc-style rule added to the agent guides.
- 2026-07-27 — docs: rename docs/reconciliation.md to docs/conflicts.md to end the name collision with the check-in reconciliation.md files; all referrers retargeted.
- 2026-10-03 — feat: settle the collection on-ramp contract (ADR 0113, issue #2) — saved collections are declared once in saved_collections.py and pulled through one `scrolls sync <source> --collection <name>` loop; --bookmarks/--reading-lists kept as aliases, --list-collections answers honestly when a source has none, and naming two collections (including a repeated --collection) is refused before any pull.
- 2026-10-22 — refactor: remove the Field Theory runtime dependency (issue #5) — `scrolls import fieldtheory` and `fieldtheory.py` deleted outright, the cli.md demo re-seeded on the native X sync's row shape, ADR 0009 amended as history and the inspiration doc moved to past-tense lineage.
- 2026-10-22 — docs: audit every adapter against the collection-import principle (issue #3) — a Collections verdict per adapter plus an at-a-glance table (4 reachable, 22 gap, 16 none), the adapter contract now requires it, and a docs test keeps the catalog, table, counts and collection registry in step.
- 2026-10-22 — feat: read captured PDFs into the scroll (ADR 0114, issue #10) — `scrolls media` reads every held PDF through the shared pypdf seam, backfills from disk, and the scroll renders a `## Documents` section; read, empty, and unread stay distinct.
- 2026-10-22 — feat: carry a bundle's media in an opt-in sidecar (ADR 0115, issue #12) — `export bundle --with-media DIR` writes the in-scope files with a SHA-256 manifest beside an unchanged bundle; `import bundle` adopts them hash-checked, never overwriting, and reports a `media` block.
- 2026-10-28 — fix: harden v1 capture, import/archive validation, artifact ownership, stale-view repair, KB annotation identity, HTTP decoding, browser profile selection, and result limits; add release verification evidence.
- 2026-10-29 — docs: roadmap maintenance pass; 261029 check-in, ledger H426–H441 re-compacted into the table, queue requeued as H442–H445 (#22–#25).
- 2026-10-29 — fix: a cited DOI is not a work identity (ADR 0116, issue #22) — only scholarly-record sources' `doi.org` links join a work; on a copy of the live library 185 Wikipedia-only works drop to 0 and the posture verdict from `at_risk` to `attention`.
- 2026-10-29 — feat: make `scrolls maintain` safe to schedule (ADR 0117, issue #23) — one pass at a time under an `flock` run lock (a second pass skips with exit 75 and names the holder; a killed pass never wedges the schedule), plus a daily launchd/cron recipe in docs/dogfood.md.
- 2026-10-29 — feat: record saves removed upstream (ADR 0118, issue #24) — a complete collection walk records `saved_upstream`/`unsaved_upstream` on a ledger membership axis (report-only, the save stays held); walks now report what they saw and whether they finished, so a deleted-but-bookmarked post is never mistaken for a removal. An older walk that finishes after a newer one records nothing, and an unreadable optional cookie (X's `twid`) leaves the session usable.
- 2026-10-29 — feat: make held document text searchable (ADR 0119, issue #25) — a derived `document_text` column feeds a fourth FTS5 column, so `search` and `context` find what a read PDF says; schema 9 backfills it, and every command now upgrades an older library before it runs. Every test now gets its own library (`tests/conftest.py`), so the suite can never upgrade the developer's.
- 2026-10-29 — docs: closing check-in for the 2026-10-29 queue — H442–H445 done, the live queue marked drained, and the next steps recorded (schedule `maintain`, one live collection pull) with the candidates observed but not queued.
- 2026-11-17 — fix: two boundary gaps in the v1 hardening (ADR 0120) — removal compares file ownership by on-disk identity, so a peer's different-case spelling of one file no longer loses its copy; a gzip response read with no byte cap stops at 256 MiB decoded.
- 2026-11-17 — fix: six Codex review findings on the v1 hardening (ADR 0120) — a response cut short of its declared length is a transport error instead of a held capture; scroll ownership folds case, so a peer's differently-cased path is never overwritten; duplicate cleanup keeps a scroll an outside item still names; `doctor --fix` re-reads rows between repairs; KB group names are one line; `classify`, `set` and `media` report a rejected scroll path instead of a traceback.
- 2026-11-17 — fix: second Codex review round on the v1 hardening (ADR 0120) — a gzip response cut short after a complete member is a transport error; a forced media capture never overwrites a file a peer names in another case; recorded paths use forward slashes on every platform; a legacy multi-line KB heading is read whole; removal stops with the row in place when a file cannot be inspected; `get_tag_page` looks a tag up by its one-line name.
- 2026-11-17 — fix: third Codex review round on the v1 hardening (ADR 0120) — a KB tombstone keeps a legacy multi-line name whole; a forced media capture never takes a path a peer records; removal handles two refs to one file; `doctor` compares scrolls as text like `md` and reports a non-regular scroll path instead of reading it; `get_tag_page` finds a page kept at an older filename; a failed media write keeps the recorded size decision.
- 2026-11-17 — fix: fourth Codex review round on the v1 hardening (ADR 0120) — a new KB group never takes a page name that differs from an existing one only in case; `get_tag_page` matches with the compiler's own tag key; `doctor --fix` rebuilds a scroll that is not valid UTF-8; removal unlinks every path an item records for one file.
- 2026-11-17 — fix: fifth Codex review round on the v1 hardening (ADR 0120) — scrolls are written and compared as exact bytes, so held text with CRLF is current once rendered; `archive restore --hash` validates only the row it selects; `get_tag_page` prefers a live page over a tombstone; a directory named like a KB page no longer aborts the compile.
- 2026-11-17 — fix: sixth Codex review round on the v1 hardening (ADR 0120) — a batch media capture never writes to a path another item records, even before that file is downloaded; `doctor` audits the scroll of an item back at the fetched stage; the tag-page lookup skips a directory named like a page.
- 2026-11-17 — fix: seventh Codex review round on the v1 hardening (ADR 0120) — `export bundle --with-media` reports a recorded path the validator rejects as a JSON error instead of a traceback. Loop closed: the remaining findings concern data no released version wrote.
- 2026-12-04 — docs: 261204 check-in — PRs #26–#32 merged (CI green on `8ee86b4` for 3.11–3.13; 4,985 passing locally on 3.14.0), stalled scheduled `maintain` and failed live pulls recorded, fail-closed release script and a bounded 0.1.0 support statement proposed; queue still drained, next steps validate the sibling browser/FTS fixes.
- 2026-12-04 — fix: two live-custody verification defects — an unreadable browser profile root is now a typed `BrowserCookieError` (X/Wikipedia sync return the error envelope, `auto` falls back to the next browser, and `maintain` records an X recheck `error` instead of aborting); `doctor` reports a read-only database's FTS check as `fts.status: unavailable` (`in_sync: null`, no issue) instead of a false out-of-sync.
- 2026-12-12 — fix: distinguish FTS writer locks from drift and commit rebuilds only after verification.
- 2026-12-12 — fix: report unreadable pinned browser databases and Firefox profile roots through collection sync and maintenance.
- 2026-12-12 — docs: record the local custody rehearsal, combined Python matrix, companion checks and remaining release gates.
- 2026-12-12 — test: verify read-only custody and shared maintenance history over a real MCP stdio session.
- 2026-12-12 — fix: keep readable browser profiles discoverable when a sibling denies directory access.
- 2026-11-29 — feat: `scrolls export snapshot <path>` writes a read-only SQLite view of the library for the iOS companion (ADR 0121) — stored custody columns, byte-exact scrolls, the whole ledger and an FTS5 index that ranks like `scrolls search`; documented in `docs/cli.md` and `docs/library-format.md`.
- 2026-12-04 — refactor: rebase the iOS companion onto the distilled trunk (PR #32) — `export snapshot` keeps its `{"error": ...}` envelope through the shared `_fail` helper and sits beside the new `_held_items`; ADR 0121, `docs/cli.md` and `docs/library-format.md` carry over unchanged.
- 2026-12-04 — fix: the iOS companion reads and binds SQLite text by byte length, so an embedded NUL no longer truncates Markdown or an exact-match lookup; a Documents snapshot with the installed `exported_at` is removed only when byte-identical, otherwise left in place and reported.
- 2026-12-12 — fix: preserve late snapshot destinations and limit iOS staging cleanup to installer files. Refuse to install or replace folders or links.
- 2026-12-12 — fix: stop snapshot export if a link changes targets while the library is read or rendered.
- 2026-12-12 — test: integrate the December check-in, custody fixes and iOS companion, keeping all changelog entries. All 5,088 tests passed on each supported Python and 103 Swift tests passed.
- 2026-12-12 — fix: refuse duplicate repairs that would discard a capture, displace custody history or take an unrelated item’s id.
- 2026-12-12 — fix: reject truncated custody blocks and unpaired Unicode surrogates before importing any rows.
- 2026-12-12 — fix: export snapshots without startup migrations and report unreadable history instead of dropping ledger or archive data.
- 2026-12-12 — fix: refuse writes through shared hard links and preserve annotation line endings across regeneration and tombstones.
- 2026-12-12 — fix: match queued phone bookmarks to Mac-normalized snapshot URLs without changing the saved links or queue deduplication.
- 2026-12-12 — test: record release review fixes, 5,131 tests per supported Python, 104 Swift tests, bookmark handoff and a second offline repair rehearsal.
- 2026-12-14 — test: verify the full offline JSONL and media restore. The scheduled job still runs the older checkout and fails on Chrome permissions.
- 2026-12-14 — test: check that a denied browser profile lets the next maintenance pass reach another source. Six offline passes covered the full library copy.
- 2026-12-17 — fix: give iOS UI tests temporary snapshots, Documents and capture queues so fixture launches preserve installed data.
- 2026-12-17 — fix: preserve X and Wikipedia membership when a collection page loses entries, counts or pagination data.
- 2026-12-17 — fix: check each Wikipedia list's reported size and distinct entries before recording a save as removed.
- 2026-12-17 — fix: treat inconclusive X rechecks as errors and compare only the requested post before reporting drift or loss.
- 2026-12-17 — fix: keep readable X bookmarks through damaged expansions, validate account and post IDs and omit profile data from OAuth errors.
- 2026-12-17 — fix: keep bundle, reconciliation and archive previews from initializing or upgrading the destination library.
- 2026-12-17 — fix: order equal search scores by item ID before the limit so restores and the phone show the same results.
- 2026-12-17 — fix: preserve SQLite database, WAL and shared-memory files during previews and phone snapshot export.
- 2026-12-17 — fix: read maintenance history and trends from the log without migrating SQLite or checkpointing a copied library.
- 2026-12-17 — fix: keep malformed Wikipedia projects and unfinished reading-list pages from creating false article IDs or removals.
- 2026-12-17 — fix: preserve completed maintenance runs across damaged log entries and recover from unusable baselines.
- 2026-12-19 — fix: keep collection membership unchanged when X repeats a bookmark or Wikipedia repeats a save within one list, even across pages.
- 2026-12-19 — fix: count desktop and mobile Wikipedia links to one article as the same save within a reading list.
- 2026-12-19 — fix: reject ambiguous or unwritable backups before import, preserve Unicode text and catch bundle fences joined to records.
- 2026-12-19 — fix: validate media manifests before restoring a bundle and preserve Unicode separators in filenames.
