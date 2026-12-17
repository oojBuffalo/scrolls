# Scrolls verification on 2026-12-12

## Maintenance record boundaries on 2026-12-17

In a temporary library on `c133bef`, a partial JSON line swallowed the
next completed pass. The command returned 0 but the new run was absent
from history. A single invalid UTF-8 byte broke the whole read. A
malformed coverage map in `last-run.json` stopped the next pass.

The writer now preserves the existing bytes and separates the next
record. The log reader skips damaged entries before applying the limit.
The baseline and log readers accept older snapshots with missing axes.

All 437 focused tests passed on CPython 3.12.10. A separate probe
checked 555 truncation points, 552 individual byte errors and 82 invalid
snapshots. Seven offline passes completed. All 84 history reads agreed
across the CLI and MCP. These synthetic checks leave the scheduled
04:00 pass and the live repair open.

## Wikipedia article identity on 2026-12-17

On `0a73760`, a fixture with article title `One` and a project ending in
`/wiki/Old` created a new article named `Old/wiki/One`. The sync marked
`One` as removed. It also accepted an empty list catalog marked as an
unfinished batch.

The same sync now counts the bad entry as a failure and imports a
readable neighbor. It leaves membership unchanged. All 151 focused
tests passed on CPython 3.12.10. A separate offline check covered
592 walks. All 280 damaged cases deferred comparison. The 312 controls
included slashes in titles, other Wikimedia projects and a valid
continuation after an unfinished batch.

## X bookmark metadata on 2026-12-17

On `1e11437` a malformed user in the second OAuth page aborted
the walk. An account response without an ID appeared in the CLI error.
The injected transport now retains readable posts on all three pages
of a damaged walk and reports an invalid account without profile
fields or a bookmarks request. Both documented spellings of the long
post and quote fields produced the same content hash.

All 535 focused tests passed on CPython 3.12.10. A separate offline
check covered 902 page variations across both X routes and Wikipedia.
All 887 damaged cases prevented comparison and all 15 controls allowed
it. The checks used synthetic accounts. The OAuth route remains
unverified against live X.

## X verification on 2026-12-17

On `9c097f5` an HTTP 200 login error marked a fixture post as gone.
A response for another post counted as drift. Both now record `error`
with the original hash and no observed hash. The 388 focused tests
passed on CPython 3.12.10.

An offline CLI run verified 432 synthetic rendered posts. The ledger
recorded 48 unchanged, 24 edits, 72 confirmed losses and 288 errors.
A retry selected exactly those 288 errors and recorded each as unchanged
on a clean response. All 720 events matched the expected hashes. All
23 item columns and all rendered files stayed intact. SQLite passed
its integrity check.

## Wikipedia list sizes on 2026-12-17

On `98bf94b`, a fixture advertised two lists with one entry each.
A response carrying only the first entry marked the second as removed.
The same response now leaves both memberships intact. A complete
empty walk then records both removals.

All 125 focused tests passed on CPython 3.12.10. An offline check
varied two list sizes, the actual entries per list and the page break.
All 125 matching walks qualified for comparison. All 3,000 inconsistent
walks deferred it, including 300 with the right total across lists.
Article counts and merged tags matched in all 3,125 cases.

## Collection membership on 2026-12-17

On `f601614` an X timeline with a missing entries array marked both
posts in a two-post fixture as removed. A Wikipedia list page with
a null continuation let a partial walk compare. The OAuth route also
accepted a nonzero record count with no records.

The CLI tests now establish a baseline, serve damaged pages, then
serve a complete empty collection. Only the last walk records the
removals. Readable posts and articles from the incomplete walk stay
held. This follows [ADR 0118](../../../adr/0118-saves-removed-upstream.md)
without changing the ledger or the export format.

All 213 focused collection tests passed on CPython 3.12.10. A separate
offline check varied the response shape, count and continuation across
the first three X pages and both Wikipedia stages. None of 449 damaged
cases qualified for comparison. All three explicit empty-page controls
did. The checks used fixtures. Private accounts still need complete
walks on a copy to establish their first baselines.

## Simulator verification on 2026-12-17

The 11 existing UI tests passed on `043933c`. The debug reset hook
deleted the ordinary snapshot directory and capture queue before
opening a temporary Inbox. A fixture launch without that flag could
use the ordinary paths. A new test queued one link on a snapshot
launch and saw it again on a separate Documents launch. Both runs
used dedicated test app and App Group identifiers.

Every debug fixture launch now selects a fresh temporary directory
before resolving any normal storage. The regression passed on its
own and as part of all 12 UI tests on an iPhone 17 Pro simulator
running iOS 26.2. All 104 Swift package tests passed. The release
build for a generic simulator succeeded and its app binary contained
none of the test environment keys.

## Bounded maintenance rehearsal on 2026-12-14

