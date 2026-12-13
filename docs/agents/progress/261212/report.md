# Scrolls verification on 2026-12-12

## Code under test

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
