import Foundation
import Testing
@testable import ScrollsCore

private func queue() -> CaptureQueue {
    CaptureQueue(directory: TestSnapshot.scratchDirectory().appendingPathComponent("queue"))
}

@Suite struct CaptureQueueTests {
    @Test func addTrimsAndStoresFields() throws {
        let queue = queue()
        let date = Date(timeIntervalSince1970: 1_700_000_000)
        let capture = try queue.add(url: "  https://Example.com/path?q=1  ", title: "  Hi  ", tags: [" a ", "", "b", "a"], note: " note ", capturedAt: date)
        #expect(capture.url == "https://Example.com/path?q=1")
        #expect(capture.title == "Hi" && capture.note == "note" && capture.tags == ["a", "b"])
        #expect(capture.capturedAt == date && capture.exportedAt == nil)
        let stored = try #require(queue.all().first)
        #expect(stored == capture)
        let blank = try queue.add(url: "https://example.com/blank", title: "  ", note: "\n")
        #expect(blank.title == nil && blank.note == nil && blank.tags.isEmpty)
    }

    @Test func rejectsNonWebAndHostlessURLs() {
        let queue = queue()
        for bad in ["", "   ", "ftp://example.com", "javascript:alert(1)", "file:///etc/passwd", "https://", "http:///nohost", "not a url", "mailto:a@b.c", "example.com/no-scheme"] {
            #expect(throws: CaptureQueueError.invalidURL, "\(bad)") { try queue.add(url: bad) }
        }
        #expect(queue.all().isEmpty)
    }

    @Test func acceptsHttpAndHttpsOnly() throws {
        let queue = queue()
        _ = try queue.add(url: "http://example.com/a")
        _ = try queue.add(url: "HTTPS://example.com/b")
        #expect(queue.all().count == 2)
    }

    @Test func dedupesCaseInsensitivelyOnSchemeAndHostOnly() throws {
        let queue = queue()
        let first = try queue.add(url: "https://Example.com/Path?Q=1#Frag")
        do {
            _ = try queue.add(url: "HTTPS://EXAMPLE.COM/Path?Q=1#Frag")
            Issue.record("duplicate accepted")
        } catch CaptureQueueError.duplicate(let existing) {
            #expect(existing == first)
        }
        // Path, query and fragment compare exactly.
        _ = try queue.add(url: "https://example.com/path?Q=1#Frag")
        _ = try queue.add(url: "https://example.com/Path?q=1#Frag")
        _ = try queue.add(url: "https://example.com/Path?Q=1#frag")
        _ = try queue.add(url: "http://example.com/Path?Q=1#Frag")
        _ = try queue.add(url: "https://example.com:8443/Path?Q=1#Frag")
        #expect(queue.all().count == 6)
    }

    @Test func allIsNewestFirst() throws {
        let queue = queue()
        let old = try queue.add(url: "https://e.com/old", capturedAt: Date(timeIntervalSince1970: 100))
        let new = try queue.add(url: "https://e.com/new", capturedAt: Date(timeIntervalSince1970: 300))
        let mid = try queue.add(url: "https://e.com/mid", capturedAt: Date(timeIntervalSince1970: 200))
        #expect(queue.all().map(\.id) == [new.id, mid.id, old.id])
    }

    @Test func removeDeletesOnlyNamedCaptures() throws {
        let queue = queue()
        let a = try queue.add(url: "https://e.com/a")
        let b = try queue.add(url: "https://e.com/b")
        try queue.remove(ids: [a.id, UUID()])
        #expect(queue.all().map(\.id) == [b.id])
        // The URL is free again after removal.
        _ = try queue.add(url: "https://e.com/a")
        #expect(queue.all().count == 2)
    }

    @Test func markExportedStampsDate() throws {
        let queue = queue()
        let a = try queue.add(url: "https://e.com/a", title: "A", tags: ["t"], note: "n")
        let b = try queue.add(url: "https://e.com/b")
        let when = Date(timeIntervalSince1970: 1_800_000_000)
        try queue.markExported(ids: [a.id, UUID()], at: when)
        let all = Dictionary(uniqueKeysWithValues: queue.all().map { ($0.id, $0) })
        #expect(all[a.id]?.exportedAt == when && all[a.id]?.title == "A" && all[a.id]?.tags == ["t"] && all[a.id]?.note == "n")
        #expect(all[b.id]?.exportedAt == nil)
    }