[Push CI](https://github.com/oojBuffalo/scrolls/actions/runs/49260858976)
passed on Python 3.11–3.13 at `d7b1877`. A disposable library restored
the database, media and two prior history entries. The test rebuilt the
derived files and checked the database and media before starting.

Six manual runs used the scheduled job’s `maintain --limit 200`. The X
adapter encountered a deliberately unreadable Chrome directory in a
temporary home. Other adapters returned their held items unchanged.
Network requests and browser access were disabled.

A regression test covers Chrome and Firefox. After an X error, the
next one-item pass reached a different source and preserved both
captures. All 5,132 tests passed on each of Python 3.11, 3.12 and 3.13.

- All six passes completed. The 1,200 checks reached all 1,048 distinct
  items. The 482 failed X rechecks each recorded a profile error.
  The history grew from two entries to eight.
- The item and archive rows, all earlier events and 5,394 media digests
  matched after the runs. The ledger gained exactly 1,200 events.
  The final audit reported zero structural issues and a healthy FTS index.
- The live database digest and modification time did not change. The
  temporary library was removed. These results cover the error path
  and progress across bounded runs. The 04:00 job still needs a completed
  pass on the candidate before scheduled support can be claimed.

## Full restore rehearsal on 2026-12-14

[Push CI](https://github.com/oojBuffalo/scrolls/actions/runs/49051907349)
passed on CPython 3.11, 3.12 and 3.13 at `027bbcb`. On that commit, the
CLI exported items, events and the empty prior-content archive from
a disposable database copy. SQLite opened the live source read-only.
The rehearsal used two temporary homes with no network access.

- The first import into a new home restored all 1,048 items and 1,942
  events. A second import added nothing. Both databases passed SQLite
  `quick_check`. All 23 item columns and all six portable event columns
  matched. The three re-exported JSONL streams matched byte for byte.
- After `doctor --fix` and `kb` ran in both homes, all 1,048 regenerated
  scrolls and 3,072 regenerated library pages matched byte for byte.
  Eight search queries returned the same 160 ranked results.
- The JSONL files carried media references. With the files absent, the
  audit reported 5,394 missing media files and no other issues. A separate
  copy restored all 5,394 files. Their SHA-256 digests matched the source.
  The audit then reported zero issues, a healthy FTS index and score 100.
- A subsequent `maintain --no-recheck` preserved the item, event and
  archive rows and all media digests. The temporary homes were removed.
  The live database digest and modification time stayed unchanged.

The 04:00 local launchd job still targets the root checkout at `f3f5ddc`.
Its December 14 error log ends with a permission failure while listing
Chrome profiles. The latest completed history entry remains November 12.
A scheduled pass on the candidate and the live repair remain open.

## Source release checks

GitHub recorded PRs #33, #35 and #34 as merged into `work/scrolls-dev`.
[Push CI](https://github.com/oojBuffalo/scrolls/actions/runs/49050419419)
passed on CPython 3.11 through 3.13 for `7a05aa8`. The release review
below sampled custody and handoff paths in the 687 commits from
`60c5c87` through `7a05aa8`. Elijah's review of the full diff remains open.

Five fixes brought the code to `fd8ed73`. Each environment installed
the locked dependencies and a non-editable package from a clean Git
archive without a checkout. All 5,131 tests passed on each of CPython
3.11, 3.12 and 3.13 on macOS. The external-network guard produced its
expected warning. The installed CLI reported `scrolls 0.1.0`.

All 104 Swift tests passed. The app, extension and UI test targets built
for a generic iOS Simulator destination. The 11 UI runs below predate
the follow-up fixes. A separate round trip sent 27 synthetic URLs through
Swift bookmark export, Python import, SQLite snapshot export and Swift
queue matching. All 14 references and 13 captures matched only their own
group, including every tracking key the Mac strips.

A fresh library copy had eight stale scrolls. One repair fixed all eight.
Offline maintenance recorded a pass. A second repair found no issues.
The capture fields, ledger and archive matched their original digests.
The phone file passed SQLite `quick_check` with 1,048 items and 1,942
events. The source file list, sizes and modification times were unchanged.

## Standards

| Reproduced on `7a05aa8` | Verified fix |
| --- | --- |
| Merging URL variants could erase a body and attach the other body's verdict to it. | `b60944b` refuses the group before writing if evidence or identity would be lost. |
| A missing end marker could silently drop an entire ledger from a restore. | `58e95f5` checks markers in preview and import, while retaining older one-block files. |
| An escaped lone surrogate could fail after a prior item was committed. | `58e95f5` rejects malformed Unicode in all four import formats before inserting records. |
| SQLite read errors could appear as empty history on a current library. | `59577e6` checks the schema before allowing a missing ledger or archive. |
| Rewriting a shared inode could truncate a peer's file. | `06e24a4` checks the open file before truncation. |
| Regeneration changed annotation line endings. | `06e24a4` preserves the bytes and shares the writer with tombstones. |

## Spec

Two findings above also broke the product contract. Duplicate repair
discarded held data and an interrupted restore silently omitted history.
Two further mismatches concerned the companion.

- **Read-only export** — CLI startup upgraded a v8 library. `59577e6`
  keeps its original bytes and exports the stored schema version.
- **Inbox matching** — only one of four test URLs matched after Mac
  normalization. `fd8ed73` reconciles decorations while retaining the
  literal queued URL and its original deduplication rules.

The standards review found six defects and the spec review found four.
Both identified loss of a distinct capture as the most serious risk.

## Initial code under test

The custody worktree extends [PR #35](https://github.com/oojBuffalo/scrolls/pull/35)
at `de343bd`. The companion worktree extends
[PR #34](https://github.com/oojBuffalo/scrolls/pull/34) at `037d017`.
Both start from `8ee86b4`. The results include local edits beyond those
branches. Neither PR head nor the integration trunk changed during these checks.

| Local check | Result |
| --- | --- |
| Combined custody and companion suites on CPython 3.11, 3.12 and 3.13 | 5,088 passed on each |
| Standalone custody suite on CPython 3.14 | 5,008 passed |
| Standalone companion suite on CPython 3.14 | 5,065 passed |
| ScrollsCore on macOS | 103 tests passed |
| Xcode 27 app, share extension and UI test build | Succeeded |
| iPhone 17 Pro simulator, iOS 26.2, synthetic fixture | 11 UI tests passed |

These checks ran on macOS. The extra CPython 3.14 runs leave the proposed
support range unchanged. Linux CI is still required on the reviewed
integration commit.

The combined test used a temporary source tree with both sets of changes.
The CLI and architecture documentation merged cleanly. Both branches append
to the changelog, so the combined copy retained both additions. The Python
network guard emitted its expected warning when it blocked a test connection.

## Integration checks

The subsequent pushes passed the Ubuntu matrix on CPython 3.11–3.13.
The [custody run](https://github.com/oojBuffalo/scrolls/actions/runs/49049469887)
tested `590b97d` and the
[companion run](https://github.com/oojBuffalo/scrolls/actions/runs/49049468183)
tested `585cd4a`.

The integration candidate `f4ae3cf` combines both heads with the December 4
check-in from [PR #33](https://github.com/oojBuffalo/scrolls/pull/33).
Only the changelog conflicted. The merge kept all three sets of entries.
A fresh run on this tree passed all 5,088 Python tests on each supported
version on macOS, plus 103 Swift tests. The release check still requires
a successful push run for the exact reviewed commit.

## Failure cases

Three fixture tests first reproduced a denied directory hiding a readable
profile or masking the requested Firefox profile on Python 3.13. All 50
browser selection and X session tests passed on each of 3.11 through 3.14
after the fix.

The snapshot tests covered a file arriving during export, another snapshot
replacing the original, an in-place update, and a link changing targets.
The installer tests preserved unrelated staging files and folders, rejected
directories and symbolic links, and kept the prior snapshot on failure.

## Installed CLI and MCP

Two non-editable installs from the locked dependencies exchanged the phone
bookmark fixture. The first import added two items. The second skipped both
duplicates. A scoped bundle restored into an empty library matched every
column of the exported item.

The MCP stdio server returned all the same custody fields as the CLI on a
read-only fixture database. One maintenance pass from each interface
produced the same two-entry history in both.

## Library rehearsal

A SQLite backup and filesystem clones supplied a disposable library. The
source database was opened read-only. No browser session was used.

- **Repair** — `doctor` reported eight stale scrolls and score 99.
  `doctor --fix` repaired all eight on the copy. `maintain --no-recheck`
  completed and a second audit reported zero issues and score 100.
- **Writer lock** — while another connection held `BEGIN IMMEDIATE`,
  both doctor modes returned `fts.status = unavailable`, zero issues and
  zero repairs. Once the lock cleared, the status returned to `ok`.
- **Collection errors** — a temporary home with an unreadable test profile
  produced exit 1 and one JSON error each for X bookmarks and Wikipedia
  reading lists. The item and custody event row digests stayed unchanged.
- **Phone snapshot** — the Python export passed SQLite `quick_check`.
  A second export through the same symlink replaced its target. The Swift
  reader installed the result and matched source totals. The snapshot
  omitted raw captures, link lists and media files.

The Swift reader and the exported SQLite file agreed on every metadata row,
all 29,344 fields across 1,048 items, and all 13,594 fields across 1,942
events. The comparison decoded JSON fields and treated flags as booleans.
Eight searches returned 1,523 hits in total. The Swift results matched the
Python library searches in membership and rank, with ties ordered by item ID.

The temporary libraries and exported snapshots were removed. No live
repair, account baseline, scheduled pass or release was performed.
