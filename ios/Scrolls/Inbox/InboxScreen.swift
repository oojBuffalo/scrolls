import ScrollsCore
import SwiftUI

/// The Inbox tab: URLs queued on this phone, waiting for the Mac.
struct InboxScreen: View {
    @Environment(AppModel.self) private var app

    @State private var showsAddSheet = false
    @State private var exportPayload: ExportPayload?

    var body: some View {
        NavigationStack {
            Group {
                if app.captures.isEmpty {
                    emptyState
                } else {
                    queueList
                }
            }
            .navigationTitle("Inbox")
            .toolbar {
                ToolbarItem(placement: .topBarLeading) { exportButton }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        showsAddSheet = true
                    } label: {
                        Label("Add link", systemImage: "plus")
                    }
                    .accessibilityIdentifier("inbox.addButton")
                }
            }
            .sheet(isPresented: $showsAddSheet) {
                AddCaptureSheet()
            }
            .sheet(item: $exportPayload) { payload in
                ActivityView(url: payload.url) { completed in
                    if completed { Task { await app.markExported(ids: payload.ids) } }
                }
                .presentationDetents([.medium, .large])
            }
        }
    }

    // MARK: List

    private var queueList: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Queued on this phone. Nothing here is held until your Mac ingests it.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    if !app.queueIsReachableFromShareSheet {
                        Label("The Save to Scrolls share extension cannot reach this queue on this build. Add links here instead.", systemImage: "exclamationmark.circle")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                    if !app.heldCaptureIDs.isEmpty {
                        Button {
                            Task { await app.clearHeld() }
                        } label: {
                            Label("Clear held (\(app.heldCaptureIDs.count))", systemImage: "checkmark.circle")
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.large)
                        .accessibilityIdentifier("inbox.clearHeld")
                    }
                }
                .listRowSeparator(.hidden)
            }
            Section {
                ForEach(app.captures) { capture in
                    CaptureRow(capture: capture, status: status(of: capture))
                        // No full swipe: a queued link may exist only on this phone, so deleting takes a deliberate tap.
                        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                            Button(role: .destructive) {
                                Task { await app.deleteCaptures(ids: [capture.id]) }
                            } label: {
                                Label("Delete", systemImage: "trash")
                            }
                        }
                }
            }
            Section {
                macDisclosure
            }
        }
        .accessibilityIdentifier("inbox.list")
        .refreshable { await app.refreshQueue() }
    }

    private func status(of capture: Capture) -> CaptureStatus {
        if app.heldCaptureIDs.contains(capture.id) { return .held }
        if app.referenceCaptureIDs.contains(capture.id) { return .referenceOnly }
        if let exported = capture.exportedAt { return .exported(exported) }
        return .queued
    }

    // MARK: Export

    private var exportButton: some View {
        Button {
            export()
        } label: {
            Label("Export for Mac", systemImage: "square.and.arrow.up")
        }
        .disabled(exportCandidates.isEmpty)
        .accessibilityIdentifier("inbox.exportButton")
    }

    /// Captures not yet exported, or every capture when all have been; never ones the Mac already holds.
    private var exportCandidates: [Capture] {
        let waiting = app.unheldCaptures
        let fresh = waiting.filter { $0.exportedAt == nil }
        return fresh.isEmpty ? waiting : fresh
    }

    private func export() {
        let captures = exportCandidates
        guard !captures.isEmpty else { return }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("CaptureExports", isDirectory: true)
        let file = directory.appendingPathComponent(BookmarkFile.suggestedFileName())
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try Data(BookmarkFile.render(captures).utf8).write(to: file, options: .atomic)
            exportPayload = ExportPayload(url: file, ids: Set(captures.map(\.id)))
        } catch {
            app.notice = AppModel.Notice(title: "Could not prepare the export", message: error.localizedDescription)
        }
    }

    // MARK: Empty state and Mac steps

    private var emptyState: some View {
        ContentUnavailableView {
            Label("Nothing queued", systemImage: "tray")
        } description: {
            VStack(spacing: 8) {
                Text("Share a page from Safari → Save to Scrolls. It waits here until you hand it to your Mac.")
                if !app.queueIsReachableFromShareSheet {
                    Text("The share extension cannot reach this queue on this build, so add links with the plus button.")
                }
            }
        } actions: {
            Button("Add a link") { showsAddSheet = true }
                .buttonStyle(.bordered)
                .controlSize(.large)
        }
        .accessibilityIdentifier("inbox.empty")
    }

    private var macDisclosure: some View {
        DisclosureGroup("What happens on your Mac") {
            VStack(alignment: .leading, spacing: 10) {
                Text("Export for Mac writes a bookmark file. AirDrop it or save it to Files, then on your Mac:")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                CommandBlock(command: "scrolls import bookmarks <file>")
                CommandBlock(command: "scrolls fetch")
                CommandBlock(command: "scrolls md")
                Text("Once your Mac has captured a link, the next snapshot shows it as held. Until then it reads \u{201C}On your Mac, not captured yet\u{201D}.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            .padding(.vertical, 4)
        }
    }
}

/// Where a queued capture stands.
enum CaptureStatus: Equatable {
    case queued
    case exported(Date)
    case held
    /// The Mac lists the link but has not captured its content.
    case referenceOnly

    var text: String {
        switch self {
        case .queued: "Queued"
        case .exported(let date): "Exported \(date.formatted(date: .abbreviated, time: .omitted))"
        case .held: "Now held on your Mac"
        case .referenceOnly: "On your Mac, not captured yet"
        }
    }

    var symbol: String {
        switch self {
        case .queued: "clock"
        case .exported: "paperplane"
        case .held: "checkmark.circle"
        case .referenceOnly: "link"
        }
    }

    var tint: Color {
        switch self {
        case .queued: .secondary
        case .exported: .secondary
        case .held: .green
        case .referenceOnly: .secondary
        }
    }
}

private struct CaptureRow: View {
    let capture: Capture
    let status: CaptureStatus

    private var title: String {
        if let title = capture.title, !title.isEmpty { return title }
        return DisplayURL.hostAndPath(capture.url)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.headline)
                .fontDesign(.serif)
                .lineLimit(2)
            Text([DisplayURL.host(capture.url), capture.capturedAt.formatted(date: .abbreviated, time: .shortened)]
                .compactMap { $0 }.joined(separator: " · "))
                .font(.subheadline)
                .foregroundStyle(.secondary)
            if !capture.tags.isEmpty {
                Text(capture.tags.map { "#\($0)" }.joined(separator: " "))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            Label {
                Text(status.text)
            } icon: {
                Image(systemName: status.symbol).foregroundStyle(status.tint)
            }
            .font(.footnote.weight(.medium))
        }
        .padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("capture.\(capture.id.uuidString)")
    }
}

private struct ExportPayload: Identifiable {
    let id = UUID()
    let url: URL
    let ids: Set<UUID>
}
