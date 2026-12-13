import Foundation

// MARK: - Vocabularies

/// Custody fidelity tiers, best held first.
public enum FidelityTier: String, Sendable, CaseIterable, Hashable {
    case full, partial, reference
}

/// Drift postures in reading order.
public enum DriftPosture: String, Sendable, CaseIterable, Hashable {
    case verified, unverified, drifted, rotted, error

    /// Whether this posture deserves the user's attention.
    public var needsAttention: Bool {
        self == .drifted || self == .rotted || self == .error
    }
}

/// How strongly a search hit matched, by the highest-weighted column hit.
public enum MatchStrength: String, Sendable, Hashable {
    /// A query token landed in the title.
    case strong
    /// A query token landed in the summary.
    case moderate
    /// Tokens landed only in body text.
    case weak
}

// MARK: - Meta

/// The custody block `scrolls status` prints, decoded leniently.
public struct CustodySummary: Sendable, Hashable {
    /// The library's overall custody score, when present.
    public let score: Double?
    /// Item counts per fidelity tier.
    public let tiers: [String: Int]
    /// Item counts per drift axis.
    public let drift: [String: Int]
    /// Verified-versus-total recheck coverage.
    public let coverage: (verified: Int, total: Int)?
    /// The whole-library posture verdict: `sound`, `attention` or `at_risk`.
    public let postureVerdict: String?
    /// Why the posture is what it is.
    public let postureReasons: [String]
    /// Open import conflicts.
    public let conflicts: Int?
    /// The untouched JSON, so newer fields stay reachable.
    public let raw: JSONValue

    public init(raw: JSONValue) {
        self.raw = raw
        score = raw["score"]?.doubleValue
        tiers = Self.counts(raw["tiers"])
        drift = Self.counts(raw["drift"])
        if let verified = raw["coverage"]?["verified"]?.intValue, let total = raw["coverage"]?["total"]?.intValue {
            coverage = (verified, total)
        } else {
            coverage = nil
        }
        postureVerdict = raw["posture"]?["verdict"]?.stringValue
        postureReasons = raw["posture"]?["reasons"]?.arrayValue?.compactMap(\.stringValue) ?? []
        conflicts = raw["conflicts"]?.intValue
    }

    private static func counts(_ value: JSONValue?) -> [String: Int] {
        var out: [String: Int] = [:]
        for (key, entry) in value?.objectValue ?? [:] {
            if let count = entry.intValue { out[key] = count }
        }
        return out
    }

    public static func == (lhs: CustodySummary, rhs: CustodySummary) -> Bool { lhs.raw == rhs.raw }
    public func hash(into hasher: inout Hasher) { hasher.combine(raw) }
}

/// The snapshot's `meta` table, decoded.
public struct SnapshotMeta: Sendable, Hashable {
    /// `scrolls <version>` of the exporter.
    public let generator: String
    /// The snapshot format version (`format_version`).
    public let formatVersion: Int
    /// The library's schema version when it was read.
    public let librarySchemaVersion: Int?
    /// ISO-8601 UTC export time, as written.
    public let exportedAt: String
    /// Number of items held in the snapshot.
    public let itemCount: Int
    /// Number of ledger events held in the snapshot.
    public let eventCount: Int
    /// What the snapshot leaves out, e.g. `raw_text`, `links`, `media_files`.
    public let omits: [String]
    /// The one-line custody headline `scrolls status` prints.
    public let headline: String
    /// The custody block.
    public let custody: CustodySummary
    /// Per-source custody counts, as the Mac wrote them.
    public let bySource: JSONValue
    /// Every meta row, verbatim.
    public let raw: [String: String]

    /// `exportedAt` parsed to a `Date`, when it is valid ISO 8601.
    public var exportedAtDate: Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: exportedAt)
    }

    init(rows: [String: String]) {
        raw = rows
        generator = rows["generator"] ?? ""
        formatVersion = Int(rows["format_version"] ?? "") ?? 1
        librarySchemaVersion = Int(rows["library_schema_version"] ?? "")
        exportedAt = rows["exported_at"] ?? ""
        itemCount = Int(rows["item_count"] ?? "") ?? 0
        eventCount = Int(rows["event_count"] ?? "") ?? 0
        omits = rows["omits"].flatMap { JSONValue(jsonString: $0) }?.arrayValue?.compactMap(\.stringValue) ?? []
        headline = rows["headline"] ?? ""
        custody = CustodySummary(raw: rows["custody"].flatMap { JSONValue(jsonString: $0) } ?? .null)
        bySource = rows["by_source"].flatMap { JSONValue(jsonString: $0) } ?? .null
    }
}

// MARK: - Items

