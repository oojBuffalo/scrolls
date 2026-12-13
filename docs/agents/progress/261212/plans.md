# Next checks after the local rehearsal

This is a follow-up to the [December 4 plan](https://github.com/oojBuffalo/scrolls/pull/33).
It carries forward the same release gates and leaves the
[autonomous queue](../../autonomous-roadmap.md) unchanged.

## Objectives

1. Verify the push CI run for the combined `work/scrolls-dev` commit.
   The [report](report.md) records the PR checks and the local integration
   run. Review the full diff from `main` before selecting a release SHA.
2. Once Elijah updates the checkout used by launchd, run maintenance
   manually and verify the next completed 04:00 pass in `maintain --history`.
   Tie the evidence to the release candidate.
3. Check both private collections on a copy with the intended accounts.
   A session error leaves the integrations experimental. Record a first
   baseline only after a complete walk.
4. Leave the backed-up live repair, release review, support statement and
   tag to Elijah under the December 4 plan.

## 1, 3 and 7 days

| Horizon | Next evidence |
| --- | --- |
| Day 1 | Reviewed integration diff and push CI for its exact SHA |
| Day 3 | Manual and scheduled maintenance history, collection outcomes on a copy |
| Day 7 | Post-backup live audit and a release decision scoped to the evidence |

Keep scheduled maintenance experimental without a recorded successful
pass on the candidate. The release remains source-only.
