import ScrollsCore
import SwiftUI

/// One scroll, read in a web view with its custody one glance away.
struct ReaderView: View {
    let itemID: String

    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var typeSize

    @State private var detail: ItemDetail?
    @State private var events: [LedgerEvent] = []
    @State private var concepts: [(slug: String, display: String)] = []
    @State private var html: String?
    @State private var markdownFile: URL?
    @State private var didFinishLoading = false
    @State private var showsCustody = false

    private struct LoadKey: Hashable {
        let itemID: String
        let generation: Int
    }

    var body: some View {
        content
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbar }
            .sheet(isPresented: $showsCustody) {
                if let detail, let meta = app.meta {
                    CustodySheet(detail: detail, events: events, concepts: concepts, snapshotExportedAt: meta.exportedAt) { filters in
                        app.showLibrary(LibraryRequest(filters: filters))
                    }
                }
            }
            .task(id: LoadKey(itemID: itemID, generation: app.snapshotGeneration)) {
                await load()
            }
    }

    // MARK: Content

    @ViewBuilder
    private var content: some View {
        if let detail {
            VStack(spacing: 0) {
                custodyStrip(detail)
                Divider()
                if let html {
                    // The html is part of the token: a newer snapshot can change the body of the open scroll.
                    ScrollWebView(html: html, reloadToken: AnyHashable([detail.id, "\(typeSize)", html]))
                } else {
                    Spacer()
                }
            }
        } else if didFinishLoading {
            ContentUnavailableView(
                "Scroll not found", systemImage: "questionmark.folder",
                description: Text("This scroll is not in the installed snapshot."))
        } else {
            ProgressView()
        }
    }

    private func custodyStrip(_ detail: ItemDetail) -> some View {
        Button {
            showsCustody = true
        } label: {
            HStack(alignment: .center, spacing: 8) {
                FlowLayout(spacing: 6, rowSpacing: 4) {
                    CustodyBadge(kind: .fidelity, raw: detail.fidelity)
                    CustodyBadge(kind: .drift, raw: detail.drift)
                    if detail.conflict { MarkBadge(kind: .conflict) }
                    Text(checkedText(detail) + " · " + snapshotAgeText)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.vertical, 3)
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.tertiary)
                    .accessibilityHidden(true)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .background(.bar)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(stripAccessibilityLabel(detail))
        .accessibilityHint("Opens the custody details")
        .accessibilityIdentifier("reader.custodyStrip")
    }

    private func checkedText(_ detail: ItemDetail) -> String {
        guard let checked = detail.lastChecked, !checked.isEmpty else { return "never checked" }
        return "checked " + (SnapshotDates.relative(checked) ?? checked)
    }

    /// Every custody fact here is as of the installed snapshot, whatever the clock says now.
    private var snapshotAgeText: String {
        guard let exportedAt = app.meta?.exportedAt, let relative = SnapshotDates.relative(exportedAt) else {
            return "as of this snapshot"
        }
        return "as of a snapshot from \(relative)"
    }

    private func stripAccessibilityLabel(_ detail: ItemDetail) -> String {
        let fidelity = CustodyVocabulary.fidelity(detail.fidelity).label
        let drift = CustodyVocabulary.drift(detail.drift).label
        let conflict = detail.conflict ? ", open import conflict" : ""
        return "Custody: \(fidelity), \(drift)\(conflict), \(checkedText(detail)), \(snapshotAgeText)"
    }

    // MARK: Toolbar

    @ToolbarContentBuilder
    private var toolbar: some ToolbarContent {
        if let detail {
            ToolbarItem(placement: .topBarTrailing) {
                if let link = URL(string: detail.url) {
                    Link(destination: link) {
                        Label("Open original", systemImage: "safari")
                    }
                    .accessibilityIdentifier("reader.openOriginal")
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    if let link = URL(string: detail.url) {
                        ShareLink(item: link) { Label("Share link", systemImage: "link") }
                    }
                    if let markdownFile {
                        ShareLink(item: markdownFile) {
                            Label("Share scroll as Markdown", systemImage: "doc.text")
                        }
                    }
                } label: {
                    Label("Share", systemImage: "square.and.arrow.up")
                }
                .accessibilityIdentifier("reader.shareMenu")
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    showsCustody = true
                } label: {
                    Label("Custody details", systemImage: "info.circle")
                }
                .accessibilityIdentifier("reader.infoButton")
            }
        }
    }

    // MARK: Loading

    private func load() async {
        guard let store = app.store else {
            didFinishLoading = true
            return
        }
        let loaded = try? await store.item(id: itemID)
        guard !Task.isCancelled else { return }
        detail = loaded
        didFinishLoading = true
        guard let loaded else { return }
        html = ReaderPage.html(for: loaded)
        events = (try? await store.events(itemID: itemID)) ?? []
        concepts = (try? await store.concepts(itemID: itemID)) ?? []
        markdownFile = Self.writeMarkdown(for: loaded)
    }

    /// Writes the scroll's bytes to `<slug>.md` in the temporary directory, for sharing.
    private static func writeMarkdown(for detail: ItemDetail) -> URL? {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("ScrollExports", isDirectory: true)
        let name = slug(detail.title ?? "", fallback: slug(detail.id, fallback: "scroll"))
        let file = directory.appendingPathComponent(name + ".md")
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try Data(detail.scroll.utf8).write(to: file, options: .atomic)
            return file
        } catch {
            return nil
        }
    }

    /// A lowercase, hyphenated file stem of at most 60 characters.
    static func slug(_ text: String, fallback: String) -> String {
        var stem = ""
        var pendingDash = false
        for character in text.lowercased() {
            if character.isLetter || character.isNumber {
                if pendingDash, !stem.isEmpty { stem.append("-") }
                pendingDash = false
                stem.append(character)
            } else {
                pendingDash = true
            }
        }
        let trimmed = String(stem.prefix(60)).trimmingCharacters(in: CharacterSet(charactersIn: "-"))
        return trimmed.isEmpty ? fallback : trimmed
    }
}
