import Foundation

/// A span inside a paragraph, heading or list item.
public enum ScrollInline: Sendable, Hashable {
    /// Literal text. A `\$` escape has already become `$`.
    case text(String)
    /// Inline TeX from `$tex$`.
    case math(String)
    /// An http(s) link from a CommonMark autolink or a bare URL; the label is the URL.
    case link(url: String)
    /// A single newline inside a paragraph.
    case lineBreak
}

/// A block of a scroll body.
public enum ScrollBlock: Sendable, Hashable {
    /// A Markdown `#`, `##` or `###` heading (`level` 1 to 3).
    case heading(level: Int, content: [ScrollInline])
    /// A MediaWiki `== Heading ==` line; `level` is the count of `=` signs per side (2 to 6).
    case subheading(level: Int, text: String)
    case paragraph([ScrollInline])
    case bullets([[ScrollInline]])
    /// A `$$tex$$` line.
    case displayMath(String)
}

/// One entry of the scroll's final `## Links` section.
public struct ScrollLink: Sendable, Hashable {
    /// `Source` or `Canonical`; `nil` for a plain extracted link.
    public let label: String?
    public let url: String

    public init(label: String?, url: String) {
        self.label = label
        self.url = url
    }
}

/// A scroll (frontmatter plus Markdown-ish body) split into displayable parts.
public struct ScrollDocument: Sendable, Hashable {
    /// Frontmatter keys in file order.
    public let frontmatterKeys: [String]
    /// Frontmatter values; each is single-line JSON in the file.
    public let frontmatter: [String: JSONValue]
    /// The leading `# ` heading, which repeats the item's title; not part of ``blocks``.
    public let leadingTitle: String?
    /// The body, without the leading title and without the `## Links` section.
    public let blocks: [ScrollBlock]
    /// The final `## Links` section as a list.
    public let links: [ScrollLink]

    /// Parses the bytes `render_markdown` wrote. Malformed input degrades to a body-only document.
    public init(markdown: String) {
        let (keys, values, body) = Self.splitFrontmatter(markdown)
        frontmatterKeys = keys
        frontmatter = values
        var lines = body.components(separatedBy: "\n").map { $0.hasSuffix("\r") ? String($0.dropLast()) : $0 }
        // The final `## Links` section is the one `render_markdown` appends last.
        var parsedLinks: [ScrollLink] = []
        if let index = lines.lastIndex(of: "## Links") {
            parsedLinks = lines[(index + 1)...].compactMap(Self.link(from:))
            lines = Array(lines[..<index])
        }
        links = parsedLinks
        var blocks = Self.blocks(from: lines)
        if case .heading(1, let content)? = blocks.first {
            leadingTitle = content.map(Self.plain).joined()
            blocks.removeFirst()
        } else {
            leadingTitle = nil
        }
        self.blocks = blocks
    }

    // MARK: Frontmatter

    private static func splitFrontmatter(_ text: String) -> ([String], [String: JSONValue], String) {
        guard text.hasPrefix("---\n") else { return ([], [:], text) }
        let rest = text.dropFirst(4)
        var keys: [String] = []
        var values: [String: JSONValue] = [:]
        var consumed = rest.startIndex
        var cursor = rest.startIndex
        while cursor < rest.endIndex {
            let lineEnd = rest[cursor...].firstIndex(of: "\n") ?? rest.endIndex
            let line = rest[cursor..<lineEnd]
            let next = lineEnd < rest.endIndex ? rest.index(after: lineEnd) : rest.endIndex
            if line == "---" {
                return (keys, values, String(rest[next...]))
            }
            if let colon = line.firstIndex(of: ":") {
                let key = String(line[..<colon])
                let raw = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
                keys.append(key)
                values[key] = JSONValue(jsonString: raw) ?? .string(raw)
            }
            cursor = next
            consumed = next
        }
        _ = consumed
        // No closing fence: treat the whole text as body.
        return ([], [:], text)
    }

    // MARK: Links section

    private static func link(from line: String) -> ScrollLink? {
        guard line.hasPrefix("- ") else { return nil }
        var rest = Substring(line.dropFirst(2))
        var label: String?
        for candidate in ["Source", "Canonical"] where rest.hasPrefix(candidate + ": ") {
            label = candidate
            rest = rest.dropFirst(candidate.count + 2)
        }
        guard rest.hasPrefix("<"), rest.hasSuffix(">"), rest.count > 2 else { return nil }
        return ScrollLink(label: label, url: String(rest.dropFirst().dropLast()))
    }

    // MARK: Blocks

    private static func blocks(from lines: [String]) -> [ScrollBlock] {
        var blocks: [ScrollBlock] = []
        var paragraph: [String] = []
        var bullets: [[ScrollInline]] = []

        func flushParagraph() {
            guard !paragraph.isEmpty else { return }
            var inlines: [ScrollInline] = []
            for (offset, line) in paragraph.enumerated() {
                if offset > 0 { inlines.append(.lineBreak) }
                inlines += parseInline(line)
            }
            blocks.append(.paragraph(inlines))
            paragraph = []
        }
        func flushBullets() {
            guard !bullets.isEmpty else { return }
            blocks.append(.bullets(bullets))
            bullets = []
        }
        func flushAll() { flushParagraph(); flushBullets() }

        for line in lines {
            if line.trimmingCharacters(in: .whitespaces).isEmpty {
                flushAll()
            } else if let (level, text) = markdownHeading(line) {
                flushAll()
                blocks.append(.heading(level: level, content: parseInline(text)))
            } else if let (level, text) = wikiHeading(line) {
                flushAll()
                blocks.append(.subheading(level: level, text: text))
            } else if let tex = displayMath(line) {
                flushAll()
                blocks.append(.displayMath(tex))
            } else if line.hasPrefix("- ") {
                flushParagraph()
                bullets.append(parseInline(String(line.dropFirst(2))))
            } else {
                flushBullets()
                paragraph.append(line)
            }
        }
        flushAll()
        return blocks
    }

