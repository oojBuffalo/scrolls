# Progress Report — 2026-12-04

**Date:** 2026-12-04
**Branch:** `work/scrolls-dev` (agent trunk) — HEAD `8ee86b4`, 665 commits
ahead of `main`, 0 behind
**Since:** the 2026-10-29 check-in at `e271186`
**Suite:** 4,985 passed (`uv run --locked pytest -q`, Python 3.14.0, 169 s)

This is a **facts-only** report. The judgment lives beside it:
`reconciliation.md` (did the 2026-10-29 plan happen?) and `plans.md` (what
next). Per-slice detail is in git, the roadmap ledger and `CHANGELOG.md`.

## Codebase shape

Git-tracked Python files and physical lines, `e271186` → `8ee86b4`.

| Area | 2026-10-29 | 2026-12-04 | Δ |
| --- | --- | --- | --- |
| Source (`src/`) | 101 files, 41,772 lines | 106 files, 41,590 lines | +5 files, −182 lines |
| Tests (`tests/`) | 140 files, 96,278 lines | 154 files, 98,886 lines | +14 files, +2,608 lines |
| Test modules (`test_*.py`) | — | 151 | — |
| Tests collected | 4,663 | 4,985 | +322 |
| Numbered ADRs | 0001–0115 | 0001–0120 | +5 (0116–0120) |
| Fetch adapters / collections | 40 / 2 | 40 / 2 | unchanged |

Source measured 43,342 lines at the PR #31 merge (`f3f5ddc`) and 41,590
after PR #32.

## What merged (PRs #26–#32)

| PR | Content | ADR |
| --- | --- | --- |
| #26 | Roadmap refresh and the 2026-10-29 check-in | — |
| #27 | H442 — a cited DOI is not a work identity (#22) | 0116 |
| #28 | H443 — `maintain` run lock, schedulable (#23) | 0117 |
| #29 | H444 — saves removed upstream are recorded (#24) | 0118 |
| #30 | H445 — held document text is searchable, schema 9 (#25) | 0119 |
| #31 | v1 custody boundary hardening (the 2026-10-28 audit) | 0120 |
| #32 | Behavior-preserving distillation of `src/` | — |

**The H442–H445 stack** merged into trunk as `100d194` on 2026-11-10.

**PR #31 went through Codex review** (2026-11-17). `CHANGELOG.md` has eight
lines dated that day: one boundary-gap fix and seven review-fix entries,
so seven Codex review rounds.
Fixes covered file-ownership by on-disk identity,
case-folded scroll and media paths, truncated and gzip responses, byte-exact
scroll comparison, KB tag-page lookup, and typed errors instead of
tracebacks.

**PR #32 is a refactor only.** Shared fetch-adapter tails
(`sources/common.py`, `sources/registry.py`), and distilled CLI, custody
core, query, on-ramp and KB modules. Four follow-up fixes restored exact
legacy behavior: evaluation order, guarded URL construction, byte-identical
registry normalisers, and event-batch ordering.

## Sibling work in flight (at cutoff)

- **iOS companion.** A SwiftUI snapshot reader and capture queue on iOS;
  the Mac remains the capture authority (ADR 0121). It and
  `scrolls export snapshot` are rebased onto #32 in
  `feat/ios-companion-pr`; 525 focused tests passed. Timestamp collision
  and embedded-NUL handling are under review. No PR existed at
  the observed cutoff.
- **Live-custody fixes.** A sibling branch is implementing typed handling
  of an unreadable browser profile and a truthful read-only FTS diagnostic
  in `doctor`, with tests. Not merged at cutoff.
- **Issues.** `gh issue list --state open` returned no issues.

## Verification

| Check | Result |
| --- | --- |
| Build | `uv build` on `8ee86b4`: `scrolls-0.1.0.tar.gz`, then `scrolls-0.1.0-py3-none-any.whl` built from it |
| Suite | `uv run --locked pytest -q` on Python 3.14.0: **4,985 passed**, 1 warning, 169 s |
| CLI output | `status`, `doctor` and `maintain --history --trend` emit JSON by default; `--json` is rejected |
| Remote CI | `ci.yml` push run [47475719135](https://github.com/oojBuffalo/scrolls/actions/runs/47475719135) on `8ee86b4`: success on Ubuntu 3.11, 3.12 and 3.13 |

Python 3.14 is outside the CI matrix. The version in
`pyproject.toml` stays `0.1.0`; nothing was tagged or published.

## The live library (`~/.scrolls`)

### Current audit — read-only, 2026-12-04

| Fact | Value |
| --- | --- |
| Schema | 9 |
| Items | 1,048 rendered, all full fidelity, all unclassified — 566 Wikipedia, 482 X |
| Drift | 732 unchanged, 316 drifted (all Wikipedia), 0 rotted, 0 error, 0 unverified |
| Custody score | 99 |
| Posture | `at_risk` — `custody_integrity`, `source_drift` |
| Works / conflicts | 0 / 0 |
| Duplicate content | 2 groups, 4 items |
| Doctor | Exit 1 — 8 stale Wikipedia scrolls |

**The FTS finding is a sandbox artifact.** Under the write-denied sandbox,
`doctor` also flagged FTS: its integrity check is an SQL `INSERT`, which
fails with `SQLITE_READONLY`. The same external-content FTS5 check on a
writable disposable backup passed.

**`custody_integrity` comes from the 8 stale scrolls**, which drop the
score from 100 to 99. `source_drift` is the 316 drifted articles.

### Recorded history — `maintain --history --trend`

| Recorded (UTC) | Score | Drifted | Posture |
| --- | --- | --- | --- |
| 2026-11-11 09:00 | 100 | 193 | `attention` (`source_drift`) |
| 2026-11-12 09:00 | 100 | 316 | `attention` (`source_drift`) |

The trend reads `regressing` (+123 drifted). Each pass recorded 200
rechecks. These are the only two completed passes on record; the last
recheck is 2026-11-12 09:00:06 UTC. No completed pass or custody event
follows the 2026-11-17 `f3f5ddc` merge.

### Scheduler and collection pulls

From the sibling custody run (`/tmp/scrolls-live-custody-261204.md`):

- **`dev.scrolls.maintain` is failing.** It targets the root checkout at
  `f3f5ddc`, daily at 04:00 local, `--limit 200`. The launchd
  registration reports seven invocations, last exit 1. Retained stderr
  holds seven tracebacks, each a `PermissionError` listing the Chrome
  profile root during X recapture. Causes on dates without a retained
  trace are unknown.
- **Both live collection pulls failed the same way.** X bookmarks and
  Wikipedia reading lists, unbounded, on a private copy: exit 1 during
  browser discovery, also with network access outside the sandbox. No walk
  ran and no account baseline exists.
- **The pulls wrote nothing measurable.** Membership ledger 0/0 before and
  after; the live and post-pull copy databases share one SHA-256; the
  copy's `doctor` reports before and after the pulls match. The copy was
  removed.
- **The Dystonia attachment is a real PDF.** `en-dystonia-4.pdf`, 52,652
  bytes, `%PDF-1.6`. The JPEG observation is not reproduced on this capture.