/// One row of a list or search result. Never carries body text.
public struct ItemRow: Sendable, Hashable, Identifiable {
    public let id: String
    public let source: String
    public let url: String
    public let title: String?
    public let author: String?
    public let category: String?
    public let domain: String?
    public let savedAt: String
    public let publishedAt: String?
    /// `full`, `partial` or `reference`.
    public let fidelity: String
    /// `verified`, `unverified`, `drifted`, `rotted` or `error`.
    public let drift: String
    public let lastChecked: String?
    /// Whether an import conflict is open for this item.
    public let conflict: Bool
    /// Whether another held item shares this item's content hash.
    public let contentDuplicate: Bool
    /// A search snippet with `SearchSyntax.highlightStart`/`highlightEnd` markers; `nil` outside a search.
    public let snippet: String?
    /// How strongly the item matched; `nil` outside a search.
    public let matchStrength: MatchStrength?

    /// The title, falling back to the URL.
    public var displayTitle: String { (title?.isEmpty == false ? title : nil) ?? url }
    /// ``fidelity`` as an enum; `nil` for a value this app does not know.
    public var fidelityTier: FidelityTier? { FidelityTier(rawValue: fidelity) }
    /// ``drift`` as an enum; `nil` for a value this app does not know.
    public var driftPosture: DriftPosture? { DriftPosture(rawValue: drift) }
    /// True when the item has drifted, rotted, errored, or has an open conflict.
    public var needsAttention: Bool { (driftPosture?.needsAttention ?? false) || conflict }
    /// ``snippet`` split into plain and highlighted runs.
    public var snippetSegments: [SnippetSegment] { snippet.map(SearchSyntax.segments(of:)) ?? [] }

    public init(
        id: String, source: String, url: String, title: String? = nil, author: String? = nil,
        category: String? = nil, domain: String? = nil, savedAt: String, publishedAt: String? = nil,
        fidelity: String, drift: String, lastChecked: String? = nil, conflict: Bool = false,
        contentDuplicate: Bool = false, snippet: String? = nil, matchStrength: MatchStrength? = nil
    ) {
        self.id = id; self.source = source; self.url = url; self.title = title; self.author = author
        self.category = category; self.domain = domain; self.savedAt = savedAt; self.publishedAt = publishedAt
        self.fidelity = fidelity; self.drift = drift; self.lastChecked = lastChecked
        self.conflict = conflict; self.contentDuplicate = contentDuplicate
        self.snippet = snippet; self.matchStrength = matchStrength
    }
}

/// A media reference, decoded leniently. The snapshot carries refs, never bytes.
public struct MediaRef: Sendable, Hashable {
    /// Every key the Mac recorded (`url`, `type`, `path`, `bytes`, ...).
    public let fields: [String: JSONValue]

    public var url: String? { fields["url"]?.stringValue }
    /// The held file's library-relative path on the Mac, if one is held.
    public var path: String? { fields["path"]?.stringValue }
    /// The media type tag (`type`), e.g. `image` or `pdf`.
    public var type: String? { fields["type"]?.stringValue }
    /// A short label: the last path component of the URL or path.
    public var displayName: String {
        let source = url ?? path ?? ""
        let name = source.split(separator: "/").last.map(String.init) ?? source
        return name.isEmpty ? "media" : name
    }

    public init(fields: [String: JSONValue]) { self.fields = fields }

    /// A legacy plain-string ref becomes `{"url": s}`.
    static func decode(_ value: JSONValue) -> MediaRef? {
        switch value {
        case .string(let url): return MediaRef(fields: ["url": .string(url)])
        case .object(let fields): return MediaRef(fields: fields)
        default: return nil
        }
    }
}

/// Everything about one item, including its rendered scroll.
public struct ItemDetail: Sendable, Hashable, Identifiable {
    public let id: String
    public let source: String
    public let sourceID: String?
    public let url: String
    public let canonicalURL: String?
    public let title: String?
    public let author: String?
    public let publishedAt: String?
    public let savedAt: String
    public let summary: String?
    public let extractedText: String?
    public let documentText: String?
    public let category: String?
    public let domain: String?
    public let tags: [String]
    public let concepts: [String]
    public let media: [MediaRef]
    /// How many links the scroll's `## Links` section lists.
    public let linkCount: Int
    public let contentHash: String?
    public let provenance: [String: JSONValue]?
    public let stage: String
    public let fidelity: String
    public let drift: String
    public let lastChecked: String?
    public let conflict: Bool
    /// The classification method bucket (`rules`, `llm`, `manual`, ...).
    public let method: String
    public let contentDuplicate: Bool
    /// The scroll Markdown, byte-exact from `render_markdown`.
    public let scroll: String

    public var displayTitle: String { (title?.isEmpty == false ? title : nil) ?? url }
    public var fidelityTier: FidelityTier? { FidelityTier(rawValue: fidelity) }
    public var driftPosture: DriftPosture? { DriftPosture(rawValue: drift) }
    public var needsAttention: Bool { (driftPosture?.needsAttention ?? false) || conflict }
    /// The scroll parsed for display.
    public var document: ScrollDocument { ScrollDocument(markdown: scroll) }
}

