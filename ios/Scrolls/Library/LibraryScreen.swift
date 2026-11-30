import ScrollsCore
import SwiftUI

/// A push destination for one scroll's reader.
struct ItemRoute: Hashable {
    let id: String
}

/// A push destination for the "needs attention" Library list.
struct AttentionRoute: Hashable {}

/// The Library tab: onboarding until a snapshot is installed, then the list and its reader.
struct LibraryScreen: View {
    @Environment(AppModel.self) private var app
    @State private var model = LibraryModel()
    @State private var path: [ItemRoute] = []

    var body: some View {
        NavigationStack(path: $path) {
            Group {
                if app.hasSnapshot {
                    LibraryListView(model: model)
                } else {
                    OnboardingView()
                }
            }
            .navigationTitle(app.hasSnapshot ? "Library" : "")
            .navigationBarTitleDisplayMode(.large)
            .navigationDestination(for: ItemRoute.self) { route in
                ReaderView(itemID: route.id)
            }
        }
        .task(id: app.libraryRequest) {
            guard let request = app.takeLibraryRequest() else { return }
            path = []
            model.apply(request)
        }
    }
}

/// The attention list pushed from the Custody tab, with its own model.
struct AttentionLibraryView: View {
    @State private var model = LibraryModel(filters: .attention)

    var body: some View {
        LibraryListView(model: model)
            .navigationTitle("Needs attention")
            .navigationBarTitleDisplayMode(.inline)
    }
}

/// The list, search, sort and filters shared by the Library tab and the attention list.
struct LibraryListView: View {
    @Environment(AppModel.self) private var app
    @Bindable var model: LibraryModel

    @State private var showsFilters = false

    private struct LoadKey: Hashable {
        let signature: LibraryModel.Signature
        let generation: Int
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            content
        }
        .searchable(text: $model.searchText, prompt: "Search saved scrolls")
        .textInputAutocapitalization(.never)
        .autocorrectionDisabled()
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) { sortMenu }
            ToolbarItem(placement: .topBarTrailing) { filterButton }
        }
        .sheet(isPresented: $showsFilters) {
            FilterSheet(model: model)
        }
        .task(id: LoadKey(signature: model.signature, generation: app.snapshotGeneration)) {
            await model.reload(store: app.store)
        }
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(model.countText(snapshotTotal: app.meta?.itemCount ?? 0))
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .accessibilityIdentifier("library.count")
            if let exportedAt = app.meta?.exportedAt, let relative = SnapshotDates.relative(exportedAt) {
                snapshotAge(relative, isStale: (SnapshotDates.ageInDays(exportedAt) ?? 0) >= SnapshotDates.staleAfterDays)
            }
            if model.filters.isActive {
                FlowLayout(spacing: 6, rowSpacing: 6) {
                    ForEach(model.filters.chips) { chip in
                        Button {
                            model.remove(chip)
                        } label: {
                            HStack(spacing: 4) {
                                Text(chip.text)
                                Image(systemName: "xmark")
                                    .imageScale(.small)
                            }
                            .font(.caption.weight(.medium))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(.tint.opacity(0.14), in: Capsule())
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Remove filter \(chip.text)")
                    }
                    Button { model.clearFilters() } label: {
                        Text("Clear")
                            .padding(.horizontal, 6)
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .font(.caption.weight(.semibold))
                        .accessibilityIdentifier("library.clearFilters")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 20)
        .padding(.vertical, 8)
    }

    /// Custody on every row is as of the snapshot, so its age sits above the list; the warning icon is tinted, the text is not.
    private func snapshotAge(_ relative: String, isStale: Bool) -> some View {
        Label {
            Text(isStale
                ? "Snapshot from \(relative). Custody facts may be out of date."
                : "Custody as of a snapshot from \(relative).")
        } icon: {
            Image(systemName: isStale ? "clock.badge.exclamationmark" : "clock")
                .foregroundStyle(isStale ? Color.orange : Color.secondary)
        }
        .font(.footnote)
        .foregroundStyle(isStale ? Color.primary : Color.secondary)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("library.snapshotAge")
    }

    // MARK: Content

    @ViewBuilder
    private var content: some View {
        if let message = model.errorMessage {
            ContentUnavailableView {
                Label("The library could not be read", systemImage: "exclamationmark.triangle")
            } description: {
                Text(message)
            }
        } else if model.hasLoaded && model.rows.isEmpty {
            emptyResults
        } else {
            List {
                ForEach(model.rows) { row in
                    NavigationLink(value: ItemRoute(id: row.id)) {
                        ItemRowView(row: row)
                    }
                    .accessibilityIdentifier("row.\(row.id)")
                    .onAppear {
                        Task { await model.loadMore(store: app.store, after: row) }
                    }
                }
            }
            .listStyle(.plain)
            .accessibilityIdentifier("library.list")
        }
    }

    @ViewBuilder
    private var emptyResults: some View {
        if model.isScoped {
            ContentUnavailableView {
                Label(model.isSearching ? "No matches" : "Nothing here", systemImage: "magnifyingglass")
            } description: {
                Text(model.isSearching
                    ? "No saved scroll matches “\(model.searchText.trimmingCharacters(in: .whitespacesAndNewlines))” with these filters."
                    : "No saved scroll matches these filters.")
            } actions: {
                if model.filters.isActive {
                    Button("Clear filters") { model.clearFilters() }
                        .buttonStyle(.bordered)
                }
            }
        } else {
            ContentUnavailableView {
                Label("No scrolls in this snapshot", systemImage: "books.vertical")
            } description: {
                Text("The snapshot was written from an empty library. Save something on your Mac and export a new one.")
            }
        }
    }

    // MARK: Toolbar

    private var sortMenu: some View {
        Menu {
            Picker("Sort", selection: Binding(get: { model.effectiveSort }, set: { model.sort = $0 })) {
                if model.isSearching { Text("Relevance").tag(ItemQuery.Sort.relevance) }
                Text("Newest").tag(ItemQuery.Sort.savedNewest)
                Text("Oldest").tag(ItemQuery.Sort.savedOldest)
                Text("Title").tag(ItemQuery.Sort.title)
            }
        } label: {
            Label("Sort", systemImage: "arrow.up.arrow.down")
        }
        .accessibilityIdentifier("library.sortMenu")
    }

    private var filterButton: some View {
        Button {
            showsFilters = true
        } label: {
            Label(
                "Filters",
                systemImage: model.filters.isActive
                    ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
        }
        .accessibilityLabel(model.filters.isActive ? "Filters, \(model.filters.chips.count) active" : "Filters")
        .accessibilityIdentifier("library.filterButton")
    }
}