    @Test func reconcileMatchesURLsExactly() throws {
        let queue = queue()
        let held = try queue.add(url: "https://e.com/held")
        let canonical = try queue.add(url: "https://e.com/canonical")
        _ = try queue.add(url: "https://e.com/other")
        _ = try queue.add(url: "https://E.com/Held")  // differs from the held URL exactly
        let matches = queue.reconcile(heldURLs: ["https://e.com/held", "https://e.com/canonical", "https://e.com/nothing"])
        #expect(Set(matches.map(\.id)) == [held.id, canonical.id])
        #expect(queue.reconcile(heldURLs: []).isEmpty)
    }

    @Test func reconcileTreatsSchemeAndHostCaseAsTheSameURLLikeAdd() throws {
        let queue = queue()
        let upperHost = try queue.add(url: "https://Example.COM/a")
        let lowerHost = try queue.add(url: "HTTPS://example.org/b")
        let pathCase = try queue.add(url: "https://example.net/Path")
        let matches = queue.reconcile(heldURLs: ["https://example.com/a", "https://EXAMPLE.org/b", "https://example.net/path"])
        #expect(Set(matches.map(\.id)) == [upperHost.id, lowerHost.id])
        #expect(!matches.contains { $0.id == pathCase.id })  // the path stays case-sensitive
        // Held entries that are not http(s) URLs are ignored, not fatal.
        #expect(queue.reconcile(heldURLs: ["not a url", ""]).isEmpty)
    }

    @Test func reconcileUsesTheMacBookmarkIdentityWithoutChangingTheQueue() throws {
        let queue = queue()
        let urls = [
            "https://example.org",
            "http://example.org:80/p?gclid=1&ref=A&&si=3&utm_medium=tag#one",
            "https://example.org:8443/p?a=%2B&a=2&MC_EID=123",
            "https://example.org/b?fbclid=click#fragment",
        ]
        for url in urls { try queue.add(url: url) }
        let matches = queue.reconcile(heldURLs: [
            "https://example.org/", "http://example.org/p?ref=A&si=3",
            "https://example.org:8443/p?a=%2B&a=2", "https://example.org/b",
        ])
        #expect(Set(matches.map(\.url)) == Set(urls))
        #expect(Set(queue.all().map(\.url)) == Set(urls))
        #expect(queue.reconcile(heldURLs: [
            "http://example.org/p?ref=A", "https://example.org/p?a=%2B&a=2",
            "https://example.org:8443/p?a=2&a=%2B", "https://example.org:8443/p?a=+&a=2",
            "https://example.org/b?source=feed",
        ]).isEmpty)
    }

    @Test func corruptFilesAreSkippedNotFatal() throws {
        let queue = queue()
        let good = try queue.add(url: "https://e.com/good")
        try "{ not json".write(to: queue.directory.appendingPathComponent("broken.json"), atomically: true, encoding: .utf8)
        try Data().write(to: queue.directory.appendingPathComponent("empty.json"))
        try "{\"id\":1}".write(to: queue.directory.appendingPathComponent("wrongshape.json"), atomically: true, encoding: .utf8)
        try "ignored".write(to: queue.directory.appendingPathComponent("notes.txt"), atomically: true, encoding: .utf8)
        #expect(queue.all().map(\.id) == [good.id])
        _ = try queue.add(url: "https://e.com/second")
        #expect(queue.all().count == 2)
    }

    @Test func missingDirectoryReadsAsEmptyAndIsCreatedOnWrite() throws {
        let queue = queue()
        #expect(queue.all().isEmpty)
        #expect(queue.reconcile(heldURLs: ["x"]).isEmpty)
        try queue.remove(ids: [UUID()])
        #expect(!FileManager.default.fileExists(atPath: queue.directory.path))
        _ = try queue.add(url: "https://e.com/a")
        #expect(FileManager.default.fileExists(atPath: queue.directory.path))
    }

    @Test func twoQueueValuesShareOneDirectory() throws {
        let first = queue()
        let second = CaptureQueue(directory: first.directory)
        _ = try first.add(url: "https://e.com/a")
        #expect(second.all().count == 1)
        #expect(throws: CaptureQueueError.self) { try second.add(url: "https://e.com/a") }
    }

    @Test func reconcilesAgainstASnapshotsHeldURLs() async throws {
        let (store, _) = try TestSnapshot.store()
        let queue = queue()
        let held = try queue.add(url: "https://example.com/dup")  // a canonical_url in the fixture
        _ = try queue.add(url: "https://example.com/not-held")
        let matches = queue.reconcile(heldURLs: try await store.heldURLs())
        #expect(matches.map(\.id) == [held.id])
    }
}

