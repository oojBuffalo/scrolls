import SwiftUI
import UIKit

/// The system share sheet for one file, reporting whether the user completed it.
///
/// `ShareLink` cannot say whether a share finished, and the Inbox must mark
/// captures exported only when they actually left the phone.
struct ActivityView: UIViewControllerRepresentable {
    let url: URL
    let onFinish: (Bool) -> Void

    func makeUIViewController(context: Context) -> UIActivityViewController {
        let controller = UIActivityViewController(activityItems: [url], applicationActivities: nil)
        controller.completionWithItemsHandler = { _, completed, _, _ in
            onFinish(completed)
        }
        return controller
    }

    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}
