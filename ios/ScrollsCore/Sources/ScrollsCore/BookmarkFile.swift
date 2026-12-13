import Foundation

/// Writes captures as a Netscape bookmark file, the format `scrolls import bookmarks` reads.
public enum BookmarkFile {
    /// The file body for `captures`, oldest first, so the output is deterministic.
    public static func render(_ captures: [Capture]) -> String {
        let ordered = captures.sorted { ($0.capturedAt, $0.id.uuidString) < ($1.capturedAt, $1.id.uuidString) }
        var lines = [
            "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
            "<!-- This is an automatically generated file. DO NOT EDIT! -->",
            "<META HTTP-EQUIV=\"Content-Type\" CONTENT=\"text/html; charset=UTF-8\">",
            "<TITLE>Scrolls captures</TITLE>",
            "<H1>Scrolls captures</H1>",
            "<DL><p>",
        ]
        for capture in ordered {
            var attributes = "HREF=\"\(escape(capture.url))\""
            attributes += " ADD_DATE=\"\(Int(capture.capturedAt.timeIntervalSince1970))\""
            let tags = capture.tags
                .map { $0.replacingOccurrences(of: ",", with: " ").trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
            if !tags.isEmpty { attributes += " TAGS=\"\(escape(tags.joined(separator: ",")))\"" }
            let title = collapse(capture.title ?? "")
            lines.append("    <DT><A \(attributes)>\(escape(title.isEmpty ? capture.url : title))</A>")
            let note = collapse(capture.note ?? "")
            if !note.isEmpty { lines.append("    <DD>\(escape(note))") }
        }
        lines.append("</DL><p>")
        return lines.joined(separator: "\n") + "\n"
    }

    /// A date-stamped file name such as `scrolls-captures-20261129.html`.
    public static func suggestedFileName(on date: Date = Date()) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "scrolls-captures-%04d%02d%02d.html", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    private static func escape(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    /// Collapses every run of whitespace, newlines included, to one space.
    private static func collapse(_ text: String) -> String {
        text.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    }
}
