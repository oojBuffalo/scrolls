import ScrollsCore
import SwiftUI

/// Everything the snapshot knows about how one scroll is held, in plain language.
struct CustodySheet: View {
    let detail: ItemDetail
    let events: [LedgerEvent]
    /// The concepts the scroll is filed under, each with the slug a Library filter needs.
    let concepts: [(slug: String, display: String)]
    let snapshotExportedAt: String
    /// Called after the sheet dismisses itself, to show the Library filtered by a tag or concept.
    let onFilter: (LibraryFilters) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var copiedHash = false

    var body: some View {
        NavigationStack {
            List {
                standingSection
                asOfSection
                factsSection
                if let provenance = detail.provenance, !provenance.isEmpty {
                    provenanceSection(provenance)
                }
                if !detail.tags.isEmpty || !concepts.isEmpty {
                    labelsSection
                }
                mediaSection
                linksSection
                ledgerSection
            }
            .navigationTitle("Custody")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
        .accessibilityIdentifier("custody.sheet")
    }

    // MARK: Standing

    private var standingSection: some View {
        Section {
            VStack(alignment: .leading, spacing: 6) {
                CustodyBadge(kind: .fidelity, raw: detail.fidelity, prominent: true)
                    .accessibilityIdentifier("custody.headline")
                Text(CustodyVocabulary.fidelity(detail.fidelity).sentence)
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            .padding(.vertical, 4)
            VStack(alignment: .leading, spacing: 6) {
                CustodyBadge(kind: .drift, raw: detail.drift, prominent: true)
                Text(CustodyVocabulary.drift(detail.drift).sentence)
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            .padding(.vertical, 4)
        }
    }

    private var asOfSection: some View {
        Section {
            if detail.conflict {
                notice(
                    "exclamationmark.2", .orange, "Open import conflict",
                    "An imported capture disagrees with the copy held here. The held copy is unchanged.")
            }
            if detail.contentDuplicate {
                notice(
                    "doc.on.doc", .secondary, "Content duplicate",
                    "Another held scroll has byte-identical content. Both copies are kept.")
            }
        } header: {
            Text("As of this snapshot (\(SnapshotDates.dayAndTime(snapshotExportedAt)))")
                .textCase(nil)
        } footer: {
            Text("Custody facts are only as fresh as the snapshot. Export a new one from your Mac to refresh them.")
        }
    }

    private func notice(_ symbol: String, _ tint: Color, _ title: String, _ message: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .frame(width: 24)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.weight(.semibold))
                Text(message).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: Facts

    private var factsSection: some View {
        Section("Facts") {
            fact("Saved", SnapshotDates.dayAndTime(detail.savedAt))
            if let published = detail.publishedAt, !published.isEmpty {
                fact("Published", SnapshotDates.dayAndTime(published))
            }
            fact("Last checked", detail.lastChecked.map(SnapshotDates.dayAndTime) ?? "Never")
            fact("Stage", detail.stage)
            fact("Classification", detail.method)
            if let sourceID = detail.sourceID, !sourceID.isEmpty {
                fact("Source id", "\(detail.source) · \(sourceID)")
            } else {
                fact("Source", detail.source)
            }
            if let hash = detail.contentHash, !hash.isEmpty {
                hashRow(hash)
            }
        }
    }

    private func fact(_ label: String, _ value: String) -> some View {
        LabeledContent(label) {
            Text(value)
                .multilineTextAlignment(.trailing)
                .textSelection(.enabled)
        }
        .accessibilityElement(children: .combine)
    }

    private func hashRow(_ hash: String) -> some View {
        Button {
            copy(hash)
        } label: {
            LabeledContent("Content hash") {
                HStack(spacing: 6) {
                    Text(hash)
                        .font(.system(.footnote, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Image(systemName: copiedHash ? "checkmark" : "doc.on.doc")
                        .imageScale(.small)
                        .foregroundStyle(.secondary)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .contextMenu {
            Button("Copy hash", systemImage: "doc.on.doc") { copy(hash) }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Content hash")
        .accessibilityValue(hash)
        .accessibilityHint("Copies the full hash")
        .accessibilityIdentifier("custody.contentHash")
    }

    private func copy(_ hash: String) {
        UIPasteboard.general.string = hash
        copiedHash = true
        Task {
            try? await Task.sleep(for: .seconds(2))
            copiedHash = false
        }
    }

    private func provenanceSection(_ provenance: [String: JSONValue]) -> some View {
        Section {
            DisclosureGroup("Provenance") {
                ForEach(provenance.keys.sorted(), id: \.self) { key in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(key).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        Text(provenance[key]?.displayText ?? "")
                            .font(.footnote)
                            .textSelection(.enabled)
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    // MARK: Tags and concepts

    private var labelsSection: some View {
        Section("Filed under") {
            if !detail.tags.isEmpty {
                chips(title: "Tags", values: detail.tags.map { ($0, $0) }, symbol: "tag") { LibraryFilters(tag: $0) }
            }
            if !concepts.isEmpty {
                chips(title: "Concepts", values: concepts.map { ($0.display, $0.slug) }, symbol: "lightbulb") {
                    LibraryFilters(concept: $0)
                }
            }
        }
    }

    private func chips(
        title: String, values: [(label: String, filterValue: String)], symbol: String,
        filter: @escaping (String) -> LibraryFilters
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            FlowLayout(spacing: 6, rowSpacing: 6) {
                ForEach(values, id: \.filterValue) { value in
                    Button {
                        dismiss()
                        onFilter(filter(value.filterValue))
                    } label: {
                        Label(value.label, systemImage: symbol)
                            .font(.footnote.weight(.medium))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(.tint.opacity(0.14), in: Capsule())
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("\(title.dropLast()) \(value.label)")
                    .accessibilityHint("Shows the Library filtered by this")
                }
            }
        }
        .padding(.vertical, 2)
    }

    // MARK: Media

    @ViewBuilder
    private var mediaSection: some View {
        if !detail.media.isEmpty {
            Section {
                ForEach(Array(detail.media.enumerated()), id: \.offset) { _, media in
                    mediaRow(media)
                }
            } header: {
                Text("Media")
            } footer: {
                Text("This snapshot lists media but carries none. Nothing here is loaded from the network.")
            }
        }
    }

    private func mediaRow(_ media: MediaRef) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: Self.mediaSymbol(media.type))
                .frame(width: 24)
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(media.displayName)
                    .font(.subheadline.weight(.medium))
                    .lineLimit(2)
                    .truncationMode(.middle)
                Text([media.type, Self.mediaStatus(media)].compactMap { $0 }.joined(separator: " · "))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }

    static func mediaStatus(_ media: MediaRef) -> String {
        if media.path != nil { return "Held on your Mac — not in this snapshot" }
        if let oversize = media.fields["oversize"], oversize != .null, oversize != .bool(false) {
            return "Declined on capture (too large)"
        }
        return "Remote reference — not held"
    }

    private static func mediaSymbol(_ type: String?) -> String {
        switch type?.lowercased() {
        case "image", "photo": "photo"
        case "pdf", "document": "doc.richtext"
        case "video": "play.rectangle"
        case "audio": "waveform"
        default: "paperclip"
        }
    }

    // MARK: Links

    @ViewBuilder
    private var linksSection: some View {
        let links = detail.document.links
        if detail.linkCount > 0 || !links.isEmpty {
            Section {
                DisclosureGroup("Links (\((links.isEmpty ? detail.linkCount : links.count).grouped))") {
                    if links.isEmpty {
                        Text("The link list is not part of this snapshot's scroll.")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                    ForEach(Array(links.enumerated()), id: \.offset) { _, link in
                        if let url = Self.webURL(link.url) {
                            Link(destination: url) {
                                VStack(alignment: .leading, spacing: 2) {
                                    if let label = link.label {
                                        Text(label).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                                    }
                                    Text(link.url)
                                        .font(.footnote)
                                        .lineLimit(2)
                                        .truncationMode(.middle)
                                }
                                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            }
                        } else {
                            Text(link.url).font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private static func webURL(_ text: String) -> URL? {
        guard let url = URL(string: text), let scheme = url.scheme?.lowercased(),
              scheme == "http" || scheme == "https"
        else { return nil }
        return url
    }

    // MARK: Ledger

    private var ledgerSection: some View {
        Section("Ledger") {
            if events.isEmpty {
                Text("No custody events recorded")
                    .foregroundStyle(.secondary)
            } else {
                ForEach(events) { event in
                    LedgerEventRow(event: event)
                }
            }
        }
    }
}

/// One custody ledger event: what happened, on which axis, when, and for drift the hashes.
struct LedgerEventRow: View {
    let event: LedgerEvent
    var title: String?

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: CustodyVocabulary.ledgerSymbol(event.status))
                .frame(width: 24)
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                if let title {
                    Text(title)
                        .font(.subheadline.weight(.semibold))
                        .fontDesign(.serif)
                        .lineLimit(2)
                }
                Text(CustodyVocabulary.ledgerLabel(event.status))
                    .font(title == nil ? .subheadline.weight(.semibold) : .subheadline)
                Text("\(CustodyVocabulary.axisName(event.axis)) · \(SnapshotDates.dayAndTime(event.checkedAt))")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                if event.status == "drifted", let prior = event.priorHash, let observed = event.observedHash {
                    Text("\(Self.short(prior)) → \(Self.short(observed))")
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
                if let detail = event.detail, !detail.isEmpty {
                    Text(detail)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }

    private static func short(_ hash: String) -> String {
        let bare = hash.split(separator: ":").last.map(String.init) ?? hash
        return String(bare.prefix(8))
    }
}
