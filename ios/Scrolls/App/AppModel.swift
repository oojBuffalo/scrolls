import Foundation
import Observation
import ScrollsCore

/// The one observable state of the app: the installed snapshot and the capture queue.
///
/// Everything that changes which snapshot is shown goes through ``importSnapshot(from:)``,
/// which validates first, so a bad file never replaces the good one.
@Observable
final class AppModel {
    enum SnapshotState {
        case none
        case loaded(SnapshotStore, SnapshotMeta)
        case failed(String)
    }

    enum Tab: Hashable {
        case library, custody, inbox
    }

    /// A message for the user, shown once in an alert.
    struct Notice: Identifiable {
        let id = UUID()
        let title: String
        let message: String
    }

    // MARK: Snapshot

    private(set) var snapshot: SnapshotState = .none
    /// Bumped after every install, so screens that key off it reload.
    private(set) var snapshotGeneration = 0
    /// True while a snapshot is being validated, installed or opened.
    private(set) var isWorking = false

    // MARK: Navigation and prompts

    var selectedTab: Tab = .library
    var notice: Notice?
    var showsImporter = false
    /// A Library filter another screen asked for; the Library consumes it.
    private(set) var libraryRequest: LibraryRequest?

    // MARK: Capture queue

    let queue: CaptureQueue
    /// False when the App Group container is unavailable and the share sheet cannot reach the queue.
    let queueIsReachableFromShareSheet: Bool
    private(set) var captures: [Capture] = []
    /// Queued captures whose URL the loaded snapshot holds captured content for.
    private(set) var heldCaptureIDs: Set<UUID> = []
    /// Queued captures the snapshot lists only as a reference: on the Mac, not captured yet.
    private(set) var referenceCaptureIDs: Set<UUID> = []

    // MARK: Paths

    let snapshotURL: URL
    private let documentsURL: URL?
    private var reportedCandidates: Set<String> = []
    /// The tail of the snapshot work queue; see ``serially(_:)``.
    private var snapshotWork: Task<Void, Never>?

    // MARK: Conveniences

    var store: SnapshotStore? {
        if case .loaded(let store, _) = snapshot { return store }
        return nil
    }

    var meta: SnapshotMeta? {
        if case .loaded(_, let meta) = snapshot { return meta }
        return nil
    }

    var hasSnapshot: Bool { store != nil }

    /// Captures that are still waiting: not held on the Mac yet.
    var unheldCaptures: [Capture] { captures.filter { !heldCaptureIDs.contains($0.id) } }

    init() {
        let manager = FileManager.default
        #if DEBUG
        // Select the test container before resolving the shared queue or scanning
        // Documents. A fixture launch must never delete or import a user's files.
        let environment = ProcessInfo.processInfo.environment
        if environment["SCROLLS_UITEST_RESET"] == "1"
            || environment["SCROLLS_UITEST_SNAPSHOT"] != nil
            || environment["SCROLLS_UITEST_DOCUMENTS"] != nil {
            let root = manager.temporaryDirectory
                .appendingPathComponent("ScrollsUITest-\(UUID().uuidString)", isDirectory: true)
            snapshotURL = root.appendingPathComponent("Snapshot/library.scrollsnap")
            documentsURL = root.appendingPathComponent("Documents", isDirectory: true)
            queue = CaptureQueue(directory: root.appendingPathComponent("Captures", isDirectory: true))
            queueIsReachableFromShareSheet = false
            return
        }
        #endif

        let support = manager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? manager.temporaryDirectory
        snapshotURL = support.appendingPathComponent("Snapshot", isDirectory: true)
            .appendingPathComponent("library.scrollsnap")
        documentsURL = manager.urls(for: .documentDirectory, in: .userDomainMask).first

        var queueDirectory = support.appendingPathComponent("Captures", isDirectory: true)
        var reachable = false
        if let group = Bundle.main.object(forInfoDictionaryKey: "ScrollsAppGroup") as? String,
           !group.isEmpty,
           let container = manager.containerURL(forSecurityApplicationGroupIdentifier: group) {
            queueDirectory = container.appendingPathComponent("Captures", isDirectory: true)
            reachable = true
        }

        queue = CaptureQueue(directory: queueDirectory)
        queueIsReachableFromShareSheet = reachable
    }