// MARK: - Ledger

/// The custody ledger axis an event belongs to.
public enum LedgerAxis: String, Sendable, Hashable {
    /// A re-capture verdict: `unchanged`, `drifted`, `rotted`, `error`.
    case verify
    /// An import conflict and its resolutions: `conflict`, `resolved`, `superseded`.
    case conflict
    /// Collection membership: `saved_upstream`, `unsaved_upstream`.
    case membership
    /// A status this app does not know.
    case unknown
}

/// One custody ledger row.
public struct LedgerEvent: Sendable, Hashable, Identifiable {
    public let seq: Int
    public let itemID: String
    public let checkedAt: String
    public let status: String
    public let priorHash: String?
    public let observedHash: String?
    public let detail: String?

    public var id: Int { seq }

    /// The axis this event belongs to, from its status.
    public var axis: LedgerAxis {
        switch status {
        case "unchanged", "drifted", "rotted", "error": return .verify
        case "conflict", "resolved", "superseded": return .conflict
        case "saved_upstream", "unsaved_upstream": return .membership
        default: return .unknown
        }
    }

    public init(
        seq: Int, itemID: String, checkedAt: String, status: String,
        priorHash: String? = nil, observedHash: String? = nil, detail: String? = nil
    ) {
        self.seq = seq; self.itemID = itemID; self.checkedAt = checkedAt; self.status = status
        self.priorHash = priorHash; self.observedHash = observedHash; self.detail = detail
    }
}

// MARK: - Facets

/// One facet choice and how many items it would yield.
public struct FacetEntry: Sendable, Hashable, Identifiable {
    /// The filter value to put in an ``ItemQuery``.
    public let value: String
    /// The label to show.
    public let display: String
    public let count: Int
    public var id: String { value }

    public init(value: String, display: String, count: Int) {
        self.value = value; self.display = display; self.count = count
    }
}

/// Facet counts per dimension, each sorted by count descending then value.
public struct Facets: Sendable, Hashable {
    public var sources: [FacetEntry]
    /// Uncategorised items are reported with value `""`.
    public var categories: [FacetEntry]
    public var tags: [FacetEntry]
    public var concepts: [FacetEntry]
    public var fidelity: [FacetEntry]
    public var drift: [FacetEntry]

    public init(
        sources: [FacetEntry] = [], categories: [FacetEntry] = [], tags: [FacetEntry] = [],
        concepts: [FacetEntry] = [], fidelity: [FacetEntry] = [], drift: [FacetEntry] = []
    ) {
        self.sources = sources; self.categories = categories; self.tags = tags
        self.concepts = concepts; self.fidelity = fidelity; self.drift = drift
    }
}

// MARK: - Query

/// What to list or search. Every filter ANDs with the others.
public struct ItemQuery: Sendable, Hashable {
    /// Result ordering.
    public enum Sort: String, Sendable, Hashable, CaseIterable {
        /// Best match first (bm25, then id); without search text this behaves as `.savedNewest`.
        /// This is what a search gets when the caller sets no sort.
        case relevance
        case savedNewest
        case savedOldest
        case title
    }

    /// A free-text search; a string with no tokens means no search.
    public var text: String?
    /// Exact source.
    public var source: String?
    /// Exact category; `nil` is no filter and `""` means uncategorised.
    public var category: String?
    /// A tag, matched case-insensitively.
    public var tag: String?
    /// A concept slug.
    public var concept: String?
    /// A fidelity tier.
    public var fidelity: String?
    /// A drift posture.
    public var drift: String?
    /// Only items that drifted, rotted, errored, or have an open conflict.
    public var attentionOnly: Bool
    /// The ordering; `nil` means relevance while searching and newest-saved otherwise.
    public var sort: Sort?
    /// Page size; `nil` returns everything.
    public var limit: Int?
    public var offset: Int

    /// The ordering that applies: an explicit ``sort``, else relevance for a search, else newest-saved.
    public var effectiveSort: Sort { sort ?? (isSearching ? .relevance : .savedNewest) }

    /// Whether `text` holds at least one search token.
    public var isSearching: Bool { SearchSyntax.matchExpression(text ?? "") != nil }

    public init(
        text: String? = nil, source: String? = nil, category: String? = nil, tag: String? = nil,
        concept: String? = nil, fidelity: String? = nil, drift: String? = nil,
        attentionOnly: Bool = false, sort: Sort? = nil, limit: Int? = 200, offset: Int = 0
    ) {
        self.text = text; self.source = source; self.category = category; self.tag = tag
        self.concept = concept; self.fidelity = fidelity; self.drift = drift
        self.attentionOnly = attentionOnly; self.sort = sort; self.limit = limit; self.offset = offset
    }
}
