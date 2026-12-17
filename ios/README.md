# Scrolls for iOS

A native SwiftUI companion for a Scrolls library that lives on your Mac. It
opens a read-only snapshot of the library, shows how well each scroll is held,
and queues links you find on the phone for the Mac to capture.

The Mac is the only custodian. The phone never fetches, verifies, syncs or
holds raw captures. The decision and its reasons are in
[ADR 0121](../docs/adr/0121-phone-companion-reads-a-snapshot.md).

## What it is, and what it is not

- **Is:** a reader with search, filters, a custody view per scroll, and an
  Inbox that queues URLs.
- **Is not:** a backup, a second library, or a capture client. Nothing on the
  phone is held until your Mac ingests it.
- **Never online by itself:** the app fetches nothing. A link you tap in a scroll opens in Safari.

## What is in this folder

| Target | Kind | What it does |
| --- | --- | --- |
| `Scrolls` | iOS app | Library, Custody and Inbox tabs; the reader; snapshot import |
| `ScrollsShare` | Share extension | "Save to Scrolls" in the share sheet; adds the page URL to the Inbox queue |
| `ScrollsUITests` | XCUITest bundle | End-to-end tests against the committed fixture snapshot |
| `ScrollsCore` | Swift package | Snapshot reader, search, rendering and the capture queue; no UI |

Other folders: `Config/` holds the build settings and Info plists, and
`scripts/` holds the fixture generator.

## Requirements

- **Xcode 27** with the iOS 27 SDK.
- **iOS 18.0 or later** as the deployment target.
- **Swift 6** language mode.
- **Scrolls on the Mac**, with a `scrolls` that has `export snapshot`.

## First-time setup

Signing is personal, so it is kept out of the repository.

1. Copy `Config/Local.xcconfig.example` to `Config/Local.xcconfig`. The copy is
   gitignored.
2. Set `DEVELOPMENT_TEAM` in it to your Apple developer team id.
3. If the bundle id is taken on your team, change `SCROLLS_BUNDLE_ID` in
   `Config/Base.xcconfig`. The share extension and the App Group derive their
   ids from it.

A simulator build needs none of this.

## Build and run on a simulator

1. Open `Scrolls.xcodeproj` in Xcode.
2. Pick the **Scrolls** scheme and an iPhone simulator.
3. Press Run.

The app starts on onboarding until a snapshot is installed. To try it, import
`ScrollsCore/Tests/ScrollsCoreTests/Fixtures/fixture.scrollsnap`, a synthetic
library of twelve scrolls.

## Installing on a phone

Signing is automatic with the team set in `Local.xcconfig`. The phone must be
paired with this Mac, unlocked, and have Developer Mode on.

**Build.** The share extension and the app share the capture queue through an
App Group, and Xcode can only provision that with an Apple ID signed in under
Xcode → Settings → Accounts:

```bash
cd ios
xcodebuild -project Scrolls.xcodeproj -scheme Scrolls -configuration Release \
  -destination 'generic/platform=iOS' -derivedDataPath DerivedData \
  -allowProvisioningUpdates build
```

**Build without an account.** A team wildcard profile that is already on the
Mac cannot carry an App Group. Sign without it and everything works except
"Save to Scrolls" in the share sheet; links are added from the Inbox instead,
and the Inbox says so:

```bash
xcodebuild -project Scrolls.xcodeproj -scheme Scrolls -configuration Release \
  -destination 'generic/platform=iOS' -derivedDataPath DerivedData \
  CODE_SIGN_ENTITLEMENTS="$PWD/Config/NoAppGroup.entitlements" build
```

**Install, hand it a snapshot, launch.** `<device>` is the phone's name or
UDID from `xcrun devicectl list devices`:

```bash
xcrun devicectl device install app --device <device> \
  DerivedData/Build/Products/Release-iphoneos/Scrolls.app
scrolls export snapshot ~/Desktop/library.scrollsnap
xcrun devicectl device copy to --device <device> \
  --domain-type appDataContainer --domain-identifier com.oojbuffalo.scrolls \
  --source ~/Desktop/library.scrollsnap --destination Documents/library.scrollsnap
xcrun devicectl device process launch --device <device> com.oojbuffalo.scrolls
```

