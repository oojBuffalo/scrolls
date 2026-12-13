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
    /// Match the Mac bookmark importer's normalized URL (ADR 0023). The
    /// queue keeps the original URL, including the user's chosen fragment.
    ///
    /// - Parameter heldURLs: From ``SnapshotStore/heldURLs()``.
    public func reconcile(heldURLs: Set<String>) -> [Capture] {
        func key(_ url: String) -> String? { Self.identityKey(url, forSnapshot: true) }
        let held = Set(heldURLs.compactMap(key))
        return all().filter { key($0.url).map(held.contains) ?? false }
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

    // Keep in sync with _TRACKING_NAMES in src/scrolls/sources/urls.py.
    private static let trackingNames: Set<String> = [
        "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "twclid",
        "yclid", "igshid", "mc_cid", "mc_eid", "_hsenc", "_hsmi", "mkt_tok",
        "vero_conv", "vero_id", "oly_anon_id", "oly_enc_id",
    ]

    /// New entries ignore case only in the scheme and host. Snapshot
    /// matching also accounts for the Mac's normalization during import.
    static func identityKey(_ text: String, forSnapshot: Bool = false) -> String? {
        guard var components = URLComponents(string: text),
              let scheme = components.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = components.host?.lowercased(), !host.isEmpty
        else { return nil }
        if forSnapshot {
            if components.port == (scheme == "https" ? 443 : 80) { components.port = nil }
            if components.percentEncodedPath.isEmpty { components.percentEncodedPath = "/" }
            components.fragment = nil
            // Keep the order, repetitions and encoding of every other query part.
            if let query = components.percentEncodedQuery {
                let kept = query.split(separator: "&").filter { part in
                    let name = part.prefix { $0 != "=" }.lowercased()
                    return !name.hasPrefix("utm_") && !trackingNames.contains(name)
                }
                components.percentEncodedQuery = kept.isEmpty ? nil : kept.joined(separator: "&")
            }
        }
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
