"""Scheduled custody maintenance — the delta layer (roadmap H22/H23/H34).

`scrolls maintain` is the dogfood flow's recurring sibling: one agent-runnable
pass that *audits*, runs a *bounded drift recheck*, *regenerates views*, and
reports a **custody delta** against the previous run. The composition of audit
(`run_doctor`), recheck (`verify`), and regenerate (`compile_kb`) already ships
and lives in `cli._cmd_maintain`; this module owns the one genuinely new piece:
distilling a doctor report into a comparable **custody snapshot** and computing
the delta between this run's snapshot and the last recorded one.

Custody posture (custody-vision §2.4). A snapshot is a *record*, like the
custody ledger — never raw data, always regenerable from a fresh `doctor` run.
It is stored at `root/.maintenance/last-run.json`, dot-prefixed so it is never a
compiled `library/` page and never created by `init`; losing or corrupting it
just means "first run" (no baseline), so the maintenance pass degrades safely.
The snapshot carries only the custody-relevant scalars the delta compares —
score, fidelity tiers, drift posture, recheck coverage, and the stale
enrichment/summary counts — so the diff stays small and the artifact is
human-readable. Recheck coverage (the `{verified, total}` fraction of the
verifiable held set, roadmap H115) rides the snapshot so `maintain --history` /
`--trend` show the monotone-coverage progress the bounded recheck (H55/H83)
drives across runs, not just a point-in-time figure on one report.

The delta is **cross-run** (vs the previous recorded snapshot), not within-run:
the authoritative snapshot is the *post-maintenance* state, so the maintenance
command records fresh drift events and regenerates views first, then audits
once, and that single picture is both reported and recorded for next time. The
delta tolerates a missing baseline (`first_run`) and missing axes (a snapshot
written by an older schema), mirroring the forward-compatible item import
(ADR 0082): unknown keys are ignored, absent counts default to zero.

Alongside `last-run.json` (the single baseline for the next delta), each run
also **appends** its `{recorded_at, snapshot, delta}` record to an append-only
`<root>/.maintenance/log.jsonl` (roadmap H36). The log is the custody *trend*,
not just the last diff: a worker or agent reads the score/drift trajectory over
time from `scrolls maintain --history`. It follows the custody-ledger posture
(custody-vision §2.4) — append, never rewrite — and the same degrade-safely
read posture as the snapshot: a missing log is an empty history (never an
error), and one corrupt line is skipped rather than hiding every good run.

Every pass — the CLI's and the MCP `run_maintenance` act — runs under one
run lock, `<root>/.maintenance/lock` (`maintenance_lock`, ADR 0117), so a
scheduled pass that overruns makes the next one skip rather than overlap.
Reading the history never takes it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from scrolls.custody import (
    FIDELITY_TIERS,
    latest_events,
    parse_since,
    recheck_coverage,
    render_custody_headline,
    weakest_source,
)
from scrolls.doctor import run_doctor
from scrolls.items import (
    ScrollItem,
    archive_integrity_block,
    archived_records,
    content_duplicate_groups,
    get_fidelity,
    list_items,
)
from scrolls.kb import compile_kb
from scrolls.paths import LibraryPaths, get_paths

# The axes a snapshot carries from a doctor report. `score`/`enrichment_stale`/
# `summaries_stale` are scalar; `tiers`/`drift` are count mappings.
_DRIFT_AXES = ("checked", "unverified", "unchanged", "drifted", "rotted", "error")

# Each repairable finding category maps to the one explicit, on-request command
# that closes it — maintain *names* the command, never runs it (custody §2.4:
# `doctor --fix` / `scrolls media` / `classify --stale` / `kb --stale` stay the
# explicit mutations). Ordered so the `suggested` block is deterministic, and
# grouped by command: structural findings `doctor --fix` repairs (duplicate
# items, missing or stale scrolls, an out-of-sync FTS index) share one suggestion. `orphan_scrolls` has no entry:
# doctor never deletes a file it cannot prove it wrote, so there is no on-request
# repair to suggest — the orphan is surfaced (it still bumps `issues`/the exit
# code), never acted on, so maintain points at a command only when one actually
# closes the gap.
_REPAIR_COMMANDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("scrolls doctor --fix", ("duplicates", "missing_scrolls", "stale_scrolls", "fts")),
    ("scrolls media", ("missing_media",)),
    ("scrolls classify --stale", ("enrichment_stale",)),
    ("scrolls kb --stale", ("summaries_stale",)),
)

# The two refresh findings whose command takes a `--source <S>` scope
# (`classify --stale --source` H154, `kb --stale --source` H172). When such a
# finding's stale debt is confined to a *strict subset* of the library's held
# sources, `suggest_repairs` names the minimal scoped act per offending source
# instead of the whole-library sweep (roadmap H181) — consulting the same
# per-source maps the report's `enrichment_by_source`/`summary_by_source` carry.
_SCOPABLE_REFRESH = frozenset({"enrichment_stale", "summaries_stale"})

SNAPSHOT_RELPATH = Path(".maintenance") / "last-run.json"
LOG_RELPATH = Path(".maintenance") / "log.jsonl"
LOCK_RELPATH = Path(".maintenance") / "lock"

# `scrolls maintain --history` with no count prints this many recent runs.
DEFAULT_HISTORY_LIMIT = 10

# The exit code of a pass that skipped because another holds the lock:
# sysexits' EX_TEMPFAIL, "try again later". Distinct from 1 (structural
# issues remain) so a scheduler can tell a skip from a finding (ADR 0117).
EXIT_ALREADY_RUNNING = 75


def snapshot_path(paths: LibraryPaths) -> Path:
    """Where a library's last maintenance snapshot is recorded."""
    return paths.root / SNAPSHOT_RELPATH


def log_path(paths: LibraryPaths) -> Path:
    """Where a library's append-only maintenance run log lives."""
    return paths.root / LOG_RELPATH


def lock_path(paths: LibraryPaths) -> Path:
    """Where a library's maintenance run lock lives."""
    return paths.root / LOCK_RELPATH


class MaintenanceBusy(RuntimeError):
    """Another maintenance pass holds this library's run lock.

    Attributes:
        holder: The running pass's `{pid, started_at}` as it recorded them, or
            None when the lock file could not be read.
    """

    def __init__(self, holder: dict[str, Any] | None) -> None:
        self.holder = holder
        since = f" since {holder['started_at']}" if holder else ""
        super().__init__(f"maintenance already running{since}")


@contextlib.contextmanager
def maintenance_lock(paths: LibraryPaths, *, now: str) -> Iterator[None]:
    """Hold the library's maintenance run lock for one pass (ADR 0117).

    A second pass while one runs is refused, not queued: a scheduled pass
    that overruns its interval makes the next tick skip rather than overlap,
    so two passes never recheck, append, and record a baseline at once. The
    lock is an OS file lock (`flock`) on `.maintenance/lock`, so it dies with
    its holder: a pass killed mid-run leaves the file but not the lock, and
    the next pass runs. The holder writes its `{pid, started_at}` into the
    file so a refused pass can say who holds it.

    Args:
        paths: The library whose maintenance is being run.
        now: This pass's start time, recorded for a refused pass to report.

    Yields:
        None, while the lock is held.

    Raises:
        MaintenanceBusy: Another pass holds the lock.
    """
    path = lock_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            raise MaintenanceBusy(_read_holder(handle.read())) from None
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({"pid": os.getpid(), "started_at": now}))
            handle.flush()
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read_holder(text: str) -> dict[str, Any] | None:
    """The `{pid, started_at}` a lock holder recorded, or None if unreadable."""
    try:
        holder = json.loads(text)
    except ValueError:
        return None
    if not isinstance(holder, dict) or not isinstance(holder.get("started_at"), str):
        return None
    return holder


def custody_snapshot(doctor_report: dict[str, Any]) -> dict[str, Any]:
    """Distil a `run_doctor` report into the comparable custody scalars.

    Reads only the report's custody view, never the structural repair counts —
    maintain reports custody posture, and `doctor` already owns structural drift.

    Includes the recheck `coverage` (`{verified, total}` over the verifiable
    held set, roadmap H113/H115) the audit's drift block carries, so the snapshot
    records *how much* of the library is covered — the monotone-coverage progress
    a bounded recheck (H55/H83) drives, made visible across `--history`/`--trend`,
    not just on a single pass's report (H109). Read defensively (the module's
    degrade-safely posture): a report whose drift block predates H113 reads the
    honest zeroed `{verified: 0, total: 0}`, never a `KeyError`.

    Includes the **at-risk-works count** (`custody.works.at_risk`, roadmap
    H263/H267) — the works no representation safely holds, the consolidation-level
    custody loss the live pass surfaces as the whole `at_risk_works` block (H263). The
    snapshot records only the *scalar* `at_risk` count (the comparable-scalars record
    the delta subtracts; `most_at_risk`'s named work is not a quantity a delta can
    difference, and the live pass already carries it), so `--history`/`--trend` show
    whether *consolidation* health is improving or degrading — the at-risk counterpart
    of recording recheck `coverage`. Read defensively like the rest: a report without a
    `works` block (an older schema), or one a `--source` pass left `status: "skipped"`
    (a scoped item set fragments works → `at_risk: 0`), reads the honest `0`, never a
    `KeyError`. Only the **fully-unscoped** persisting pass records the snapshot
    (`run_maintain`), so a recorded `at_risk` is always the whole-library count.

    Includes the **unresolved import-conflict count** (`custody.conflicts.items`,
    roadmap H275/H279) — the held items whose latest import-conflict still disagrees
    with the held copy (`unresolved_conflicts`, the resolution-aware predicate). This
    is the JSON-`status` counterpart of the readable `_Conflicts:_` briefing line
    (H277): `scrolls status` renders no readable conflict line, so it carries the
    machine scalar instead, beside `drift`/`at_risk`. Folds the same audit view
    `doctor`'s `custody.conflicts` reports — a **pure read of the report `run_doctor`
    already produced** (no extra ledger query), so the `status` scalar converges
    field-for-field with `doctor`'s `custody.conflicts.items` by construction. Unlike
    the whole-library-only `at_risk`, it **scopes by source for free** (a held item
    owns a source, so a `--source` audit narrows the conflict fold — `custody.drift`'s
    source-attributable posture, not `custody.works`'s cross-source one). Read
    defensively like the rest: a report predating H275 (no `conflicts` block) reads the
    honest `0`, never a `KeyError`. The cross-run `delta`/`--trend` treatment of this
    scalar (the `at_risk` → H267/H268 analogue) ships in H283: `compute_delta` subtracts
    it (`delta["conflicts"]`), `compute_trend` differences it (`conflicts_change`), and
    `conflicts_headline` renders the readable `maintain`/trend `_Conflicts:_` line.

    Includes the **archive-integrity mismatch count** (`custody.archive.mismatched`,
    roadmap H293/H298) — the archived priors whose advertised `prior_hash` no longer
    equals their snapshot body's `content_hash` (a corrupt/laundered recovery row a
    bad import or hand-edited bundle could land). This is the JSON-`status`
    counterpart of the readable `_Archive:_` `maintain` line (H298): `scrolls status`
    renders no readable archive line, so it carries the machine scalar
    (`archive_mismatched`) instead, beside `conflicts`/`at_risk`. Folds the same audit
    view `doctor`'s `custody.archive` reports — a **pure read of the report
    `run_doctor` already produced** (no extra archive query), so the `status` scalar
    converges with `doctor`'s `custody.archive.mismatched` and the `maintain` headline
    by construction. Unlike the source-attributable `conflicts`, the archive is a
    single **whole-library** recovery store (not source-owned), so a `--source` audit
    leaves it `status: "skipped"` (`_check_archive_integrity` runs only unscoped) and
    the scalar reads the honest `0` — the same skipped→0 the whole-library-only
    `at_risk` carries. Read defensively like the rest: a report predating H293 (no
    `archive` block) reads the honest `0`, never a `KeyError`.

    Includes the **content-duplicate redundancy scalars** (`content_duplicate_groups`
    / `content_duplicate_items`, roadmap H327) — the count of byte-identical holding
    groups (`custody.content_duplicates.total_groups`) and their member total
    (`.total_items`): held items sharing a non-null `content_hash` across different ids
    (H325). These are the JSON-`status` counterpart of the readable `_Duplicates:_`
    `maintain` line, the `archive_mismatched` precedent — `status` carries the machine
    scalars where `maintain` renders the line. A **pure read** of the report `run_doctor`
    already produced (no extra query), so they converge with `doctor`'s
    `custody.content_duplicates` and the `maintain` headline by construction. A
    content group spans sources, so like the whole-library-only `at_risk` a `--source`
    audit leaves the block `status: "skipped"` and these read the honest `0`. Read
    defensively: a report predating H325 (no `content_duplicates` block) reads `0`.

    Includes the **whole-library posture verdict** (`custody.posture`, roadmap
    H369/H370) — `doctor`'s one-field distillation of the custody sub-blocks into a
    `sound`/`attention`/`at_risk` band plus the contributing `reasons` (custody-vision
    §3.1). This is the JSON-`status` counterpart of the readable `_Posture:_` `maintain`
    line (the `archive_mismatched` precedent — `status` carries the machine value where
    `maintain` renders the line), carried **whole** (the `{verdict, reasons}` dict, not a
    bare scalar) so `status.custody.posture` is field-for-field equal to
    `doctor.custody.posture`. A **pure read** of the report `run_doctor` already produced
    (`_assess_custody_posture` folds the same sub-blocks, no extra query), so the two
    converge with the `maintain` headline by construction. Scope-honest like the verdict
    itself: a `--source` audit's posture reflects only the source-attributable axes (the
    whole-library alarms skip), exactly as the underlying fold reports. Read defensively:
    a report predating H369 (no `posture` block) folds to the honest skeleton default
    ``{"verdict": "sound", "reasons": []}`` (an empty/uncomputed posture is healthy, the
    `run_doctor` skeleton contract), never a `KeyError`.
    """
    custody = doctor_report["custody"]
    drift = custody["drift"]
    posture = custody.get("posture", {"verdict": "sound", "reasons": []})
    return {
        "score": custody["score"],
        "tiers": dict(custody["tiers"]),
        "drift": {axis: drift[axis] for axis in _DRIFT_AXES},
        "coverage": dict(drift.get("coverage", {"verified": 0, "total": 0})),
        "enrichment_stale": custody["enrichment"]["stale"],
        "summaries_stale": custody["summaries"]["stale"],
        "at_risk": custody.get("works", {}).get("at_risk", 0),
        "conflicts": custody.get("conflicts", {}).get("items", 0),
        "archive_mismatched": custody.get("archive", {}).get("mismatched", 0),
        # the content-identity redundancy scalars (roadmap H327): the count of
        # byte-identical holding groups (`custody.content_duplicates.total_groups`)
        # and their member total (`.total_items`) — the JSON-`status` counterpart of
        # the readable `_Duplicates:_` `maintain` line (the archive scalar precedent,
        # H298: `status` renders no readable duplicates line, so it carries the
        # machine scalars instead, beside `archive_mismatched`/`conflicts`/`at_risk`).
        # A pure read of the report `run_doctor` already produced (no extra query), so
        # the scalars converge with `doctor`'s `custody.content_duplicates` and the
        # `maintain` headline by construction. Like the whole-library-only `at_risk`,
        # a `--source` audit leaves the block `status: "skipped"` and these read the
        # honest 0 — a content group spans sources, so a scoped item set fragments it
        # below the 2-id floor (H325). Read defensively: a report predating H325 (no
        # `content_duplicates` block) reads 0, never a `KeyError`.
        "content_duplicate_groups": custody.get("content_duplicates", {}).get(
            "total_groups", 0
        ),
        "content_duplicate_items": custody.get("content_duplicates", {}).get(
            "total_items", 0
        ),
        # the whole-library posture verdict (roadmap H369/H370): `doctor`'s
        # `custody.posture` one-field distillation (sound/attention/at_risk + the
        # contributing reasons) — the JSON-`status` counterpart of the readable
        # `_Posture:_` `maintain` line (the `archive_mismatched` precedent: `status`
        # carries the machine value, `maintain` renders the line). Carried *whole* (a
        # fresh `{verdict, reasons}` copy, not a bare scalar) so `status.custody.posture`
        # is field-for-field equal to `doctor.custody.posture`. A pure read of the report
        # `run_doctor` already produced (`_assess_custody_posture`, no extra query), so
        # the two converge with the headline by construction. Read defensively: a report
        # predating H369 folds to the honest `sound`/empty skeleton, never a `KeyError`.
        "posture": {
            "verdict": posture.get("verdict", "sound"),
            "reasons": list(posture.get("reasons", [])),
        },
    }


