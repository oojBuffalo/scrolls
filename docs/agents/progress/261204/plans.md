# Plans — 2026-12-04

**Question this file answers:** with the 2026-10-29 queue merged and the
release gates reconciled, what comes next?

This file is the operative steer. The roadmap's live queue
(`docs/agents/autonomous-roadmap.md`) stays authoritative for slices.

## Queue state

**The queue remains drained.** No H item is reserved and no open GitHub
issue exists. The two defects this check-in surfaced — an unreadable
Chrome profile crashing `sync --collection` and scheduled `maintain`, and
a false FTS finding from `doctor` on a read-only library — are already
being fixed on a sibling branch, with tests. Do not file or ship duplicate
work for them.

## Logical objectives

1. **Validate the sibling fixes.** Review the typed browser-permission
   handling and the read-only FTS diagnostic and their tests; confirm a
   successful CI push run once they reach trunk.
2. **Re-run maintenance.** Elijah updates the checkout launchd runs; run
   `maintain` once by hand, then confirm one completed 04:00 pass in
   `maintain --history`.
3. **Re-run both private collection pulls** on a copy. Expected: a walk
   and the first account baselines, or a typed no-session result instead
   of a traceback.
4. **Repair the 8 stale scrolls.** `scrolls doctor --fix` on the live
   library, by Elijah, after a backup.
5. **Finish the iOS companion review** (timestamp collision, embedded-NUL
   handling) on `feat/ios-companion-pr`; open its PR once that closes.
6. **Cut v0.1.0** on a reviewed, CI-green trunk SHA, with the statement
   below.

## Proposed 0.1.0 support statement

Claims are bounded to what was measured and what Elijah approves.

- **Supported:** local custody core — capture, verify, drift, export and
  import, bundles, doctor, manual `maintain`, MCP — on macOS and Linux,
  CPython 3.11–3.13. The 39 public source keys passed a live capture on
  2026-10-28.
- **Scheduled `maintain` — gated.** It currently aborts on an unreadable
  Chrome profile. Claim it only if a completed scheduled pass is recorded
  on the release SHA; otherwise list it as experimental.
- **Experimental:** X bookmarks and Wikipedia reading-list collections via
  the browser session, and the macOS Keychain cookie decryption they use.
  Fixture-tested; no live walk has completed.
- **Optional, opt-in, unverified live:** X API via `--auth oauth` and paid
  LLM classify/KB. Both need billed credentials.
- **Not claimed:** Windows, Python 3.14 (local pass only), concurrent
  writers, power-loss recovery.
- **Distribution:** a git tag and GitHub source only. No PyPI or npm
  release is made or implied.

## Release gates — human actions remaining

| Gate | Action for Elijah |
| --- | --- |
| CI on the release SHA | Met for `8ee86b4` ([run 47475719135](https://github.com/oojBuffalo/scrolls/actions/runs/47475719135)); a later SHA needs its own successful push run — the script checks it |
| Review | Accept the trunk diff `main..<SHA>` (665 commits at `8ee86b4`) and supply that SHA |
| Support statement | Accept or edit the statement above; it goes in the tag message |
| Scheduled `maintain` | Decide supported (needs a recorded completed pass) or experimental |
| Live integrations | None if "experimental" stands; otherwise one passing pull per source |
| Tag and push | Run the script below |

## Release script (Elijah only)

Run in a dedicated clean clone, never the launchd root checkout. It runs
in a subshell, so any failed check stops it without closing your shell.
Edit the `-m` lines to match the accepted support statement first.

Export `REVIEWED_SHA` as the full 40-character commit ID you reviewed
before running it; the script has no default. For example, if you
reviewed the check-in candidate:
`export REVIEWED_SHA=8ee86b4a30cba030eaf9b733864a5abcf14bb816`

```bash
# git clone git@github.com:oojBuffalo/scrolls.git scrolls-release && cd scrolls-release
# export REVIEWED_SHA=8ee86b4a30cba030eaf9b733864a5abcf14bb816
bash -c '
set -eu
: "${REVIEWED_SHA:?set REVIEWED_SHA}"
TAG=v0.1.0
BR=work/scrolls-dev
test -z "$(git status --porcelain --untracked-files=all)"
git fetch --no-tags --prune origin \
  "+refs/heads/main:refs/remotes/origin/main" \
  "+refs/heads/$BR:refs/remotes/origin/$BR"
test "$(git rev-parse --verify "refs/remotes/origin/$BR^{commit}")" = "$REVIEWED_SHA"
test "$(gh run list --workflow ci.yml --event push --branch "$BR" \
  --commit "$REVIEWED_SHA" --limit 1 --json conclusion --jq ".[0].conclusion")" = success
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  echo "local tag $TAG exists" >&2; exit 1; fi
rc=0; git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null || rc=$?
test "$rc" -eq 2   # 2 = absent; 0 = tag exists; anything else = lookup error
git switch main
test "$(git rev-parse main)" = "$(git rev-parse refs/remotes/origin/main)"
git merge-base --is-ancestor refs/remotes/origin/main "$REVIEWED_SHA"
git merge --ff-only "$REVIEWED_SHA"
test "$(git rev-parse HEAD)" = "$REVIEWED_SHA"
git tag -a "$TAG" "$REVIEWED_SHA" -m "scrolls 0.1.0" \
  -m "Supported: local custody core on macOS/Linux, CPython 3.11-3.13." \
  -m "Experimental: X and Wikipedia browser collections. Not on PyPI."
git push --atomic origin "refs/heads/main:refs/heads/main" "refs/tags/$TAG:refs/tags/$TAG"
'
```

**If the atomic push is rejected** (main moved or the tag appeared
upstream), the remote is unchanged. Delete only the local tag
(`git tag -d v0.1.0`), discard the clone, and start again after
re-review. Never delete or overwrite an existing remote tag; if `v0.1.0`
exists upstream, choose a new version with Elijah.

## 1/3/7-day plan

- **1 day:** review the sibling fix branch and its tests; Elijah backs up
  and runs `scrolls doctor --fix` on the live library.
- **3 days:** with the fixes on trunk and CI green, update the launchd
  checkout, run `maintain` by hand, see one completed scheduled pass, and
  re-run both collection pulls on a copy.
- **7 days:** decide the support statement and the scheduled-`maintain`
  gate; tag v0.1.0 with the script on the reviewed, CI-green SHA; open the
  iOS companion PR once its review closes.

## Considered and not queued

- **Drift review of the 316 articles.** Wikipedia edits are expected;
  reporting them is the job. Revisit if rotted or error counts appear.
- **The two duplicate-content groups.** Four items, byte-identical,
  unchanged across both passes. Nothing lost.
- **Adding 3.14 to CI.** Cheap, but not a 0.1.0 gate.
