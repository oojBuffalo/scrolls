import Foundation
import SQLite3
@testable import ScrollsCore

/// Builds contract-format snapshots in Swift so the suite is self-contained.
enum TestSnapshot {
    struct Item {
        var id: String
        var source = "web"
        var sourceID: String?
        var url: String
        var canonicalURL: String?
        var title: String?
        var author: String?
        var publishedAt: String?
        var savedAt: String
        var summary: String?
        var extractedText: String?
        var documentText: String?
        var category: String?
        var tags: [String] = []
        var concepts: [String] = []
        var media = "[]"
        var linkCount = 0
        var contentHash: String?
        var provenance: String?
        var stage = "rendered"
        var fidelity = "full"
        var drift = "unverified"
        var lastChecked: String?
        var conflict = false
        var method = "rules"
        var contentDuplicate = false
        var scroll: String?
    }

    struct Event {
        var itemID: String
        var checkedAt: String
        var status: String
        var priorHash: String?
        var observedHash: String?
        var detail: String?
    }

    static let ddl = """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
    CREATE TABLE items (
      id TEXT PRIMARY KEY,
      source TEXT NOT NULL, source_id TEXT, url TEXT NOT NULL, canonical_url TEXT,
      title TEXT, author TEXT, published_at TEXT, saved_at TEXT NOT NULL,
      summary TEXT, extracted_text TEXT, document_text TEXT,
      category TEXT, domain TEXT,
      tags TEXT NOT NULL, concepts TEXT NOT NULL, media TEXT NOT NULL,
      link_count INTEGER NOT NULL, content_hash TEXT, provenance TEXT,
      stage TEXT NOT NULL, fidelity TEXT NOT NULL, drift TEXT NOT NULL, last_checked TEXT,
      conflict INTEGER NOT NULL, method TEXT NOT NULL, content_duplicate INTEGER NOT NULL,
      scroll TEXT NOT NULL
    );
    CREATE INDEX items_saved  ON items(saved_at, id);
    CREATE INDEX items_source ON items(source);
    CREATE TABLE tags          (tag  TEXT PRIMARY KEY, display TEXT NOT NULL) WITHOUT ROWID;
    CREATE TABLE item_tags     (tag  TEXT NOT NULL, item_id TEXT NOT NULL, PRIMARY KEY (tag, item_id)) WITHOUT ROWID;
    CREATE TABLE concepts      (slug TEXT PRIMARY KEY, display TEXT NOT NULL) WITHOUT ROWID;
    CREATE TABLE item_concepts (slug TEXT NOT NULL, item_id TEXT NOT NULL, PRIMARY KEY (slug, item_id)) WITHOUT ROWID;
    CREATE TABLE events (
      seq INTEGER PRIMARY KEY,
      item_id TEXT NOT NULL, checked_at TEXT NOT NULL, status TEXT NOT NULL,
      prior_hash TEXT, observed_hash TEXT, detail TEXT
    );
    CREATE INDEX events_item ON events(item_id, seq);
    CREATE VIRTUAL TABLE items_fts USING fts5(title, summary, extracted_text, document_text, content='items', content_rowid='rowid');
    """

    /// A fresh temp directory unique to one test.
    static func scratchDirectory() -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("scrolls-tests-\(UUID().uuidString)")
        try! FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    /// The `str.lower()` form Python stores for tags where Swift's `lowercased()` differs
    /// (context-sensitive mappings such as the word-final sigma).
    static let tagKeyOverrides = ["ΑΣ": "ας"]

    static func slug(_ concept: String) -> String {
        concept.lowercased().split(whereSeparator: { !$0.isLetter && !$0.isNumber }).joined(separator: "-")
    }