# The custody snapshot's `drift` carries doctor's vocabulary
# (`checked`/`unchanged`/…); the shared headline renderer wants drift *postures*
# (`verified`/…). The one documented mapping is `verified ≡ unchanged`; the rest
# carry over by name. `checked` is the verdict *total*, not a posture, so it is
# not rendered (it is `unchanged + drifted + rotted + error`).
_SNAPSHOT_POSTURE_AXES = ("unverified", "drifted", "rotted", "error")


def snapshot_headline(snapshot: dict[str, Any]) -> str:
    """The one-line ``_Custody: …_`` headline for a recorded custody snapshot (H103).

    Every scope custody surface carries the shared `custody.custody_headline` —
    `status` (H38), the bundle briefing (H45), the `context` bundle (H47), the
    compiled `library/` pages (H95/H96) — *except* the scheduled worker's own
    primary report. `scrolls maintain` records the custody snapshot (score /
    fidelity tiers / drift posture counts) but rendered no one-line headline; this
    renders it, so the unattended worker's JSON log reads the same one-line custody
    picture the Markdown surfaces emit, without parsing the raw counts.

    Rendered from the **snapshot** the run records (not items + a fresh ledger
    read), so it converges by construction with the `custody` block it sits beside
    *and* the live pass and the `--history`/`--trend` reads share one renderer —
    a recorded snapshot has only the counts, not the items. The snapshot's `drift`
    uses doctor's vocabulary, mapped into postures by the documented
    ``verified ≡ unchanged`` rule (the rest by name; `checked` is not a posture and
    is not shown). `n` (the held total) is the tier sum — every scroll contributes
    exactly one fidelity tier — so it equals `custody_headline`'s `len(items)`. A
    snapshot missing an axis (an older schema, or no library — `score: None`,
    all-zero tiers) reads zero, the honest ``_Custody: 0 scroll(s)._``.
    """
    tiers = snapshot.get("tiers", {})
    drift = snapshot.get("drift", {})
    postures = {"verified": drift.get("unchanged", 0)}
    postures.update((axis, drift.get(axis, 0)) for axis in _SNAPSHOT_POSTURE_AXES)
    return render_custody_headline(sum(tiers.values()), tiers, postures)


def _with_movement(base: str, change: int | None, span: str) -> str:
    """Close an italic headline `base` with its movement clause (ADR 0082).

    Args:
        base: The headline text up to, but excluding, the closing ``._``.
        change: Signed movement against a baseline, or ``None`` for no baseline.
        span: What the movement is measured against (e.g. ``since last run``).

    Returns:
        ``{base}._`` when there is no baseline, else ``{base} (▲N|▼N|no change
        {span})._``.
    """
    if change is None:
        return f"{base}._"
    if change > 0:
        clause = f"▲{change} {span}"
    elif change < 0:
        clause = f"▼{abs(change)} {span}"
    else:
        clause = f"no change {span}"
    return f"{base} ({clause})._"


def at_risk_headline(
    count: int, change: int | None, *, span: str = "since last run"
) -> str:
    """The readable at-risk-works ``_At-risk works:_`` line (roadmap H268).

    The *consolidation-loss* counterpart of the `snapshot_headline` custody line
    (H103/H142) and the per-source readable `_Attention:_` line (H159): one line
    distilling the at-risk-works **scalar** H267 records (the works no
    representation safely holds) plus its signed movement, so a human skimming the
    `maintain` report or the `--trend` summary reads the consolidation-loss trend
    without parsing the delta JSON:

        ``_At-risk works: 4 (▲2 since last run)._``

    `count` is the current at-risk-works count — the snapshot's `at_risk` scalar
    for the report, the window's last snapshot for the trend. `change` is its
    signed movement — the delta's `at_risk.change` for the report, the trend's
    `at_risk_change` for the window: ``▲`` is a **rise** (more works lost their
    last safe copy — worse), ``▼`` a **fall** (a recapture restored one — better),
    and a `0` change reads the explicit ``no change`` (a baseline exists, nothing
    moved). `span` names what the change is measured against — ``since last run``
    for the report's cross-run delta, ``over N runs`` for the trend's window.

    Degrade-safe (ADR 0082): a `change` of ``None`` — a first run, a scoped
    non-persisting pass (`delta` ``None``, H165/H255), or a <2-run trend with no
    trajectory — drops the change clause entirely, the bare ``_At-risk works: N._``,
    *exactly* when there is no baseline to difference against (the same first-run /
    missing-axis honesty the snapshot/delta carry).
    """
    return _with_movement(f"_At-risk works: {count}", change, span)


def conflicts_headline(
    count: int, change: int | None, *, span: str = "since last run"
) -> str:
    """The readable unresolved-import-conflict ``_Conflicts:_`` line (roadmap H283).

    The *conflict-over-time* twin of `at_risk_headline` (H268), closing H279's
    deferred conflict-trend leg: H279 put the unresolved-conflict **scalar** on the
    `status`/snapshot custody picture but never *differenced* it, so the cross-run
    movement was recorded yet invisible. This distils that scalar plus its signed
    movement into one line a human skims, exactly as `at_risk_headline` does for the
    consolidation-loss count:

        ``_Conflicts: 3 (▲2 since last run)._``

    `count` is the current unresolved-import-conflict count — the snapshot's
    `conflicts` scalar (`custody.conflicts.items`, the held items whose latest import
    conflict still disagrees with the held copy, H275/H279) for the report, the
    window's last snapshot for the trend. `change` is its signed movement — the
    delta's `conflicts.change` for the report, the trend's `conflicts_change` for the
    window: ``▲`` a **rise** (more held items carry an unresolved peer divergence —
    worse), ``▼`` a **fall** (a `reconcile`/accept-incoming resolution cleared one —
    better), and a `0` change the explicit ``no change`` (a baseline exists, nothing
    moved). `span` names what the change is measured against — ``since last run`` for
    the report's cross-run delta, ``over N runs`` for the trend's window.

    This is the *peer-divergence* counterpart of the at-risk *consolidation-loss*
    line; like the briefing `_Conflicts:_` line (H277) it counts unresolved import
    conflicts, but where that names a point-in-time total this embeds the cross-run
    movement (the run-position-dependent shape `at_risk_headline` carries).

    Degrade-safe (ADR 0082): a `change` of ``None`` — a first run, a scoped
    non-persisting pass (`delta` ``None``, H165/H255), or a <2-run trend with no
    trajectory — drops the change clause entirely, the bare ``_Conflicts: N._``,
    *exactly* when there is no baseline to difference against (the same first-run /
    missing-axis honesty the snapshot/delta carry).
    """
    return _with_movement(f"_Conflicts: {count}", change, span)


