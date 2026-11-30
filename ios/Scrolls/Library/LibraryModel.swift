import Foundation
import Observation
import ScrollsCore

/// The query, paging and results of one Library list.
///
/// A list reloads whenever ``signature`` or the snapshot generation changes;
/// the view drives that with `.task(id:)`.
@Observable
final class LibraryModel {
    static let pageSize = 300
    private static let debounce: Duration = .milliseconds(250)

    /// The inputs that decide what the list shows.
    struct Signature: Hashable {
        var text: String
        var filters: LibraryFilters
        var sort: ItemQuery.Sort?
    }

    var searchText = ""
    var filters: LibraryFilters
    /// An explicit choice; `nil` follows the default for the situation.
    var sort: ItemQuery.Sort?

    private(set) var rows: [ItemRow] = []
    /// How many items match the scope; `nil` until the first load.
    private(set) var total: Int?
    private(set) var hasMore = false
    private(set) var errorMessage: String?
    private(set) var hasLoaded = false

    private var loadedText = ""
    private var loadToken = 0
    private var isLoadingMore = false

    init(filters: LibraryFilters = LibraryFilters()) {
        self.filters = filters
    }

    var signature: Signature { Signature(text: searchText, filters: filters, sort: sort) }

    var isSearching: Bool { SearchSyntax.matchExpression(searchText) != nil }

    /// Whether the list is narrower than the whole snapshot.
    var isScoped: Bool { isSearching || filters.isActive }

    /// The ordering in force: the user's pick, else relevance while searching, else newest first.
    var effectiveSort: ItemQuery.Sort {
        guard let sort else { return isSearching ? .relevance : .savedNewest }
        if sort == .relevance && !isSearching { return .savedNewest }
        return sort
    }

    func query(offset: Int = 0, limit: Int? = LibraryModel.pageSize) -> ItemQuery {
        ItemQuery(
            text: isSearching ? searchText : nil, source: filters.source, category: filters.category,
            tag: filters.tag, concept: filters.concept, fidelity: filters.fidelity, drift: filters.drift,
            attentionOnly: filters.attentionOnly, sort: effectiveSort, limit: limit, offset: offset)
    }

    func apply(_ request: LibraryRequest) {
        searchText = ""
        sort = nil
        filters = request.filters
    }

    func clearFilters() {
        filters = LibraryFilters()
    }

    func remove(_ chip: FilterChip) {
        if let dimension = chip.dimension {
            filters[dimension] = nil
        } else {
            filters.attentionOnly = false
        }
    }

    /// Loads the first page and the scoped count.
    func reload(store: SnapshotStore?) async {
        guard let store else {
            rows = []
            total = nil
            hasMore = false
            hasLoaded = false
            return
        }
        if isSearching, searchText != loadedText {
            try? await Task.sleep(for: Self.debounce)
            if Task.isCancelled { return }
        }
        loadedText = searchText
        loadToken += 1
        let token = loadToken
        do {
            let query = query()
            let page = try await store.items(query)
            let count = try await store.count(query)
            guard token == loadToken, !Task.isCancelled else { return }
            rows = page
            total = count
            hasMore = page.count >= Self.pageSize && page.count < count
            errorMessage = nil
            hasLoaded = true
        } catch {
            guard token == loadToken, !Task.isCancelled else { return }
            rows = []
            total = nil
            hasMore = false
            errorMessage = error.localizedDescription
            hasLoaded = true
        }
    }

    /// Appends the next page when the last row scrolls into view.
    func loadMore(store: SnapshotStore?, after row: ItemRow) async {
        guard let store, hasMore, !isLoadingMore, row.id == rows.last?.id else { return }
        isLoadingMore = true
        defer { isLoadingMore = false }
        let token = loadToken
        guard let page = try? await store.items(query(offset: rows.count)), token == loadToken else { return }
        let known = Set(rows.map(\.id))
        rows += page.filter { !known.contains($0.id) }
        hasMore = page.count >= Self.pageSize && rows.count < (total ?? 0)
    }

    /// "1,048 scrolls" for the whole snapshot, "37 of 1,048" for a narrowed list.
    func countText(snapshotTotal: Int) -> String {
        guard let total else { return "Loading…" }
        if isScoped { return "\(total.grouped) of \(snapshotTotal.grouped)" }
        return total == 1 ? "1 scroll" : "\(total.grouped) scrolls"
    }
}
