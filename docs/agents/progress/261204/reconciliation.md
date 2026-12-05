# Reconciliation — 2026-12-04

**Question this file answers:** did development match the 2026-10-29 plan
(`../261029/plans.md`) and the 2026-10-28 release gates
(`../261028/report.md`)? Judged against `docs/vision.md`, with `report.md`
alongside as the facts.

## Verdict

The code side landed: H442–H445, the v1 hardening and the distillation all
merged, and CI passed on `8ee86b4`. The custody side did not: only two
scheduled passes completed (the last on 2026-11-12), and the live
collection pull never got past the browser.

## The 2026-10-29 after-queue objectives

| Objective | Scope | Outcome |
| --- | --- | --- |
| Merge H442–H445 | PRs #26–#30 into trunk | **Done** — `100d194`, 2026-11-10 |
| `maintain` is scheduled | launchd `dev.scrolls.maintain`, daily 04:00, `--limit 200` | **Partly** — two completed passes (11-11, 11-12); seven retained stderr tracebacks, each a Chrome `PermissionError`; causes on unlogged dates unknown |
| One live collection pull on a copy | `sync --collection` per source on a copied `SCROLLS_HOME` | **Attempted, failed** — both sources exit 1 in browser discovery; no walk |
| Cut the next queue from what those surface | Maintenance rule §5 | **Done here** — no new slot; the surfaced defects are already in a sibling branch |

## Candidate observations from 2026-10-29

| Observation | Then | Now |
| --- | --- | --- |
| Unreadable browser directory crashes `sync` with a raw `PermissionError` | Seen only under the agent sandbox | **Confirmed in production** — it breaks the scheduled pass and both pulls, outside the sandbox too |
| A `.pdf` link serving a JPEG (Dystonia) | Read as an unreadable document | **Not reproduced** — the held file is a valid one-page PDF |
| The first account-scoped walk is a baseline | Nothing to build | **Still true, and no baseline exists yet** — no walk completed |

## 2026-10-28 release gates

| Gate | Then | Now | Proposed 0.1.0 position |
| --- | --- | --- | --- |
| Authorized live integrations — X, Wikipedia reading lists, Keychain | Fixture-tested only | Pulls attempted 12-04, failed before any request | **Experimental** in 0.1.0; fixture-tested, not supported |
| Paid Anthropic classify/KB | Fixture-tested only | Not run | **Optional, unverified live**; billed key required |
| Final remote commit | Hardening uncommitted | Merged (#31, #32); CI success on `8ee86b4`, Ubuntu 3.11–3.13 | **Met for `8ee86b4`**; any later final SHA needs its own successful CI run |
| Version and support statement | Not chosen | `0.1.0` unchanged; proposal in `plans.md` | **Blocking** — Elijah accepts or edits it |
| Platform scope | macOS 3.11–3.13 local, Ubuntu CI | Adds macOS 3.14.0 local (4,985 passed) | macOS + Linux, CPython 3.11–3.13 supported; 3.14 observed only |
| Windows, concurrent writers, power loss | Not exercised | Not exercised | **Unsupported / unclaimed** |

**Past vs current matrix.** The 2026-10-28 matrix is 4,886 passed on
3.11.12, 3.12.10 and 3.13.5 against the uncommitted hardening. The current
evidence is CI on `8ee86b4` (Ubuntu 3.11–3.13) plus one local
interpreter (macOS 3.14.0).

## Deviations and corrections

1. **Scheduled maintenance stopped completing.** No pass is recorded after
   2026-11-12, and retained stderr holds seven Chrome `PermissionError`
   tracebacks. H443's run lock addressed overlapping runs only; it did not
   make an optional browser read non-fatal. **Correction:** the sibling
   branch's typed permission handling, then a re-run of `maintain`.

2. **The scheduler targets an older checkout.** `dev.scrolls.maintain`
   runs the root checkout at `f3f5ddc`, behind trunk by #32.
   **Correction:** Elijah updates it once the sibling fix is on trunk.

3. **The two posture surfaces read differently.** History says
   `attention` at score 100; today's audit says `at_risk` at 99. The
   difference is the 8 stale scrolls (`custody_integrity`) that `doctor`
   reports; they were unrepaired at audit time.

4. **The iOS companion was off trunk;** it is now rebased onto #32 and
   under review. No further correction.

5. **No product-direction correction.** #32 changed no behavior; #31
   tightened raw-capture and ownership guarantees. Vision unchanged.
