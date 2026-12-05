import Foundation
import Testing
@testable import ScrollsCore

private func ids(_ rows: [ItemRow]) -> [String] { rows.map(\.id) }

@Suite struct SnapshotOpenTests {
    @Test func opensContractSnapshotAndReadsMeta() async throws {
        let (store, _) = try TestSnapshot.store()
        let meta = try await store.meta()
        #expect(meta.generator == "scrolls 0.0.0-test")
        #expect(meta.formatVersion == 1)
        #expect(meta.librarySchemaVersion == 42)
        #expect(meta.itemCount == 10)
        #expect(meta.eventCount == 7)
        #expect(meta.omits == ["raw_text", "links", "media_files"])
        #expect(meta.headline == "10 items, 1 drifted")
        #expect(meta.exportedAtDate == Date(timeIntervalSince1970: 1_795_953_600))
        #expect(meta.custody.score == 87.5)
        #expect(meta.custody.tiers["full"] == 6)
        #expect(meta.custody.drift["drifted"] == 1)
        #expect(meta.custody.coverage?.verified == 1 && meta.custody.coverage?.total == 8)
        #expect(meta.custody.postureVerdict == "attention")
        #expect(meta.custody.postureReasons == ["1 drifted"])
        #expect(meta.custody.conflicts == 1)
        #expect(meta.custody.raw["future_field"] == .bool(true))
        #expect(meta.bySource["web"]?["items"]?.intValue == 6)
    }

    @Test func rejectsNewerFormat() throws {
        var options = TestSnapshot.Options()
        options.userVersion = 2
        let url = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), options: options)
        #expect(throws: SnapshotError.newerThanApp(snapshotVersion: 2, supportedVersion: 1)) {
            _ = try SnapshotStore(url: url)
        }
    }

    @Test func rejectsWrongApplicationIDAndVersionZero() throws {
        var options = TestSnapshot.Options()
        options.applicationID = 12345
        let wrongID = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), options: options)
        #expect(throws: SnapshotError.self) { _ = try SnapshotStore(url: wrongID) }
        do { _ = try SnapshotStore(url: wrongID) } catch let error as SnapshotError {
            guard case .notASnapshot = error else { Issue.record("expected notASnapshot, got \(error)"); return }
        }
        options = TestSnapshot.Options()
        options.userVersion = 0
        let zero = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), options: options)
        #expect(throws: SnapshotError.self) { _ = try SnapshotStore(url: zero) }
    }

    @Test func rejectsTextFileMissingTablesAndMissingFile() throws {
        let directory = TestSnapshot.scratchDirectory()
        let text = directory.appendingPathComponent("notes.scrollsnap")
        try "hello, this is not sqlite at all".write(to: text, atomically: true, encoding: .utf8)
        do { _ = try SnapshotStore(url: text); Issue.record("text file opened") } catch let error as SnapshotError {
            guard case .notASnapshot = error else { Issue.record("got \(error)"); return }
        }
        var options = TestSnapshot.Options()
        options.includeSchema = false
        let bare = TestSnapshot.make(in: directory, name: "bare.scrollsnap", options: options)
        do { _ = try SnapshotStore(url: bare); Issue.record("schema-less opened") } catch let error as SnapshotError {
            guard case .notASnapshot(let reason) = error else { Issue.record("got \(error)"); return }
            #expect(reason.contains("missing tables"))
        }
        let missing = directory.appendingPathComponent("nope.scrollsnap")
        do { _ = try SnapshotStore(url: missing); Issue.record("missing opened") } catch let error as SnapshotError {
            guard case .cannotOpen = error else { Issue.record("got \(error)"); return }
        }
    }

    @Test func queryingLeavesFileBytesAndDirectoryUntouched() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let url = TestSnapshot.make(in: directory)
        let before = try Data(contentsOf: url)
        let listing = try FileManager.default.contentsOfDirectory(atPath: directory.path).sorted()
        let store = try SnapshotStore(url: url)
        _ = try await store.items(ItemQuery(text: "swift"))
        _ = try await store.facets()
        _ = try await store.item(id: "a01")
        _ = try await store.events(itemID: "a02")
        #expect(try Data(contentsOf: url) == before)
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path).sorted() == listing)
    }

    @Test func pathWithSpecialCharactersOpens() async throws {
        let directory = TestSnapshot.scratchDirectory().appendingPathComponent("odd dir #1 100% ?x")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = TestSnapshot.make(in: directory, name: "my snap?.scrollsnap")
        let store = try SnapshotStore(url: url)
        #expect(try await store.meta().itemCount == 10)
    }
}