    private static func markdownHeading(_ line: String) -> (Int, String)? {
        for (prefix, level) in [("### ", 3), ("## ", 2), ("# ", 1)] where line.hasPrefix(prefix) {
            return (level, String(line.dropFirst(prefix.count)).trimmingCharacters(in: .whitespaces))
        }
        return nil
    }

    private static func wikiHeading(_ line: String) -> (Int, String)? {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        let leading = trimmed.prefix(while: { $0 == "=" }).count
        let trailing = trimmed.reversed().prefix(while: { $0 == "=" }).count
        guard leading >= 2, leading <= 6, leading == trailing, trimmed.count > leading * 2 else { return nil }
        let inner = trimmed.dropFirst(leading).dropLast(trailing).trimmingCharacters(in: .whitespaces)
        guard !inner.isEmpty, !inner.hasPrefix("="), !inner.hasSuffix("=") else { return nil }
        return (leading, inner)
    }

    private static func displayMath(_ line: String) -> String? {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.hasPrefix("$$"), trimmed.hasSuffix("$$"), trimmed.count > 4 else { return nil }
        let tex = String(trimmed.dropFirst(2).dropLast(2)).trimmingCharacters(in: .whitespaces)
        return tex.isEmpty ? nil : tex
    }

    // MARK: Inline

    static func plain(_ inline: ScrollInline) -> String {
        switch inline {
        case .text(let text): return text
        case .math(let tex): return "$" + tex + "$"
        case .link(let url): return url
        case .lineBreak: return " "
        }
    }

    /// Parses one line of text into inline spans.
    static func parseInline(_ line: String) -> [ScrollInline] {
        let chars = Array(line)
        var spans: [ScrollInline] = []
        var text = ""
        var i = 0
        func flushText() {
            if !text.isEmpty { spans.append(.text(text)) }
            text = ""
        }
        while i < chars.count {
            let c = chars[i]
            if c == "\\", i + 1 < chars.count, chars[i + 1] == "$" {
                text.append("$")
                i += 2
            } else if c == "$", let end = closingDollar(chars, from: i + 1), end > i + 1 {
                flushText()
                spans.append(.math(String(chars[(i + 1)..<end])))
                i = end + 1
            } else if c == "<", let end = autolinkEnd(chars, at: i) {
                flushText()
                spans.append(.link(url: String(chars[(i + 1)..<end])))
                i = end + 1
            } else if (c == "h" || c == "H"), isBareURLStart(chars, at: i) {
                let end = bareURLEnd(chars, from: i)
                flushText()
                spans.append(.link(url: String(chars[i..<end])))
                i = end
            } else {
                text.append(c)
                i += 1
            }
        }
        flushText()
        return spans
    }

    /// The index of the unescaped `$` closing math that opened before `start`.
    private static func closingDollar(_ chars: [Character], from start: Int) -> Int? {
        var i = start
        while i < chars.count {
            if chars[i] == "\\" {
                i += 2
            } else if chars[i] == "$" {
                return i
            } else {
                i += 1
            }
        }
        return nil
    }

    private static func hasScheme(_ chars: [Character], at i: Int) -> Int? {
        for scheme in ["https://", "http://"] {
            let end = i + scheme.count
            if end < chars.count,
               String(chars[i..<end]).lowercased() == scheme,
               !chars[end].isWhitespace, chars[end] != ">", chars[end] != "<" {
                return end
            }
        }
        return nil
    }

    private static func autolinkEnd(_ chars: [Character], at i: Int) -> Int? {
        guard hasScheme(chars, at: i + 1) != nil else { return nil }
        var j = i + 1
        while j < chars.count {
            if chars[j] == ">" { return j }
            if chars[j].isWhitespace || chars[j] == "<" { return nil }
            j += 1
        }
        return nil
    }

    private static func isBareURLStart(_ chars: [Character], at i: Int) -> Bool {
        if i > 0, chars[i - 1].isLetter || chars[i - 1].isNumber { return false }
        return hasScheme(chars, at: i) != nil
    }

    private static func bareURLEnd(_ chars: [Character], from i: Int) -> Int {
        var end = i
        while end < chars.count, !chars[end].isWhitespace, !"<>\"".contains(chars[end]) { end += 1 }
        // Trailing sentence punctuation is not part of the URL.
        while end > i {
            let last = chars[end - 1]
            if ".,;:!?'\"]}".contains(last) {
                end -= 1
            } else if last == ")" {
                let slice = chars[i..<end]
                if slice.filter({ $0 == "(" }).count < slice.filter({ $0 == ")" }).count { end -= 1 } else { break }
            } else {
                break
            }
        }
        return end
    }
}
