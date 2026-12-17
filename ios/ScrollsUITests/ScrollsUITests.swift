import XCTest

/// Drives the app on the simulator against the committed fixture snapshot.
///
/// Each fixture launch has fresh temporary storage, so none depends on another. The
/// fixture is the file the Python exporter wrote: 12 scrolls, from `wikipedia` and `x`,
/// with one drifted, one rotted and one error verdict, one open conflict, two content
/// duplicates and two uncategorised items.
final class ScrollsUITests: XCTestCase {
    private static let fixture: String = {
        // …/ios/ScrollsUITests/ScrollsUITests.swift → …/ios/ScrollsCore/Tests/…/fixture.scrollsnap
        let ios = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return ios.appendingPathComponent("ScrollsCore/Tests/ScrollsCoreTests/Fixtures/fixture.scrollsnap").path
    }()

    private let driftedID = "wikipedia:en:Fixture_Drifted"
    private let untitledID = "x:1004"

    override func setUp() {
        continueAfterFailure = false
    }

    // MARK: Helpers

    @MainActor
    private func launch(withSnapshot: Bool) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchEnvironment["SCROLLS_UITEST_RESET"] = "1"
        if withSnapshot { app.launchEnvironment["SCROLLS_UITEST_SNAPSHOT"] = Self.fixture }
        app.launch()
        return app
    }

    /// Any element with this accessibility identifier.
    @MainActor
    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    @MainActor
    private func waitForLabel(_ element: XCUIElement, _ label: String, timeout: TimeInterval = 15, file: StaticString = #filePath, line: UInt = #line) {
        let expectation = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", label), object: element)
        let result = XCTWaiter().wait(for: [expectation], timeout: timeout)
        XCTAssertEqual(result, .completed, "Expected label “\(label)”, found “\(element.label)”", file: file, line: line)
    }

    @MainActor
    private func waitForLabel(containing text: String, in element: XCUIElement, timeout: TimeInterval = 15, file: StaticString = #filePath, line: UInt = #line) {
        let expectation = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label CONTAINS %@", text), object: element)
        let result = XCTWaiter().wait(for: [expectation], timeout: timeout)
        XCTAssertEqual(result, .completed, "Expected a label containing “\(text)”, found “\(element.label)”", file: file, line: line)
    }

    /// Swipes `container` up until `target` is hittable.
    @MainActor
    private func scroll(_ container: XCUIElement, to target: XCUIElement, maxSwipes: Int = 8) {
        _ = target.waitForExistence(timeout: 2)
        var swipes = 0
        while !target.isHittable && swipes < maxSwipes {
            container.swipeUp()
            swipes += 1
        }
    }

    /// The library tab with the fixture installed and all 12 scrolls counted.
    @MainActor
    private func launchLibrary() -> XCUIApplication {
        let app = launch(withSnapshot: true)
        XCTAssertTrue(element(app, "library.list").waitForExistence(timeout: 30), "The library list never appeared")
        waitForLabel(element(app, "library.count"), "12 scrolls")
        return app
    }

    @MainActor
    private func openRow(_ app: XCUIApplication, id: String) {
        let row = element(app, "row.\(id)")
        scroll(element(app, "library.list"), to: row)
        XCTAssertTrue(row.waitForExistence(timeout: 10), "No row for \(id)")
        row.tap()
        XCTAssertTrue(element(app, "reader.custodyStrip").waitForExistence(timeout: 15), "The reader never showed its custody strip")
    }

    @MainActor
    private func openFilters(_ app: XCUIApplication) {
        let button = element(app, "library.filterButton")
        XCTAssertTrue(button.waitForExistence(timeout: 10))
        button.tap()
        XCTAssertTrue(element(app, "filter.sheet").waitForExistence(timeout: 10))
    }

    @MainActor
    private func closeFilters(_ app: XCUIApplication) {
        app.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(element(app, "library.list").waitForExistence(timeout: 10))
    }

    // MARK: 0. Arrival through the Documents folder

    /// Launch and scene activation both look in Documents; the file must install once, quietly.
    @MainActor
    func testSnapshotDroppedInDocumentsInstallsWithoutAnAlert() {
        let app = XCUIApplication()
        app.launchEnvironment["SCROLLS_UITEST_RESET"] = "1"
        app.launchEnvironment["SCROLLS_UITEST_DOCUMENTS"] = Self.fixture
        app.launch()
        XCTAssertTrue(element(app, "library.list").waitForExistence(timeout: 30), "The library list never appeared")
        waitForLabel(element(app, "library.count"), "12 scrolls")
        XCTAssertFalse(app.alerts.firstMatch.waitForExistence(timeout: 3), app.alerts.firstMatch.label)
    }

    // MARK: 1. No snapshot

    @MainActor
    func testOnboardingWithoutSnapshotAndInboxStillWorks() {
        let app = launch(withSnapshot: false)

        XCTAssertTrue(element(app, "onboarding.view").waitForExistence(timeout: 20), "Onboarding was not shown")
        XCTAssertTrue(element(app, "onboarding.importButton").exists)
        // CommandBlock labels its text "Command: <command>" for VoiceOver.
        let command = app.staticTexts
            .matching(NSPredicate(format: "label CONTAINS %@", "scrolls export snapshot ~/Desktop/library.scrollsnap"))
            .firstMatch
        XCTAssertTrue(command.waitForExistence(timeout: 5), "The export command is not shown")

        // The Custody tab shows the same onboarding.
        app.tabBars.buttons["Custody"].tap()
        XCTAssertTrue(element(app, "onboarding.importButton").waitForExistence(timeout: 10))

        // The Inbox works with no snapshot.
        app.tabBars.buttons["Inbox"].tap()
        XCTAssertTrue(element(app, "inbox.empty").waitForExistence(timeout: 10))
        let add = element(app, "inbox.addButton")
        XCTAssertTrue(add.isHittable)
        add.tap()
        XCTAssertTrue(element(app, "inbox.urlField").waitForExistence(timeout: 10))
    }

    // MARK: 2. Library

    @MainActor
    func testLibraryShowsAllScrollsWithCustodyBadges() {
        let app = launchLibrary()

        let drifted = element(app, "row.\(driftedID)")
        scroll(element(app, "library.list"), to: drifted)
        XCTAssertTrue(drifted.waitForExistence(timeout: 10))
        XCTAssertTrue(drifted.label.contains("Fixture drifted article"), drifted.label)
        XCTAssertTrue(drifted.label.contains("Fidelity: Held in full"), drifted.label)
        XCTAssertTrue(drifted.label.contains("Drift: Drifted"), drifted.label)

        let rotted = element(app, "row.wikipedia:en:Fixture_Rotted")
        scroll(element(app, "library.list"), to: rotted)
        XCTAssertTrue(rotted.label.contains("Drift: Source gone"), rotted.label)

        // The conflict mark and the duplicate mark show on the rows that carry them.
        let conflicted = element(app, "row.x:1002")
        scroll(element(app, "library.list"), to: conflicted)
        XCTAssertTrue(conflicted.label.contains("Open import conflict"), conflicted.label)
        let duplicate = element(app, "row.wikipedia:en:Fixture_Graph")
        scroll(element(app, "library.list"), to: duplicate)
        XCTAssertTrue(duplicate.label.contains("Content duplicate"), duplicate.label)
    }

    // MARK: 3. Search

    @MainActor
    func testSearchNarrowsClearsAndReportsNoMatches() {
        let app = launchLibrary()

        let search = app.searchFields.firstMatch
        XCTAssertTrue(search.waitForExistence(timeout: 10))
        search.tap()
        search.typeText("fixture graph")
        waitForLabel(element(app, "library.count"), "2 of 12")
        XCTAssertTrue(element(app, "row.wikipedia:en:Fixture_Graph").waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "row.wikipedia:en:Fixture_Mirror").waitForExistence(timeout: 10))

        // Clear by deleting what was typed.
        search.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: "fixture graph".count))
        waitForLabel(element(app, "library.count"), "12 scrolls")

        search.typeText("zzzqqqxx")
        let results = app.staticTexts["No matches"]
        XCTAssertTrue(results.waitForExistence(timeout: 10), "No empty state for a search with no hits")
        waitForLabel(element(app, "library.count"), "0 of 12")
    }

    // MARK: 4. Filters

    @MainActor
    func testFilterByDriftShowsOneRowAndARemovableChip() {
        let app = launchLibrary()

        openFilters(app)
        let drifted = element(app, "filter.drift.drifted")
        scroll(element(app, "filter.sheet"), to: drifted)
        XCTAssertTrue(drifted.waitForExistence(timeout: 10), "No Drifted choice in the filter sheet")
        XCTAssertTrue(drifted.label.contains("Drifted"), drifted.label)
        drifted.tap()
        closeFilters(app)

        waitForLabel(element(app, "library.count"), "1 of 12")
        XCTAssertTrue(element(app, "row.\(driftedID)").waitForExistence(timeout: 10))
        let chip = app.buttons["Remove filter Drift: Drifted"]
        XCTAssertTrue(chip.waitForExistence(timeout: 10), "The filter chip is missing")

        chip.tap()
        waitForLabel(element(app, "library.count"), "12 scrolls")
        XCTAssertFalse(chip.exists)
    }

    @MainActor
    func testNeedsAttentionFilterYieldsTheFourAttentionItems() {
        let app = launchLibrary()

        openFilters(app)
        let toggle = element(app, "filter.attention")
        XCTAssertTrue(toggle.waitForExistence(timeout: 10))
        toggle.switches.firstMatch.tap()
        closeFilters(app)

        waitForLabel(element(app, "library.count"), "4 of 12")
        // Drifted, rotted, check error, and the open import conflict.
        for id in [driftedID, "wikipedia:en:Fixture_Rotted", "x:1005", "x:1002"] {
            let row = element(app, "row.\(id)")
            scroll(element(app, "library.list"), to: row)
            XCTAssertTrue(row.exists, "Attention row \(id) is missing")
        }
        XCTAssertTrue(app.buttons["Remove filter Needs attention"].exists)
        XCTAssertTrue(element(app, "library.clearFilters").exists)
    }

    // MARK: 5. Reader and custody sheet

    @MainActor
    func testDriftedItemShowsCustodyStripAndLedger() {
        let app = launchLibrary()
        openRow(app, id: driftedID)

        let strip = element(app, "reader.custodyStrip")
        XCTAssertTrue(strip.label.contains("Drifted"), strip.label)
        XCTAssertTrue(strip.label.contains("Held in full"), strip.label)
        XCTAssertTrue(element(app, "reader.web").waitForExistence(timeout: 15), "The reader's web view is missing")

        strip.tap()
        let sheet = element(app, "custody.sheet")
        XCTAssertTrue(sheet.waitForExistence(timeout: 10))
        let headline = element(app, "custody.headline")
        XCTAssertTrue(headline.waitForExistence(timeout: 10))
        XCTAssertEqual(headline.label, "Fidelity: Held in full")

        let asOf = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'As of this snapshot'")).firstMatch
        scroll(sheet, to: asOf, maxSwipes: 3)
        XCTAssertTrue(asOf.exists, "The “As of this snapshot” line is missing")

        let ledger = app.descendants(matching: .any)
            .matching(NSPredicate(format: "label BEGINSWITH 'Source drifted'")).firstMatch
        scroll(sheet, to: ledger)
        XCTAssertTrue(ledger.exists, "The ledger has no “Source drifted” row")
        XCTAssertTrue(ledger.label.contains("Re-check"), ledger.label)
    }

    @MainActor
    func testConflictAndSnapshotAgeAreSpokenNotOnlyShown() {
        let app = launchLibrary()
        // The list says how old the snapshot behind every row is.
        let age = element(app, "library.snapshotAge")
        XCTAssertTrue(age.waitForExistence(timeout: 10), "The Library shows no snapshot age")
        // The fixture was exported 2026-01-02, so it is always past the 14-day mark.
        XCTAssertTrue(age.label.hasPrefix("Snapshot from"), age.label)
        XCTAssertTrue(age.label.contains("may be out of date"), age.label)

        openRow(app, id: "x:1002")
        let strip = element(app, "reader.custodyStrip")
        XCTAssertTrue(strip.label.contains("open import conflict"), strip.label)
        XCTAssertTrue(strip.label.contains("as of a snapshot from"), strip.label)
    }

    @MainActor
    func testUntitledReferenceOnlyItemOpensAndReadsReferenceOnly() {
        let app = launchLibrary()

        // The untitled item falls back to its URL in the list.
        let row = element(app, "row.\(untitledID)")
        scroll(element(app, "library.list"), to: row)
        XCTAssertTrue(row.waitForExistence(timeout: 10))
        XCTAssertTrue(row.label.contains("Fidelity: Reference only"), row.label)
        row.tap()

        let strip = element(app, "reader.custodyStrip")
        XCTAssertTrue(strip.waitForExistence(timeout: 15), "The untitled item did not open")
        XCTAssertTrue(strip.label.contains("Reference only"), strip.label)
        XCTAssertTrue(strip.label.contains("never checked"), strip.label)

        strip.tap()
        let headline = element(app, "custody.headline")
        XCTAssertTrue(headline.waitForExistence(timeout: 10))
        XCTAssertEqual(headline.label, "Fidelity: Reference only")
    }

    // MARK: 6. Custody tab

    @MainActor
    func testCustodyTabShowsSnapshotAndLinksToAttention() {
        let app = launchLibrary()

        app.tabBars.buttons["Custody"].tap()
        XCTAssertTrue(element(app, "custody.list").waitForExistence(timeout: 15))
        XCTAssertTrue(element(app, "custody.snapshotCard").waitForExistence(timeout: 10))

        let count = app.descendants(matching: .any)
            .matching(NSPredicate(format: "label BEGINSWITH 'Scrolls' AND label CONTAINS '12'")).firstMatch
        XCTAssertTrue(count.waitForExistence(timeout: 10), "The snapshot card does not show 12 scrolls")

        let sentence = app.staticTexts["A view of your library, not a backup — raw captures, link lists and media files stay on your Mac."]
        XCTAssertTrue(sentence.waitForExistence(timeout: 10), "The “not a backup” sentence is missing")

        let verdict = element(app, "custody.verdict")
        XCTAssertTrue(verdict.waitForExistence(timeout: 10))
        XCTAssertEqual(verdict.label, "Posture: Needs attention")

        let attention = element(app, "custody.attention")
        scroll(element(app, "custody.list"), to: attention)
        XCTAssertTrue(attention.label.contains("Needs attention (4)"), attention.label)
        attention.tap()

        waitForLabel(element(app, "library.count"), "4 of 12")
        XCTAssertTrue(app.buttons["Remove filter Needs attention"].waitForExistence(timeout: 10))
    }

    // MARK: 7. Inbox

    /// Either fixture hook must isolate its Inbox, even without the reset flag.
    @MainActor
    func testFixtureLaunchesKeepTheirInboxesSeparateWithoutReset() {
        let app = XCUIApplication()
        app.launchEnvironment["SCROLLS_UITEST_SNAPSHOT"] = Self.fixture
        app.launch()
        waitForLabel(element(app, "library.count"), "12 scrolls")
        app.tabBars.buttons["Inbox"].tap()
        XCTAssertTrue(element(app, "inbox.empty").waitForExistence(timeout: 15))
        addLink(app, "https://example.com/fixture-only")
        XCTAssertTrue(element(app, "inbox.list").waitForExistence(timeout: 10))
        app.terminate()

        app.launchEnvironment.removeValue(forKey: "SCROLLS_UITEST_SNAPSHOT")
        app.launchEnvironment["SCROLLS_UITEST_DOCUMENTS"] = Self.fixture
        app.launch()
        waitForLabel(element(app, "library.count"), "12 scrolls")
        app.tabBars.buttons["Inbox"].tap()
        XCTAssertTrue(element(app, "inbox.empty").waitForExistence(timeout: 15))
        XCTAssertFalse(element(app, "inbox.exportButton").isEnabled)
    }

    @MainActor
    func testInboxQueuesRejectsDeletesAndGatesExport() {
        let app = launch(withSnapshot: false)
        app.tabBars.buttons["Inbox"].tap()
        XCTAssertTrue(element(app, "inbox.empty").waitForExistence(timeout: 15))

        let export = element(app, "inbox.exportButton")
        XCTAssertTrue(export.exists)
        XCTAssertFalse(export.isEnabled, "Export must be disabled with nothing queued")

        // Add a link.
        addLink(app, "https://example.com/a")
        XCTAssertTrue(element(app, "inbox.list").waitForExistence(timeout: 10))
        let capture = app.descendants(matching: .any)
            .matching(NSPredicate(format: "identifier BEGINSWITH 'capture.'")).firstMatch
        XCTAssertTrue(capture.waitForExistence(timeout: 10), "The queued link did not appear")
        XCTAssertTrue(capture.label.contains("example.com/a"), capture.label)
        XCTAssertTrue(capture.label.contains("Queued"), capture.label)
        XCTAssertTrue(export.isEnabled, "Export must be enabled once something is queued")

        // The same link again is refused.
        element(app, "inbox.addButton").tap()
        let field = element(app, "inbox.urlField")
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("https://example.com/a")
        element(app, "inbox.saveButton").tap()
        let duplicate = element(app, "inbox.error")
        XCTAssertTrue(duplicate.waitForExistence(timeout: 10), "No error for a duplicate")
        waitForLabel(containing: "already in the queue", in: duplicate)

        // Something that is not a URL is refused.
        field.tap()
        field.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: "https://example.com/a".count))
        field.typeText("notaurl")
        element(app, "inbox.saveButton").tap()
        let invalid = element(app, "inbox.error")
        XCTAssertTrue(invalid.waitForExistence(timeout: 10), "No error for a non-URL")
        waitForLabel(containing: "Only http and https", in: invalid)
        app.buttons["Cancel"].tap()
        XCTAssertTrue(element(app, "inbox.list").waitForExistence(timeout: 10))
        XCTAssertEqual(
            app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'capture.'")).count, 1,
            "A refused link must not be queued")

        // Swipe to delete.
        capture.swipeLeft()
        let delete = app.buttons["Delete"]
        XCTAssertTrue(delete.waitForExistence(timeout: 10))
        delete.tap()
        XCTAssertTrue(element(app, "inbox.empty").waitForExistence(timeout: 10), "The queue should be empty again")
        XCTAssertFalse(element(app, "inbox.exportButton").isEnabled)
    }

    @MainActor
    private func addLink(_ app: XCUIApplication, _ url: String) {
        element(app, "inbox.addButton").tap()
        let field = element(app, "inbox.urlField")
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText(url)
        element(app, "inbox.saveButton").tap()
    }
}