@Suite struct SnapshotListTests {
    @Test func listsNewestFirstByDefaultAndOldestOnRequest() async throws {
        let (store, _) = try TestSnapshot.store()
        let newest = try await store.items(ItemQuery())
        #expect(ids(newest) == ["a10", "a09", "a08", "a07", "a06", "a05", "a04", "a03", "a02", "a01"])
        let oldest = try await store.items(ItemQuery(sort: .savedOldest))
        #expect(ids(oldest) == ["a01", "a02", "a03", "a04", "a05", "a06", "a07", "a08", "a09", "a10"])
    }

    @Test func titleSortIsCaseInsensitiveAndFallsBackToURL() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(sort: .title))
        let titles = rows.map { $0.title ?? $0.url }
        #expect(titles == titles.sorted { $0.lowercased() < $1.lowercased() })
        #expect(rows.first?.displayTitle == "<script>alert(1)</script>")
    }

    @Test func limitAndOffsetPage() async throws {
        let (store, _) = try TestSnapshot.store()
        #expect(ids(try await store.items(ItemQuery(limit: 3))) == ["a10", "a09", "a08"])
        #expect(ids(try await store.items(ItemQuery(limit: 2, offset: 3))) == ["a07", "a06"])
        #expect(try await store.items(ItemQuery(limit: nil)).count == 10)
        #expect(ids(try await store.items(ItemQuery(sort: .savedOldest, limit: nil, offset: 8))) == ["a09", "a10"])
        #expect(try await store.count(ItemQuery(limit: 1)) == 10)
    }

    @Test func rowCarriesStoredCustodyColumns() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(sort: .savedOldest, limit: nil))
        let a02 = try #require(rows.first { $0.id == "a02" })
        #expect(a02.fidelity == "full" && a02.drift == "drifted" && a02.lastChecked == "2026-02-02T00:00:00+00:00")
        #expect(a02.needsAttention && a02.driftPosture == .drifted && a02.fidelityTier == .full)
        #expect(a02.snippet == nil && a02.matchStrength == nil)
        let a05 = try #require(rows.first { $0.id == "a05" })
        #expect(a05.conflict && a05.fidelity == "reference" && a05.title == nil && a05.displayTitle == a05.url)
        #expect(try #require(rows.first { $0.id == "a08" }).contentDuplicate)
        #expect(!(try #require(rows.first { $0.id == "a01" }).needsAttention))
        let a01 = try #require(rows.first { $0.id == "a01" })
        #expect(a01.author == "Ada Lovelace" && a01.publishedAt == "2025-12-31T09:30:00+00:00")
        #expect(a01.savedAt == "2026-01-01T10:00:00+00:00" && a01.domain == "example.com")
    }

    @Test func eachFilterAndTheirAND() async throws {
        let (store, _) = try TestSnapshot.store()
        #expect(Set(ids(try await store.items(ItemQuery(source: "arxiv")))) == ["a04", "a09"])
        #expect(Set(ids(try await store.items(ItemQuery(category: "programming")))) == ["a01", "a02", "a05"])
        #expect(Set(ids(try await store.items(ItemQuery(tag: "swift")))) == ["a01", "a02", "a06"])
        #expect(Set(ids(try await store.items(ItemQuery(tag: "SWIFT")))) == ["a01", "a02", "a06"])
        #expect(ids(try await store.items(ItemQuery(concept: "actor-model"))) == ["a01"])
        #expect(Set(ids(try await store.items(ItemQuery(fidelity: "partial")))) == ["a03"])
        #expect(Set(ids(try await store.items(ItemQuery(drift: "rotted")))) == ["a04"])
        #expect(ids(try await store.items(ItemQuery(source: "web", category: "programming", tag: "swift", drift: "drifted"))) == ["a02"])
        #expect(try await store.items(ItemQuery(source: "x", category: "programming")).isEmpty)
        #expect(try await store.items(ItemQuery(tag: "nonexistent")).isEmpty)
    }

    @Test func tagFilterLowercasesLikePythonForFinalSigma() async throws {
        // Python stores "ΑΣ" as "ας" (final sigma); Swift's plain lowercased() gives "ασ".
        var options = TestSnapshot.Options()
        options.items = [
            TestSnapshot.Item(id: "g1", url: "https://e.com/g", title: "Greek", savedAt: "2026-03-01T00:00:00+00:00", tags: ["ΑΣ"]),
            TestSnapshot.Item(id: "g2", url: "https://e.com/h", title: "Other", savedAt: "2026-03-02T00:00:00+00:00", tags: ["ΣΑ"]),
        ]
        options.events = []
        let (store, _) = try TestSnapshot.store(options)
        #expect(ids(try await store.items(ItemQuery(tag: "ΑΣ"))) == ["g1"])
        #expect(ids(try await store.items(ItemQuery(tag: "ας"))) == ["g1"])
        #expect(ids(try await store.items(ItemQuery(tag: "ΣΑ"))) == ["g2"])
        #expect(try await store.count(ItemQuery(tag: "ΑΣ")) == 1)
        #expect("ΑΣ".pythonLowercased == "ας" && "ΣΑΣ".pythonLowercased == "σας" && "Σ".pythonLowercased == "σ")
        #expect("ΑΣ.".pythonLowercased == "ας." && "ΑΣΑ".pythonLowercased == "ασα" && "Swift".pythonLowercased == "swift")
    }

    @Test func emptyCategoryMeansUncategorised() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(category: ""))
        #expect(Set(ids(rows)) == ["a03", "a06", "a08", "a09"])
        #expect(try await store.count(ItemQuery(category: "")) == 4)
    }

    @Test func attentionOnlyCoversDriftAndConflict() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(attentionOnly: true))
        #expect(Set(ids(rows)) == ["a02", "a04", "a05", "a07"])
        // a07 is merely unverified; only its open conflict puts it in the attention view.
        #expect(try #require(rows.first { $0.id == "a07" }).drift == "unverified")
        #expect(ids(try await store.items(ItemQuery(source: "web", attentionOnly: true, sort: .savedOldest))) == ["a02", "a05", "a07"])
    }

    @Test func countMatchesItemsAcrossFilters() async throws {
        let (store, _) = try TestSnapshot.store()
        for query in [ItemQuery(), ItemQuery(source: "web"), ItemQuery(text: "swift"), ItemQuery(text: "swift", tag: "swift"), ItemQuery(attentionOnly: true)] {
            var all = query
            all.limit = nil
            #expect(try await store.count(query) == (try await store.items(all)).count)
        }
    }

    @Test func listQueriesNeverSelectBodyText() async throws {
        // ItemRow has no body fields at all; detail is the only path to text.
        let (store, _) = try TestSnapshot.store()
        let detail = try #require(try await store.item(id: "a01"))
        #expect(detail.extractedText?.contains("Actors isolate") == true)
    }
}