    /// The standard ten-item fixture; items are in `(saved_at, id)` order.
    static let standardItems: [Item] = [
        Item(id: "a01", sourceID: "src-a01", url: "https://example.com/swift", title: "Swift concurrency primer",
             author: "Ada Lovelace", publishedAt: "2025-12-31T09:30:00+00:00",
             savedAt: "2026-01-01T10:00:00+00:00", summary: "Actors and async code",
             extractedText: "Actors isolate state. Swift makes data races a compile error.",
             category: "programming", tags: ["Swift", "Concurrency"], concepts: ["Actor model"], linkCount: 3,
             contentHash: "h1", provenance: "{\"engine\":\"rules\",\"tier\":2}", drift: "verified",
             lastChecked: "2026-02-01T00:00:00+00:00", scroll: "---\nid: \"a01\"\n---\n\n# Swift concurrency primer\n"),
        Item(id: "a02", url: "https://example.com/sqlite", title: "SQLite internals",
             savedAt: "2026-01-02T10:00:00+00:00", summary: "How the b-tree works",
             extractedText: "The page format is a b-tree. Even swift code can link it.",
             category: "programming", tags: ["sqlite", "swift"], contentHash: "h2",
             drift: "drifted", lastChecked: "2026-02-02T00:00:00+00:00"),
        Item(id: "a03", source: "x", url: "https://x.com/u/status/1", title: "A post about actors",
             savedAt: "2026-01-03T10:00:00+00:00", summary: "swift actors rule", stage: "detected", fidelity: "partial"),
        Item(id: "a04", source: "arxiv", url: "https://arxiv.org/abs/1706.03762", title: "Attention is all you need",
             savedAt: "2026-01-04T10:00:00+00:00", summary: "A new architecture",
             documentText: "The transformer relies on attention.", category: "papers",
             tags: ["ML"], concepts: ["Attention"], contentHash: "h4", drift: "rotted",
             lastChecked: "2026-02-04T00:00:00+00:00"),
        Item(id: "a05", url: "https://example.com/bare", savedAt: "2026-01-05T10:00:00+00:00",
             category: "programming", fidelity: "reference", drift: "error", conflict: true),
        Item(id: "a06", url: "https://example.com/hostile", title: "<script>alert(1)</script>",
             savedAt: "2026-01-06T10:00:00+00:00", extractedText: "He said \"hello\" and 'bye' & left.",
             tags: ["Swift"]),
        Item(id: "a07", url: "https://example.com/unicode", title: "Café résumé 日本語",
             savedAt: "2026-01-07T10:00:00+00:00", extractedText: "naïve façade and 日本語 text", category: "languages",
             conflict: true),
        Item(id: "a08", url: "https://example.com/dup1", canonicalURL: "https://example.com/dup",
             title: "Duplicate one", savedAt: "2026-01-08T10:00:00+00:00", extractedText: "same bytes",
             contentHash: "same", contentDuplicate: true),
        Item(id: "a09", source: "arxiv", url: "https://example.com/dup2", title: "Duplicate two",
             savedAt: "2026-01-08T10:00:00+00:00", extractedText: "same bytes",
             contentHash: "same", contentDuplicate: true),
        Item(id: "a10", source: "wikipedia", url: "https://en.wikipedia.org/wiki/Math", title: "Math",
             savedAt: "2026-01-10T10:00:00+00:00", extractedText: "The value $x^2$ grows.", category: "science",
             media: "[\"https://upload.example/a.png\", {\"type\":\"image\",\"url\":\"https://upload.example/b.png\",\"path\":\"media/b.png\"}, 7]",
             provenance: "not json"),
    ]

    static let standardEvents: [Event] = [
        Event(itemID: "a01", checkedAt: "2026-01-20T00:00:00+00:00", status: "unchanged"),
        Event(itemID: "a02", checkedAt: "2026-01-21T00:00:00+00:00", status: "unchanged"),
        Event(itemID: "a02", checkedAt: "2026-02-02T00:00:00+00:00", status: "drifted",
              priorHash: "h2", observedHash: "h2b", detail: "content changed"),
        Event(itemID: "a05", checkedAt: "2026-02-03T00:00:00+00:00", status: "conflict", detail: "import conflict"),
        Event(itemID: "a04", checkedAt: "2026-02-04T00:00:00+00:00", status: "rotted"),
        Event(itemID: "a03", checkedAt: "2026-02-05T00:00:00+00:00", status: "saved_upstream", detail: "likes"),
        Event(itemID: "a01", checkedAt: "2026-02-06T00:00:00+00:00", status: "weird_new_status"),
    ]

    static let standardMeta: [String: String] = [
        "kind": "view", "format_version": "1", "generator": "scrolls 0.0.0-test",
        "library_schema_version": "42", "exported_at": "2026-11-29T12:00:00+00:00",
        "item_count": "10", "event_count": "7", "omits": "[\"raw_text\",\"links\",\"media_files\"]",
        "custody": "{\"score\":87.5,\"tiers\":{\"full\":6,\"partial\":1,\"reference\":1},\"drift\":{\"verified\":1,\"unverified\":5,\"drifted\":1,\"rotted\":1,\"error\":1},\"coverage\":{\"verified\":1,\"total\":8},\"posture\":{\"verdict\":\"attention\",\"reasons\":[\"1 drifted\"]},\"conflicts\":1,\"future_field\":true}",
        "headline": "10 items, 1 drifted",
        "by_source": "{\"web\":{\"items\":6}}",
    ]

    struct Options {
        var applicationID = 1_396_920_908
        var userVersion = 1
        var items = TestSnapshot.standardItems
        var events = TestSnapshot.standardEvents
        var meta = TestSnapshot.standardMeta
        var includeSchema = true
    }

