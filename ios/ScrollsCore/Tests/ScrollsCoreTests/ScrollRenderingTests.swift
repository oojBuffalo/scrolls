import Foundation
import Testing
@testable import ScrollsCore

private let sampleScroll = """
---
id: "a01"
url: "https://example.com/a?x=1&y=2"
title: "Swift: the \\"primer\\""
tags: ["Swift", "Concurrency"]
---

# Swift: the "primer"

## Summary

An intro with $x^2$ inline math and a price of \\$5 and \\$6.

## Extracted Content

First line
second line of the same paragraph.

== Background ==

=== Details ===

- one bullet
- two bullet with <https://example.com/b> inside

$$E = mc^2$$

Plain URL https://example.com/c, then text. (see https://example.com/d_(x)).

---

## Links

- Source: <https://example.com/a?x=1&y=2>
- Canonical: <https://example.com/canon>
- <https://example.com/extra>
- <javascript:alert(1)>
"""

@Suite struct ScrollDocumentTests {
    @Test func splitsFrontmatterFromBody() {
        let document = ScrollDocument(markdown: sampleScroll)
        #expect(document.frontmatterKeys == ["id", "url", "title", "tags"])
        #expect(document.frontmatter["id"] == .string("a01"))
        #expect(document.frontmatter["title"] == .string("Swift: the \"primer\""))
        #expect(document.frontmatter["tags"] == .array([.string("Swift"), .string("Concurrency")]))
        #expect(document.leadingTitle == "Swift: the \"primer\"")
    }

    @Test func bodyLineOfDashesIsNotTheFrontmatterFence() {
        let document = ScrollDocument(markdown: sampleScroll)
        let paragraphs = document.blocks.compactMap { block -> [ScrollInline]? in
            if case .paragraph(let inlines) = block { return inlines } else { return nil }
        }
        #expect(paragraphs.contains([.text("---")]))
        #expect(document.frontmatter.count == 4)
    }

    @Test func parsesHeadingsParagraphsAndLineBreaks() {
        let document = ScrollDocument(markdown: sampleScroll)
        #expect(document.blocks.first == .heading(level: 2, content: [.text("Summary")]))
        #expect(document.blocks.contains(.paragraph([.text("First line"), .lineBreak, .text("second line of the same paragraph.")])))
        #expect(document.blocks.contains(.heading(level: 2, content: [.text("Extracted Content")])))
    }

    @Test func parsesMediaWikiSubheadings() {
        let document = ScrollDocument(markdown: sampleScroll)
        #expect(document.blocks.contains(.subheading(level: 2, text: "Background")))
        #expect(document.blocks.contains(.subheading(level: 3, text: "Details")))
        let lone = ScrollDocument(markdown: "---\nid: \"x\"\n---\n\n==Tight==\n\n= nope =\n\n== unbalanced ===\n")
        #expect(lone.blocks.contains(.subheading(level: 2, text: "Tight")))
        #expect(!lone.blocks.contains { if case .subheading(_, "nope") = $0 { true } else { false } })
    }