@Suite struct SnapshotSearchTests {
    @Test func ranksTitleAboveSummaryAboveBody() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(text: "swift", sort: .relevance))
        #expect(ids(rows).prefix(3).elementsEqual(["a01", "a03", "a02"]))
        #expect(Set(ids(rows)) == ["a01", "a02", "a03"])
        #expect(rows[0].matchStrength == .strong)
        #expect(rows[1].matchStrength == .moderate)
        #expect(rows[2].matchStrength == .weak)
    }

    @Test func snippetCarriesPrivateUseMarkers() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(text: "swift"))
        let top = try #require(rows.first)
        let snippet = try #require(top.snippet)
        #expect(snippet.contains("\u{E000}") && snippet.contains("\u{E001}"))
        let highlighted = top.snippetSegments.filter(\.isHighlighted).map { $0.text.lowercased() }
        #expect(highlighted.contains("swift"))
        #expect(!top.snippetSegments.map(\.text).joined().contains("\u{E000}"))
    }

    @Test func multipleTokensAreAnded() async throws {
        let (store, _) = try TestSnapshot.store()
        #expect(ids(try await store.items(ItemQuery(text: "swift actors"))).first == "a03")
        #expect(Set(ids(try await store.items(ItemQuery(text: "swift actors")))) == ["a01", "a03"])
        #expect(try await store.items(ItemQuery(text: "swift zzzmissing")).isEmpty)
        #expect(Set(ids(try await store.items(ItemQuery(text: "  swift \t actors \n")))) == ["a01", "a03"])
    }

    @Test func tokensSplitByAnyWhitespaceAndQuotesAreDropped() async throws {
        let (store, _) = try TestSnapshot.store()
        let tab = try await store.items(ItemQuery(text: "swift\tactors"))
        let quoted = try await store.items(ItemQuery(text: "\"swift\" \"actors\""))
        #expect(Set(ids(tab)) == ["a01", "a03"] && Set(ids(quoted)) == ["a01", "a03"])
        #expect(Set(ids(try await store.items(ItemQuery(text: "swift\u{00A0}actors")))) == ["a01", "a03"])
        let lone = try await store.items(ItemQuery(text: "swi\"ft"))
        #expect(Set(ids(lone)) == Set(ids(try await store.items(ItemQuery(text: "swift")))))
    }

    @Test func operatorsTypedLiterallyAreJustText() async throws {
        let (store, _) = try TestSnapshot.store()
        // None of these may throw an FTS syntax error.
        for text in ["swift OR sqlite", "swift AND actors", "NOT swift", "swift*", "*", "title:swift", "NEAR(swift actors)", "swift -actors", "(swift", "swift)", "^swift", "a:b:c", "\"", "\"\"\"", "'", "swift'"] {
            _ = try await store.items(ItemQuery(text: text))
            _ = try await store.count(ItemQuery(text: text))
        }
        // `swift OR sqlite` is the AND of three literal tokens, so nothing holds them all.
        #expect(try await store.items(ItemQuery(text: "swift OR sqlite")).isEmpty)
        // A prefix star is not a wildcard.
        #expect(try await store.items(ItemQuery(text: "swif*")).isEmpty)
        // A column prefix is not a column filter; "title:swift" tokenizes as the phrase "title swift".
        #expect(try await store.items(ItemQuery(text: "title:swift")).isEmpty)
    }

    @Test func unicodeSearchesFoldDiacritics() async throws {
        let (store, _) = try TestSnapshot.store()
        #expect(ids(try await store.items(ItemQuery(text: "cafe"))) == ["a07"])
        #expect(ids(try await store.items(ItemQuery(text: "RÉSUMÉ"))) == ["a07"])
        #expect(ids(try await store.items(ItemQuery(text: "日本語"))) == ["a07"])
        #expect(ids(try await store.items(ItemQuery(text: "naive facade"))) == ["a07"])
    }

    @Test func documentTextIsSearchedAsWeak() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(text: "transformer"))
        #expect(ids(rows) == ["a04"] && rows[0].matchStrength == .weak)
        let attention = try await store.items(ItemQuery(text: "attention"))
        #expect(ids(attention) == ["a04"] && attention[0].matchStrength == .strong)
    }

    @Test func tokenlessTextBehavesAsNoSearch() async throws {
        let (store, _) = try TestSnapshot.store()
        for text in ["", "   ", "\"", " \" \" "] {
            let rows = try await store.items(ItemQuery(text: text, sort: .relevance))
            #expect(rows.count == 10 && rows.allSatisfy { $0.snippet == nil && $0.matchStrength == nil })
            #expect(ids(rows).first == "a10")
            #expect(try await store.count(ItemQuery(text: text)) == 10)
        }
        #expect(SearchSyntax.matchExpression("") == nil)
        #expect(SearchSyntax.matchExpression(" \" ") == nil)
    }

    @Test func filtersAndSortsComposeWithSearch() async throws {
        let (store, _) = try TestSnapshot.store()
        #expect(ids(try await store.items(ItemQuery(text: "swift", source: "web", sort: .savedOldest))) == ["a01", "a02"])
        #expect(ids(try await store.items(ItemQuery(text: "swift", category: "programming", drift: "drifted"))) == ["a02"])
        #expect(ids(try await store.items(ItemQuery(text: "swift", category: "", sort: .savedNewest))) == ["a03"])
        #expect(try await store.count(ItemQuery(text: "swift", tag: "swift")) == 2)
        let titled = try await store.items(ItemQuery(text: "swift", sort: .title))
        #expect(titled.count == 3 && titled.allSatisfy { $0.snippet != nil && $0.matchStrength != nil })
    }

    @Test func hostileTitleHitsAreReturnedVerbatim() async throws {
        let (store, _) = try TestSnapshot.store()
        let rows = try await store.items(ItemQuery(text: "hello"))
        #expect(ids(rows) == ["a06"])
        #expect(rows[0].title == "<script>alert(1)</script>")
    }

    @Test func tieBreakFollowsIdEvenWhenRowidOrderDisagrees() async throws {
        // Rowids follow (saved_at, id), so an earlier-saved item with a larger id has the lower rowid.
        var options = TestSnapshot.Options()
        options.items = [
            TestSnapshot.Item(id: "t2", url: "https://e.com/2", title: "Twin", savedAt: "2026-03-01T00:00:00+00:00", extractedText: "zebrafish quokka"),
            TestSnapshot.Item(id: "t1", url: "https://e.com/1", title: "Twin", savedAt: "2026-03-02T00:00:00+00:00", extractedText: "zebrafish quokka"),
        ]
        options.events = []
        let (store, _) = try TestSnapshot.store(options)
        let rows = try await store.items(ItemQuery(text: "zebrafish quokka", sort: .relevance))
        #expect(ids(rows) == ["t1", "t2"])
    }

    @Test func tieBreakIsDeterministicById() async throws {
        let (store, _) = try TestSnapshot.store()
        let first = try await store.items(ItemQuery(text: "same bytes", sort: .relevance))
        #expect(ids(first) == ["a08", "a09"])
    }

    @Test func searchingWithoutAnExplicitSortRanksByRelevance() async throws {
        let (store, _) = try TestSnapshot.store()
        let byDefault = try await store.items(ItemQuery(text: "swift"))
        let relevance = try await store.items(ItemQuery(text: "swift", sort: .relevance))
        #expect(ids(byDefault) == ids(relevance))
        #expect(ids(byDefault) == ["a01", "a03", "a02"])  // saved-newest would be a03, a02, a01
        // Without search text the default is still newest first, and an explicit sort still wins.
        #expect(ids(try await store.items(ItemQuery(limit: 2))) == ["a10", "a09"])
        #expect(ids(try await store.items(ItemQuery(text: "swift", sort: .savedNewest))) == ["a03", "a02", "a01"])
    }

    @Test func matchExpressionMirrorsPython() {
        #expect(SearchSyntax.matchExpression("a b") == "\"a\" \"b\"")
        #expect(SearchSyntax.matchExpression("a\"b c\"") == "\"ab\" \"c\"")
        #expect(SearchSyntax.matchExpression("x\u{1C}y") == "\"x\" \"y\"")
        #expect(SearchSyntax.matchExpression("OR *") == "\"OR\" \"*\"")
        #expect(SearchSyntax.matchExpression("日本 語") == "\"日本\" \"語\"")
        #expect(SearchSyntax.tokens("  one\ttwo\nthree  ") == ["one", "two", "three"])
        #expect(SearchSyntax.columnExpression(column: "title", tokens: ["a", "b"]) == "title : (\"a\" OR \"b\")")
    }
}

