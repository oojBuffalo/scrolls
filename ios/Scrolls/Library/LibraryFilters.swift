import ScrollsCore

/// The facet dimensions a Library list can be narrowed by.
enum FilterDimension: String, CaseIterable, Hashable, Identifiable {
    case source, category, fidelity, drift, tag, concept

    var id: String { rawValue }

    var title: String {
        switch self {
        case .source: "Source"
        case .category: "Category"
        case .fidelity: "Fidelity"
        case .drift: "Drift"
        case .tag: "Tags"
        case .concept: "Concepts"
        }
    }

    /// A singular noun for chips.
    var noun: String {
        switch self {
        case .source: "Source"
        case .category: "Category"
        case .fidelity: "Fidelity"
        case .drift: "Drift"
        case .tag: "Tag"
        case .concept: "Concept"
        }
    }
}

/// The filters on a Library list: at most one value per dimension, plus "needs attention".
struct LibraryFilters: Hashable {
    var source: String?
    /// `""` means uncategorised.
    var category: String?
    var fidelity: String?
    var drift: String?
    var tag: String?
    var concept: String?
    var attentionOnly = false

    static let attention = LibraryFilters(attentionOnly: true)

    var isActive: Bool {
        source != nil || category != nil || fidelity != nil || drift != nil
            || tag != nil || concept != nil || attentionOnly
    }

    subscript(dimension: FilterDimension) -> String? {
        get {
            switch dimension {
            case .source: source
            case .category: category
            case .fidelity: fidelity
            case .drift: drift
            case .tag: tag
            case .concept: concept
            }
        }
        set {
            switch dimension {
            case .source: source = newValue
            case .category: category = newValue
            case .fidelity: fidelity = newValue
            case .drift: drift = newValue
            case .tag: tag = newValue
            case .concept: concept = newValue
            }
        }
    }

    /// One removable chip per active filter.
    var chips: [FilterChip] {
        var chips: [FilterChip] = []
        if attentionOnly { chips.append(FilterChip(dimension: nil, text: "Needs attention")) }
        for dimension in FilterDimension.allCases {
            guard let value = self[dimension] else { continue }
            chips.append(FilterChip(dimension: dimension, text: "\(dimension.noun): \(Self.display(value, in: dimension))"))
        }
        return chips
    }

    /// The reader-facing text of a filter value.
    static func display(_ value: String, in dimension: FilterDimension) -> String {
        switch dimension {
        case .category: value.isEmpty ? "Uncategorised" : value
        case .fidelity: CustodyVocabulary.fidelity(value).label
        case .drift: CustodyVocabulary.drift(value).label
        default: value
        }
    }
}

/// An active filter as a removable chip. A `nil` dimension is the attention toggle.
struct FilterChip: Hashable, Identifiable {
    let dimension: FilterDimension?
    let text: String
    var id: String { dimension?.rawValue ?? "attention" }
}
