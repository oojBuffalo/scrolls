import Foundation

/// How a search string becomes an FTS5 `MATCH` expression.
///
/// Mirrors `src/scrolls/search.py`: split on whitespace, drop every double
/// quote, wrap each token in double quotes, join with spaces (implicit AND).
/// No operators and no prefix `*`: `OR`, `NEAR`, `col:` and `*` typed by the
/// user are matched as text, never parsed.
public enum SearchSyntax {
    /// Marks the start of a highlighted run in a result snippet (U+E000).
    public static let highlightStart: Character = "\u{E000}"
    /// Marks the end of a highlighted run in a result snippet (U+E001).
    public static let highlightEnd: Character = "\u{E001}"

    /// The search tokens of `text`: whitespace-split, quotes removed, empties dropped.
    ///
    /// Splitting follows Python's `str.split()`: Unicode whitespace plus the
    /// ASCII separators U+001C to U+001F.
    public static func tokens(_ text: String) -> [String] {
        var tokens: [String] = []
        var current = String.UnicodeScalarView()
        func flush() {
            if !current.isEmpty { tokens.append(String(current)) }
            current = String.UnicodeScalarView()
        }
        for scalar in text.unicodeScalars {
            if isSplitter(scalar) {
                flush()
            } else if scalar != "\"" {
                current.append(scalar)
            }
        }
        flush()
        return tokens
    }

    /// The implicit-AND `MATCH` expression, or `nil` when there are no tokens.
    ///
    /// - Parameter text: What the user typed.
    public static func matchExpression(_ text: String) -> String? {
        let quoted = tokens(text).map { "\"\($0)\"" }
        return quoted.isEmpty ? nil : quoted.joined(separator: " ")
    }

    /// A column-restricted any-token expression: `title : ("a" OR "b")`.
    ///
    /// Used to find which column a hit landed in, as `search.py` does.
    public static func columnExpression(column: String, tokens: [String]) -> String {
        "\(column) : (" + tokens.map { "\"\($0)\"" }.joined(separator: " OR ") + ")"
    }

    /// Splits a snippet from ``ItemRow/snippet`` into plain and highlighted runs.
    public static func segments(of snippet: String) -> [SnippetSegment] {
        var segments: [SnippetSegment] = []
        var current = ""
        var highlighted = false
        func flush() {
            if !current.isEmpty { segments.append(SnippetSegment(text: current, isHighlighted: highlighted)) }
            current = ""
        }
        for character in snippet {
            if character == highlightStart {
                flush()
                highlighted = true
            } else if character == highlightEnd {
                flush()
                highlighted = false
            } else {
                current.append(character)
            }
        }
        flush()
        return segments
    }

    private static func isSplitter(_ scalar: Unicode.Scalar) -> Bool {
        scalar.properties.isWhitespace || (0x1C...0x1F).contains(scalar.value)
    }
}

/// One run of a search snippet, either plain or a highlighted match.
public struct SnippetSegment: Sendable, Hashable {
    /// The run's text, with highlight markers removed.
    public let text: String
    /// Whether the run is a matched term.
    public let isHighlighted: Bool

    public init(text: String, isHighlighted: Bool) {
        self.text = text
        self.isHighlighted = isHighlighted
    }
}