def archive_integrity_headline(
    archive: dict[str, Any], change: int | None = None, *, span: str = "since last run"
) -> str | None:
    """The readable archive-integrity ``_Archive:_`` line (roadmap H298/H299).

    The readable surfacing of `doctor`'s `custody.archive` integrity check (H293):
    every archived prior's advertised ``prior_hash`` — the fingerprint `archive
    list`/`archive restore --hash` key on — must equal its model-complete
    ``snapshot`` body's own ``content_hash``. They agree at archival time by
    construction, but the archive *travels* (`export/import archive`, the portable
    `--with-archive` bundle), so a corrupt/hand-edited stream or a bad `import
    archive` could land a row where they diverge — a custody-honesty bug invisible
    until restore (`archive restore --hash <prior_hash>` would silently adopt
    content with a *different* hash than advertised).

    H293 put that check on the JSON read surfaces (`doctor`, MCP
    `get_library_health`), but `maintain`'s readable custody summary — which already
    folds score/tiers/drift/`conflicts_headline`/`at_risk_works` — was *blind* to it,
    so the scheduled maintenance pass an operator skims reported a conflict but never
    a tampered/laundered backup. This is the `conflicts_headline` (H283) /
    `_Conflicts:_` briefing (H277) sibling on the archive axis:

        ``_Archive: 2 prior(s) fail integrity (prior_hash ≠ snapshot)._``

    `archive` is `doctor`'s `custody.archive` block (``{status, checked, mismatched,
    events}``). The count is its ``mismatched`` — the same number `doctor`'s JSON
    block and the `status` `archive_mismatched` scalar (H298) carry, so the three
    surfaces converge by construction.

    **The cross-run movement clause (H299).** `change` is the signed first→last
    movement in the mismatch count — the delta's ``archive_mismatched.change`` for
    the report, the trend's ``archive_mismatched_change`` for the window: ``▲`` a
    **rise** (new corruption landed — a bad `import archive` / a hand-edited
    `--with-archive` bundle, worse), ``▼`` a **fall** (a prior was re-imported clean
    or the backup rebuilt — better), and a `0` change the explicit ``no change`` (the
    corruption persists, unrepaired). `span` names what it is measured against —
    ``since last run`` for the report's delta, ``over N runs`` for the trend's
    window. A ``change`` of ``None`` — a first run, a scoped non-persisting pass, or a
    <2-run trend — drops the clause, the bare H298 point-in-time line.

    **Omitted entirely** (returns ``None``, never a fabricated ``_Archive: 0 …_``)
    when there is nothing to flag — a *steady-clean* store (``mismatched == 0`` with
    no fall to report) *or* a skipped audit (``status != "ok"``: a `--source`
    `maintain` pass, which leaves the archive block at its `status: "skipped"` default
    since the whole-library-only `_check_archive_integrity` never ran, or a
    pre-H293/uninitialized report — the skip dominates any movement, since a skipped
    audit makes no claim). This keeps the H277 `_Conflicts:_`/`_Attention:_`
    omit-when-clean briefing posture rather than the always-rendered
    `conflicts_headline`: a tampered backup is the exception worth a line, a clean
    store is the silent norm. **The one exception (H299): a *repaired* backup** — the
    count just fell *to* zero (``mismatched == 0`` with ``change < 0``) — still
    renders, because a fix is the direction worth surfacing, not silently swallowing
    (the roadmap's "a repaired backup"); a steady-zero store stays omitted. The
    `maintain` report and the `--trend` envelope carry the key with this ``None`` when
    omitted (the `attention`-precedent stable shape).
    """
    if archive.get("status") != "ok":
        return None
    mismatched = archive.get("mismatched", 0)
    # The omit-when-clean briefing posture (H298), trend-aware (H299): the steady-clean
    # norm stays silent, but a *fall to zero* (a repaired backup) is the one clean state
    # still worth a line — surface the fix, never a fabricated steady `_Archive: 0 …_`.
    if mismatched <= 0 and not (change is not None and change < 0):
        return None
    base = f"_Archive: {mismatched} prior(s) fail integrity (prior_hash ≠ snapshot)"
    return _with_movement(base, change, span)


def duplicates_headline(
    content_duplicates: dict[str, Any],
    change: int | None = None,
    *,
    span: str = "since last run",
) -> str | None:
    """The readable content-duplicate ``_Duplicates:_`` line (roadmap H327/H330).

    The readable surfacing of `doctor`'s `custody.content_duplicates` redundancy
    report (H325) for the scheduled `maintain` pass an operator skims: held items
    sharing a non-null ``content_hash`` across *different* ids — the same bytes
    saved from two URLs, a mirror, a cross-post, or one work captured by two source
    adapters (a genuinely new custody *shape*, custody-vision §2.7, distinct from
    the URL-spelling auto-mergeable dupes and from canonical DOI works). H325 put
    the fold on the JSON read surfaces (`doctor`, MCP `get_library_health`) but
    `maintain`'s readable custody summary — which already folds
    score/tiers/drift/`conflicts_headline`/`archive_integrity_headline`/`at_risk_works`
    — was *blind* to it. This is the `archive_integrity_headline` (H298) sibling on
    the content-identity axis:

        ``_Duplicates: 2 group(s) of byte-identical content (5 item(s))._``

    `content_duplicates` is `doctor`'s `custody.content_duplicates` block
    (``{status, groups, total_groups, total_items}``). The counts are its
    ``total_groups`` (N, the redundancy clusters) and ``total_items`` (M, every
    member across them, H325/H326) — the same numbers `doctor`'s JSON block carries
    and the `status` `content_duplicate_groups`/`content_duplicate_items` scalars the
    snapshot carries (H327), so the three surfaces converge by construction.

    **Omitted entirely** (returns ``None``, never a fabricated ``_Duplicates: 0 …_``)
    when there is nothing to flag — a library with no byte-identical holdings
    (``total_groups == 0``) *or* a skipped audit (``status != "ok"``: a `--source`
    `maintain` pass leaves the block at its `status: "skipped"` default, since the
    whole-library-only `_check_content_duplicates` never ran — a content group spans
    sources, so a scoped item set fragments it below the 2-id floor, H325 — or a
    pre-H325/uninitialized report). This keeps the
    `archive_integrity_headline`/`_Conflicts:_` omit-when-clean briefing posture: a
    redundancy worth a glance is the exception worth a line, no duplicates is the
    silent norm.

    **The cross-run movement clause (H330).** `change` is the signed first→last
    movement in the *group* count — the delta's ``content_duplicate_groups.change``
    for the report, the trend's ``content_duplicates_change`` for the window: ``▲``
    **new** redundancy (a fresh byte-identical pair landed), ``▼`` **pruned** copies
    (an operator deleted a duplicate), and a `0` change the explicit ``no change``.
    `span` names what it is measured against — ``since last run`` for the report's
    delta, ``over N runs`` for the trend's window. A ``change`` of ``None`` — a first
    run, a scoped non-persisting pass, or a <2-run trend — drops the clause, the bare
    H327 point-in-time line.

    **The one documented divergence from the archive trend precedent (H330): the
    omit-when-clean stays *unconditional*.** `archive_integrity_headline` keeps a
    fall-to-zero "repaired backup" line (H299) because a fixed backup is a direction
    worth surfacing; content duplicates have no such exception. They are
    **report-only, never a defect** — holding two faithful copies is a redundancy
    fact an operator may *want*, and there is no `--fix` merge that "repairs" them
    (raw is sacred; the no-fabricated-act discipline, H325). A count that fell *to*
    zero is just an operator pruning a copy, not a fix, so the ``▲``/``▼`` clause is
    shown only while ``total_groups > 0``; both the steady-clean and the fallen-clean
    states stay silently omitted regardless of ``change``.
    """
    if content_duplicates.get("status") != "ok":
        return None
    total_groups = content_duplicates.get("total_groups", 0)
    # Unconditional omit-when-clean (H330): unlike `archive_integrity_headline`'s
    # fall-to-zero exception, a zero group count is ALWAYS omitted — a fall to zero is
    # an operator pruning a copy, not a defect being repaired, so there is no clean
    # state worth a line (the one documented divergence from the archive precedent).
    if total_groups <= 0:
        return None
    total_items = content_duplicates.get("total_items", 0)
    base = (
        f"_Duplicates: {total_groups} group(s) of byte-identical content "
        f"({total_items} item(s))"
    )
    return _with_movement(base, change, span)


def posture_headline(
    verdict: str,
    reasons: list[str],
    before: str | None = None,
    *,
    span: str = "since last run",
) -> str:
    """The readable whole-library posture ``_Posture:_`` line (roadmap H370/H372).

    The readable surfacing of `doctor`'s `custody.posture` verdict (H369) for the
    scheduled `maintain` pass an operator skims: the one line distilling the custody
    sub-blocks into a ``sound``/``attention``/``at_risk`` band plus its contributing
    reasons (custody-vision §3.1), so the operator reads *"is the library in good
    custody?"* in one glance instead of cross-referencing the score / tiers / drift /
    `_Conflicts:_` / `_Archive:_` / `_Duplicates:_` lines beside it:

        ``_Posture: at_risk (custody_integrity, source_drift)._``

    `verdict` is the worst band any custody axis fires and `reasons` lists **every**
    contributor in `doctor`'s fixed severity order (hard before soft) — the same two
    fields `doctor`'s `custody.posture` block carries and the `status`
    `custody.posture` scalar (H370) reads, so the three surfaces converge by
    construction. The reasons render as a comma-joined parenthetical; a verdict with
    **no** reasons drops the clause entirely (the bare ``_Posture: <verdict>._``),
    never a fabricated empty ``(…)``.

    **The cross-run movement clause (roadmap H372).** `before` is the prior
    **verdict band** the run is differenced against — the last run's verdict for the
    report's cross-run delta, the window's first verdict for the trend. When given, a
    movement clause follows the reasons parenthetical naming the band transition, the
    at_risk/conflicts trend precedent (H268/H283) on the categorical posture axis:

        ``_Posture: at_risk (at_risk_works, source_drift) (sound → at_risk since last run)._``

    The clause tracks the **band**, not the reasons set — a same-band reasons change is
    not a posture movement (the count-scalar precedent moves only the headline figure);
    a steady band reads the explicit ``(no change {span})``, and a recovery to ``sound``
    reads ``(at_risk → sound {span})``. `span` names what the movement is measured
    against — ``since last run`` for the report's cross-run delta, ``over N runs`` for
    the trend's window (the at_risk/conflicts span precedent). ``before`` of ``None`` —
    a first run, a scoped non-persisting pass (`delta` ``None``), a <2-run trend, or a
    point-in-time briefing (H371) — drops the movement clause entirely, the bare H370
    point-in-time line, *exactly* when there is no prior band to difference against.

    **The deliberate divergence from the omit-when-clean siblings**
    (`archive_integrity_headline` H298, `duplicates_headline` H327): this line is
    rendered **always**, including the clean ``sound`` verdict. Those siblings name a
    *specific defect* (a tampered backup, a redundant holding) whose absence is the
    silent norm; this line names the *whole-library* custody verdict, and the one line
    that says "all clear" has briefing value — an operator skimming the report wants to
    see custody is sound, not infer it from the absence of the other lines. So unlike
    every other `maintain` headline, `posture_headline` never returns ``None`` (the
    roadmap's resolved "render it always").

    A pure renderer over the verdict + reasons + prior band (no audit, no ledger read) —
    the live pass folds `doctor`'s `custody.posture` block once and threads its two
    fields here, so the rendered line and the `doctor`/`status` JSON verdict can never
    disagree.
    """
    line = f"_Posture: {verdict}"
    if reasons:
        line += f" ({', '.join(reasons)})"
    if before is not None:
        if before == verdict:
            line += f" (no change {span})"
        else:
            line += f" ({before} → {verdict} {span})"
    return f"{line}._"


def render_posture(db_path: Path) -> list[str]:
    """The readable whole-library ``_Posture:_`` line for a shareable briefing —
    the shared fold every briefing surface reads (roadmap H371).

    Audits the library once (`run_doctor`, read-only — the briefing never repairs)
    and renders its `custody.posture` verdict (H369) via the *same*
    `posture_headline` the scheduled `maintain` summary uses (H370) — so the
    shareable `export bundle`, the agent `context` briefing, the `maintain` line,
    `scrolls status`, and `doctor`'s `custody.posture` JSON audit all name the same
    verdict by construction (the H373 cross-surface convergence, extended to the
    briefings). One fold, one renderer — a recipient skimming the bundle reads the
    same custody verdict the exporter's `doctor` does.

    **The deliberate divergence from the in-scope `_Conflicts:_`/`_Archive:_`/
    `_Duplicates:_` siblings** (H277/H319/H331, which fold over the briefing's own
    item scope): this line names the **whole-library** verdict, not an in-scope one.
    Posture is a *library-level* fact (H369: the seven custody blocks distilled into
    one "is the library in good custody?" read; there is no per-arbitrary-scope
    posture fold), so the line carries the custody verdict of the library the slice
    was shared *from* — exporter-side provenance, like the briefing prose's "how this
    slice looked when shared" and the export timestamp. It is the briefing analogue
    of the whole-library `_Archive:_`/`_Duplicates:_` lines the compiled landing
    `library/index.md` carries (H321/H334), not of the in-scope bundle lines.

    **Rendered always** — including the clean ``sound`` verdict (the H370 resolve):
    unlike the omit-when-clean siblings this names the whole-library verdict, and the
    one line that says "all clear" has briefing value (a recipient wants to see
    custody is sound, not infer it from the absence of the other lines). So this
    returns ``[line, ""]`` unconditionally, never ``[]`` — the documented divergence
    from `render_archive_integrity`/`render_content_duplicates`.

    The audit is whole-library (`run_doctor` with no `--source`), so the briefing's
    own scope facets do not narrow it — the verdict converges with unscoped `doctor`/
    `status`/`maintain`. A missing/uninitialized library audits to the honest
    skeleton ``sound`` (the `run_doctor`/`_assess_custody_posture` contract); the
    library root is `db_path.parent` (`get_paths`'s single layout source).
    """
    report = run_doctor(get_paths(db_path.parent))
    posture = report["custody"].get("posture", {"verdict": "sound", "reasons": []})
    return [posture_headline(posture.get("verdict", "sound"), posture.get("reasons", [])), ""]


