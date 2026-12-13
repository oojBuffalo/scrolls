import ScrollsCore
import SwiftUI

/// Facet filters for a Library list: one value per dimension, each with its count.
struct FilterSheet: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss
    @Bindable var model: LibraryModel

    @State private var facets: Facets?
    @State private var facetSearch = ""
    @State private var expanded: Set<FilterDimension> = []

    private static let collapsedCount = 12

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Toggle("Needs attention", isOn: $model.filters.attentionOnly)
                        .accessibilityIdentifier("filter.attention")
                } footer: {
                    Text("Drifted, gone, failed checks and open import conflicts.")
                }
                if let facets {
                    ForEach(FilterDimension.allCases) { dimension in
                        dimensionSection(dimension, entries: entries(of: dimension, in: facets))
                    }
                } else {
                    Section { ProgressView().frame(maxWidth: .infinity) }
                }
            }
            .navigationTitle("Filters")
            .navigationBarTitleDisplayMode(.inline)
            .searchable(text: $facetSearch, placement: .navigationBarDrawer(displayMode: .automatic), prompt: "Find a tag, source or concept")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Clear") { model.clearFilters() }
                        .disabled(!model.filters.isActive)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .task(id: model.signature) {
                facets = try? await app.store?.facets(scope: model.query(limit: nil))
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
        .accessibilityIdentifier("filter.sheet")
    }

    private func entries(of dimension: FilterDimension, in facets: Facets) -> [FacetEntry] {
        switch dimension {
        case .source: facets.sources
        case .category: facets.categories
        case .fidelity: facets.fidelity
        case .drift: facets.drift
        case .tag: facets.tags
        case .concept: facets.concepts
        }
    }

    @ViewBuilder
    private func dimensionSection(_ dimension: FilterDimension, entries all: [FacetEntry]) -> some View {
        let query = facetSearch.trimmingCharacters(in: .whitespacesAndNewlines)
        let matching = query.isEmpty ? all : all.filter { label(dimension, $0).localizedCaseInsensitiveContains(query) }
        let selected = model.filters[dimension]
        let isCollapsible = query.isEmpty && all.count > Self.collapsedCount && !expanded.contains(dimension)
        let visible: [FacetEntry] = {
            guard isCollapsible else { return matching }
            var top = Array(matching.prefix(Self.collapsedCount))
            if let selected, !top.contains(where: { $0.value == selected }),
               let entry = matching.first(where: { $0.value == selected }) {
                top.append(entry)
            }
            return top
        }()
        if !visible.isEmpty {
            Section(dimension.title) {
                ForEach(visible) { entry in
                    Button {
                        model.filters[dimension] = selected == entry.value ? nil : entry.value
                    } label: {
                        HStack {
                            if dimension == .fidelity || dimension == .drift {
                                Image(systemName: symbol(dimension, entry.value))
                                    .foregroundStyle(tint(dimension, entry.value))
                                    .frame(width: 24)
                                    .accessibilityHidden(true)
                            }
                            Text(label(dimension, entry))
                                .foregroundStyle(.primary)
                            Spacer()
                            Text(entry.count.grouped)
                                .foregroundStyle(.secondary)
                                .monospacedDigit()
                            Image(systemName: "checkmark")
                                .fontWeight(.semibold)
                                .opacity(selected == entry.value ? 1 : 0)
                                .accessibilityHidden(true)
                        }
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("\(label(dimension, entry)), \(entry.count.scrollsText)")
                    .accessibilityAddTraits(selected == entry.value ? .isSelected : [])
                    .accessibilityIdentifier("filter.\(dimension.rawValue).\(entry.value)")
                }
                if isCollapsible && matching.count > visible.count {
                    Button("Show all \(all.count.grouped)") { expanded.insert(dimension) }
                }
            }
        }
    }

    private func label(_ dimension: FilterDimension, _ entry: FacetEntry) -> String {
        switch dimension {
        case .fidelity, .drift: LibraryFilters.display(entry.value, in: dimension)
        case .category: entry.value.isEmpty ? "Uncategorised" : entry.display
        default: entry.display
        }
    }

    private func symbol(_ dimension: FilterDimension, _ value: String) -> String {
        dimension == .fidelity ? CustodyVocabulary.fidelity(value).symbol : CustodyVocabulary.drift(value).symbol
    }

    private func tint(_ dimension: FilterDimension, _ value: String) -> Color {
        dimension == .fidelity ? CustodyVocabulary.fidelity(value).tint : CustodyVocabulary.drift(value).tint
    }
}