@Suite struct SnapshotDetailTests {
    @Test func textWithEmbeddedNULIsReadAndBoundByteExact() async throws {
        let scroll = "---\nid: \"n\\u0000ul\"\n---\n\nbefore\u{0}after\n"
        var options = TestSnapshot.Options()
        options.items = [
            TestSnapshot.Item(id: "n", url: "https://example.com/n", savedAt: "2026-01-01T00:00:00+00:00"),
            TestSnapshot.Item(id: "n\u{0}ul", url: "https://example.com/n\u{0}ul", title: "t\u{0}tail",
                              savedAt: "2026-01-02T00:00:00+00:00", scroll: scroll),
        ]
        let (store, _) = try TestSnapshot.store(options)
        let detail = try #require(try await store.item(id: "n\u{0}ul"))
        #expect(detail.id == "n\u{0}ul" && detail.title == "t\u{0}tail" && detail.url == "https://example.com/n\u{0}ul")
        #expect(detail.scroll == scroll)
        #expect(try await store.item(id: "n")?.title == nil)
        #expect(try await store.item(id: "n\u{0}") == nil)
    }

    @Test func detailDecodesEveryColumn() async throws {
        let (store, _) = try TestSnapshot.store()
        let detail = try #require(try await store.item(id: "a01"))
        #expect(detail.title == "Swift concurrency primer" && detail.source == "web")
        #expect(detail.tags == ["Swift", "Concurrency"] && detail.concepts == ["Actor model"])
        #expect(detail.provenance?["engine"] == .string("rules") && detail.provenance?["tier"]?.intValue == 2)
        #expect(detail.contentHash == "h1" && detail.stage == "rendered" && detail.method == "rules")
        #expect(detail.fidelity == "full" && detail.drift == "verified" && !detail.conflict && !detail.contentDuplicate)
        #expect(detail.scroll.hasPrefix("---\nid: \"a01\"\n---\n"))
        #expect(detail.domain == "example.com" && detail.linkCount == 3)
        #expect(detail.sourceID == "src-a01" && detail.author == "Ada Lovelace")
        #expect(detail.publishedAt == "2025-12-31T09:30:00+00:00" && detail.savedAt == "2026-01-01T10:00:00+00:00")
        #expect(try #require(try await store.item(id: "a02")).sourceID == nil)
        // Open conflicts and shared hashes survive the detail path too.
        #expect(try #require(try await store.item(id: "a05")).conflict)
        #expect(try #require(try await store.item(id: "a07")).conflict)
        #expect(try #require(try await store.item(id: "a08")).contentDuplicate)
        #expect(!(try #require(try await store.item(id: "a05")).contentDuplicate))
        #expect(detail.document.leadingTitle == "Swift concurrency primer")
        #expect(try await store.item(id: "missing") == nil)
        #expect(try await store.item(id: "a01' OR '1'='1") == nil)
    }