    // MARK: Lifecycle

    /// Opens the installed snapshot, then looks for a new one in Documents. Call once at launch.
    func start() async {
        #if DEBUG
        if let path = ProcessInfo.processInfo.environment["SCROLLS_UITEST_DOCUMENTS"], let documentsURL {
            // Stands in for a file dropped into Documents through Finder or Files.
            let dropped = documentsURL.appendingPathComponent("dropped.scrollsnap")
            try? FileManager.default.createDirectory(at: documentsURL, withIntermediateDirectories: true)
            try? FileManager.default.copyItem(at: URL(fileURLWithPath: path), to: dropped)
        }
        #endif
        await serially {
            await self.openInstalled()
            #if DEBUG
            if let path = ProcessInfo.processInfo.environment["SCROLLS_UITEST_SNAPSHOT"], !path.isEmpty {
                // Copies the file; the source is never removed.
                if let message = await self.install(from: URL(fileURLWithPath: path)) {
                    self.notice = Notice(title: "Snapshot not installed", message: message)
                }
            }
            #endif
            await self.installFromDocuments()
        }
        await refreshQueue()
    }

    /// Re-reads what may have changed while the app was suspended.
    func sceneBecameActive() async {
        await serially { await self.installFromDocuments() }
        await refreshQueue()
    }

    /// Runs snapshot work one piece at a time, in arrival order.
    ///
    /// Launch, scene activation and "Open in Scrolls" can all arrive together; each waits
    /// its turn instead of being turned away, so a file is never refused or installed twice.
    private func serially<T: Sendable>(_ work: @escaping @MainActor () async -> T) async -> T {
        let previous = snapshotWork
        let task = Task { @MainActor in
            await previous?.value
            return await work()
        }
        snapshotWork = Task { _ = await task.value }
        return await task.value
    }

    // MARK: Snapshot arrival

    /// The single import path: a picked file, an opened file, or a test hook.
    ///
    /// - Parameter url: A snapshot file, possibly security scoped. It is never deleted.
    /// - Returns: Whether the snapshot was installed. On failure an alert is queued.
    @discardableResult
    func importSnapshot(from url: URL) async -> Bool {
        if let message = await serially({ await self.install(from: url) }) {
            notice = Notice(title: "Snapshot not installed", message: message)
            return false
        }
        if selectedTab == .inbox { selectedTab = .library }
        return true
    }

    /// Handles a URL the system handed to the app.
    func handleIncoming(_ url: URL) async {
        guard url.isFileURL else { return }
        await importSnapshot(from: url)
    }

    /// Installs `source` over the current snapshot.
    ///
    /// - Returns: `nil` on success, or the typed error's text.
    private func install(from source: URL) async -> String? {
        isWorking = true
        defer { isWorking = false }
        do {
            try await SnapshotInstaller.install(from: source, to: snapshotURL)
        } catch {
            let message = error.localizedDescription
            return hasSnapshot ? message + " Your current snapshot is unchanged." : message
        }
        // Drop the old store before opening the new one.
        snapshot = .none
        do {
            let store = try SnapshotStore(url: snapshotURL)
            let meta = try await store.meta()
            snapshot = .loaded(store, meta)
        } catch {
            snapshot = .failed(error.localizedDescription)
            snapshotGeneration += 1
            return error.localizedDescription
        }
        snapshotGeneration += 1
        await refreshQueue()
        return nil
    }

    private func openInstalled() async {
        guard FileManager.default.fileExists(atPath: snapshotURL.path) else {
            snapshot = .none
            return
        }
        isWorking = true
        defer { isWorking = false }
        do {
            let store = try SnapshotStore(url: snapshotURL)
            let meta = try await store.meta()
            snapshot = .loaded(store, meta)
        } catch {
            snapshot = .failed(error.localizedDescription)
        }
        snapshotGeneration += 1
    }