Use a regular snapshot file. The installer refuses folders and symbolic links
at either end of an import. It validates a local copy before replacing the
installed snapshot.

The app installs the file from its Documents folder on launch and removes it
from there.

## Tests

**Core tests** need no simulator:

```bash
cd ios/ScrollsCore && swift test
```

**UI tests** drive the app on a simulator. List yours with
`xcrun simctl list devices available`, then:

```bash
cd ios && xcodebuild -project Scrolls.xcodeproj -scheme Scrolls \
  -destination 'platform=iOS Simulator,id=<simulator-udid>' \
  -parallel-testing-enabled NO test
```

In debug builds, `SCROLLS_UITEST_RESET=1` starts with an empty snapshot
and Inbox in a fresh temporary directory. `SCROLLS_UITEST_SNAPSHOT=<path>`
installs a fixture there. `SCROLLS_UITEST_DOCUMENTS=<path>` simulates a file
arriving in a temporary Documents folder. Either fixture hook isolates
the launch on its own. The normal snapshot, Documents folder and shared
capture queue stay untouched.

## Shared fixtures

Two files are asserted from both languages, so a format change cannot pass on
one side only. Both live in `ScrollsCore/Tests/ScrollsCoreTests/Fixtures/`.

| File | Written by | Checked by |
| --- | --- | --- |
| `fixture.scrollsnap` | the real Python exporter | `CrossLanguageTests.swift` reads it; `tests/test_snapshot_export.py` rebuilds it and compares |
| `captures-golden.html` | `BookmarkFile.render` in Swift | `CrossLanguageTests.swift` asserts the bytes; `tests/test_snapshot_export.py` imports it with `load_bookmark_export` |

**Refresh the snapshot** from the repository root after the exporter changes:

```bash
PYTHONPATH=src python ios/scripts/make_fixture_snapshot.py \
  ios/ScrollsCore/Tests/ScrollsCoreTests/Fixtures/fixture.scrollsnap
```

The script seeds a throwaway library, never `~/.scrolls`, and uses a fixed
`exported_at`, so re-running gives the same content.

**Refresh the bookmark golden** by hand. It has no generator: edit the file to
match what `BookmarkFile.render` now emits for `goldenCaptures`, then run both
test suites. The Python test also checks that `scrolls import bookmarks` still
reads it.

## Day to day

1. **On the Mac,** write a snapshot:

   ```bash
   scrolls export snapshot ~/Desktop/library.scrollsnap
   ```

2. **Get the file onto the phone** by any one of these:
   - **AirDrop or Files:** open the file and choose Scrolls ("Open in Scrolls").
   - **Import button:** tap Import in the app and pick the file.
   - **Documents folder:** drop it into the app's Documents folder with Finder
     file sharing. It installs the next time the app opens, unless it was
     exported before the snapshot you already have, or at the same second with
     different contents; the app says so and leaves the file alone. Only a
     byte-identical copy of the installed snapshot is removed silently.
3. **Read.** Browse, search and open scrolls. A bad file never replaces the
   snapshot you already have.
4. **Refresh** by running step 1 again. Re-exporting replaces only a Scrolls
   snapshot.

To bring links back to the Mac:

1. **Capture on the phone.** Use Share, then Save to Scrolls, or the plus button
   in the Inbox.
2. **Export.** In the Inbox, tap Export for Mac and AirDrop or save the file.
3. **Import on the Mac:**

   ```bash
   scrolls import bookmarks <file>
   ```

The Mac fetches the pages from there. Until it has captured a link, the Inbox
reads "On your Mac, not captured yet". Once the next snapshot holds its
content, the Inbox marks it done.

The Inbox compares links using the Mac bookmark importer's URL rules. It
ignores fragments, default ports and known campaign parameters, and treats
an empty path as `/`. The original queued URL stays intact. Path case,
non-default ports and the order and encoding of other query parameters
still matter.

## What the phone does not hold

- **Raw captures:** the original fetched bytes stay on the Mac.
- **Link lists:** the outbound links of each scroll are left out.
- **Media files:** images and attachments are not copied.

Custody facts such as fidelity and drift are as of the snapshot. The phone
cannot re-check anything, so a verdict is only as fresh as your last export.