    @Test func mediaDecodesLeniently() async throws {
        let (store, _) = try TestSnapshot.store()
        let detail = try #require(try await store.item(id: "a10"))
        #expect(detail.media.count == 2)
        #expect(detail.media[0].url == "https://upload.example/a.png")
        #expect(detail.media[1].type == "image" && detail.media[1].path == "media/b.png")
        #expect(detail.media[1].displayName == "b.png")
        #expect(detail.provenance == nil)  // "not json" decodes to nothing, not a crash
        #expect(try #require(try await store.item(id: "a02")).media.isEmpty)
    }

    @Test func heldURLsAreTheCapturedItemsAndTheirCanonicals() async throws {
        let (store, _) = try TestSnapshot.store()
        let urls = try await store.heldURLs()
        // Eight captured items, one with a canonical URL. a05 is reference-only; a03 is a
        // note-only bookmark still at stage `detected` (fidelity `partial`, page never fetched).
        #expect(urls.count == 9)
        #expect(urls.contains("https://example.com/dup") && urls.contains("https://example.com/dup1"))
        #expect(try await store.uncapturedURLs() == ["https://example.com/bare", "https://x.com/u/status/1"])
    }

    @Test func anUncapturedMatchIsNotHeld() async throws {
        let (store, _) = try TestSnapshot.store()
        let directory = TestSnapshot.scratchDirectory()
        let queue = CaptureQueue(directory: directory.appendingPathComponent("q"))
        let reference = try queue.add(url: "https://example.com/bare")
        let noteOnly = try queue.add(url: "https://x.com/u/status/1")
        let held = try queue.add(url: "https://example.com/swift")
        #expect(queue.reconcile(heldURLs: try await store.heldURLs()).map(\.id) == [held.id])
        #expect(Set(queue.reconcile(heldURLs: try await store.uncapturedURLs()).map(\.id)) == [reference.id, noteOnly.id])
    }