    @Test func parsesBulletsAndDisplayMath() {
        let document = ScrollDocument(markdown: sampleScroll)
        #expect(document.blocks.contains(.bullets([
            [.text("one bullet")],
            [.text("two bullet with "), .link(url: "https://example.com/b"), .text(" inside")],
        ])))
        #expect(document.blocks.contains(.displayMath("E = mc^2")))
    }

    @Test func parsesInlineMathAndDollarEscapes() {
        let document = ScrollDocument(markdown: sampleScroll)
        let expected: [ScrollInline] = [
            .text("An intro with "), .math("x^2"), .text(" inline math and a price of $5 and $6."),
        ]
        #expect(document.blocks.contains(.paragraph(expected)))
        #expect(ScrollDocument.parseInline("cost \\$5 and \\$6") == [.text("cost $5 and $6")])
        #expect(ScrollDocument.parseInline("a $b$ c") == [.text("a "), .math("b"), .text(" c")])
        #expect(ScrollDocument.parseInline("lonely $ dollar") == [.text("lonely $ dollar")])
        #expect(ScrollDocument.parseInline("$a\\$b$") == [.math("a\\$b")])
        #expect(ScrollDocument.parseInline("$\\alpha\\ $") == [.math("\\alpha\\ ")])
        #expect(ScrollDocument.parseInline("empty $$ pair") == [.text("empty $$ pair")])
    }

    @Test func parsesAutolinksAndBareURLs() {
        #expect(ScrollDocument.parseInline("see <https://e.com/x> now") == [.text("see "), .link(url: "https://e.com/x"), .text(" now")])
        #expect(ScrollDocument.parseInline("go https://e.com/x, ok") == [.text("go "), .link(url: "https://e.com/x"), .text(", ok")])
        #expect(ScrollDocument.parseInline("(https://e.com/p_(q)).") == [.text("("), .link(url: "https://e.com/p_(q)"), .text(").")])
        #expect(ScrollDocument.parseInline("<notaurl> and <ftp://x>") == [.text("<notaurl> and <ftp://x>")])
        #expect(ScrollDocument.parseInline("xhttps://e.com") == [.text("xhttps://e.com")])
        #expect(ScrollDocument.parseInline("https:// alone") == [.text("https:// alone")])
        #expect(ScrollDocument.parseInline("<https://e.com/a b>") == [.text("<"), .link(url: "https://e.com/a"), .text(" b>")])
    }

    @Test func linksSectionBecomesAListNotBlocks() {
        let document = ScrollDocument(markdown: sampleScroll)
        #expect(document.links == [
            ScrollLink(label: "Source", url: "https://example.com/a?x=1&y=2"),
            ScrollLink(label: "Canonical", url: "https://example.com/canon"),
            ScrollLink(label: nil, url: "https://example.com/extra"),
            ScrollLink(label: nil, url: "javascript:alert(1)"),
        ])
        #expect(!document.blocks.contains(.heading(level: 2, content: [.text("Links")])))
    }

    @Test func lastLinksHeadingWinsOverBodyOne() {
        let text = "---\nid: \"x\"\n---\n\n# T\n\n## Links\n\nbody mentions links\n\n## Links\n- Source: <https://e.com>\n"
        let document = ScrollDocument(markdown: text)
        #expect(document.links == [ScrollLink(label: "Source", url: "https://e.com")])
        #expect(document.blocks.contains(.heading(level: 2, content: [.text("Links")])))
    }

    @Test func degradesGracefullyOnMalformedInput() {
        #expect(ScrollDocument(markdown: "").blocks.isEmpty)
        let noFence = ScrollDocument(markdown: "---\nid: \"x\"\nno closing fence\n")
        #expect(noFence.frontmatter.isEmpty)
        let plain = ScrollDocument(markdown: "just text\r\nsecond\r\n")
        #expect(plain.blocks == [.paragraph([.text("just text"), .lineBreak, .text("second")])])
        let badValue = ScrollDocument(markdown: "---\ntitle: not json\n---\n\nbody\n")
        #expect(badValue.frontmatter["title"] == .string("not json"))
        let empty = ScrollDocument(markdown: "---\n---\nbody\n")
        #expect(empty.blocks == [.paragraph([.text("body")])])
    }
}

@Suite struct ScrollHTMLTests {
    @Test func pageIsCompleteWithCSPAndStyles() {
        let html = ScrollHTML.page(for: sampleScroll)
        #expect(html.hasPrefix("<!doctype html>"))
        #expect(html.contains("<meta charset=\"utf-8\">"))
        #expect(html.contains("http-equiv=\"Content-Security-Policy\""))
        #expect(html.contains("default-src 'none'"))
        #expect(html.contains("img-src data:"))
        #expect(html.contains("script-src 'none'"))
        #expect(!html.contains("<script"))
        #expect(html.contains("font: -apple-system-body") || html.contains("font:-apple-system-body"))
        #expect(html.contains("prefers-color-scheme: dark"))
        #expect(html.contains("overflow-wrap:anywhere"))
        #expect(html.contains("<span class=\"math-inline\">x^2</span>"))
        #expect(html.contains("<div class=\"math-display\">E = mc^2</div>"))
        #expect(html.contains("price of $5 and $6."))
        #expect(html.contains("<h3 class=\"wiki\">Background</h3>"))
        #expect(html.contains("<h4 class=\"wiki\">Details</h4>"))
        #expect(html.contains("<p>First line<br>second line of the same paragraph.</p>"))
        #expect(html.contains("<p>---</p>"))
        #expect(html.contains("<li>one bullet</li>"))
    }

    @Test func titleIsDroppedUnlessRequested() {
        #expect(!ScrollHTML.page(for: sampleScroll).contains("<h1>"))
        #expect(ScrollHTML.page(for: sampleScroll, showsTitle: true).contains("<h1>Swift: the &quot;primer&quot;</h1>"))
        #expect(ScrollHTML.page(for: sampleScroll).contains("<title>Swift: the &quot;primer&quot;</title>"))
    }

