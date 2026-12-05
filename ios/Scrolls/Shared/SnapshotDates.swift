import Foundation

/// Snapshot timestamps are ISO 8601 with a `+00:00` offset.
///
/// A date-only or unparsable string is shown verbatim, never guessed at.
enum SnapshotDates {
    /// Parses a full ISO 8601 timestamp, with or without fractional seconds.
    static func parse(_ text: String) -> Date? {
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        if let date = plain.date(from: text) { return date }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return fractional.date(from: text)
    }

    /// A date for lists, e.g. "Dec 1, 2025".
    static func day(_ text: String) -> String {
        guard let date = parse(text) else { return text }
        return date.formatted(date: .abbreviated, time: .omitted)
    }

    /// A date and time for detail views.
    static func dayAndTime(_ text: String) -> String {
        guard let date = parse(text) else { return text }
        return date.formatted(date: .abbreviated, time: .shortened)
    }

    /// A phrase such as "3 days ago"; `nil` when the text does not parse.
    static func relative(_ text: String) -> String? {
        guard let date = parse(text) else { return nil }
        return date.formatted(.relative(presentation: .named, unitsStyle: .wide))
    }

    /// A snapshot this many days old or older is flagged as possibly out of date.
    static let staleAfterDays = 14

    /// Whole days between a timestamp and now; `nil` when the text does not parse.
    static func ageInDays(_ text: String, now: Date = Date()) -> Int? {
        guard let date = parse(text) else { return nil }
        return Calendar.current.dateComponents([.day], from: date, to: now).day
    }
}

/// A short human form of a URL: host and path.
enum DisplayURL {
    static func hostAndPath(_ text: String) -> String {
        guard let components = URLComponents(string: text), let host = components.host else { return text }
        let path = components.path == "/" ? "" : components.path
        return host + path
    }

    static func host(_ text: String) -> String? {
        URLComponents(string: text)?.host
    }
}

extension Int {
    /// The count with locale grouping, e.g. "1,048".
    var grouped: String { formatted(.number) }

    /// "1 scroll" or "1,048 scrolls".
    var scrollsText: String { self == 1 ? "1 scroll" : "\(grouped) scrolls" }
}