def render_archive_integrity(
    db_path: Path, item_ids: list[str] | None
) -> list[str]:
    """The readable ``_Archive:_`` line for any corrupt prior — the shared fold every
    readable archive-integrity surface reads (roadmap H319/H320/H321).

    Folds the *single divergence-truth source* `archive_integrity_block` over the
    scoped ``archived_records`` and renders it via the *same*
    `archive_integrity_headline` the scheduled `maintain` summary uses — so the
    shareable `export bundle` (H319), the agent `context` briefing (H320), and the
    compiled landing `library/index.md` (H321) emit a byte-identical line that
    converges with `doctor`'s `custody.archive` JSON audit for the same record set by
    construction (a reader skimming any of them sees the same recovery-store
    corruption the JSON read does).

    ``item_ids`` chooses the audit scope:

    - a **list of ids** — the briefing's in-scope item set (the bundle/context
      scope, the ``_Conflicts:_`` precedent);
    - ``None`` — the **whole-library** store (``archived_records``'s default), the
      view a compiled landing page takes (H321: a single non-source-attributable
      recovery store, like `doctor`'s archive audit and the at-risk-works
      ``index.md`` line — *not* in-scope);
    - an **empty list** — the honest empty audit (the in-scope-of-nothing scope
      reads no store), distinguished from ``None`` so an empty *scope* never reads
      the whole-library store.

    Returns ``[line, ""]`` so the caller appends it directly, or ``[]`` on honest
    absence — a clean, empty, or whole-clean store — like the sibling divergence
    lines (the omit-when-clean briefing posture, §2.4).
    """
    if item_ids is not None and not item_ids:
        return []  # an empty *scope* reads no store — never the whole-library default
    line = archive_integrity_headline(
        archive_integrity_block(archived_records(db_path, item_ids))
    )
    return [line, ""] if line else []


def render_content_duplicates(
    items: list[ScrollItem] | None, db_path: Path | None = None
) -> list[str]:
    """The readable ``_Duplicates:_`` line for byte-identical holdings — the shared
    content-identity renderer (roadmap H331, whole-library generalization H334).

    Folds the *single divergence-truth source* `content_duplicate_groups` (H325) over the
    chosen item set and renders it via the *same* `duplicates_headline` the scheduled
    `maintain` summary uses — **point-in-time, no trend clause** (`change` defaults to
    ``None``: a briefing/landing page carries no cross-run delta, the
    `render_archive_integrity` posture) — so the shareable `export bundle` (H319's
    `_Archive:_`-briefing analogue on the content-identity axis), the agent `context`
    briefing, and the compiled landing `library/index.md` (H334) emit a byte-identical
    line that converges with `doctor`'s `custody.content_duplicates` JSON audit and the
    `maintain` headline for the same item set by construction. The
    `render_archive_integrity`/`render_at_risk_works` sibling on the content-identity axis
    (one fold, one renderer).

    ``items`` chooses the audit scope (the `render_archive_integrity` H321 precedent):

    - a **list of items** — the briefing's in-scope set (the bundle/context scope, the
      ``_Conflicts:_``/``_Archive:_`` precedent), so a content group split across the
      scope boundary reads only its in-scope members — a redundancy fact about the
      holdings the briefing actually carries, not the whole library (a documented scope
      divergence, like `doctor`'s whole-library-only `--source` skip). The caller passes
      the **uncollapsed** matched set (bundle's gathered `items`, `context`'s
      `scope_items`): content identity is a *relational* fact across distinct ids — two
      byte-identical representations of one work (a preprint mirrored into its DOI
      capture, the H329 case) are a content duplicate, but a work-collapse folds them
      into one canonical id and hides the group, so this patterns with
      `render_at_risk_works` (uncollapsed), not with the per-item
      `_Conflicts:_`/`_Archive:_` lines (collapsed);
    - ``None`` — the **whole-library** holdings (``list_items(db_path)``, exactly the set
      `doctor`'s `custody.content_duplicates` folds), the view the compiled landing
      `index.md` takes (H334: a content group spans sources, so the alarm is
      non-source-attributable and whole-library, like the archive/at-risk `index.md`
      lines — *not* in-scope); needs ``db_path``;
    - an **empty list** — the honest in-scope-of-nothing audit (no holdings, no groups),
      distinguished from ``None`` so an empty *scope* never loads the whole library.

    Returns ``[line, ""]`` so the caller appends it directly, or ``[]`` on honest
    absence — a scope with no byte-identical holdings — like the sibling divergence lines
    (the omit-when-clean briefing posture, §2.4). `duplicates_headline` itself omits the
    line whenever ``total_groups == 0`` (H327/H330), so an empty/clean/unique scope is the
    silent norm with no fabricated ``_Duplicates: 0 …_``.
    """
    if items is None:
        if db_path is None:
            raise ValueError(
                "render_content_duplicates(None) needs a db_path for the "
                "whole-library fold"
            )
        items = list_items(db_path)
    line = duplicates_headline(content_duplicate_groups(items))
    return [line, ""] if line else []


def _finding_present(report: dict[str, Any], category: str) -> bool:
    """Whether a doctor report carries this repairable finding category.

    Read directly from the *full* report `run_doctor` returns (not the distilled
    snapshot, which drops the structural findings): a non-empty findings list, an
    out-of-sync FTS index, or a non-zero stale enrichment/summary count.
    """
    if category == "fts":
        # `in_sync` is None when the check was skipped/unsupported — only a
        # definite False is the repairable "out of sync" finding `doctor --fix`
        # rebuilds, not an absent or indeterminate one.
        return report.get("fts", {}).get("in_sync") is False
    if category == "enrichment_stale":
        return report.get("custody", {}).get("enrichment", {}).get("stale", 0) > 0
    if category == "summaries_stale":
        return report.get("custody", {}).get("summaries", {}).get("stale", 0) > 0
    return bool(report.get(category))  # duplicates / missing_scrolls / missing_media


def suggest_repairs(
    report: dict[str, Any], source: str | None = None
) -> list[dict[str, Any]]:
    """Name the explicit on-request command that closes each finding (roadmap H40).

    maintain audits and reports but never repairs (custody §2.4); this turns the
    audit's findings into *actionable guidance* — for each repairable category in
    the report, the explicit command an operator or agent runs to close it. The
    structural fixes `doctor --fix` performs are grouped into one suggestion;
    missing media (`scrolls media`), stale classifications (`classify --stale`),
    and stale summaries (`kb --stale`) are each their own.

    Suggested **by category, never by the aggregate `issues` count**: an orphan
    scroll bumps `issues` (and the exit code) but has no on-request repair, so it
    yields no suggestion — maintain never points at a command that would not
    actually close the gap. A clean report yields the honest empty list (G1).

    Each entry is ``{command, addresses}`` where `addresses` lists exactly the
    finding categories present that the command closes, in a fixed order.

    The two enrichment-axis refreshes (`classify --stale`, `kb --stale`) are
    further **source-scoped** when their debt is confined (roadmap H181): if the
    stale items/summaries sit in a strict subset of the library's held sources, the
    suggestion becomes one ``--source <S>`` command per offending source — the
    minimal act, never re-running the clean sources — instead of the whole-library
    sweep. See `_scoped_refresh`.

    `source` is the scope a `maintain --source <S>` pass ran under (roadmap H182):
    when set, the audit was already pre-filtered to <S> (its held-source universe
    collapsed to ``{S}``, so the H181 strict-subset rule would emit the *whole-library*
    sweep — wrong for a deliberately scoped pass). A scoped pass therefore always
    names the scoped refresh ``<command> --source <S>`` when the finding is present,
    honoring the operator's declared scope. The whole-library pass (`source` ``None``)
    is unchanged.
    """
    # The held-source universe (every held source, clean or not) — `doctor`'s
    # `custody.by_source` (H104). A refresh finding's debt is "confined" when its
    # offending sources are a strict subset of this; an absent block (an empty or
    # pre-H104 report) leaves it empty, so scoping degrades to the whole-library
    # command rather than scoping over a universe it cannot see.
    held_sources = set(report.get("custody", {}).get("by_source", {}))
    suggestions = []
    for command, categories in _REPAIR_COMMANDS:
        addresses = [c for c in categories if _finding_present(report, c)]
        if not addresses:
            continue
        # The scopable refreshes each own their command group alone (a single
        # category), so a confined one expands into per-source commands; the
        # grouped structural/media suggestions keep their whole-library shape.
        if len(addresses) == 1 and addresses[0] in _SCOPABLE_REFRESH:
            suggestions += _scoped_refresh(
                command, addresses[0], report, held_sources, source
            )
        else:
            suggestions.append({"command": command, "addresses": addresses})
    return suggestions


def _scoped_refresh(
    command: str,
    category: str,
    report: dict[str, Any],
    held_sources: set[str],
    source: str | None = None,
) -> list[dict[str, Any]]:
    """The minimal scoped act(s) for one confined refresh finding (roadmap H181/H182).

    Refines `suggest_repairs`' two `--source`-scopable refreshes (`classify --stale`
    H154, `kb --stale` H172). The offending sources are this pass's audit map
    (`custody.enrichment.by_source` H135 / `custody.summaries.by_source` H171, the
    same `enrichment_by_source`/`summary_by_source` the report carries); `held_sources`
    is the whole-library universe (`custody.by_source` H104). When the offenders are a
    **strict** subset — at least one held source is clean on this axis — a scoped
    ``--source <S>`` command per offender is more targeted than the whole-library
    sweep, which would re-run the clean sources too. When every held source is stale
    (offenders == universe) *or* the universe is unknown (a pre-H104 report with no
    `by_source`), scoping buys nothing, so the whole-library command — already the
    minimal act — stands.

    On the **summary axis** the H171 attribution carries through: a stale concept
    spanning several sources is "stale for" each, so `summary_by_source` names them
    all and each earns its own scoped `kb --stale --source <S>`. Refreshing under any
    one of them regenerates the whole cluster (H172), so the per-offender commands
    *double-cover* a shared cluster — a harmless redundancy (regeneration is
    idempotent), the price of the minimal-per-source shape; their union still
    refreshes exactly the offenders set, missing nothing.

    `source` short-circuits this for an explicitly scoped pass (roadmap H182): a
    `maintain --source <S>` pass pre-filtered the audit to <S>, so `held_sources` has
    collapsed to ``{S}`` and the offenders are ``{S}`` too — making the strict-subset
    test above False, which would emit the whole-library sweep even though the operator
    scoped to <S>. When `source` is set the finding is present *for <S>* (the scoped
    audit attributes it to no one else), so the minimal act is exactly the scoped
    ``<command> --source <S>`` — one command, named after the declared scope rather
    than re-derived from the collapsed universe.
    """
    if source is not None:
        return [{"command": f"{command} --source {source}", "addresses": [category]}]
    reader = (
        report_enrichment_by_source
        if category == "enrichment_stale"
        else report_summary_by_source
    )
    offenders = sorted(reader(report))
    if offenders and set(offenders) < held_sources:
        return [
            {"command": f"{command} --source {s}", "addresses": [category]}
            for s in offenders
        ]
    return [{"command": command, "addresses": [category]}]


def _canonical_keep(ids: list[str], by_id: dict[str, ScrollItem]) -> str:
    """The copy to keep for a content-duplicate group (roadmap H356).

    A deterministic canonical pick over a group of byte-identical members —
    **highest fidelity, then earliest ``saved_at``, then lowest id** — the ADR 0095
    canonical-representation precedent (`works._canonical`) on the content-identity
    axis. The rule deliberately differs from `_canonical`'s *source* precedence: the
    copies are byte-identical, so source rank is irrelevant; what matters is which
    copy the library still holds at the best fidelity (the most re-derivable content)
    and acquired first. `full` > `partial` > `reference` via the `FIDELITY_TIERS`
    index (a ``min``, so tier 0 = `full` wins); ties break to the earliest
    ``saved_at`` (ISO timestamps sort lexically), then the lowest id, so the keep is
    stable run to run.

    Defensive (the module's degrade-safely posture): an id absent from ``by_id`` — a
    group member outside the resolved item set, which the whole-library fold should
    never produce — sorts worst on every axis, so it is never the keep yet can still
    be pruned.
    """

    def key(item_id: str) -> tuple[int, str, str]:
        item = by_id.get(item_id)
        if item is None:
            return (len(FIDELITY_TIERS), "", item_id)
        return (FIDELITY_TIERS.index(get_fidelity(item)), item.saved_at, item_id)

    return min(ids, key=key)