    /// Installs the newest `.scrollsnap` dropped into the app's Documents folder, then removes it.
    ///
    /// A file that fails, or was exported before the installed snapshot, is left in place and reported once.
    /// One with the same export time is removed only when it is a byte-identical copy of the installed
    /// file; a different export from the same second is left in place and reported like an older one.
    private func installFromDocuments() async {
        guard let documentsURL,
              let candidate = SnapshotInstaller.newestCandidate(in: documentsURL)
        else { return }
        let modified = (try? candidate.resourceValues(forKeys: [.contentModificationDateKey]))?
            .contentModificationDate ?? .distantPast
        let key = "\(candidate.path)|\(modified.timeIntervalSince1970)"
        if reportedCandidates.contains(key) { return }
        // Judge by the export time inside the file, not its modification time: Finder keeps
        // the original mtime, so a clock skew or a roll-back would otherwise be ignored for good.
        if let current = meta.flatMap({ SnapshotDates.parse($0.exportedAt) }),
           let offered = (try? await SnapshotInstaller.validate(at: candidate)).flatMap({ SnapshotDates.parse($0.exportedAt) }),
           offered <= current {
            if offered == current, SnapshotInstaller.isIdenticalCopy(candidate, of: snapshotURL) {
                // The installed export, left behind by an install that could not remove it.
                try? FileManager.default.removeItem(at: candidate)
                return
            }
            // exported_at has seconds precision: an equal time is not proof of the same export.
            let reason = offered == current
                ? "It has the same export time as the snapshot you have but different contents"
                : "It was exported before the snapshot you have"
            reportedCandidates.insert(key)
            notice = Notice(
                title: "\(candidate.lastPathComponent) was not installed",
                message: "\(reason), so it was left alone. Use Replace snapshot to install it anyway, or remove it from the app's Documents folder.")
            return
        }
        if let message = await install(from: candidate) {
            reportedCandidates.insert(key)
            notice = Notice(title: "\(candidate.lastPathComponent) was not installed", message: message)
            return
        }
        try? FileManager.default.removeItem(at: candidate)
    }

    // MARK: Cross-screen requests

    /// Shows the Library filtered as `request` says.
    func showLibrary(_ request: LibraryRequest) {
        libraryRequest = request
        selectedTab = .library
    }

    /// Takes the pending Library request, if any.
    func takeLibraryRequest() -> LibraryRequest? {
        defer { libraryRequest = nil }
        return libraryRequest
    }

    // MARK: Capture queue

    /// Re-reads the queue and checks it against the loaded snapshot.
    func refreshQueue() async {
        let queue = queue
        captures = await Task.detached(priority: .userInitiated) { queue.all() }.value
        guard let store else {
            heldCaptureIDs = []
            referenceCaptureIDs = []
            return
        }
        let heldURLs = (try? await store.heldURLs()) ?? []
        let referenceURLs = (try? await store.uncapturedURLs()) ?? []
        let (held, reference) = await Task.detached(priority: .userInitiated) {
            (queue.reconcile(heldURLs: heldURLs), queue.reconcile(heldURLs: referenceURLs))
        }.value
        heldCaptureIDs = Set(held.map(\.id))
        referenceCaptureIDs = Set(reference.map(\.id)).subtracting(heldCaptureIDs)
    }

    /// Queues a URL.
    ///
    /// - Throws: ``CaptureQueueError``.
    func addCapture(url: String, title: String?, tags: [String]) async throws {
        try queue.add(url: url, title: title, tags: tags)
        await refreshQueue()
    }

    func deleteCaptures(ids: Set<UUID>) async {
        do {
            try queue.remove(ids: ids)
        } catch {
            notice = Notice(title: "Could not delete", message: error.localizedDescription)
        }
        await refreshQueue()
    }

    func markExported(ids: Set<UUID>) async {
        do {
            try queue.markExported(ids: ids)
        } catch {
            notice = Notice(title: "Could not update the queue", message: error.localizedDescription)
        }
        await refreshQueue()
    }

    /// Removes every queued capture whose content the Mac now holds.
    func clearHeld() async {
        await deleteCaptures(ids: heldCaptureIDs)
    }
}

/// A request to show the Library with a filter applied.
struct LibraryRequest: Hashable, Identifiable {
    let id = UUID()
    let filters: LibraryFilters
}