    @Test func conceptsCarryTheSlugTheFilterNeeds() async throws {
        let (store, _) = try TestSnapshot.store()
        let concepts = try await store.concepts(itemID: "a01")
        #expect(concepts.map(\.slug) == ["actor-model"] && concepts.map(\.display) == ["Actor model"])
        // The display text is not the filter; the slug is.
        #expect(try await store.items(ItemQuery(concept: "Actor model")).isEmpty)
        #expect(try await store.items(ItemQuery(concept: concepts[0].slug)).map(\.id) == ["a01"])
        #expect(try await store.concepts(itemID: "a02").isEmpty)
    }
}

@Suite struct SnapshotFacetTests {
    private func isOrdered(_ entries: [FacetEntry]) -> Bool {
        for (a, b) in zip(entries, entries.dropFirst()) {
            if a.count < b.count { return false }
            if a.count == b.count && a.value > b.value { return false }
        }
        return true
    }

    private func counts(_ entries: [FacetEntry]) -> [String: Int] {
        Dictionary(uniqueKeysWithValues: entries.map { ($0.value, $0.count) })
    }

    @Test func unscopedFacetsCountEverythingSortedByCountThenValue() async throws {
        let (store, _) = try TestSnapshot.store()
        let facets = try await store.facets()
        #expect(facets.sources.map(\.value) == ["web", "arxiv", "wikipedia", "x"])
        #expect(counts(facets.sources) == ["web": 6, "arxiv": 2, "x": 1, "wikipedia": 1])
        #expect(counts(facets.categories) == ["programming": 3, "": 4, "papers": 1, "languages": 1, "science": 1])
        #expect(facets.categories.first?.value == "")
        #expect(facets.categories.first { $0.value == "" }?.display == "Uncategorised")
        #expect(facets.tags.first?.value == "swift" && facets.tags.first?.display == "Swift" && facets.tags.first?.count == 3)
        #expect(counts(facets.tags) == ["swift": 3, "concurrency": 1, "sqlite": 1, "ml": 1])
        #expect(facets.concepts.map(\.display).sorted() == ["Actor model", "Attention"])
        #expect(counts(facets.fidelity) == ["full": 8, "partial": 1, "reference": 1])
        #expect(counts(facets.drift) == ["unverified": 6, "verified": 1, "drifted": 1, "rotted": 1, "error": 1])
        for entries in [facets.sources, facets.categories, facets.tags, facets.drift] {
            #expect(isOrdered(entries))
        }
    }