def suggest_duplicate_prunes(
    content_duplicates: dict[str, Any], items: list[ScrollItem]
) -> list[dict[str, Any]]:
    """Per-group prune guidance for byte-identical holdings (roadmap H356).

    `suggest_repairs` (H40) turns every *repairable* finding into the explicit
    command that closes it, but the content-identity finding
    (`doctor.custody.content_duplicates`, H325) is deliberately absent from
    `_REPAIR_COMMANDS`: there is no library-wide auto-fix and `doctor --fix`
    correctly never merges a duplicate (raw is sacred; content-identity across ids is
    custody-distinct provenance, custody-vision §2.4 / H337). So an operator sees "N
    group(s) of byte-identical content" (the H327 `_Duplicates:_` line) with no
    guidance on *which copy to keep* or *how to prune the rest*. This fills that gap
    with **report-only** guidance — never auto-executed, never a `doctor --fix` step:
    for each byte-identical holding group, the **keep** copy (a deterministic
    canonical pick, `_canonical_keep`) and the `scrolls rm` command that prunes the
    redundant copies. A prune is an operator decision (raw is sacred), so this is
    *guidance*, not a repair the pass performs.

    **Per-group** (decisive choice a): each group keeps a different copy, so it
    threads as its own report block beside `suggested` rather than a single
    `_REPAIR_COMMANDS` category command (which maps one finding category → one fixed
    command — the wrong shape for a per-group, never-auto-fixable finding). The
    groups are `doctor`'s authoritative `custody.content_duplicates.groups` (the
    single divergence-truth source, H325), so this converges with the `_Duplicates:_`
    headline and the JSON audit by construction: a clean library — or a
    `--source`-scoped pass, where a content group spans sources so the block stays
    `status: "skipped"` with no `groups` (decisive choice b, H328) — has no `groups`
    and yields the honest empty list (decisive choice c, the H40 omit-when-clean
    discipline).

    ``items`` is the whole-library holdings (a content group's members are
    cross-source, H328), used only to resolve each group's keep copy.

    Each entry is ``{content_hash, keep, prune, command}``:

    - ``keep`` — the one copy to retain (`_canonical_keep`);
    - ``prune`` — the redundant ids to remove (every member but ``keep``), sorted;
    - ``command`` — the single ``scrolls rm <prune ids>`` that prunes them (`rm`
      takes ``nargs="+"``), the explicit act an operator runs — **never
      auto-executed, never a `doctor --fix` step** (decisive choice d, H325/H337).
    """
    groups = content_duplicates.get("groups", [])
    if not groups:
        return []
    by_id = {item.id: item for item in items}
    suggestions = []
    for group in groups:
        ids = group["ids"]
        keep = _canonical_keep(ids, by_id)
        prune = sorted(member for member in ids if member != keep)
        suggestions.append(
            {
                "content_hash": group["content_hash"],
                "keep": keep,
                "prune": prune,
                "command": "scrolls rm " + " ".join(prune),
            }
        )
    return suggestions


def report_by_source(report: dict[str, Any]) -> dict[str, dict[str, dict[str, int]]]:
    """The per-source custody breakdown from this pass's doctor audit (roadmap H123).

    `doctor`'s `custody` block carries a `by_source` map — the whole-library
    fidelity-tier / drift-posture aggregate split per source (`custody.custody_counts_by_source`,
    roadmap H104) — so the audit names *which* source's custody is weakest (most
    reference-only, most drifted: the source to target a `verify --drift`/`media`/
    recapture at). The scheduled worker's own `maintain` report distils only the
    *whole-library* `custody_snapshot` (which drops `by_source`), so an unattended
    log could not show the per-source picture without re-running `doctor`. This
    threads the breakdown the audit already produces into the report.

    A pure read of the report `run_doctor` returns — **no new ledger read**, the
    map is already computed in the audit. Surfaced **live-pass only** (like
    `suggest_repairs` H40 and the recheck `scope`/`since` H83): it is derived fresh
    from this pass's audit, never recorded in the snapshot/log, so `--history` /
    `--trend` (which replay recorded snapshots) carry none. Because each per-source
    group folds through the same `custody_counts`, the breakdown sums to the
    whole-library `custody` block the report carries beside it by construction
    (the H104 sum-to-whole posture, per source — every item lands in exactly one
    source group). Each entry also carries the per-source ``coverage``
    (``{verified, total}``, roadmap H121) the audit folds into `custody_counts_by_source`,
    so the scheduled worker's per-source picture names which source is least
    *covered* too, at parity with `doctor`. Honest absence: a report without the block
    (an empty library, or an older schema) reads as the empty map, never a `KeyError`
    — the module's degrade-safely posture on this axis.
    """
    return dict(report.get("custody", {}).get("by_source", {}))


def report_enrichment_by_source(report: dict[str, Any]) -> dict[str, int]:
    """The per-source stale-classification debt from this pass's doctor audit (roadmap H147).

    `doctor`'s `custody.enrichment` block carries a `by_source` map (roadmap H135) —
    a flat ``{source: stale_count}`` of the *offending* sources only (a source with
    no stale classifications is omitted, the ``items``-list posture), source keys in
    sorted order, summing to the whole-library ``enrichment.stale`` by construction.
    It names *which* source's `classify --stale` an operator should run — the
    re-derivability counterpart of `report_by_source`'s per-source coverage on the
    drift axis (H123). The scheduled worker's own `maintain` report distils only the
    *whole-library* `enrichment_stale` scalar (via `custody_snapshot`), so an
    unattended log could not name the source without re-running `doctor`. This threads
    the per-source map the audit already produces into the report.

    A pure read of the report `run_doctor` returns — **no new read**, the map is
    already computed in the audit (`doctor._check_enrichment_provenance`). A
    **standalone** report member, not folded into the drift `by_source` entries, so
    the H123 ``by_source`` ≡ `custody_counts_by_source` byte-identity and the H127
    convergence stay untouched (mirroring how H135 kept it under `custody.enrichment`,
    not `custody.by_source`). Surfaced **live-pass only** (like `report_by_source`
    H123, `suggest_repairs` H40, and the recheck `scope`/`since` H83): derived fresh
    from this pass's audit, never recorded in the snapshot/log, so `--history` /
    `--trend` (which replay recorded snapshots) carry none. Honest absence: a report
    without the block (an empty library, no stale items, or an older schema) reads as
    the empty map, never a `KeyError` — the module's degrade-safely posture on this axis.
    """
    return dict(report.get("custody", {}).get("enrichment", {}).get("by_source", {}))


def report_summary_by_source(report: dict[str, Any]) -> dict[str, int]:
    """The per-source stale-summary debt from this pass's doctor audit (roadmap H171/H175).

    `doctor`'s `custody.summaries` block carries a `by_source` map (roadmap H171) —
    a flat ``{source: stale_count}`` of the *offending* sources only (a source with
    no stale summaries is omitted, the ``items``-list posture), source keys in sorted
    order. It names *which* source's `kb --stale` an operator should run — the
    summary-axis sibling of `report_enrichment_by_source` (H147), which does the same
    on the classification axis. The scheduled worker's own `maintain` report distils
    only the *whole-library* `summaries_stale` scalar (via `custody_snapshot`), so an
    unattended log could not name the source without re-running `doctor`. This threads
    the per-source map the audit already produces into the report.

    A pure read of the report `run_doctor` returns — **no new read**, the map is
    already computed in the audit (`doctor._check_summary_provenance`). A **standalone**
    report member, like `report_enrichment_by_source`.

    **The load-bearing asymmetry (H171):** a concept summary spans a *cluster* whose
    live members can come from several sources, and the stored fingerprint records only
    the digest (not which member moved), so a stale summary is attributed to *every*
    source among its members. One multi-source stale concept therefore counts toward
    each contributing source, and ``sum(by_source.values()) >= summaries_stale`` —
    the map need **not** sum to the whole, unlike the drift/enrichment maps where each
    item has exactly one source. The `maintain`↔`doctor` tie is consequently
    **faithful-read equality** (``summary_by_source == doctor.custody.summaries.by_source``),
    never a sum-to-whole check.

    Surfaced **live-pass only** (like `report_enrichment_by_source` H147, `report_by_source`
    H123, `suggest_repairs` H40): derived fresh from this pass's audit, never recorded
    in the snapshot/log, so `--history` / `--trend` (which replay recorded snapshots)
    carry none. Honest absence: a report without the block (an empty library, no stale
    summaries, or an older schema) reads as the empty map, never a `KeyError` — the
    module's degrade-safely posture on this axis.
    """
    return dict(report.get("custody", {}).get("summaries", {}).get("by_source", {}))


def report_at_risk_works(report: dict[str, Any]) -> dict[str, Any]:
    """The at-risk-works consolidation alarm from this pass's doctor audit (roadmap H263).

    `doctor`'s `custody.works` block names the works no representation safely holds —
    the consolidation-level analogue of the weakest-source `attention` flag (the H261
    `safely_held == False` set: every copy of the work degraded or moved, no unmoved
    full form anywhere). The scheduled worker's own `maintain` report distils only the
    *whole-library* `custody_snapshot` (which drops `works`), so an unattended log could
    not surface the at-risk works without re-running `doctor`. This threads the block the
    audit already produces into the report — the consolidation counterpart of
    `report_by_source`'s per-item per-source picture (H123).

    A pure read of the report `run_doctor` returns — **no new ledger read**, the block is
    already folded in the audit (`doctor._check_at_risk_works`). Surfaced
    **live-pass only** (like `report_by_source` H123, the `attention` flag, and
    `suggest_repairs` H40): derived fresh from this pass's audit, never recorded in the
    snapshot/log, so `--history`/`--trend` (which replay recorded snapshots) carry none.

    A work spans sources, so the audit computes the alarm **whole-library only** (the
    `doctor` `source is None` branch): an unscoped or `--fidelity` pass carries the
    computed block (`status: "ok"`), a `--source` pass carries the skipped default
    (`status: "skipped"` — a scoped item set fragments works). Honest absence: a report
    without the block (an empty library, or an older schema) reads the skipped default,
    never a `KeyError` — the module's degrade-safely posture on this axis.
    """
    return dict(
        report.get("custody", {}).get(
            "works",
            {"status": "skipped", "total": 0, "at_risk": 0, "most_at_risk": None},
        )
    )


# `weakest_source` — the distillation of `doctor`'s per-source breakdown to the
# one source worth flagging — now lives in `custody.py` beside the
# `custody_counts_by_source` map it reads, so the readable `export bundle`/`context`
# briefings can render the same `attention` flag without reaching into `maintain`
# (roadmap H159). It is imported above and re-exported here, so `maintain`'s report
# (H123) and `scrolls status` (H139) keep importing it from `maintain` unchanged.


def _scalar_delta(before: int | None, after: int | None) -> dict[str, Any]:
    """before/after/change for one count; change is null on the first run."""
    change = None if before is None or after is None else after - before
    return {"before": before, "after": after, "change": change}


def _mapping_delta(
    before: dict[str, int] | None, after: dict[str, int]
) -> dict[str, dict[str, Any]]:
    """Per-key scalar deltas over the union of a count mapping's keys.

    A key present in only one side defaults to zero on the other (a tier that
    appeared or emptied between runs), so the change is always meaningful.
    """
    keys = sorted(set(after) | set(before or {}))
    return {
        key: _scalar_delta(
            None if before is None else before.get(key, 0), after.get(key, 0)
        )
        for key in keys
    }


def _posture_delta(
    before: dict[str, Any] | None, after: dict[str, Any]
) -> dict[str, Any]:
    """before/after/changed for the categorical posture *verdict band* (roadmap H372).

    The categorical twin of `_scalar_delta`: where a count delta carries a numeric
    ``change``, the posture band carries a boolean ``changed`` (the band is ordinal, not
    a quantity a subtraction would mean anything over). `before`/`after` are the
    ``sound``/``attention``/``at_risk`` verdicts; `changed` is ``None`` on the first run
    (`before` ``None`` — no baseline), else whether the band moved. The snapshot stores
    the whole ``{verdict, reasons}`` block (H370), but only the verdict band is
    differenced — a same-band reasons change is not a posture movement (the count-scalar
    precedent differences only the headline figure). A present-but-empty/missing block
    reads the skeleton ``sound`` (the `_assess_custody_posture` default), handled by the
    caller so a pre-H369 baseline differences against ``sound``, not ``None``.
    """
    after_verdict = (after or {}).get("verdict", "sound")
    if before is None:
        return {"before": None, "after": after_verdict, "changed": None}
    before_verdict = before.get("verdict", "sound")
    return {
        "before": before_verdict,
        "after": after_verdict,
        "changed": before_verdict != after_verdict,
    }