@Suite struct BookmarkFileTests {
    private func capture(_ url: String, title: String? = nil, tags: [String] = [], note: String? = nil, at seconds: TimeInterval) -> Capture {
        Capture(url: url, title: title, tags: tags, note: note, capturedAt: Date(timeIntervalSince1970: seconds))
    }

    @Test func rendersNetscapeFileOldestFirst() {
        let file = BookmarkFile.render([
            capture("https://b.example/2", title: "Second", tags: ["x", "y"], note: "a note", at: 2000),
            capture("https://a.example/1", at: 1000),
        ])
        let expected = """
        <!DOCTYPE NETSCAPE-Bookmark-file-1>
        <!-- This is an automatically generated file. DO NOT EDIT! -->
        <META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
        <TITLE>Scrolls captures</TITLE>
        <H1>Scrolls captures</H1>
        <DL><p>
            <DT><A HREF="https://a.example/1" ADD_DATE="1000">https://a.example/1</A>
            <DT><A HREF="https://b.example/2" ADD_DATE="2000" TAGS="x,y">Second</A>
            <DD>a note
        </DL><p>

        """
        #expect(file == expected)
        #expect(file.hasPrefix("<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"))
    }

    @Test func escapesAndSanitises() {
        let file = BookmarkFile.render([
            capture("https://e.com/?a=1&b=\"2\"<x>", title: "A <b> & \"q\"\nnext\tline", tags: ["a,b", " , ", "c\"d"], note: "n1\n<n2>", at: 5),
        ])
        #expect(file.contains("HREF=\"https://e.com/?a=1&amp;b=&quot;2&quot;&lt;x&gt;\""))
        #expect(file.contains("TAGS=\"a b,c&quot;d\""))
        #expect(file.contains(">A &lt;b&gt; &amp; &quot;q&quot; next line</A>"))
        #expect(file.contains("<DD>n1 &lt;n2&gt;\n"))
        #expect(!file.contains("<b>"))
    }

    @Test func omitsTagsWhenEmptyAndIsDeterministic() {
        let items = [capture("https://a.example", tags: [", ,"], at: 1), capture("https://b.example", at: 1)]
        let once = BookmarkFile.render(items)
        #expect(!once.contains("TAGS"))
        #expect(once == BookmarkFile.render(items.reversed()))
        #expect(BookmarkFile.render([]).hasSuffix("<DL><p>\n</DL><p>\n"))
    }

    @Test func suggestedFileNameIsDated() {
        #expect(BookmarkFile.suggestedFileName(on: Date(timeIntervalSince1970: 1_795_953_600)) == "scrolls-captures-20261129.html")
    }

    @Test func fileRoundTripsThroughThePythonImporterShape() throws {
        // The Python parser keys on DOCTYPE, reads HREF/ADD_DATE/TAGS and a <DD> note after the anchor.
        let file = BookmarkFile.render([capture("https://e.com/x", title: "T", tags: ["one"], note: "why", at: 86_400)])
        let lines = file.split(separator: "\n").map(String.init)
        let anchor = try #require(lines.firstIndex { $0.contains("<DT><A") })
        #expect(lines[anchor + 1].hasPrefix("    <DD>"))
    }
}