    @Test func noRemoteResourceIsEverReferenced() {
        let html = ScrollHTML.page(for: sampleScroll, assets: ScrollHTMLAssets(cspSource: "scrolls-res:", katexCSS: "katex.min.css", katexJS: "katex.min.js", bootScript: "boot.js"))
        for needle in ["src=\"http", "href=\"http://cdn", "@import", "url(http"] { #expect(!html.contains(needle)) }
        // Only user links are http(s) hrefs; stylesheet and scripts are bundled relative names.
        #expect(html.contains("<link rel=\"stylesheet\" href=\"katex.min.css\">"))
        #expect(html.contains("<script src=\"katex.min.js\"></script>"))
        #expect(html.contains("<script src=\"boot.js\"></script>"))
        #expect(html.contains("script-src scrolls-res:"))
        #expect(html.contains("font-src scrolls-res:"))
        #expect(html.contains("style-src 'unsafe-inline' scrolls-res:"))
    }

    @Test func assetNamesCannotEscapeOrInject() {
        let hostile = ScrollHTMLAssets(
            cspSource: "x; script-src *", katexCSS: "https://evil.example/k.css", katexJS: "../../etc/k.js", bootScript: "a\"onload=\"x"
        )
        let html = ScrollHTML.page(for: "body", assets: hostile)
        #expect(!html.contains("evil.example") && !html.contains("../"))
        #expect(html.contains("script-src 'none'"))
        #expect(!html.contains("script-src *"))
        #expect(!html.contains("onload=\"x"))
    }

    @Test func hostileCapturedTextIsEscaped() {
        let scroll = """
        ---
        id: "h"
        title: "<script>alert(1)</script>"
        ---

        # <script>alert(1)</script>

        ## Extracted Content

        <img src=x onerror=alert(1)> "quoted" 'single' & ampersand <b>bold</b>

        Look: <https://e.com/"onmouseover="alert(1)> and https://e.com/x"onmouseover="y

        - <svg onload=alert(1)>

        $<script>$ and $$<script>$$

        == <i>wiki</i> ==

        ---

        ## Links

        - Source: <javascript:alert(1)>
        - <https://e.com/"><script>>
        - <data:text/html,<script>>
        """
        let html = ScrollHTML.page(for: scroll, showsTitle: true)
        #expect(!html.contains("<script>alert"))
        #expect(!html.contains("<img"))
        #expect(!html.contains("<svg"))
        #expect(!html.contains("<b>"))
        #expect(!html.contains("<i>"))
        #expect(html.contains("&lt;script&gt;alert(1)&lt;/script&gt;"))
        #expect(html.contains("&lt;img src=x onerror=alert(1)&gt; &quot;quoted&quot; &#39;single&#39; &amp; ampersand &lt;b&gt;bold&lt;/b&gt;"))
        #expect(html.contains("<span class=\"math-inline\">&lt;script&gt;</span>"))
        #expect(!html.contains("href=\"javascript"))
        #expect(!html.contains("href=\"data:"))
        #expect(html.contains("<span class=\"unlinked\">javascript:alert(1)</span>"))
        #expect(!html.contains("\"onmouseover=\"") || html.contains("&quot;onmouseover=&quot;"))
        // Every href in the page is an http(s) URL with no raw quote inside.
        let hrefs = html.components(separatedBy: "href=\"").dropFirst().map { $0.prefix { $0 != "\"" } }
        for href in hrefs { #expect(href.hasPrefix("http://") || href.hasPrefix("https://")) }
    }

    @Test func linksSectionRendersLabelsAndOnlyWebAnchors() {
        let html = ScrollHTML.page(for: sampleScroll)
        #expect(html.contains("<span class=\"link-label\">Source</span> <a href=\"https://example.com/a?x=1&amp;y=2\" rel=\"noopener noreferrer\">"))
        #expect(html.contains("<span class=\"link-label\">Canonical</span>"))
        #expect(!html.contains("href=\"javascript:"))
    }

    @Test func escapeCoversTheFiveCharacters() {
        #expect(ScrollHTML.escape("<a href=\"x\">'&'</a>") == "&lt;a href=&quot;x&quot;&gt;&#39;&amp;&#39;&lt;/a&gt;")
    }

    @Test func detailExposesDocumentAndPageHelpers() {
        let document = ScrollDocument(markdown: sampleScroll)
        #expect(ScrollHTML.page(for: document) == ScrollHTML.page(for: sampleScroll))
    }
}
