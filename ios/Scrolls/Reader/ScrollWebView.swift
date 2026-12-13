import ScrollsCore
import SwiftUI
import UIKit
import WebKit

/// The page for one scroll, ready for ``ScrollWebView``.
enum ReaderPage {
    /// KaTeX and its boot script, served by ``AssetSchemeHandler``.
    static let assets = ScrollHTMLAssets(
        cspSource: "\(AssetSchemeHandler.scheme):", katexCSS: "katex.min.css",
        katexJS: "katex.min.js", bootScript: "scrolls-boot.js")

    /// Serif body text and a transparent page, so the app's background shows through in both appearances.
    private static let overrides = """
    <style>html,body{background:transparent!important}\
    body{font-family:ui-serif,"New York",Georgia,serif}\
    h1,h2,h3,h4,h5,h6{font-family:ui-serif,"New York",Georgia,serif}</style>

    """

    static func html(for detail: ItemDetail) -> String {
        let page = ScrollHTML.page(for: detail.document, assets: assets, showsTitle: true)
        guard let head = page.range(of: "</head>") else { return page }
        return page.replacingCharacters(in: head, with: overrides + "</head>")
    }
}

/// A web view that shows a scroll and nothing else.
///
/// JavaScript is on only so the bundled KaTeX can run. The delegate allows the
/// first load; a tapped web link goes to the system browser and every other
/// navigation is cancelled.
struct ScrollWebView: UIViewRepresentable {
    let html: String
    /// Identifies what `html` shows; the page is loaded again only when it changes, e.g. for another scroll or a new text size.
    let reloadToken: AnyHashable

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.setURLSchemeHandler(AssetSchemeHandler(), forURLScheme: AssetSchemeHandler.scheme)
        configuration.websiteDataStore = .nonPersistent()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.dataDetectorTypes = []
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        view.isOpaque = false
        view.backgroundColor = .clear
        view.scrollView.backgroundColor = .clear
        view.allowsLinkPreview = false
        view.allowsBackForwardNavigationGestures = false
        view.isInspectable = false
        view.accessibilityIdentifier = "reader.web"
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {
        let coordinator = context.coordinator
        guard coordinator.loaded != reloadToken else { return }
        coordinator.loaded = reloadToken
        coordinator.allowsNextNavigation = true
        view.loadHTMLString(html, baseURL: AssetSchemeHandler.baseURL)
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var loaded: AnyHashable?
        var allowsNextNavigation = false

        func webView(
            _ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction
        ) async -> WKNavigationActionPolicy {
            if allowsNextNavigation, navigationAction.targetFrame?.isMainFrame ?? false,
               navigationAction.navigationType == .other {
                allowsNextNavigation = false
                return .allow
            }
            if navigationAction.navigationType == .linkActivated, let url = navigationAction.request.url,
               let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                UIApplication.shared.open(url, options: [:], completionHandler: nil)
            }
            return .cancel
        }
    }
}
