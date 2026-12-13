import Foundation

/// One URL waiting to be handed to the Mac.
public struct Capture: Codable, Sendable, Hashable, Identifiable {
    public let id: UUID
    public let url: String
    public let title: String?
    public let tags: [String]
    public let note: String?
    public let capturedAt: Date
    /// When the capture last left the phone in a bookmark file; `nil` until then.
    public let exportedAt: Date?

    public init(
        id: UUID = UUID(), url: String, title: String? = nil, tags: [String] = [],
        note: String? = nil, capturedAt: Date = Date(), exportedAt: Date? = nil
    ) {
        self.id = id; self.url = url; self.title = title; self.tags = tags
        self.note = note; self.capturedAt = capturedAt; self.exportedAt = exportedAt
    }
}

/// Why a capture was refused.
public enum CaptureQueueError: Error, Equatable, Sendable, LocalizedError {
    /// The text is not an http or https URL with a host.
    case invalidURL
    /// The URL is already queued; the existing capture is attached.
    case duplicate(existing: Capture)
    /// The queue directory could not be written.
    case storage(reason: String)

    public var errorDescription: String? {
        switch self {
        case .invalidURL: return "Only http and https links can be queued."
        case .duplicate: return "This link is already in the queue."
        case .storage(let reason): return "The queue could not be saved: \(reason)"
        }
    }
}

/// The phone-side queue of URLs to hand to the Mac.
///
/// One JSON file per capture lives in `directory`, written atomically, so
/// the app and its share extension can both use an App Group directory with
/// no shared index to race on. A queue is not custody: it holds intentions,
/// not captured content.
public struct CaptureQueue: Sendable {
    /// Dates are stored as whole milliseconds, so a capture reads back equal to what `add` returned.
    private static func normalised(_ date: Date) -> Date {
        Date(timeIntervalSince1970: (date.timeIntervalSince1970 * 1000).rounded() / 1000)
    }

    /// The directory holding one `<uuid>.json` per capture.
    public let directory: URL

    /// - Parameter directory: Created on first write when missing.
    public init(directory: URL) {
        self.directory = directory
    }

    private static func encoder() -> JSONEncoder {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .millisecondsSince1970
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return encoder
    }

    private static func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .millisecondsSince1970
        return decoder
    }

    /// Queues a URL.
    ///
    /// - Parameters:
    ///   - url: An http(s) URL with a host; surrounding whitespace is trimmed.
    ///   - title: An optional title; blank becomes `nil`.
    ///   - tags: Tags; trimmed, blanks and repeats dropped.
    ///   - note: An optional note; blank becomes `nil`.
    ///   - capturedAt: When the capture happened.
    /// - Throws: ``CaptureQueueError``.
    @discardableResult
    public func add(
        url: String, title: String? = nil, tags: [String] = [], note: String? = nil, capturedAt: Date = Date()
    ) throws -> Capture {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let key = Self.identityKey(trimmed) else { throw CaptureQueueError.invalidURL }
        if let existing = all().first(where: { Self.identityKey($0.url) == key }) {
            throw CaptureQueueError.duplicate(existing: existing)
        }
        var cleanTags: [String] = []
        for tag in tags.map({ $0.trimmingCharacters(in: .whitespacesAndNewlines) }) where !tag.isEmpty && !cleanTags.contains(tag) {
            cleanTags.append(tag)
        }
        let capture = Capture(
            url: trimmed, title: Self.blankToNil(title), tags: cleanTags,
            note: Self.blankToNil(note), capturedAt: Self.normalised(capturedAt)
        )
        try write(capture)
        return capture
    }

    /// Every readable capture, newest first. Unreadable files are skipped.
    public func all() -> [Capture] {
        let decoder = Self.decoder()
        let files = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
        return files
            .filter { $0.pathExtension == "json" }
            .compactMap { file in (try? Data(contentsOf: file)).flatMap { try? decoder.decode(Capture.self, from: $0) } }
            .sorted { ($0.capturedAt, $0.id.uuidString) > ($1.capturedAt, $1.id.uuidString) }
    }

    /// Deletes captures. Unknown ids are ignored.
    public func remove(ids: Set<UUID>) throws {
        for id in ids {
            let file = fileURL(for: id)
            guard FileManager.default.fileExists(atPath: file.path) else { continue }
            do { try FileManager.default.removeItem(at: file) } catch {
                throw CaptureQueueError.storage(reason: error.localizedDescription)
            }
        }
    }

    /// Stamps captures as exported. Unknown ids are ignored.
    public func markExported(ids: Set<UUID>, at date: Date = Date()) throws {
        for capture in all() where ids.contains(capture.id) {
            try write(Capture(
                id: capture.id, url: capture.url, title: capture.title, tags: capture.tags,
                note: capture.note, capturedAt: capture.capturedAt, exportedAt: Self.normalised(date)
            ))
        }
    }

    /// The queued captures whose URL is a held item's `url` or `canonical_url`.
    ///
    /// URLs compare by the same identity ``add(url:title:tags:note:capturedAt:)`` dedupes
    /// on: scheme and host ignore case, everything else is exact. Held entries
    /// that are not http(s) URLs with a host never match.
    ///
    /// - Parameter heldURLs: From ``SnapshotStore/heldURLs()``.
    public func reconcile(heldURLs: Set<String>) -> [Capture] {
        let held = Set(heldURLs.compactMap(Self.identityKey))
        return all().filter { Self.identityKey($0.url).map(held.contains) ?? false }
    }

    // MARK: Internals

    private func fileURL(for id: UUID) -> URL {
        directory.appendingPathComponent(id.uuidString + ".json")
    }

    private func write(_ capture: Capture) throws {
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try Self.encoder().encode(capture).write(to: fileURL(for: capture.id), options: .atomic)
        } catch {
            throw CaptureQueueError.storage(reason: error.localizedDescription)
        }
    }

    private static func blankToNil(_ text: String?) -> String? {
        guard let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else { return nil }
        return trimmed
    }

    /// Scheme and host compare case-insensitively; everything else exactly.
    /// `nil` when the text is not an http(s) URL with a host.
    static func identityKey(_ text: String) -> String? {
        guard let components = URLComponents(string: text),
              let scheme = components.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = components.host?.lowercased(), !host.isEmpty
        else { return nil }
        var key = scheme + "://"
        if let user = components.percentEncodedUser {
            key += user + (components.percentEncodedPassword.map { ":" + $0 } ?? "") + "@"
        }
        key += host
        if let port = components.port { key += ":\(port)" }
        key += components.percentEncodedPath
        if let query = components.percentEncodedQuery { key += "?" + query }
        if let fragment = components.percentEncodedFragment { key += "#" + fragment }
        return key
    }
}