def compute_delta(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, Any]:
    """The custody change since the last run: per-axis before/after/change.

    `previous` is ``None`` only when there is no baseline at all (the first ever
    run) — then every ``before``/``change`` is ``null`` and ``first_run`` is
    true. A *present* baseline missing an axis (an older snapshot schema) reads
    as zero for that axis, never null: the run happened, the count was simply
    not yet tracked. The two cases are kept distinct so "first run" never hides
    a real-but-incomplete prior snapshot.
    """
    first_run = previous is None

    def scalar(key: str) -> dict[str, Any]:
        before = None if first_run else previous.get(key, 0)
        return _scalar_delta(before, current[key])

    def mapping(key: str) -> dict[str, dict[str, Any]]:
        before = None if first_run else previous.get(key, {})
        return _mapping_delta(before, current[key])

    def posture() -> dict[str, Any]:
        # the categorical posture-band axis (H372): a present baseline missing the block
        # (a pre-H369 snapshot) reads the skeleton `sound`, never null — the run
        # happened, the verdict was simply not yet tracked (the missing-axis-default
        # posture, ADR 0082; `mapping`'s `{}` default on the categorical axis).
        before = (
            None
            if first_run
            else previous.get("posture", {"verdict": "sound", "reasons": []})
        )
        return _posture_delta(before, current["posture"])

    return {
        "first_run": first_run,
        "since": None if first_run else previous.get("recorded_at"),
        "score": scalar("score"),
        "tiers": mapping("tiers"),
        "drift": mapping("drift"),
        # recheck coverage `{verified, total}` (H115): a count mapping like
        # `tiers`/`drift`, so it diffs per-key. A baseline lacking it (a pre-H115
        # snapshot) reads as zero for each key, never null — the run happened, the
        # coverage was simply not yet tracked (the missing-axis posture, ADR 0082).
        "coverage": mapping("coverage"),
        "enrichment_stale": scalar("enrichment_stale"),
        "summaries_stale": scalar("summaries_stale"),
        # the at-risk-works count (H267): a scalar like `score`/`enrichment_stale`,
        # so the delta subtracts it. A baseline lacking it (a pre-H267 snapshot) reads
        # zero, never null — the run happened, consolidation health was simply not yet
        # tracked (the missing-axis posture the other scalars carry, ADR 0082).
        "at_risk": scalar("at_risk"),
        # the unresolved-import-conflict count (H279/H283): a scalar like `at_risk`,
        # so the delta subtracts it — the conflict-over-time leg H279 deferred. A
        # baseline lacking it (a pre-H279 snapshot) reads zero, never null — the run
        # happened, the conflict count was simply not yet tracked (ADR 0082).
        "conflicts": scalar("conflicts"),
        # the archive-integrity mismatch count (H293/H298/H299): a scalar like
        # `conflicts`, so the delta subtracts it — the archive-over-time leg H298
        # deferred. A baseline lacking it (a pre-H298 snapshot) reads zero, never
        # null — the run happened, the archive integrity was simply not yet tracked
        # (ADR 0082). Reported, never a posture trigger (the archive is a recovery
        # convenience, not the root of trust — H293; the held copy is untouched).
        "archive_mismatched": scalar("archive_mismatched"),
        # the content-duplicate group count (H325/H327/H330): a scalar like
        # `archive_mismatched`, so the delta subtracts it — the content-identity-over-
        # time leg that snapshot (H327) deferred, now differencing the scalars it fed.
        # A baseline lacking it (a pre-H327 snapshot) reads zero, never null — the run
        # happened, the redundancy count was simply not yet tracked (ADR 0082).
        # Reported, never a posture trigger: a duplicate is a redundancy fact an
        # operator may want, never a defect (there is no `--fix` merge, raw is sacred).
        "content_duplicate_groups": scalar("content_duplicate_groups"),
        # the categorical posture-band axis (roadmap H372): the prior→current verdict
        # band transition (`{before, after, changed}`), the at_risk/conflicts scalar
        # precedent on the ordinal posture verdict. The point-in-time `_Posture:_` line
        # reads `before` to render its cross-run movement clause (`sound → at_risk`). A
        # *reported* axis, never a snapshot trigger — the snapshot already carries the
        # verdict whole (H370); this differences its band so the readable line can move.
        "posture": posture(),
    }


def _valid_snapshot(snapshot: Any) -> bool:
    """Check fields used in deltas and headlines, allowing older and newer schemas."""
    if not isinstance(snapshot, dict):
        return False
    if "recorded_at" in snapshot and not isinstance(snapshot["recorded_at"], str):
        return False
    score = snapshot.get("score")
    if score is not None and (type(score) is not int or not 0 <= score <= 100):
        return False

    def count(value: Any) -> bool:
        return type(value) is int and value >= 0

    for key in (
        "enrichment_stale", "summaries_stale", "at_risk", "conflicts",
        "archive_mismatched", "content_duplicate_groups", "content_duplicate_items",
    ):
        if key in snapshot and not count(snapshot[key]):
            return False
    for key in ("tiers", "drift", "coverage"):
        counts = snapshot.get(key, {})
        if not isinstance(counts, dict) or not all(count(v) for v in counts.values()):
            return False
    posture = snapshot.get("posture", {})
    if not isinstance(posture, dict) or not isinstance(posture.get("verdict", ""), str):
        return False
    reasons = posture.get("reasons", [])
    return isinstance(reasons, list) and all(isinstance(reason, str) for reason in reasons)


def load_snapshot(path: Path) -> dict[str, Any] | None:
    """The last recorded snapshot, or ``None`` if missing or unreadable.

    A maintenance pass must not abort because its own bookkeeping file is gone
    or corrupt: an unreadable baseline degrades to "first run", never an error.
    """
    if not path.exists():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return loaded if _valid_snapshot(loaded) else None


