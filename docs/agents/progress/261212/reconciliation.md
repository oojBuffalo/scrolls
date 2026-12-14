# Progress against the December 4 plan

The [December check-in](https://github.com/oojBuffalo/scrolls/pull/33)
sets the release scope. These results cover the local rehearsal, the PR checks and the combined tree.

| Objective | Evidence and remaining gap |
| --- | --- |
| Validate the browser and FTS fixes | Reproduced denied profile roots, sibling directories and pinned databases. Verified fallback, CLI errors and maintenance history. Writer locks leave the index unchecked. A rebuild counts only after verification and commit. Trunk CI passed on `7a05aa8`. Each later release candidate needs its own run. |
| Re-run maintenance | [Six bounded passes](report.md#bounded-maintenance-rehearsal-on-2026-12-14) reached all 1,048 items on a copy despite 482 profile errors. A completed launchd pass on the candidate remains open. |
| Pull private collections | Both commands preserved saved data on the no-session path. A live authenticated walk and account baselines remain unverified. |
| Repair stale scrolls | Rehearsed all eight repairs on a copy. The live repair remains with Elijah after backup. |
| Review the companion | Verified same-second snapshot handling and embedded NULs. Verified all exported item and event fields in Swift. Added coverage for retargeted links, late files, staging cleanup and unsafe replacement. The companion passed its Linux CI matrix. Subsequent tests covered read-only export from schema 8 and Inbox matching after Mac URL normalization. |
| Release 0.1.0 | Release requires the reviewed integration SHA, its push CI and the approved support statement. |

Follow-up review found eight distinct custody and companion defects.
The [release checks](report.md#source-release-checks) record the fixes,
the clean source installs and a second repair rehearsal.

The [December 14 rehearsal](report.md#full-restore-rehearsal-on-2026-12-14)
verified a full JSONL restore with a separate media copy. The 04:00 job
still ran the older checkout. Scheduled maintenance remains experimental.

## Two boundaries

A successful doctor exit can include an unavailable search-index check.
Inspect `fts.status` before claiming the index was verified.

A snapshot is a portable reading view. Publishing a new file needs a
filesystem that supports hard links. Existing snapshots are rechecked
immediately before the rename. Keep one writer per destination.