    @Test func eachDimensionIgnoresItsOwnFilterButHonoursTheRest() async throws {
        let (store, _) = try TestSnapshot.store()
        let facets = try await store.facets(scope: ItemQuery(source: "web", category: "programming"))
        // sources: scoped by category only, so other sources with that category would show.
        #expect(counts(facets.sources) == ["web": 3])
        // categories: scoped by source only, so every category of web items shows.
        #expect(counts(facets.categories) == ["programming": 3, "": 2, "languages": 1])
        // tags / drift: scoped by both source and category.
        #expect(counts(facets.tags) == ["swift": 2, "concurrency": 1, "sqlite": 1])
        #expect(counts(facets.drift) == ["verified": 1, "drifted": 1, "error": 1])
        #expect(counts(facets.fidelity) == ["full": 2, "reference": 1])
    }

    @Test func tagFacetIgnoresTagFilterSoPickerShowsSiblings() async throws {
        let (store, _) = try TestSnapshot.store()
        let facets = try await store.facets(scope: ItemQuery(tag: "swift"))
        #expect(counts(facets.tags) == ["swift": 3, "concurrency": 1, "sqlite": 1, "ml": 1])
        #expect(counts(facets.sources) == ["web": 3])
    }

    @Test func everyDimensionKeepsItsSiblingsWhenScopedByItself() async throws {
        let (store, _) = try TestSnapshot.store()
        let all = try await store.facets()
        let bySource = try await store.facets(scope: ItemQuery(source: "arxiv"))
        #expect(counts(bySource.sources) == counts(all.sources) && counts(bySource.sources).count == 4)
        #expect(counts(bySource.categories) == ["papers": 1, "": 1])
        let byConcept = try await store.facets(scope: ItemQuery(concept: "attention"))
        #expect(counts(byConcept.concepts) == counts(all.concepts) && counts(byConcept.concepts).count == 2)
        #expect(counts(byConcept.sources) == ["arxiv": 1])
        let byFidelity = try await store.facets(scope: ItemQuery(fidelity: "partial"))
        #expect(counts(byFidelity.fidelity) == counts(all.fidelity) && counts(byFidelity.fidelity).count == 3)
        #expect(counts(byFidelity.sources) == ["x": 1])
        let byDrift = try await store.facets(scope: ItemQuery(drift: "rotted"))
        #expect(counts(byDrift.drift) == counts(all.drift) && counts(byDrift.drift).count == 5)
        #expect(counts(byDrift.sources) == ["arxiv": 1])
        let byCategory = try await store.facets(scope: ItemQuery(category: "papers"))
        #expect(counts(byCategory.categories) == counts(all.categories))
        let byTag = try await store.facets(scope: ItemQuery(tag: "ml"))
        #expect(counts(byTag.tags) == counts(all.tags))
    }

