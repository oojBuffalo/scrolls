import Foundation
import Testing
@testable import ScrollsCore

/// The two files the Mac and the phone exchange, each tested against the
/// other side's real output rather than a hand-built stand-in.
///
/// - `fixture.scrollsnap` is written by `ios/scripts/make_fixture_snapshot.py`
///   through the Python exporter.
/// - `captures-golden.html` is what `BookmarkFile.render` emits for
///   `goldenCaptures`; `tests/test_snapshot_export.py` reads it back through
///   `load_bookmark_export`.
@Suite struct CrossLanguageTests {
    private static func fixture(_ name: String, _ ext: String) throws -> URL {
        try #require(Bundle.module.url(forResource: name, withExtension: ext, subdirectory: "Fixtures"))
    }

    static let goldenCaptures: [Capture] = [
        Capture(id: UUID(uuidString: "00000000-0000-0000-0000-000000000001")!,
                url: "https://Example.com:443/a?x=1&UTM_source=feed&y=2#section", title: "Ampersands & <angles> \"quoted\"",
                tags: ["phone", "to read"], note: "A note with <b>markup</b>",
                capturedAt: Date(timeIntervalSince1970: 1_780_000_000)),
        Capture(id: UUID(uuidString: "00000000-0000-0000-0000-000000000002")!,
                url: "https://en.wikipedia.org/wiki/SQLite",
                capturedAt: Date(timeIntervalSince1970: 1_780_000_060)),
    ]

    @Test func readsASnapshotWrittenByThePythonExporter() async throws {
        let url = try Self.fixture("fixture", "scrollsnap")
        let meta = try await SnapshotInstaller.validate(at: url)
        #expect(meta.formatVersion == SnapshotStore.supportedFormatVersion)
        #expect(meta.itemCount == 12 && meta.eventCount == 9)
        #expect(meta.exportedAt == "2026-01-02T03:04:05+00:00")
        #expect(meta.omits.contains("raw_text"))

        let store = try SnapshotStore(url: url)
        let rows = try await store.items(ItemQuery(sort: .savedOldest, limit: nil))
        #expect(rows.count == 12)
        #expect(try await store.count(ItemQuery(drift: "drifted")) == 1)
        #expect(try await store.count(ItemQuery(attentionOnly: true)) == 4)  // drifted, rotted, error, open conflict
        #expect(try await store.count(ItemQuery(category: "")) == 2)

        // Every row decodes in full and renders, including the untitled reference-only one.
        for row in rows {
            let detail = try #require(try await store.item(id: row.id))
            #expect(detail.fidelity == row.fidelity && detail.drift == row.drift)
            #expect(ScrollHTML.page(for: detail.scroll).contains("</html>"))
        }
        let drifted = try #require(try await store.item(id: "wikipedia:en:Fixture_Drifted"))
        #expect(try await store.events(itemID: drifted.id).first?.status == "drifted")

        let hits = try await store.items(ItemQuery(text: "fixture graph"))
        #expect(hits.first?.matchStrength == .strong)
        #expect(Set(hits.prefix(2).map(\.id)) == ["wikipedia:en:Fixture_Graph", "wikipedia:en:Fixture_Mirror"])
    }

    @Test func bookmarkFileMatchesTheGoldenThePythonImporterReads() throws {
        let golden = try String(contentsOf: Self.fixture("captures-golden", "html"), encoding: .utf8)
        #expect(BookmarkFile.render(Self.goldenCaptures) == golden)

        // The Python bookmark importer stores this URL after normalization.
        let queue = CaptureQueue(directory: TestSnapshot.scratchDirectory())
        let queued = try queue.add(url: Self.goldenCaptures[0].url)
        #expect(queue.reconcile(heldURLs: ["https://example.com/a?x=1&y=2"]) == [queued])
    }
}