def save_snapshot(path: Path, snapshot: dict[str, Any]) -> None:
    """Record this run's snapshot, creating `.maintenance/` if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")


def last_run_boundary(previous: dict[str, Any] | None) -> str | None:
    """The staleness boundary the default recheck windows by — the last run's
    `recorded_at`, normalized — or ``None`` to recheck everything (roadmap H83).

    A scheduled `scrolls maintain` pass should re-verify only what has *not been
    seen since the last sweep*, not the whole library every run. That window's
    boundary is exactly the timestamp the previous run recorded: an item whose
    newest ledger verdict predates it is stale (`custody.items_checked_before`),
    one checked at/after it is fresh. This reads that boundary off the last
    recorded snapshot (`load_snapshot`), normalized through the shared
    `custody.parse_since` (so it is the same ``+00:00`` shape a stored
    `checked_at` carries — the compare is apples-to-apples).

    ``None`` means *no boundary* → recheck every held item (the coverage-first
    H55 order): on the **first run** there is no baseline, and a missing, blank,
    or corrupt `recorded_at` degrades to the same "recheck all" — the module's
    degrade-safely posture (a lost snapshot already means "first run"; a lost
    *timestamp* means "re-verify everything", never an aborted pass). The
    never-checked-is-trivially-stale property makes the first-run full recheck a
    natural special case of the windowed one (a far-past/absent boundary selects
    everything), so the two paths agree.
    """
    if previous is None:
        return None
    recorded_at = previous.get("recorded_at")
    if not recorded_at:
        return None
    try:
        return parse_since(recorded_at)
    except ValueError:
        return None


def compute_trend(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Distil a window of maintenance runs into a custody *trajectory* (H46).

    Reads only the first and last run's recorded snapshot in the window — the
    net `score` change, the net drift/rot movement, and the net recheck-coverage
    movement across the span — plus a one-word `posture` so an unattended worker
    reads the direction directly, without diffing entries itself. The posture
    rule is **integrity-first** — score, then confirmed drift:

    - a *drop* in `score` is `regressing` (we hold less faithfully than before);
    - else *more* drifted/rotted scrolls is `regressing` (the sources moved);
    - else a *rise* in `score` or *fewer* drifted/rotted is `improving`;
    - else `holding`.

    ``coverage_change`` (``{verified, total}`` net deltas, roadmap H115),
    ``stale_change`` (``{enrichment, summaries}`` net deltas, roadmap H131),
    ``at_risk_change`` (the net change in the at-risk-works count, roadmap H267),
    and ``conflicts_change`` (the net change in the unresolved-import-conflict
    count, roadmap H279/H283) are *separate* axes the worker reads alongside the
    posture:

    - ``coverage_change`` — "is the library getting more covered?" (Δ``verified``
      up as bounded passes verify the never-checked tail; Δ``total`` up as new
      verifiable items are added).
    - ``stale_change`` — "is re-derivable enrichment debt accumulating?" (Δ the
      stale-classification count, H25, and Δ the stale-summary count, H29 — a
      rising figure means a ``classify --stale`` / ``kb --stale`` refresh is due).
    - ``at_risk_change`` — "is *consolidation* health degrading?" (Δ the count of
      works no representation safely holds, H263 — a rising figure means more works
      have lost their last unmoved full copy; the consolidation-loss trajectory).
    - ``conflicts_change`` — "is *peer-divergence* debt accumulating?" (Δ the count
      of held items whose latest import conflict still disagrees with the held copy,
      H275 — a rising figure means more merged peer captures diverged and await a
      ``reconcile`` decision; the conflict-over-time trajectory H279 deferred).
    - ``archive_mismatched_change`` — "is the *recovery store* gaining corrupt
      priors?" (Δ the archive-integrity mismatch count, H299 — a rising figure means
      a bad import / hand-edited bundle landed a laundered prior).
    - ``content_duplicates_change`` — "is *byte-identical redundancy* accumulating?"
      (Δ the count of content-duplicate groups, H330 — a rising figure means a fresh
      duplicate pair landed, a falling one an operator pruned a copy; report-only,
      never a defect — there is no ``--fix`` merge, raw is sacred).

    All of these are **deliberately kept out of `posture`** (the H115 precedent, on the
    staleness axis too): coverage measures *how much has been checked*, staleness
    *how much enrichment is re-derivable*, the at-risk-works count is a
    *consolidation re-view* of the very `fidelity`/`drift` facts ``score`` and
    ``drift_change`` already move the posture on (a work is at risk because its reps
    degraded or drifted), and the conflict count is a *peer-divergence* axis that
    moves **neither** the integrity ``score`` nor ``drift`` (the held copy is never
    overwritten — raw is sacred, custody §2.4) — so folding any of them into
    `posture` would report a non-integrity (or double-counted) event as integrity
    loss. A held category produced under a superseded ruleset is still held — rising
    staleness means a refresh is due, not that custody regressed — so rising coverage
    is not "improving" integrity, a steady-but-overdue library is not "regressing",
    and neither growing stale debt nor a moving at-risk/conflict/archive/duplicate
    count shifts the posture. Keeping `posture` integrity-only leaves the H46 rule
    unchanged; coverage, staleness, consolidation loss, peer divergence, archive
    corruption, and content-duplicate redundancy are reported, never posture triggers.

    Honest absence (the H21/H29 posture): a window of fewer than two runs is not
    a trajectory — a single point has no direction — so it carries null deltas
    (including ``coverage_change``/``stale_change``/``at_risk_change``/``conflicts_change``/
    ``content_duplicates_change``) and `posture` ``insufficient-history``. A `score`
    that is ``None`` on either end (an uninitialized-library run) yields a null score
    `change`, never a fabricated zero; the drift, coverage, staleness, at-risk,
    conflict, archive, and duplicate movement are still computed (absent counts read 0,
    so a pre-H115/pre-staleness/pre-H267/pre-H279/pre-H327 endpoint reads 0).
    """
    n = len(runs)
    # the current at-risk-works/conflict counts — the window's last snapshot (the
    # trend ends at the last run, like `score`'s `last`); an empty window reads 0.
    last_at_risk = runs[-1].get("snapshot", {}).get("at_risk", 0) if runs else 0
    last_conflicts = runs[-1].get("snapshot", {}).get("conflicts", 0) if runs else 0
    # the current archive-integrity mismatch count (H299): a logged snapshot is always
    # a whole-library unscoped pass (scoped passes don't persist), so its
    # `archive_mismatched` is always a real whole-library count, status "ok".
    last_archive = runs[-1].get("snapshot", {}).get("archive_mismatched", 0) if runs else 0
    # the current content-duplicate group count + member total (H330): the window's last
    # snapshot, like `archive_mismatched`. A logged snapshot is always a whole-library
    # unscoped pass (scoped passes don't persist), so the scalars are real, status "ok".
    last_snap_for_dup = runs[-1].get("snapshot", {}) if runs else {}
    last_dup_groups = last_snap_for_dup.get("content_duplicate_groups", 0)
    last_dup_items = last_snap_for_dup.get("content_duplicate_items", 0)
    # the current posture verdict band + its reasons (H372): the window's last snapshot,
    # the skeleton `sound`/empty for an empty window or a pre-H369 endpoint (ADR 0082).
    last_posture = last_snap_for_dup.get("posture", {"verdict": "sound", "reasons": []})
    last_verdict = last_posture.get("verdict", "sound")
    last_reasons = last_posture.get("reasons", [])
    if n < 2:
        return {
            "runs": n,
            "since": None,
            "score": None,
            "drift_change": None,
            "coverage_change": None,
            "stale_change": None,
            "at_risk_change": None,
            "conflicts_change": None,
            "archive_mismatched_change": None,
            "content_duplicates_change": None,
            # a single point has no trajectory → the bare point-in-time `_Posture:_` line
            # (no movement clause) + null `posture_change`, the same honest absence the
            # null `at_risk_change`/`conflicts_change` carry (H372). Unlike the
            # omit-when-clean archive/duplicate lines, the posture line is rendered always
            # (the H370 resolve), so even the `sound` window carries its bare line.
            "posture_change": None,
            "posture_headline": posture_headline(last_verdict, last_reasons),
            # a single point has no trajectory → the bare readable lines (no clause),
            # the same honest-absence the null `at_risk_change`/`conflicts_change`
            # carry (H268/H283). The archive line keeps its omit-when-clean posture —
            # bare when corrupt, `None` when clean (synthesizing the always-"ok" block
            # a logged snapshot implies, H299).
            "at_risk_headline": at_risk_headline(last_at_risk, None),
            "conflicts_headline": conflicts_headline(last_conflicts, None),
            "archive_integrity_headline": archive_integrity_headline(
                {"status": "ok", "mismatched": last_archive}, None
            ),
            # the bare content-duplicate line (H330): a single point has no trajectory →
            # no clause, the omit-when-clean posture preserved (None when no group). The
            # block is synthesized from the snapshot scalars (the always-"ok" a logged
            # whole-library run implies), like the archive line's `{status, mismatched}`.
            "duplicates_headline": duplicates_headline(
                {
                    "status": "ok",
                    "total_groups": last_dup_groups,
                    "total_items": last_dup_items,
                },
                None,
            ),
            "posture": "insufficient-history",
        }

    first, last = runs[0], runs[-1]
    first_snap, last_snap = first.get("snapshot", {}), last.get("snapshot", {})
    first_score, last_score = first_snap.get("score"), last_snap.get("score")
    score_change = (
        None if first_score is None or last_score is None else last_score - first_score
    )

    def _drift_total(snap: dict[str, Any]) -> int:
        drift = snap.get("drift", {})
        return drift.get("drifted", 0) + drift.get("rotted", 0)

    drift_change = _drift_total(last_snap) - _drift_total(first_snap)

    def _coverage(snap: dict[str, Any], axis: str) -> int:
        return snap.get("coverage", {}).get(axis, 0)

    coverage_change = {
        "verified": _coverage(last_snap, "verified") - _coverage(first_snap, "verified"),
        "total": _coverage(last_snap, "total") - _coverage(first_snap, "total"),
    }

    def _stale(snap: dict[str, Any], key: str) -> int:
        return snap.get(key, 0)

    stale_change = {
        "enrichment": _stale(last_snap, "enrichment_stale")
        - _stale(first_snap, "enrichment_stale"),
        "summaries": _stale(last_snap, "summaries_stale")
        - _stale(first_snap, "summaries_stale"),
    }

    # the at-risk-works movement (H267): the net first→last change in the count of
    # works no representation safely holds. A scalar like `drift_change`, read with
    # the same degrade-safe 0 for a pre-H267 endpoint; reported, never a posture
    # trigger (it re-views the fidelity/drift the score/drift already move on).
    at_risk_change = _stale(last_snap, "at_risk") - _stale(first_snap, "at_risk")

    # the unresolved-import-conflict movement (H279/H283): the net first→last change
    # in the count of held items whose latest import conflict still disagrees with
    # the held copy. A scalar like `at_risk_change`, degrade-safe 0 for a pre-H279
    # endpoint; reported, never a posture trigger (a peer divergence moves neither
    # the integrity score nor the drift axis — the held copy is never overwritten).
    conflicts_change = _stale(last_snap, "conflicts") - _stale(first_snap, "conflicts")

    # the archive-integrity movement (H293/H298/H299): the net first→last change in
    # the count of archived priors whose advertised `prior_hash` no longer equals
    # their snapshot body's `content_hash`. A scalar like `conflicts_change`,
    # degrade-safe 0 for a pre-H298 endpoint; reported, never a posture trigger — the
    # archive is a recovery convenience, not the root of trust (H293), so a corrupt
    # prior moves neither the integrity score nor the drift axis (the held copy is
    # untouched). Unlike conflicts (a benign expected divergence) it is a genuine
    # defect, yet still kept out of posture for that same not-the-root-of-trust reason.
    archive_mismatched_change = _stale(last_snap, "archive_mismatched") - _stale(
        first_snap, "archive_mismatched"
    )

    # the content-duplicate movement (H325/H327/H330): the net first→last change in the
    # count of byte-identical holding groups. A scalar like `archive_mismatched_change`,
    # degrade-safe 0 for a pre-H327 endpoint; reported, never a posture trigger — a
    # duplicate is a redundancy fact, never a defect (no `--fix` merge, raw is sacred),
    # so it moves neither the integrity score nor the drift axis (the H299/H283 reported-
    # not-posture discipline, on the content-identity axis).
    content_duplicates_change = _stale(last_snap, "content_duplicate_groups") - _stale(
        first_snap, "content_duplicate_groups"
    )

    # the posture-band movement (H372): the first→last verdict-band transition across the
    # window. A categorical axis like the at_risk/conflicts scalars but ordinal, so it
    # carries a boolean `changed` not a numeric delta; a pre-H369 endpoint reads the
    # skeleton `sound` (the missing-axis-default posture, ADR 0082). Reported, never a
    # trajectory trigger — the integrity-first `posture` field below stays score+drift-
    # driven; this re-views the very fidelity/drift/integrity facts it already moves on
    # (the H115/H267 reported-not-posture discipline, on the verdict axis), so folding it
    # in would double-count a verified finding as a fresh trajectory loss.
    first_verdict = first_snap.get("posture", {}).get("verdict", "sound")
    posture_change = {
        "first": first_verdict,
        "last": last_verdict,
        "changed": first_verdict != last_verdict,
    }

    if score_change is not None and score_change < 0:
        posture = "regressing"
    elif drift_change > 0:
        posture = "regressing"
    elif score_change is not None and score_change > 0:
        posture = "improving"
    elif drift_change < 0:
        posture = "improving"
    else:
        posture = "holding"

    return {
        "runs": n,
        "since": first.get("recorded_at"),
        "score": {"first": first_score, "last": last_score, "change": score_change},
        "drift_change": drift_change,
        "coverage_change": coverage_change,
        "stale_change": stale_change,
        "at_risk_change": at_risk_change,
        "conflicts_change": conflicts_change,
        "archive_mismatched_change": archive_mismatched_change,
        # the readable consolidation-loss trend line (roadmap H268): the last run's
        # at-risk count + the net movement across the window, the trend twin of the
        # report's `_At-risk works:_` line (and of the briefing `_At-risk work:_`
        # line H264). The window span replaces the report's "since last run".
        "at_risk_headline": at_risk_headline(
            last_at_risk, at_risk_change, span=f"over {n} runs"
        ),
        # the readable peer-divergence trend line (roadmap H283): the last run's
        # unresolved-conflict count + the net movement across the window, the trend
        # twin of the report's `_Conflicts:_` line (and the conflict-over-time leg
        # H279 deferred). The window span replaces the report's "since last run".
        "conflicts_headline": conflicts_headline(
            last_conflicts, conflicts_change, span=f"over {n} runs"
        ),
        # the readable archive-integrity trend line (roadmap H299): the last run's
        # mismatch count + the net movement across the window, the trend twin of the
        # report's `_Archive:_` line (the archive-over-time leg H298 deferred). The
        # window span replaces the report's "since last run". Synthesizes the
        # always-"ok" block a logged snapshot implies (every persisted run audited
        # the whole archive); keeps the omit-when-clean posture, surfacing a fall to
        # zero as a repaired backup.
        "archive_integrity_headline": archive_integrity_headline(
            {"status": "ok", "mismatched": last_archive},
            archive_mismatched_change,
            span=f"over {n} runs",
        ),
        "content_duplicates_change": content_duplicates_change,
        # the readable content-duplicate trend line (roadmap H330): the last run's group
        # count + the net movement across the window, the trend twin of the report's
        # `_Duplicates:_` line (H327). The window span replaces the report's "since last
        # run". Synthesizes the always-"ok" block a logged whole-library run implies; the
        # omit-when-clean stays *unconditional* — a fall to zero is silently omitted (no
        # repaired-backup exception, the one documented divergence from the archive line).
        "duplicates_headline": duplicates_headline(
            {
                "status": "ok",
                "total_groups": last_dup_groups,
                "total_items": last_dup_items,
            },
            content_duplicates_change,
            span=f"over {n} runs",
        ),
        "posture_change": posture_change,
        # the readable posture-band trend line (roadmap H372): the last run's verdict +
        # reasons + the band movement across the window, the trend twin of the report's
        # point-in-time `_Posture:_` line (H370). The window span replaces the report's
        # "since last run". Rendered always (the H370 resolve), even for a `sound`
        # window — the "all clear" verdict has briefing value. The `posture` field below
        # is the *integrity trajectory* (improving/holding/regressing, H46), a distinct
        # axis from this verdict-band movement (H372).
        "posture_headline": posture_headline(
            last_verdict, last_reasons, first_verdict, span=f"over {n} runs"
        ),
        "posture": posture,
    }