    @Test func textScopesFacetsToo() async throws {
        let (store, _) = try TestSnapshot.store()
        let facets = try await store.facets(scope: ItemQuery(text: "swift"))
        #expect(counts(facets.sources) == ["web": 2, "x": 1])
        #expect(counts(facets.tags) == ["swift": 2, "concurrency": 1, "sqlite": 1])
    }

    @Test func attentionAndEmptyCategoryScope() async throws {
        let (store, _) = try TestSnapshot.store()
        let attention = try await store.facets(scope: ItemQuery(attentionOnly: true))
        #expect(counts(attention.drift) == ["drifted": 1, "rotted": 1, "error": 1, "unverified": 1])
        let uncategorised = try await store.facets(scope: ItemQuery(category: ""))
        #expect(counts(uncategorised.sources) == ["web": 2, "x": 1, "arxiv": 1])
        #expect(counts(uncategorised.categories).count == 5)
    }

    @Test func facetCountsMatchWhatTheFilterWouldYield() async throws {
        let (store, _) = try TestSnapshot.store()
        let scope = ItemQuery(text: "swift")
        let facets = try await store.facets(scope: scope)
        for entry in facets.sources {
            var query = scope
            query.source = entry.value
            #expect(try await store.count(query) == entry.count)
        }
        for entry in facets.tags {
            var query = scope
            query.tag = entry.value
            #expect(try await store.count(query) == entry.count)
        }
    }
}

@Suite struct SnapshotLedgerTests {
    @Test func eventsAreNewestFirstPerItem() async throws {
        let (store, _) = try TestSnapshot.store()
        let events = try await store.events(itemID: "a01")
        #expect(events.map(\.seq) == [7, 1])
        #expect(try await store.events(itemID: "a02").map(\.status) == ["drifted", "unchanged"])
        #expect(try await store.events(itemID: "none").isEmpty)
        let drifted = try #require(try await store.events(itemID: "a02").first)
        #expect(drifted.priorHash == "h2" && drifted.observedHash == "h2b" && drifted.detail == "content changed")
        #expect(drifted.id == 3 && drifted.itemID == "a02")
    }

    @Test func recentEventsAreNewestFirstAndLimited() async throws {
        let (store, _) = try TestSnapshot.store()
        #expect(try await store.recentEvents(limit: 3).map(\.seq) == [7, 6, 5])
        #expect(try await store.recentEvents().count == 7)
        #expect(try await store.recentEvents(limit: 0).isEmpty)
    }

    @Test func axesAreClassifiedByStatus() async throws {
        let (store, _) = try TestSnapshot.store()
        let byStatus = Dictionary(try await store.recentEvents().map { ($0.status, $0.axis) }, uniquingKeysWith: { first, _ in first })
        #expect(byStatus["unchanged"] == .verify && byStatus["drifted"] == .verify && byStatus["rotted"] == .verify)
        #expect(byStatus["conflict"] == .conflict)
        #expect(byStatus["saved_upstream"] == .membership)
        #expect(byStatus["weird_new_status"] == .unknown)
        for status in ["error"] { #expect(LedgerEvent(seq: 1, itemID: "x", checkedAt: "", status: status).axis == .verify) }
        for status in ["resolved", "superseded"] { #expect(LedgerEvent(seq: 1, itemID: "x", checkedAt: "", status: status).axis == .conflict) }
        #expect(LedgerEvent(seq: 1, itemID: "x", checkedAt: "", status: "unsaved_upstream").axis == .membership)
    }

    @Test func eventCountsGroupByStatus() async throws {
        let (store, _) = try TestSnapshot.store()
        let counts = try await store.eventCounts()
        #expect(counts["unchanged"] == 2 && counts["drifted"] == 1 && counts["conflict"] == 1)
        #expect(counts.values.reduce(0, +) == 7)
    }
}
