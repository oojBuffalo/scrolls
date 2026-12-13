import Foundation

/// The bundled files a rendered page may load, and where they live.
///
/// Every field is optional: with ``none`` the page has no script and no
/// external style, and math shows as readable TeX source.
public struct ScrollHTMLAssets: Sendable, Hashable {
    /// The CSP source expression covering the bundled files, e.g. `scrolls-res:` or `file:`.
    ///
    /// Used for `script-src`, `font-src` and `style-src`. Pass the same
    /// origin the page is loaded with (`WKWebView.loadHTMLString(_:baseURL:)`).
    public var cspSource: String
    /// File name of the KaTeX stylesheet, relative to the page's base URL.
    public var katexCSS: String?
    /// File name of the KaTeX script.
    public var katexJS: String?
    /// File name of the script that runs KaTeX over `.math-inline` and `.math-display`.
    public var bootScript: String?

    public init(cspSource: String, katexCSS: String? = nil, katexJS: String? = nil, bootScript: String? = nil) {
        self.cspSource = cspSource
        self.katexCSS = katexCSS
        self.katexJS = katexJS
        self.bootScript = bootScript
    }

    /// No bundled assets: a fully static page.
    public static let none = ScrollHTMLAssets(cspSource: "")
}

/// Renders a ``ScrollDocument`` to a complete, self-contained HTML page.
///
/// Everything derived from captured text is HTML-escaped. Links are emitted
/// only for http and https. The page references no remote resource.
public enum ScrollHTML {
    /// A full HTML document for a scroll's Markdown.
    ///
    /// - Parameters:
    ///   - scroll: The `scroll` column, byte-exact.
    ///   - assets: Bundled KaTeX files, or ``ScrollHTMLAssets/none``.
    ///   - showsTitle: Whether to print the title as an `<h1>`; the app usually shows it natively.
    public static func page(for scroll: String, assets: ScrollHTMLAssets = .none, showsTitle: Bool = false) -> String {
        page(for: ScrollDocument(markdown: scroll), assets: assets, showsTitle: showsTitle)
    }

    /// A full HTML document for a parsed scroll.
    public static func page(for document: ScrollDocument, assets: ScrollHTMLAssets = .none, showsTitle: Bool = false) -> String {
        let title = document.leadingTitle ?? document.frontmatter["title"]?.stringValue ?? ""
        var body = ""
        if showsTitle, !title.isEmpty { body += "<h1>\(escape(title))</h1>\n" }
        for block in document.blocks { body += html(for: block) + "\n" }
        if !document.links.isEmpty {
            body += "<section class=\"links\"><h2>Links</h2><ul>\n"
            for link in document.links {
                let label = link.label.map { "<span class=\"link-label\">\(escape($0))</span> " } ?? ""
                body += "<li>\(label)\(anchor(url: link.url))</li>\n"
            }
            body += "</ul></section>\n"
        }

        var head = """
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
        <meta name="color-scheme" content="light dark">
        <meta http-equiv="Content-Security-Policy" content="\(escape(contentSecurityPolicy(assets), quotes: false))">
        <title>\(escape(title))</title>

        """
        if let css = usable(assets.katexCSS) { head += "<link rel=\"stylesheet\" href=\"\(escape(css))\">\n" }
        head += "<style>\(stylesheet)</style>\n"

        var scripts = ""
        for name in [assets.katexJS, assets.bootScript] {
            if let name = usable(name) { scripts += "<script src=\"\(escape(name))\"></script>\n" }
        }
        return "<!doctype html>\n<html lang=\"en\">\n<head>\n\(head)</head>\n<body>\n<article class=\"scroll\">\n\(body)</article>\n\(scripts)</body>\n</html>\n"
    }

    /// The `Content-Security-Policy` value for `assets`.
    ///
    /// Nothing loads from the network. Scripts, fonts and stylesheets load only
    /// from the bundled origin, inline styles are allowed, images only as `data:`.
    public static func contentSecurityPolicy(_ assets: ScrollHTMLAssets) -> String {
        let origin = cspToken(assets.cspSource)
        let hasScript = usable(assets.katexJS) != nil || usable(assets.bootScript) != nil
        let styleSource = "'unsafe-inline'" + (origin.map { " " + $0 } ?? "")
        return [
            "default-src 'none'",
            "style-src \(styleSource)",
            "script-src \(hasScript ? origin ?? "'none'" : "'none'")",
            "font-src \(origin ?? "'none'")",
            "img-src data:",
        ].joined(separator: "; ")
    }

