import Foundation
import WebKit

/// Serves the bundled KaTeX files, and nothing else, to the reader's web view.
///
/// The private scheme is the page's only origin. Requests are matched against
/// an allow-list of exact file names, so no path can reach another bundle file.
final class AssetSchemeHandler: NSObject, WKURLSchemeHandler {
    static let scheme = "scrolls-asset"
    static let host = "app"

    /// The page's base URL, so relative asset names resolve against the private scheme.
    static let baseURL = URL(string: "\(scheme)://\(host)/") ?? URL(fileURLWithPath: "/")

    /// Every file the reader may load, with its MIME type.
    static let allowed: [String: String] = {
        var table = [
            "katex.min.js": "text/javascript",
            "katex.min.css": "text/css",
            "scrolls-boot.js": "text/javascript",
        ]
        for font in [
            "AMS-Regular", "Caligraphic-Bold", "Caligraphic-Regular", "Fraktur-Bold", "Fraktur-Regular",
            "Main-Bold", "Main-BoldItalic", "Main-Italic", "Main-Regular", "Math-BoldItalic", "Math-Italic",
            "SansSerif-Bold", "SansSerif-Italic", "SansSerif-Regular", "Script-Regular", "Size1-Regular",
            "Size2-Regular", "Size3-Regular", "Size4-Regular", "Typewriter-Regular",
        ] {
            table["KaTeX_\(font).woff2"] = "font/woff2"
        }
        return table
    }()

    /// The bytes and type for a request URL, or `nil` for anything not on the allow-list.
    static func resource(for url: URL?) -> (data: Data, mimeType: String)? {
        guard let url, url.scheme == scheme, url.host == host else { return nil }
        let name = url.lastPathComponent
        guard url.path == "/" + name, let mimeType = allowed[name],
              let file = Bundle.main.url(forResource: name, withExtension: nil),
              let data = try? Data(contentsOf: file)
        else { return nil }
        return (data, mimeType)
    }

    func webView(_ webView: WKWebView, start urlSchemeTask: any WKURLSchemeTask) {
        let url = urlSchemeTask.request.url
        guard let url, let resource = Self.resource(for: url),
              let response = HTTPURLResponse(
                url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                headerFields: [
                    "Content-Type": resource.mimeType,
                    "Content-Length": String(resource.data.count),
                    "Cache-Control": "no-store",
                ])
        else {
            urlSchemeTask.didFailWithError(URLError(.fileDoesNotExist))
            return
        }
        urlSchemeTask.didReceive(response)
        urlSchemeTask.didReceive(resource.data)
        urlSchemeTask.didFinish()
    }

    func webView(_ webView: WKWebView, stop urlSchemeTask: any WKURLSchemeTask) {}
}
