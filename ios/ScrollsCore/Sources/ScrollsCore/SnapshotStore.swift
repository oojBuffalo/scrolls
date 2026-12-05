import Foundation

/// A read-only view over one Scrolls snapshot file.
///
/// The file is opened `SQLITE_OPEN_READONLY` with `immutable=1`, so SQLite
/// never creates a journal or WAL beside it and never touches its bytes.
/// All queries are async because the actor serialises access to the handle.
public actor SnapshotStore {
    /// The `PRAGMA application_id` every snapshot carries (`SCRL`).
    public static let applicationID = 1_396_920_908
    /// The newest snapshot format version this build reads.
    public static let supportedFormatVersion = 1

    private static let requiredTables = ["meta", "items", "tags", "item_tags", "concepts", "item_concepts", "events", "items_fts"]
    private static let ftsColumns = ["title", "summary", "extracted_text", "document_text"]
    private static let itemDetailColumns = """
        id, source, source_id, url, canonical_url, title, author, published_at, saved_at,
        summary, extracted_text, document_text, category, domain, tags, concepts, media,
        link_count, content_hash, provenance, stage, fidelity, drift, last_checked,
        conflict, method, content_duplicate, scroll
        """
    private static let requiredMetaKeys = ["format_version", "item_count", "event_count", "exported_at"]
    /// Statements that fail at prepare or step time when a table or the FTS index is not shaped as the contract says.
    private static let shapeProbes = [
        "SELECT rowid, \(itemDetailColumns) FROM items LIMIT 0",
        "SELECT seq, item_id, checked_at, status, prior_hash, observed_hash, detail FROM events LIMIT 0",
        "SELECT tag, display FROM tags LIMIT 0",
        "SELECT tag, item_id FROM item_tags LIMIT 0",
        "SELECT slug, display FROM concepts LIMIT 0",
        "SELECT slug, item_id FROM item_concepts LIMIT 0",
        """
        SELECT rowid, bm25(items_fts, 5.0, 2.0, 1.0, 1.0), snippet(items_fts, 3, '', '', '', 1)
        FROM items_fts WHERE items_fts MATCH 'title : "x" OR summary : "x" OR extracted_text : "x" OR document_text : "x"' LIMIT 1
        """,
    ]
    private static let attentionClause = "(items.drift IN ('drifted','rotted','error') OR items.conflict = 1)"

    /// The snapshot file this store reads.
    public nonisolated let url: URL
    private let database: SQLiteDatabase

    /// Opens and validates a snapshot.
    ///
    /// - Parameter url: A `.scrollsnap` file.
    /// - Throws: ``SnapshotError/notASnapshot(reason:)`` for any file that is
    ///   not a snapshot, ``SnapshotError/newerThanApp(snapshotVersion:supportedVersion:)``
    ///   for a newer format, ``SnapshotError/cannotOpen(reason:)`` when unreadable.
    public init(url: URL) throws {
        self.url = url
        let database = try SQLiteDatabase(readOnlyAt: url)
        let applicationID = try database.scalar("PRAGMA application_id") { $0.int(0) } ?? 0
        guard applicationID == Self.applicationID else {
            throw SnapshotError.notASnapshot(reason: "wrong application id")
        }
        let version = try database.scalar("PRAGMA user_version") { $0.int(0) } ?? 0
        if version > Self.supportedFormatVersion {
            throw SnapshotError.newerThanApp(snapshotVersion: version, supportedVersion: Self.supportedFormatVersion)
        }
        guard version == Self.supportedFormatVersion else {
            throw SnapshotError.notASnapshot(reason: "unknown format version \(version)")
        }
        let present = Set(try database.rows("SELECT name FROM sqlite_master WHERE type IN ('table')") { $0.string(0) })
        let missing = Self.requiredTables.filter { !present.contains($0) }
        guard missing.isEmpty else {
            throw SnapshotError.notASnapshot(reason: "missing tables: \(missing.joined(separator: ", "))")
        }
        self.database = database
    }

    // MARK: - Meta

    /// The snapshot's `meta` table.
    public func meta() throws -> SnapshotMeta {
        let rows = try database.rows("SELECT key, value FROM meta") { ($0.string(0), $0.string(1)) }
        return SnapshotMeta(rows: Dictionary(rows, uniquingKeysWith: { _, last in last }))
    }

    /// Proves the whole file is a usable snapshot, not just that its header is.
    ///
    /// Reads the meta table and requires its contract keys, runs SQLite's
    /// `quick_check`, probes every column and the full-text index this reader
    /// queries, and requires `item_count` and `event_count` to equal the rows
    /// actually present. This reads the whole file, so call it once, when a
    /// candidate is installed, not on every launch.
    ///
    /// - Returns: The snapshot's meta.
    /// - Throws: ``SnapshotError/notASnapshot(reason:)`` for damage, a wrong
    ///   structure, missing meta keys or counts that disagree with the tables;
    ///   ``SnapshotError/newerThanApp(snapshotVersion:supportedVersion:)`` when
    ///   the meta declares a newer format.
    @discardableResult
    public func verifyIntegrity() throws -> SnapshotMeta {
        do {
            let meta = try meta()
            let missing = Self.requiredMetaKeys.filter { meta.raw[$0] == nil }
            guard missing.isEmpty else {
                throw SnapshotError.notASnapshot(reason: "meta is missing \(missing.joined(separator: ", "))")
            }
            guard let declared = Int(meta.raw["format_version"] ?? "") else {
                throw SnapshotError.notASnapshot(reason: "meta format_version is not a number")
            }
            if declared > Self.supportedFormatVersion {
                throw SnapshotError.newerThanApp(snapshotVersion: declared, supportedVersion: Self.supportedFormatVersion)
            }
            guard declared == Self.supportedFormatVersion else {
                throw SnapshotError.notASnapshot(reason: "unknown format version \(declared)")
            }
            let check = try database.rows("PRAGMA quick_check(1)") { $0.string(0) }
            guard check == ["ok"] else {
                throw SnapshotError.notASnapshot(reason: "damaged file: \(check.first ?? "quick_check failed")")
            }
            for probe in Self.shapeProbes { _ = try database.rows(probe) { _ in 0 } }
            let items = try database.scalar("SELECT COUNT(*) FROM items") { $0.int(0) } ?? 0
            guard items == meta.itemCount else {
                throw SnapshotError.notASnapshot(reason: "meta claims \(meta.itemCount) items but the file holds \(items)")
            }
            let events = try database.scalar("SELECT COUNT(*) FROM events") { $0.int(0) } ?? 0
            guard events == meta.eventCount else {
                throw SnapshotError.notASnapshot(reason: "meta claims \(meta.eventCount) events but the file holds \(events)")
            }
            return meta
        } catch SnapshotError.queryFailed(let reason) {
            throw SnapshotError.notASnapshot(reason: "unexpected structure: \(reason)")
        }
    }

    /// Every URL and canonical URL of an item the Mac has captured: it reached a captured stage
    /// (`fetched`/`rendered`, the exporter's `_CAPTURED_STAGES`) and holds content. For
    /// ``CaptureQueue/reconcile(heldURLs:)``.
    ///
    /// Fidelity alone is not enough: a bookmark imported with a note is `partial` at stage
    /// `detected`, with the page itself never fetched. See ``uncapturedURLs()``.
    public func heldURLs() throws -> Set<String> {
        try urls(where: Self.capturedCondition)
    }

    /// Every URL and canonical URL of an item the snapshot lists but the Mac has not captured.
    public func uncapturedURLs() throws -> Set<String> {
        try urls(where: "NOT (\(Self.capturedCondition))")
    }

    private static let capturedCondition = "stage IN ('fetched','rendered') AND fidelity IN ('full','partial')"

    private func urls(where condition: String) throws -> Set<String> {
        let urls = try database.rows(
            """
            SELECT url FROM items WHERE \(condition)
            UNION SELECT canonical_url FROM items WHERE canonical_url IS NOT NULL AND \(condition)
            """
        ) { $0.string(0) }
        return Set(urls)
    }

    // MARK: - Items

    /// A page of items matching `query`.
    ///
    /// With search text, hits carry a highlighted snippet and a match strength.
    /// List results never read body text.
    public func items(_ query: ItemQuery) throws -> [ItemRow] {
        let expression = SearchSyntax.matchExpression(query.text ?? "")
        let filter = Self.filter(query, excluding: nil, text: expression.map { .joined($0) } ?? .none)
        let searching = expression != nil
        let snippet = searching
            ? "snippet(items_fts, -1, '\u{E000}', '\u{E001}', '…', 12)"
            : "NULL"
        let from = searching
            ? "FROM items_fts JOIN items ON items.rowid = items_fts.rowid"
            : "FROM items"
        var sql = """
        SELECT items.rowid, items.id, items.source, items.url, items.title, items.author, items.category,
               items.domain, items.saved_at, items.published_at, items.fidelity, items.drift,
               items.last_checked, items.conflict, items.content_duplicate, \(snippet)
        \(from)
        """
        if !filter.clauses.isEmpty { sql += " WHERE " + filter.clauses.joined(separator: " AND ") }
        sql += " ORDER BY " + Self.orderBy(query.effectiveSort, searching: searching)
        var binds = filter.binds
        if let limit = query.limit {
            sql += " LIMIT ? OFFSET ?"
            binds += [.int(max(limit, 0)), .int(max(query.offset, 0))]
        } else if query.offset > 0 {
            sql += " LIMIT -1 OFFSET ?"
            binds.append(.int(query.offset))
        }
        var rowids: [Int] = []
        var rows = try database.rows(sql, binds) { row -> ItemRow in
            rowids.append(row.int(0))
            return ItemRow(
                id: row.string(1), source: row.string(2), url: row.string(3), title: row.text(4),
                author: row.text(5), category: row.text(6), domain: row.text(7), savedAt: row.string(8),
                publishedAt: row.text(9), fidelity: row.string(10), drift: row.string(11),
                lastChecked: row.text(12), conflict: row.int(13) != 0, contentDuplicate: row.int(14) != 0,
                snippet: row.text(15), matchStrength: nil
            )
        }
        if searching {
            let strengths = try matchStrengths(tokens: SearchSyntax.tokens(query.text ?? ""), rowids: rowids)
            rows = zip(rows, rowids).map { row, rowid in
                ItemRow(
                    id: row.id, source: row.source, url: row.url, title: row.title, author: row.author,
                    category: row.category, domain: row.domain, savedAt: row.savedAt,
                    publishedAt: row.publishedAt, fidelity: row.fidelity, drift: row.drift,
                    lastChecked: row.lastChecked, conflict: row.conflict,
                    contentDuplicate: row.contentDuplicate, snippet: row.snippet,
                    matchStrength: strengths[rowid]
                )
            }
        }
        return rows
    }

    /// How many items match `query`, ignoring its `limit`, `offset` and `sort`.
    public func count(_ query: ItemQuery) throws -> Int {
        let expression = SearchSyntax.matchExpression(query.text ?? "")
        let filter = Self.filter(query, excluding: nil, text: expression.map { .subquery($0) } ?? .none)
        return try database.scalar("SELECT COUNT(*) FROM items" + Self.whereClause(filter), filter.binds) { $0.int(0) } ?? 0
    }

    /// Every item column for one id, or `nil` when the id is not held.
    public func item(id: String) throws -> ItemDetail? {
        try database.scalar(
            "SELECT \(Self.itemDetailColumns) FROM items WHERE id = ?",
            [.text(id)]
        ) { row in
            ItemDetail(
                id: row.string(0), source: row.string(1), sourceID: row.text(2), url: row.string(3),
                canonicalURL: row.text(4), title: row.text(5), author: row.text(6), publishedAt: row.text(7),
                savedAt: row.string(8), summary: row.text(9), extractedText: row.text(10),
                documentText: row.text(11), category: row.text(12), domain: row.text(13),
                tags: Self.decodeStrings(row.text(14)), concepts: Self.decodeStrings(row.text(15)),
                media: Self.decodeMedia(row.text(16)), linkCount: row.int(17), contentHash: row.text(18),
                provenance: row.text(19).flatMap { JSONValue(jsonString: $0) }?.objectValue,
                stage: row.string(20), fidelity: row.string(21), drift: row.string(22),
                lastChecked: row.text(23), conflict: row.int(24) != 0, method: row.string(25),
                contentDuplicate: row.int(26) != 0, scroll: row.string(27)
            )
        }
    }

    /// The concepts one item is filed under: the slug an ``ItemQuery/concept`` filter takes,
    /// and the display text, ordered by display text.
    public func concepts(itemID: String) throws -> [(slug: String, display: String)] {
        try database.rows(
            """
            SELECT c.slug, c.display FROM item_concepts l JOIN concepts c ON c.slug = l.slug
            WHERE l.item_id = ? ORDER BY c.display COLLATE NOCASE, c.slug
            """, [.text(itemID)]
        ) { (slug: $0.string(0), display: $0.string(1)) }
    }

    // MARK: - Facets

    /// Counts per dimension for what `scope` would show.
    ///
    /// Each dimension is counted over the scope's text and every filter
    /// except its own, so a picker shows what choosing each value would yield.
    public func facets(scope: ItemQuery = ItemQuery()) throws -> Facets {
        let expression = SearchSyntax.matchExpression(scope.text ?? "")
        let text: TextMode = expression.map { .subquery($0) } ?? .none
        func scalarFacet(_ column: String, _ dimension: Dimension, display: String? = nil) throws -> [FacetEntry] {
            let filter = Self.filter(scope, excluding: dimension, text: text)
            let value = "COALESCE(items.\(column), '')"
            let sql = """
            SELECT \(value) AS value, COUNT(*) AS n FROM items\(Self.whereClause(filter))
            GROUP BY value ORDER BY n DESC, value
            """
            return try database.rows(sql, filter.binds) { row in
                let value = row.string(0)
                return FacetEntry(value: value, display: value.isEmpty ? (display ?? value) : value, count: row.int(1))
            }
        }
        func joinedFacet(
            dictionary: String, link: String, keyColumn: String, _ dimension: Dimension
        ) throws -> [FacetEntry] {
            let filter = Self.filter(scope, excluding: dimension, text: text)
            let sql = """
            SELECT d.\(keyColumn), d.display, COUNT(*) AS n
            FROM \(link) l JOIN \(dictionary) d ON d.\(keyColumn) = l.\(keyColumn)
            WHERE l.item_id IN (SELECT items.id FROM items\(Self.whereClause(filter)))
            GROUP BY d.\(keyColumn), d.display ORDER BY n DESC, d.\(keyColumn)
            """
            return try database.rows(sql, filter.binds) {
                FacetEntry(value: $0.string(0), display: $0.string(1), count: $0.int(2))
            }
        }
        return Facets(
            sources: try scalarFacet("source", .source),
            categories: try scalarFacet("category", .category, display: "Uncategorised"),
            tags: try joinedFacet(dictionary: "tags", link: "item_tags", keyColumn: "tag", .tag),
            concepts: try joinedFacet(dictionary: "concepts", link: "item_concepts", keyColumn: "slug", .concept),
            fidelity: try scalarFacet("fidelity", .fidelity),
            drift: try scalarFacet("drift", .drift)
        )
    }

    // MARK: - Ledger

    /// One item's ledger, newest first.
    public func events(itemID: String) throws -> [LedgerEvent] {
        try database.rows(
            Self.eventSelect + " WHERE item_id = ? ORDER BY seq DESC", [.text(itemID)], Self.event
        )
    }

    /// The newest ledger events across the whole library.
    public func recentEvents(limit: Int = 50) throws -> [LedgerEvent] {
        try database.rows(Self.eventSelect + " ORDER BY seq DESC LIMIT ?", [.int(max(limit, 0))], Self.event)
    }

    /// Event counts keyed by status.
    public func eventCounts() throws -> [String: Int] {
        let rows = try database.rows("SELECT status, COUNT(*) FROM events GROUP BY status") { ($0.string(0), $0.int(1)) }
        return Dictionary(rows, uniquingKeysWith: { _, last in last })
    }

    // MARK: - Internals

    private static let eventSelect = "SELECT seq, item_id, checked_at, status, prior_hash, observed_hash, detail FROM events"

    private static func event(_ row: SQLRow) -> LedgerEvent {
        LedgerEvent(
            seq: row.int(0), itemID: row.string(1), checkedAt: row.string(2), status: row.string(3),
            priorHash: row.text(4), observedHash: row.text(5), detail: row.text(6)
        )
    }

    private enum Dimension { case source, category, tag, concept, fidelity, drift }
    private enum TextMode { case none, subquery(String), joined(String) }
    private struct Filter {
        var clauses: [String] = []
        var binds: [SQLBinding] = []
    }

    private static func whereClause(_ filter: Filter) -> String {
        filter.clauses.isEmpty ? "" : " WHERE " + filter.clauses.joined(separator: " AND ")
    }

    private static func filter(_ query: ItemQuery, excluding: Dimension?, text: TextMode) -> Filter {
        var filter = Filter()
        switch text {
        case .none: break
        case .subquery(let expression):
            filter.clauses.append("items.rowid IN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?)")
            filter.binds.append(.text(expression))
        case .joined(let expression):
            filter.clauses.append("items_fts MATCH ?")
            filter.binds.append(.text(expression))
        }
        if excluding != .source, let source = query.source {
            filter.clauses.append("items.source = ?")
            filter.binds.append(.text(source))
        }
        if excluding != .category, let category = query.category {
            if category.isEmpty {
                filter.clauses.append("items.category IS NULL")
            } else {
                filter.clauses.append("items.category = ?")
                filter.binds.append(.text(category))
            }
        }
        if excluding != .tag, let tag = query.tag {
            filter.clauses.append("EXISTS (SELECT 1 FROM item_tags t WHERE t.item_id = items.id AND t.tag = ?)")
            filter.binds.append(.text(tag.pythonLowercased))
        }
        if excluding != .concept, let concept = query.concept {
            filter.clauses.append("EXISTS (SELECT 1 FROM item_concepts c WHERE c.item_id = items.id AND c.slug = ?)")
            filter.binds.append(.text(concept))
        }
        if excluding != .fidelity, let fidelity = query.fidelity {
            filter.clauses.append("items.fidelity = ?")
            filter.binds.append(.text(fidelity))
        }
        if excluding != .drift, let drift = query.drift {
            filter.clauses.append("items.drift = ?")
            filter.binds.append(.text(drift))
        }
        if query.attentionOnly { filter.clauses.append(attentionClause) }
        return filter
    }

    private static func orderBy(_ sort: ItemQuery.Sort, searching: Bool) -> String {
        switch sort {
        case .relevance:
            return searching
                ? "bm25(items_fts, 5.0, 2.0, 1.0, 1.0), items.id"
                : "items.saved_at DESC, items.id DESC"
        case .savedNewest: return "items.saved_at DESC, items.id DESC"
        case .savedOldest: return "items.saved_at, items.id"
        case .title: return "COALESCE(items.title, items.url) COLLATE NOCASE, items.id"
        }
    }

    /// Per rowid, the band of the highest-weighted column any token matched.
    private func matchStrengths(tokens: [String], rowids: [Int]) throws -> [Int: MatchStrength] {
        guard !rowids.isEmpty, !tokens.isEmpty else { return [:] }
        let bands: [String: MatchStrength] = [
            "title": .strong, "summary": .moderate, "extracted_text": .weak, "document_text": .weak,
        ]
        var strengths: [Int: MatchStrength] = [:]
        for start in stride(from: 0, to: rowids.count, by: 500) {
            let chunk = Array(rowids[start..<min(start + 500, rowids.count)])
            let placeholders = Array(repeating: "?", count: chunk.count).joined(separator: ",")
            for column in Self.ftsColumns {
                let binds: [SQLBinding] = [.text(SearchSyntax.columnExpression(column: column, tokens: tokens))]
                    + chunk.map { .int($0) }
                let hits = try database.rows(
                    "SELECT rowid FROM items_fts WHERE items_fts MATCH ? AND rowid IN (\(placeholders))", binds
                ) { $0.int(0) }
                for rowid in hits where strengths[rowid] == nil { strengths[rowid] = bands[column] }
            }
        }
        return strengths
    }

    private static func decodeStrings(_ json: String?) -> [String] {
        json.flatMap { JSONValue(jsonString: $0) }?.arrayValue?.compactMap(\.stringValue) ?? []
    }

    private static func decodeMedia(_ json: String?) -> [MediaRef] {
        json.flatMap { JSONValue(jsonString: $0) }?.arrayValue?.compactMap(MediaRef.decode) ?? []
    }
}
