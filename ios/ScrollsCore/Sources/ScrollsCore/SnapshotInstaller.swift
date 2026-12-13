import Foundation

/// File plumbing for getting a snapshot into the app.
///
/// A candidate is validated before it can replace anything, so a bad file
/// never destroys the current good snapshot.
public enum SnapshotInstaller {
    /// The `.scrollsnap` extension snapshots carry.
    public static let fileExtension = "scrollsnap"

    /// Opens the file as a snapshot and proves it whole: header, meta keys,
    /// `quick_check`, table and index shape, and row counts against meta.
    ///
    /// - Throws: ``SnapshotError``.
    public static func validate(at url: URL) async throws -> SnapshotMeta {
        try await SnapshotStore(url: url).verifyIntegrity()
    }

    /// Validates `source`, then atomically replaces `destination` with it.
    ///
    /// Only regular files can be installed or replaced. The file is
    /// copied beside `destination`, validated *as the copy*, and
    /// only then swapped in. On any failure the destination is untouched and
    /// the temporary copy is removed. Staging files an interrupted install left
    /// behind are swept first, so the app is the only installer of its directory.
    ///
    /// - Parameters:
    ///   - source: A picked or shared file; security-scoped access is handled here.
    ///   - destination: The app's own snapshot path.
    /// - Returns: The installed snapshot's meta.
    @discardableResult
    public static func install(from source: URL, to destination: URL) async throws -> SnapshotMeta {
        let scoped = source.startAccessingSecurityScopedResource()
        defer { if scoped { source.stopAccessingSecurityScopedResource() } }

        let manager = FileManager.default
        if source.standardizedFileURL == destination.standardizedFileURL {
            try requireRegularFile(source)
            return try await validate(at: destination)
        }
        let directory = destination.deletingLastPathComponent()
        try manager.createDirectory(at: directory, withIntermediateDirectories: true)
        sweepStaleStagingFiles(in: directory, keeping: [source, destination])
        try requireRegularFile(source)
        let staged = directory.appendingPathComponent(".incoming-\(UUID().uuidString).\(fileExtension)")
        do {
            try manager.copyItem(at: source, to: staged)
            try requireRegularFile(staged)
            let meta = try await validate(at: staged)
            if manager.fileExists(atPath: destination.path) {
                // Foundation can replace even a nonempty directory with a file.
                try requireRegularFile(destination)
                _ = try manager.replaceItemAt(destination, withItemAt: staged)
            } else {
                try manager.moveItem(at: staged, to: destination)
            }
            return meta
        } catch {
            try? manager.removeItem(at: staged)
            throw error
        }
    }

    private static func requireRegularFile(_ url: URL) throws {
        let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
        guard attributes[.type] as? FileAttributeType == .typeRegular else {
            throw SnapshotError.cannotOpen(reason: "Snapshot installation requires a regular file. Folders and links are unsupported.")
        }
    }

    private static let stagingPrefix = ".incoming-"

    /// Remove only regular files with the exact name shape this installer writes.
    private static func sweepStaleStagingFiles(in directory: URL, keeping protected: [URL]) {
        let manager = FileManager.default
        let names = (try? manager.contentsOfDirectory(atPath: directory.path)) ?? []
        for name in names where name.hasPrefix(stagingPrefix) {
            let file = directory.appendingPathComponent(name)
            let identifier = file.deletingPathExtension().lastPathComponent.dropFirst(stagingPrefix.count)
            guard file.pathExtension == fileExtension,
                  UUID(uuidString: String(identifier)) != nil,
                  !protected.contains(where: { $0.standardizedFileURL == file.standardizedFileURL }),
                  let values = try? file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]),
                  values.isRegularFile == true, values.isSymbolicLink != true
            else { continue }
            try? manager.removeItem(at: file)
        }
    }

    /// True only when `candidate` is byte-for-byte the file at `installed`.
    ///
    /// ``install(from:to:)`` copies verbatim and the store opens read-only, so an
    /// identical copy is the one proof that a candidate adds nothing. A matching
    /// `exported_at` is not: it has seconds precision.
    public static func isIdenticalCopy(_ candidate: URL, of installed: URL) -> Bool {
        FileManager.default.contentsEqual(atPath: candidate.path, andPath: installed.path)
    }

    /// The most recently modified `*.scrollsnap` file in `directory`, or `nil`.
    public static func newestCandidate(in directory: URL) -> URL? {
        let keys: [URLResourceKey] = [.contentModificationDateKey, .isRegularFileKey, .isSymbolicLinkKey]
        let files = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: keys)) ?? []
        let candidates = files.compactMap { file -> (URL, Date)? in
            guard file.pathExtension.lowercased() == fileExtension,
                  !file.lastPathComponent.hasPrefix(stagingPrefix),
                  let values = try? file.resourceValues(forKeys: Set(keys)),
                  values.isRegularFile == true, values.isSymbolicLink != true
            else { return nil }
            return (file, values.contentModificationDate ?? .distantPast)
        }
        return candidates.max { ($0.1, $0.0.lastPathComponent) < ($1.1, $1.0.lastPathComponent) }?.0
    }
}
