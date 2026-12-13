import ScrollsCore
import SwiftUI

/// The Custody tab: the library-level picture, as of the snapshot.
struct CustodyScreen: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        NavigationStack {
            Group {
                if let meta = app.meta {
                    CustodyOverview(meta: meta)
                } else {
                    OnboardingView()
                }
            }
            .navigationTitle(app.hasSnapshot ? "Custody" : "")
            .navigationBarTitleDisplayMode(.large)
            .navigationDestination(for: ItemRoute.self) { route in
                ReaderView(itemID: route.id)
            }
            .navigationDestination(for: AttentionRoute.self) { _ in
                AttentionLibraryView()
            }
        }
    }
}

/// A recent ledger event with the title of the scroll it concerns.
private struct RecentEntry: Identifiable {
    let event: LedgerEvent
    let title: String
    var id: Int { event.seq }
}

private struct CustodyOverview: View {
    let meta: SnapshotMeta
    @Environment(AppModel.self) private var app

    @State private var driftCounts: [FacetEntry] = []
    @State private var attentionCount: Int?
    @State private var recent: [RecentEntry] = []

    var body: some View {
        List {
            snapshotCard
            postureSection
            countsSection
            sourcesSection
            attentionSection
            recentSection
            refreshSection
        }
        .accessibilityIdentifier("custody.list")
        .task(id: app.snapshotGeneration) { await load() }
    }

    // MARK: Snapshot card