    /// Escapes text for an HTML text node or a quoted attribute.
    ///
    /// - Parameter quotes: Pass `false` to leave the apostrophe alone, as a CSP
    ///   value inside a double-quoted attribute needs.
    public static func escape(_ text: String, quotes: Bool = true) -> String {
        var out = ""
        out.reserveCapacity(text.utf8.count)
        for character in text {
            switch character {
            case "&": out += "&amp;"
            case "<": out += "&lt;"
            case ">": out += "&gt;"
            case "\"": out += "&quot;"
            case "'" where quotes: out += "&#39;"
            default: out.append(character)
            }
        }
        return out
    }

    // MARK: Blocks and spans

    private static func html(for block: ScrollBlock) -> String {
        switch block {
        case .heading(let level, let content):
            let tag = "h\(min(max(level, 1), 6))"
            return "<\(tag)>\(html(for: content))</\(tag)>"
        case .subheading(let level, let text):
            let tag = "h\(min(level + 1, 6))"
            return "<\(tag) class=\"wiki\">\(escape(text))</\(tag)>"
        case .paragraph(let inlines):
            return "<p>\(html(for: inlines))</p>"
        case .bullets(let items):
            return "<ul>" + items.map { "<li>\(html(for: $0))</li>" }.joined() + "</ul>"
        case .displayMath(let tex):
            return "<div class=\"math-display\">\(escape(tex))</div>"
        }
    }

    private static func html(for inlines: [ScrollInline]) -> String {
        inlines.map { inline in
            switch inline {
            case .text(let text): return escape(text)
            case .math(let tex): return "<span class=\"math-inline\">\(escape(tex))</span>"
            case .link(let url): return anchor(url: url)
            case .lineBreak: return "<br>"
            }
        }.joined()
    }

    private static func anchor(url: String) -> String {
        guard isWebURL(url) else { return "<span class=\"unlinked\">\(escape(url))</span>" }
        return "<a href=\"\(escape(url))\" rel=\"noopener noreferrer\">\(escape(url))</a>"
    }

    private static func isWebURL(_ url: String) -> Bool {
        let lower = url.lowercased()
        return (lower.hasPrefix("http://") && lower.count > 7) || (lower.hasPrefix("https://") && lower.count > 8)
    }

    // MARK: CSP helpers

    /// Keeps an asset name only if it is a plain relative file name.
    private static func usable(_ name: String?) -> String? {
        guard let name, !name.isEmpty, !name.contains(":"), !name.hasPrefix("/"), !name.contains("..") else { return nil }
        return name
    }

    /// Keeps a CSP source token only if it cannot inject another directive.
    private static func cspToken(_ source: String) -> String? {
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:/.-_*")
        guard !source.isEmpty, source.unicodeScalars.allSatisfy(allowed.contains) else { return nil }
        return source
    }

    private static let stylesheet = """
    :root{color-scheme:light dark;--fg:#1c1c1e;--bg:#fff;--muted:#6c6c70;--rule:#d1d1d6;--accent:#0a64d6;--code:#f2f2f7}
    @media (prefers-color-scheme: dark){:root{--fg:#f2f2f7;--bg:#000;--muted:#98989d;--rule:#38383a;--accent:#64a8ff;--code:#1c1c1e}}
    html{font:-apple-system-body;-webkit-text-size-adjust:100%}
    body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,system-ui,sans-serif}
    article{max-width:38rem;margin:0 auto;padding:1rem 1rem 3rem;line-height:1.55;overflow-wrap:anywhere;word-break:break-word}
    h1,h2,h3,h4,h5,h6{line-height:1.25;margin:1.6em 0 .5em}
    h1{font-size:1.6em}h2{font-size:1.3em}h3{font-size:1.12em}
    h2{border-bottom:1px solid var(--rule);padding-bottom:.2em}
    .wiki{font-weight:600;color:var(--muted)}
    p{margin:.8em 0}ul{padding-left:1.3em}li{margin:.25em 0}
    a{color:var(--accent);text-decoration:underline;text-underline-offset:2px}
    .math-inline{font-family:ui-monospace,Menlo,monospace;font-size:.92em}
    .math-display{margin:1em 0;overflow-x:auto;text-align:center;font-family:ui-monospace,Menlo,monospace}
    .links ul{list-style:none;padding-left:0}
    .link-label{color:var(--muted);font-size:.85em;text-transform:uppercase;letter-spacing:.04em}
    """
}
