import ScrollsCore
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// The "Save to Scrolls" share extension.
///
/// It reads one web URL and its title from the shared item, queues it on the
/// App Group capture queue, and finishes. It opens no snapshot, reads no page
/// content and makes no network request.
final class ShareViewController: UIViewController {
    private var model: ShareModel?

    override func viewDidLoad() {
        super.viewDidLoad()
        let model = ShareModel(
            items: extensionContext?.inputItems.compactMap { $0 as? NSExtensionItem } ?? [],
            finish: { [weak self] in self?.extensionContext?.completeRequest(returningItems: nil) },
            cancel: { [weak self] in
                self?.extensionContext?.cancelRequest(withError: CocoaError(.userCancelled))
            })
        self.model = model

        let host = UIHostingController(rootView: ShareView(model: model))
        addChild(host)
        host.view.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(host.view)
        NSLayoutConstraint.activate([
            host.view.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            host.view.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            host.view.topAnchor.constraint(equalTo: view.topAnchor),
            host.view.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        host.didMove(toParent: self)

        Task { await model.load() }
    }
}

// MARK: - Model

/// What the extension is showing.
enum ShareState: Equatable {
    case loading
    case ready(url: String, host: String)
    case saved
    case duplicate
    /// A message and a single Done button.
    case blocked(String)
}

@Observable
final class ShareModel {
    private(set) var state: ShareState = .loading
    var title = ""
    var tags = ""
    private(set) var saveError: String?

    private let items: [NSExtensionItem]
    private let finish: () -> Void
    private let cancel: () -> Void
    private var queue: CaptureQueue?
    private var urlText = ""

    init(items: [NSExtensionItem], finish: @escaping () -> Void, cancel: @escaping () -> Void) {
        self.items = items
        self.finish = finish
        self.cancel = cancel
    }

    // MARK: Loading

    func load() async {
        guard let directory = Self.queueDirectory() else {
            state = .blocked("Scrolls cannot reach its shared storage, so this link cannot be queued. Open Scrolls and add it there instead.")
            return
        }
        queue = CaptureQueue(directory: directory)

        for item in items {
            if title.isEmpty {
                title = Self.pageTitle(of: item)
            }
        }
        guard let found = await Self.findURL(in: items) else {
            state = .blocked("Only web links can be saved. Share a page from Safari or another browser.")
            return
        }
        guard let components = URLComponents(string: found),
              let scheme = components.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = components.host, !host.isEmpty
        else {
            state = .blocked("Only http and https links can be saved to Scrolls.")
            return
        }
        urlText = found
        state = .ready(url: found, host: host)
    }

    /// The App Group queue directory, or `nil` when the container is unavailable.
    private static func queueDirectory() -> URL? {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "ScrollsAppGroup") as? String,
              !group.isEmpty,
              let container = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
        else { return nil }
        return container.appendingPathComponent("Captures", isDirectory: true)
    }

    private static func pageTitle(of item: NSExtensionItem) -> String {
        let candidates = [item.attributedTitle?.string, item.attributedContentText?.string]
        for candidate in candidates {
            let text = (candidate ?? "").split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
            // A text that is only a URL is not a title.
            if !text.isEmpty, URL(string: text)?.scheme == nil { return text }
        }
        return ""
    }

    /// The first `public.url` attachment, else the first URL found in shared plain text.
    private static func findURL(in items: [NSExtensionItem]) async -> String? {
        let providers = items.flatMap { $0.attachments ?? [] }
        for provider in providers where provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            if let url = await Self.loadURL(from: provider) { return url }
        }
        for provider in providers where provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            if let text = await Self.loadText(from: provider), let url = firstURL(in: text) { return url }
        }
        for item in items {
            if let text = item.attributedContentText?.string, let url = firstURL(in: text) { return url }
        }
        return nil
    }

    private static func loadURL(from provider: NSItemProvider) async -> String? {
        await withCheckedContinuation { continuation in
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                continuation.resume(returning: url?.absoluteString)
            }
        }
    }

    private static func loadText(from provider: NSItemProvider) async -> String? {
        await withCheckedContinuation { continuation in
            _ = provider.loadObject(ofClass: NSString.self) { text, _ in
                continuation.resume(returning: (text as? NSString).map { $0 as String })
            }
        }
    }

    private static func firstURL(in text: String) -> String? {
        guard let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue) else { return nil }
        let range = NSRange(text.startIndex..., in: text)
        return detector.matches(in: text, range: range).compactMap { $0.url?.absoluteString }.first
    }

    // MARK: Actions

    func save() async {
        guard case .ready = state, let queue else { return }
        let tagList = tags.split(separator: ",").map { String($0) }
        do {
            try queue.add(url: urlText, title: title, tags: tagList)
            state = .saved
            try? await Task.sleep(for: .seconds(1.4))
            finish()
        } catch CaptureQueueError.duplicate {
            state = .duplicate
            try? await Task.sleep(for: .seconds(1.4))
            finish()
        } catch {
            saveError = error.localizedDescription
            AccessibilityNotification.Announcement(error.localizedDescription).post()
        }
    }

    func done() { finish() }
    func cancelRequest() { cancel() }
}

// MARK: - View

struct ShareView: View {
    @Bindable var model: ShareModel

    var body: some View {
        NavigationStack {
            content
                .navigationTitle("Save to Scrolls")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { toolbar }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch model.state {
        case .loading:
            ProgressView()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .ready(_, let host):
            Form {
                Section {
                    TextField("Title", text: $model.title, axis: .vertical)
                        .lineLimit(1...3)
                        .accessibilityIdentifier("share.title")
                    LabeledContent("Site") { Text(host) }
                } footer: {
                    Text("Only the link and its title are saved. Your Mac captures the page itself.")
                }
                Section {
                    TextField("Tags, comma-separated (optional)", text: $model.tags)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .accessibilityIdentifier("share.tags")
                } footer: {
                    if let error = model.saveError {
                        Label {
                            Text(error).foregroundStyle(.primary)
                        } icon: {
                            Image(systemName: "exclamationmark.triangle").foregroundStyle(.red)
                        }
                    }
                }
            }
        case .saved:
            message(
                symbol: "tray.and.arrow.down", tint: .green, title: "Queued",
                text: "Queued. Your Mac ingests it the next time you export captures.")
        case .duplicate:
            message(symbol: "tray.full", tint: .secondary, title: "Already queued", text: "This link is already waiting in Scrolls.")
        case .blocked(let text):
            message(symbol: "exclamationmark.triangle", tint: .orange, title: "Cannot save this", text: text)
        }
    }

    private func message(symbol: String, tint: Color, title: String, text: String) -> some View {
        ContentUnavailableView {
            Label {
                Text(title)
            } icon: {
                Image(systemName: symbol).foregroundStyle(tint)
            }
        } description: {
            Text(text)
        }
        .accessibilityElement(children: .combine)
    }

    @ToolbarContentBuilder
    private var toolbar: some ToolbarContent {
        switch model.state {
        case .ready:
            ToolbarItem(placement: .cancellationAction) {
                Button("Cancel") { model.cancelRequest() }
            }
            ToolbarItem(placement: .confirmationAction) {
                Button("Save") { Task { await model.save() } }
                    .fontWeight(.semibold)
                    .accessibilityIdentifier("share.save")
            }
        case .blocked, .saved, .duplicate:
            ToolbarItem(placement: .confirmationAction) {
                Button("Done") { model.done() }
                    .fontWeight(.semibold)
            }
        case .loading:
            ToolbarItem(placement: .cancellationAction) {
                Button("Cancel") { model.cancelRequest() }
            }
        }
    }
}