    private var snapshotCard: some View {
        Section {
            VStack(alignment: .leading, spacing: 8) {
                Text("Snapshot")
                    .font(.title3.weight(.semibold))
                    .fontDesign(.serif)
                    .accessibilityAddTraits(.isHeader)
                LabeledContent("Exported") {
                    Text(SnapshotDates.dayAndTime(meta.exportedAt))
                }
                if let relative = SnapshotDates.relative(meta.exportedAt) {
                    LabeledContent("Age") { Text(relative) }
                }
                LabeledContent("Scrolls") { Text(meta.itemCount.grouped).monospacedDigit() }
                LabeledContent("Ledger events") { Text(meta.eventCount.grouped).monospacedDigit() }
                if !meta.generator.isEmpty {
                    LabeledContent("Written by") { Text(meta.generator) }
                }
                if let days = SnapshotDates.ageInDays(meta.exportedAt), days >= SnapshotDates.staleAfterDays {
                    Label {
                        Text("This snapshot is \(days) days old. Export a fresh one from your Mac to see current custody.")
                    } icon: {
                        Image(systemName: "clock.badge.exclamationmark").foregroundStyle(.orange)
                    }
                    .font(.subheadline)
                    .padding(.top, 4)
                }
                Text("A view of your library, not a backup — raw captures, link lists and media files stay on your Mac.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .padding(.top, 2)
            }
            .padding(.vertical, 4)
        }
        .accessibilityIdentifier("custody.snapshotCard")
    }

    // MARK: Posture

    @ViewBuilder
    private var postureSection: some View {
        if let verdict = meta.custody.postureVerdict {
            let style = CustodyVocabulary.verdict(verdict)
            Section("Posture") {
                VStack(alignment: .leading, spacing: 8) {
                    BadgeCapsule(text: style.label, symbol: style.symbol, tint: style.tint, prominent: true)
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("Posture: \(style.label)")
                        .accessibilityIdentifier("custody.verdict")
                    ForEach(meta.custody.postureReasons, id: \.self) { reason in
                        Text(CustodyVocabulary.reason(reason))
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    if meta.custody.postureReasons.isEmpty && verdict == "sound" {
                        Text(Self.soundSentence(coverage: meta.custody.coverage))
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    if let score = meta.custody.score {
                        LabeledContent("Integrity score") {
                            Text("\(Int(score.rounded())) of 100").monospacedDigit()
                        }
                        .font(.subheadline)
                        .padding(.top, 2)
                    }
                }
                .padding(.vertical, 4)
            }
        }
    }

    /// "Sound" means no problem is recorded, not that every source was re-checked, so say how many were.
    private static func soundSentence(coverage: (verified: Int, total: Int)?) -> String {
        guard let coverage else { return "No problems are recorded." }
        return "No problems are recorded. Re-checked since capture: \(coverage.verified.grouped) of \(coverage.total.scrollsText)."
    }

    // MARK: Counts

    @ViewBuilder
    private var countsSection: some View {
        let tiers = Self.ordered(meta.custody.tiers, known: FidelityTier.allCases.map(\.rawValue))
        if !tiers.isEmpty {
            Section("How well scrolls are held") {
                let total = max(tiers.map(\.count).reduce(0, +), 1)
                ForEach(tiers) { entry in
                    let style = CustodyVocabulary.fidelity(entry.value)
                    CountBar(label: style.label, symbol: style.symbol, tint: style.tint, count: entry.count, total: total)
                }
            }
        }
        if !driftCounts.isEmpty {
            Section("Whether sources still match") {
                let total = max(driftCounts.map(\.count).reduce(0, +), 1)
                ForEach(driftCounts) { entry in
                    let style = CustodyVocabulary.drift(entry.value)
                    CountBar(label: style.label, symbol: style.symbol, tint: style.tint, count: entry.count, total: total)
                }
            }
        }
    }

    private static func ordered(_ counts: [String: Int], known: [String]) -> [FacetEntry] {
        let extra = counts.keys.filter { !known.contains($0) }.sorted()
        return (known + extra).compactMap { key in
            counts[key].map { FacetEntry(value: key, display: key, count: $0) }
        }
    }

    // MARK: Sources

    @ViewBuilder
    private var sourcesSection: some View {
        if let sources = meta.bySource.objectValue, !sources.isEmpty {
            Section("By source") {
                ForEach(sources.keys.sorted(), id: \.self) { name in
                    if let summary = Self.sourceSummary(sources[name]) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(name).font(.subheadline.weight(.semibold))
                            Text(summary)
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
    }

    /// A short sentence for one source's custody block, or `nil` when it does not decode.
    private static func sourceSummary(_ block: JSONValue?) -> String? {
        guard let block, block.objectValue != nil else { return nil }
        var parts: [String] = []
        let summary = CustodySummary(raw: block)
        let tiers = summary.tiers
        let tierParts = FidelityTier.allCases.compactMap { tier in
            tiers[tier.rawValue].flatMap { $0 > 0 ? "\($0.grouped) \(CustodyVocabulary.fidelity(tier.rawValue).label.lowercased())" : nil }
        }
        if !tierParts.isEmpty { parts.append(tierParts.joined(separator: ", ")) }
        let drift = summary.drift
        let driftParts = DriftPosture.allCases.compactMap { posture in
            drift[posture.rawValue].flatMap { $0 > 0 ? "\($0.grouped) \(CustodyVocabulary.drift(posture.rawValue).label.lowercased())" : nil }
        }
        if !driftParts.isEmpty { parts.append(driftParts.joined(separator: ", ")) }
        if let coverage = summary.coverage {
            parts.append("re-checked \(coverage.verified.grouped) of \(coverage.total.grouped)")
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    // MARK: Attention and activity

    private var attentionSection: some View {
        Section {
            if let count = attentionCount, count > 0 {
                NavigationLink(value: AttentionRoute()) {
                    Label("Needs attention (\(count.grouped))", systemImage: "exclamationmark.triangle")
                        .frame(minHeight: 44)
                }
                .accessibilityIdentifier("custody.attention")
            } else if attentionCount == 0 {
                Label("Nothing needs attention", systemImage: "checkmark.circle")
                    .foregroundStyle(.secondary)
                    .accessibilityIdentifier("custody.attention")
            }
        } footer: {
            Text("Scrolls that drifted, disappeared, failed a check, or have an open import conflict.")
        }
    }

    @ViewBuilder
    private var recentSection: some View {
        if !recent.isEmpty {
            Section("Recent ledger activity") {
                ForEach(recent) { entry in
                    NavigationLink(value: ItemRoute(id: entry.event.itemID)) {
                        LedgerEventRow(event: entry.event, title: entry.title)
                    }
                }
            }
        }
    }

    // MARK: Refresh

    private var refreshSection: some View {
        Section {
            Button {
                app.showsImporter = true
            } label: {
                Label("Replace snapshot…", systemImage: "square.and.arrow.down")
                    .frame(minHeight: 44, alignment: .leading)
            }
            .accessibilityIdentifier("custody.replaceButton")
            DisclosureGroup("How to refresh") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("On your Mac, write a new snapshot, then bring it here with Import, AirDrop or Files.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    CommandBlock(command: SnapshotCommand.export)
                }
                .padding(.vertical, 4)
            }
        }
    }

    // MARK: Loading

    private func load() async {
        guard let store = app.store else { return }
        let facets = try? await store.facets()
        let attention = try? await store.count(ItemQuery(attentionOnly: true, limit: nil))
        let events = (try? await store.recentEvents(limit: 30)) ?? []
        var titles: [String: String] = [:]
        for id in Set(events.map(\.itemID)) {
            if let detail = try? await store.item(id: id) {
                titles[id] = detail.title?.isEmpty == false ? detail.title : DisplayURL.hostAndPath(detail.url)
            }
        }
        guard !Task.isCancelled else { return }
        driftCounts = facets?.drift ?? []
        attentionCount = attention
        recent = events.map { RecentEntry(event: $0, title: titles[$0.itemID] ?? $0.itemID) }
    }
}

/// A label, a number and a bar. The bar is reinforcement: text and number carry the meaning.
private struct CountBar: View {
    let label: String
    let symbol: String
    let tint: Color
    let count: Int
    let total: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label {
                    Text(label)
                } icon: {
                    Image(systemName: symbol).foregroundStyle(tint)
                }
                Spacer()
                Text(count.grouped).monospacedDigit().foregroundStyle(.secondary)
            }
            .font(.subheadline)
            GeometryReader { proxy in
                ZStack(alignment: .leading) {
                    Capsule().fill(.quaternary)
                    Capsule()
                        .fill(tint)
                        .frame(width: max(count > 0 ? 4 : 0, proxy.size.width * CGFloat(count) / CGFloat(total)))
                }
            }
            .frame(height: 6)
            .accessibilityHidden(true)
        }
        .padding(.vertical, 2)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(label): \(count) of \(total)")
    }
}