def append_log_entry(path: Path, entry: dict[str, Any]) -> None:
    """Append one run's record to the maintenance log (append-only).

    The custody-ledger posture (custody-vision §2.4): a maintenance run is an
    event, so the log grows by appending a single JSON line, never by rewriting
    earlier runs. `.maintenance/` is created on demand, mirroring `save_snapshot`.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(entry) + "\n").encode("utf-8")
    with path.open("ab") as handle:
        # An interrupted append can leave a valid record or a fragment without
        # its delimiter. Never rewrite that tail or join the next run to it.
        if handle.tell():
            try:
                with path.open("rb") as reader:
                    reader.seek(-1, os.SEEK_END)
                    needs_newline = reader.read(1) != b"\n"
            except PermissionError:
                # An append-only writer can always add a harmless blank line.
                needs_newline = True
            if needs_newline:
                line = b"\n" + line
        handle.write(line)


def read_log(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    """The recorded maintenance runs oldest-first; the last `limit` if given.

    Custody-safe like `load_snapshot`: a missing log is an empty history (honest
    absence, never an error), and a corrupt or blank line is skipped rather than
    aborting the whole read — one bad append never hides the good runs before it.
    A non-positive `limit` is an empty window; `None` returns the full history.
    """
    try:
        # Split bytes first. Bad UTF-8 belongs to one record, and Unicode
        # separators inside a JSON string are ordinary data.
        lines = path.read_bytes().splitlines()
    except OSError:
        return []
    entries: list[dict[str, Any]] = []
    for line in lines:
        try:
            loaded = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            continue
        if (
            isinstance(loaded, dict)
            and isinstance(loaded.get("recorded_at"), str)
            and _valid_snapshot(loaded.get("snapshot"))
        ):
            entries.append(loaded)
    if limit is not None:
        entries = entries[-limit:] if limit > 0 else []
    return entries


def maintain_coverage(
    paths: LibraryPaths, source: str | None = None, fidelity: str | None = None
) -> dict[str, int]:
    """Recheck coverage from a standalone ledger read — the ``--no-recheck`` path.

    The recheck path folds its events into its own `latest_events` read; with no
    recheck there is no recheck, so this reads the ledger once to report the same
    ``{verified, total}`` coverage of the verifiable (hash-bearing) held set
    (roadmap H109). A missing store is the honest empty ``{verified: 0, total: 0}``
    — nothing held, nothing to verify. `source` scopes the verifiable set to one
    source's held items (roadmap H165), so an offline scoped pass reports <S>'s
    coverage, agreeing with the scoped audit's `custody.drift.coverage`.

    `fidelity` is the holdings-axis scope (roadmap H255): the offline twin of the
    `verify --fidelity` recheck (H252) — the verifiable set narrows to the held,
    hash-bearing items at one custody-fidelity tier (`get_fidelity`, the same
    primitive the read surfaces fold), so an offline ``--fidelity`` pass reports
    *that tier's* coverage. A tier holding no fingerprint (typically `reference`)
    is the honest empty ``{verified: 0, total: 0}``. The two scopes never combine
    (one scope axis per pass, enforced at the CLI), so only one filter ever bites.
    """
    if not paths.db_path.exists():
        return {"verified": 0, "total": 0}
    hash_bearing = [
        item for item in list_items(paths.db_path, source=source) if item.content_hash
    ]
    if fidelity is not None:
        hash_bearing = [item for item in hash_bearing if get_fidelity(item) == fidelity]
    return recheck_coverage(hash_bearing, latest_events(paths.db_path))


def skipped_recheck_report(
    paths: LibraryPaths, source: str | None = None, fidelity: str | None = None
) -> dict[str, Any]:
    """The ``recheck`` block of a pass that skipped the live edge (``--no-recheck``).

    The recheck is the one live network edge (behind the `live_recapture` seam);
    a ``--no-recheck`` pass — and every MCP pass (roadmap H196), which must not
    trigger implicit re-captures — skips it, recording no new drift events. The
    block is the honest skipped shape: zeroed verdict counts, ``scope``/``since``
    null (no window was used), and the coverage figure still read from the current
    ledger (`maintain_coverage`) so even an offline pass reports "N of M verifiable
    items carry a verdict". `source`/`fidelity` scope that coverage read to one
    source's held items (H165) or one custody-fidelity tier (H255) respectively.
    """
    return {
        "skipped": True, "scope": None, "since": None, "checked": 0,
        "unchanged": 0, "drifted": 0, "rotted": 0, "error": 0,
        "coverage": maintain_coverage(paths, source, fidelity),
    }


def assemble_report(
    paths: LibraryPaths,
    *,
    recheck_report: dict[str, Any],
    previous: dict[str, Any] | None,
    source: str | None,
    fidelity: str | None = None,
    now: str,
) -> dict[str, Any]:
    """Build a maintenance-pass report from a recheck result (roadmap H34/H196).

    The shared composition both the CLI `scrolls maintain` command and the MCP
    `run_maintenance` act run, after the caller has performed the *recheck* step
    (the one live edge — the CLI may re-capture through the `cli.live_recapture`
    seam; an MCP pass passes a `skipped_recheck_report`). Given that recheck
    result, this performs the deterministic, network-free rest of the pass:

    1. *regenerate* views (`compile_kb` — never an LLM re-synthesis),
    2. *audit* the post-maintenance state once (`run_doctor`, read-only — maintain
       never ``--fix``es),
    3. compute the **custody delta** vs the last recorded snapshot and, for an
       *unscoped* whole-library pass, *record* this run's snapshot (the next delta
       baseline) and *append* it to the trend log,
    4. assemble the report: the recheck counts, the compiled-view counts, the
       distilled `custody` snapshot + one-line `headline`, the live-pass-only
       per-source breakdowns (`by_source`/`enrichment_by_source`/`summary_by_source`),
       the single weakest-source `attention` flag, the consolidation-level
       `at_risk_works` alarm (roadmap H263, the work-level counterpart of `attention`),
       the `delta`, the structural `issues` count, and the `suggested` on-request
       repair commands.

    **The two scope axes are non-persisting focused triage** — a pass scoped on
    *either* axis records no snapshot/log baseline, so its `delta` is the honest
    ``null`` (custody-vision §2.4 / ADR 0082); the *unscoped* whole-library pass
    owns the cross-run trend. The axes differ in *what* the scope narrows:

    - ``source`` (H165): the recheck (caller-side) *and* the audit narrow to <S>
      — `run_doctor(source=)` scopes via `list_items(source=)`, so every reported
      block is the one-source view and `by_source` collapses to ``{S: …}``. The
      snapshot it would record is a one-source slice (the stored snapshot drops
      `by_source`), so recording it would clobber the single whole-library baseline.
    - ``fidelity`` (H255): only the *recheck* narrows to the tier (caller-side, the
      `verify --fidelity` held hash-bearing subset); the **audit/regenerate stay
      whole-library** — a fidelity tier spans sources, so `run_doctor`'s source
      semantics (`by_source`-singleton collapse, orphan/FTS skip) don't apply, and
      scoping the audit is a separate, larger change deferred unless the recheck-only
      shape proves insufficient. The whole-library snapshot it *could* record is
      correct, but a partial-recheck pass is a focused triage, not a trend
      checkpoint, so it is still non-persisting (null delta) — a fidelity pass must
      not stamp the trend as if it had rechecked the whole library.

    Report-only and idempotent: it regenerates `library/` views and records the
    snapshot/log bookkeeping, but never repairs index rows, reclassifies, or
    re-summarizes — `doctor --fix` / `classify --stale` / `kb --stale` stay the
    explicit, on-request mutations.
    """
    # 1. REGENERATE views from canonical rows (views are regenerable). Whole-library
    #    even under any scope: a deterministic global recompile, not a scoped one.
    compiled = compile_kb(paths)

    # 2. AUDIT the post-maintenance state, read-only. `source` scopes the whole
    #    audit to <S> via the shipped pre-filter (roadmap H162); a `fidelity` scope
    #    leaves the audit whole-library (the recheck alone is scoped, H255).
    report = run_doctor(paths, source=source)
    current = custody_snapshot(report)

    # 3. DELTA vs the last recorded snapshot, then record this run's — but only for
    #    an *unscoped* pass. A pass scoped on either axis is a non-persisting focused
    #    triage: it keeps no baseline (a source pass's snapshot is a one-source slice;
    #    a fidelity pass rechecked only one tier), so its delta is honestly `null`.
    if source is None and fidelity is None:
        delta = compute_delta(previous, current)
        save_snapshot(snapshot_path(paths), {**current, "recorded_at": now})
        append_log_entry(
            log_path(paths),
            {"recorded_at": now, "snapshot": current, "delta": delta},
        )
    else:
        delta = None

    by_source = report_by_source(report)
    # Per-group prune guidance for the content-identity finding (roadmap H356):
    # `doctor`'s content-duplicate report has no `_REPAIR_COMMANDS` entry (there is
    # no auto-fix — `doctor --fix` never merges a duplicate, H337), so turn each
    # byte-identical group into the keep copy + the `scrolls rm` that prunes the
    # rest. Whole-library only — under a `--source` pass the block is `skipped` with
    # no `groups` (a content group spans sources, H328) — so the whole-library items
    # load happens only when the unscoped audit actually found redundancy (the common
    # clean case loads nothing). Derived from `doctor`'s authoritative `groups`, so it
    # converges with the `_Duplicates:_` headline and the JSON audit by construction.
    content_dupes = report["custody"].get("content_duplicates", {})
    dupe_items = list_items(paths.db_path) if content_dupes.get("groups") else []
    return {
        "recorded_at": now,
        "source": source,
        "fidelity": fidelity,
        "recheck": recheck_report,
        "compiled": dataclasses.asdict(compiled),
        "custody": current,
        "headline": snapshot_headline(current),
        # the readable consolidation-loss line (roadmap H268): the at-risk-works
        # count + its signed movement since the last run, the readable counterpart
        # of the snapshot's `at_risk` scalar (H267). A scoped non-persisting pass
        # records no baseline (`delta` is None), so its change clause is dropped —
        # the bare `_At-risk works: N._`, exactly when the delta has no baseline.
        "at_risk_headline": at_risk_headline(
            current["at_risk"],
            None if delta is None else delta["at_risk"]["change"],
        ),
        # the readable peer-divergence line (roadmap H283): the unresolved-conflict
        # count + its signed movement since the last run, the readable counterpart of
        # the snapshot's `conflicts` scalar (H279, the conflict-over-time leg that
        # snapshot deferred). A scoped non-persisting pass records no baseline
        # (`delta` is None), so its change clause is dropped — the bare
        # `_Conflicts: N._`, exactly when the delta has no baseline. Unlike `at_risk`
        # (whole-library only — works span sources), the conflict count is
        # source-attributable, so a `--source` pass narrows it to <S> (H279).
        "conflicts_headline": conflicts_headline(
            current["conflicts"],
            None if delta is None else delta["conflicts"]["change"],
        ),
        # the readable archive-integrity line (roadmap H298/H299): the count of
        # archived priors whose advertised `prior_hash` diverges from their snapshot
        # body (`doctor`'s `custody.archive`, H293), plus its signed movement since the
        # last run (H299) — surfaced for the scheduled pass an operator skims, which
        # was previously blind to this axis. The *count* is rendered from the live
        # audit's archive block (not the distilled snapshot, which keeps only the
        # `archive_mismatched` scalar `status` reads), so it converges with `doctor`'s
        # `custody.archive.mismatched` by construction (only the clause is added); the
        # *change* is the delta's `archive_mismatched.change`. A scoped non-persisting
        # pass records no baseline (`delta` is None) → the bare H298 line; a `--source`
        # pass also leaves the block `status: "skipped"` → `None` regardless (the
        # `attention` stable-shape precedent). Never a fabricated steady `_Archive: 0
        # …_`, but a fall to zero (a repaired backup) is surfaced (H299).
        "archive_integrity_headline": archive_integrity_headline(
            report["custody"].get("archive", {}),
            None if delta is None else delta["archive_mismatched"]["change"],
        ),
        # the readable content-duplicate line (roadmap H327/H330): the count of
        # byte-identical holding groups + their member total (`doctor`'s
        # `custody.content_duplicates`, H325), plus its signed movement since the last
        # run (H330) — surfaced for the scheduled pass an operator skims, which was
        # previously blind to this redundancy axis. The *count* is rendered from the
        # *same* live audit block `doctor` reports (not the distilled snapshot scalars,
        # which `status` reads), so it converges with `doctor`'s
        # `custody.content_duplicates` and the `status` scalars by construction; the
        # *change* is the delta's `content_duplicate_groups.change`. A scoped
        # non-persisting pass records no baseline (`delta` is None) → the bare H327 line;
        # a `--source` pass also leaves the block `status: "skipped"` → `None` regardless
        # (a content group spans sources). **Omit-when-clean stays unconditional**: unlike
        # the archive line (H299), there is no fall-to-zero "repaired backup" line —
        # content duplicates are report-only, never a defect (no `--fix` merge, H325).
        "duplicates_headline": duplicates_headline(
            report["custody"].get("content_duplicates", {}),
            None if delta is None else delta["content_duplicate_groups"]["change"],
        ),
        # the readable whole-library posture line (roadmap H369/H370): `doctor`'s
        # `custody.posture` verdict (sound/attention/at_risk) + its contributing reasons,
        # distilled into one line for the scheduled pass an operator skims — the readable
        # counterpart of the snapshot's `posture` scalar `status` carries (H370). Rendered
        # from the *same* live audit block `doctor` reports (not the distilled snapshot),
        # so it converges with `doctor`'s `custody.posture` and the `status` scalar by
        # construction. **Unlike every other headline it is rendered always** — including
        # the clean `sound` verdict — because it names the *whole-library* custody verdict,
        # and the one line that says "all clear" has briefing value (the H370 resolve, the
        # documented divergence from the omit-when-clean `_Archive:_`/`_Duplicates:_`
        # siblings). The cross-run posture-movement clause (`sound → at_risk`, roadmap
        # H372) is read off the delta's new `posture` axis: `delta["posture"]["before"]`
        # is the prior verdict band, or `None` when there is no baseline (a first run, or
        # a scoped non-persisting pass with `delta` None) → the bare point-in-time line,
        # exactly when the delta has no baseline (the at_risk/conflicts movement
        # precedent). Under `--source` the verdict reflects only the source-attributable
        # axes (the whole-library alarms skip), exactly as the `_assess_custody_posture`
        # fold reports.
        "posture_headline": posture_headline(
            report["custody"].get("posture", {}).get("verdict", "sound"),
            report["custody"].get("posture", {}).get("reasons", []),
            None if delta is None else delta["posture"]["before"],
        ),
        "by_source": by_source,
        "attention": weakest_source(by_source),
        # the consolidation-level custody alarm (roadmap H263): the works no
        # representation safely holds, the work-level counterpart of `attention`.
        # Whole-library only (a work spans sources), so a `--source` pass carries
        # the skipped default; live-pass only, like `attention`/`by_source`.
        "at_risk_works": report_at_risk_works(report),
        "enrichment_by_source": report_enrichment_by_source(report),
        "summary_by_source": report_summary_by_source(report),
        "delta": delta,
        "issues": report["issues"],
        "suggested": suggest_repairs(report, source=source),
        # the content-identity prune guidance (roadmap H356): per-group keep copy +
        # the `scrolls rm` that prunes the redundant copies — report-only, never a
        # `doctor --fix` step (the content-duplicate finding has no auto-fix, H337).
        # Empty on a clean library or a `--source`-scoped pass (no `groups`).
        "duplicate_prunes": suggest_duplicate_prunes(content_dupes, dupe_items),
    }
