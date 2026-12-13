# 0121: The phone companion reads a snapshot

Date: 2026-11-29

Status: accepted

## Context

Scrolls is a Python CLI over a library on one Mac. The request was to bring it
to iOS, as a port or as a companion.

A port is not available. The capture pipeline borrows the logged-in desktop
browser session ([0108](0108-x-bookmarks-native-sync.md),
[0113](0113-collection-on-ramp-contract.md)), and iOS gives an app no
route to another browser's cookie store. A phone that re-implemented capture
would also be a second custodian with its own drift verdicts.

The phone is still where saved things get read, and where new things get
found. So the useful shape is a reader plus a capture queue, with the Mac
remaining the only custodian.

## Decision

- **The Mac writes a snapshot.** `scrolls export snapshot <path>` writes one
  SQLite file holding every item, its rendered scroll, the custody ledger, and
  the search index. `src/scrolls/snapshot_export.py` owns the format.
- **Custody is computed once, by the canonical code.** Fidelity, drift posture,
  `last_checked`, the open-conflict flag, the classification method and the
  content-duplicate flag are stored columns. The phone never re-derives them,
  so it cannot disagree with `list` or `search`.
- **Search parity is structural.** The snapshot's FTS5 table has the library's
  four columns in the library's order over the same raw text, and the app
  builds the same quoted-token `MATCH` with the same BM25 weights.
- **The scroll travels byte-exact.** The `scroll` column is the output of
  `render_markdown`, the same bytes `scrolls md` writes. The app renders it and
  can hand it on as a `.md` file.
- **The snapshot is a view, never a backup.** It omits `raw_text` and media
  files, and says so in its `meta` table. `scrolls export items` stays the
  model-complete export.
- **The app is a native SwiftUI reader.** `ios/` holds the Xcode project. It
  opens the snapshot read-only, and makes no network request of its own.
- **Snapshots arrive as files.** The app takes one from the Files picker, from
  "Open in Scrolls", or from its own Documents folder. There is no server, no
  account, and no sync service.
- **Phone captures are a queue, not custody.** The share sheet and the app
  queue URLs on the phone and say plainly that they are not yet held. The queue
  leaves as a Netscape bookmark file, which `scrolls import bookmarks` already
  reads.

## Custody and scope

- **§2.1, custody stays with one steward.** The phone holds a copy of the view
  and a list of intentions. It never fetches, verifies, or records an event.
- **§2.2, raw is sacred.** Every snapshot column is re-derivable from the
  library, and the export never writes to the library it reads.
- **§2.3 and §2.4, fidelity and drift travel with every row.** The list, the
  search results and the item page all show both, and the ledger timeline shows
  every axis under its own name.
- **§2.5, the library is a way-station.** The capture queue leaves in a format
  an existing importer reads, so nothing is stranded on the phone.
- **§2.6, one contract across surfaces.** Derived values are stored rather than
  re-implemented in Swift.
- **§4, no cloud sync and no remote account.** File transfer is the whole
  delivery mechanism.

Not in this slice:

- **Media files.** The snapshot carries each item's media refs but no bytes.
  The app lists them and states where they are held. A media sidecar in the
  shape of [0115](0115-bundle-media-sidecar.md) is the natural follow-up.
- **A linked folder.** Re-reading a snapshot from a folder the user picks would
  make delivery automatic through whatever file provider they already use.
- **Works clustering and the `stale_*` filters.** Neither is reproducible
  without the live library.

## Verification

- **The format is tested where it is written.** `tests/test_snapshot_export.py`
  pins the schema, the stored custody columns against `list`, and search
  results against `search`.
- **The two languages share fixtures.** A snapshot written by the Python
  exporter is committed under `ios/ScrollsCore/Tests/ScrollsCoreTests/Fixtures`
  and read by the Swift tests. A bookmark file written by the Swift queue is
  read back by `load_bookmark_export` in the Python suite.
- **The app is tested on a simulator.** `ios/ScrollsUITests` drives the fixture
  snapshot through browse, search, the item page and the capture queue.
