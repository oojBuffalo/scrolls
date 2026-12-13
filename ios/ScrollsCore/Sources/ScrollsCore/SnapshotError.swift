import Foundation

/// Why a snapshot could not be opened or read.
public enum SnapshotError: Error, Equatable, Sendable, LocalizedError {
    /// The file is not a Scrolls snapshot: not SQLite, the wrong
    /// `application_id`, an unknown format version, or tables missing.
    case notASnapshot(reason: String)
    /// The snapshot's format version is newer than this app understands.
    case newerThanApp(snapshotVersion: Int, supportedVersion: Int)
    /// The file could not be opened at all (missing, unreadable).
    case cannotOpen(reason: String)
    /// A query failed after the snapshot opened.
    case queryFailed(reason: String)

    public var errorDescription: String? {
        switch self {
        case .notASnapshot(let reason):
            return "This is not a Scrolls snapshot (\(reason))."
        case .newerThanApp(let found, let supported):
            return "This snapshot is format version \(found), newer than this app supports (\(supported)). Update Scrolls to read it."
        case .cannotOpen(let reason):
            return "The snapshot could not be opened: \(reason)"
        case .queryFailed(let reason):
            return "The snapshot could not be read: \(reason)"
        }
    }
}