    /// Writes a snapshot file and returns its URL.
    @discardableResult
    static func make(in directory: URL, name: String = "test.scrollsnap", options: Options = Options()) -> URL {
        let url = directory.appendingPathComponent(name)
        var db: OpaquePointer?
        precondition(sqlite3_open(url.path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func run(_ sql: String) {
            var error: UnsafeMutablePointer<CChar>?
            if sqlite3_exec(db, sql, nil, nil, &error) != SQLITE_OK {
                preconditionFailure("SQL failed: \(error.map { String(cString: $0) } ?? "?") in \(sql.prefix(80))")
            }
        }
        func insert(_ sql: String, _ values: [Any?]) {
            var stmt: OpaquePointer?
            precondition(sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK, String(cString: sqlite3_errmsg(db)))
            defer { sqlite3_finalize(stmt) }
            for (offset, value) in values.enumerated() {
                let index = Int32(offset + 1)
                switch value {
                case let text as String: sqlite3_bind_text(stmt, index, text, -1, SQLITE_TRANSIENT)
                case let number as Int: sqlite3_bind_int64(stmt, index, Int64(number))
                default: sqlite3_bind_null(stmt, index)
                }
            }
            precondition(sqlite3_step(stmt) == SQLITE_DONE, String(cString: sqlite3_errmsg(db)))
        }
        run("PRAGMA journal_mode=DELETE")
        run("PRAGMA application_id = \(options.applicationID)")
        run("PRAGMA user_version = \(options.userVersion)")
        guard options.includeSchema else { return url }
        run(ddl)
        for (key, value) in options.meta { insert("INSERT INTO meta VALUES (?, ?)", [key, value]) }
        var tagDisplay: [String: String] = [:]
        var conceptDisplay: [String: String] = [:]
        for item in options.items {
            let domain = URL(string: item.url)?.host
            func json(_ values: [String]) -> String {
                String(data: try! JSONSerialization.data(withJSONObject: values), encoding: .utf8)!
            }
            insert(
                "INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [item.id, item.source, item.sourceID, item.url, item.canonicalURL, item.title, item.author,
                 item.publishedAt, item.savedAt, item.summary, item.extractedText, item.documentText,
                 item.category, domain, json(item.tags), json(item.concepts), item.media, item.linkCount, item.contentHash,
                 item.provenance, item.stage, item.fidelity, item.drift, item.lastChecked,
                 item.conflict ? 1 : 0, item.method, item.contentDuplicate ? 1 : 0,
                 item.scroll ?? "---\nid: \"\(item.id)\"\n---\n\n# \(item.title ?? item.id)\n"]
            )
            for tag in item.tags {
                let key = tagKeyOverrides[tag] ?? tag.lowercased()
                tagDisplay[key] = tagDisplay[key] ?? tag
                insert("INSERT OR IGNORE INTO item_tags VALUES (?, ?)", [key, item.id])
            }
            for concept in item.concepts {
                let key = slug(concept)
                conceptDisplay[key] = concept
                insert("INSERT OR IGNORE INTO item_concepts VALUES (?, ?)", [key, item.id])
            }
        }
        for (tag, display) in tagDisplay { insert("INSERT INTO tags VALUES (?, ?)", [tag, display]) }
        for (key, display) in conceptDisplay { insert("INSERT INTO concepts VALUES (?, ?)", [key, display]) }
        for (offset, event) in options.events.enumerated() {
            insert(
                "INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                [offset + 1, event.itemID, event.checkedAt, event.status, event.priorHash, event.observedHash, event.detail]
            )
        }
        run("INSERT INTO items_fts(items_fts) VALUES('rebuild')")
        run("INSERT INTO items_fts(items_fts) VALUES('optimize')")
        return url
    }

    /// A file with the right header and table names but wrong columns and an empty meta.
    static func makeHollow(at url: URL) {
        var db: OpaquePointer?
        precondition(sqlite3_open(url.path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        let sql = """
        PRAGMA journal_mode=DELETE;
        PRAGMA application_id = 1396920908;
        PRAGMA user_version = 1;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE items (id TEXT);
        CREATE TABLE tags (tag TEXT);
        CREATE TABLE item_tags (tag TEXT);
        CREATE TABLE concepts (slug TEXT);
        CREATE TABLE item_concepts (slug TEXT);
        CREATE TABLE events (seq INTEGER);
        CREATE VIRTUAL TABLE items_fts USING fts5(title);
        """
        precondition(sqlite3_exec(db, sql, nil, nil, nil) == SQLITE_OK)
    }

    static func store(_ options: Options = Options()) throws -> (SnapshotStore, URL) {
        let directory = scratchDirectory()
        let url = make(in: directory, options: options)
        return (try SnapshotStore(url: url), url)
    }
}
