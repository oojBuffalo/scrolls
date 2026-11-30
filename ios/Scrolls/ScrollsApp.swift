import ScrollsCore
import SwiftUI

@main
struct ScrollsApp: App {
    var body: some Scene {
        WindowGroup {
            Text("Scrolls · SQLite \(ScrollsCore.sqliteVersion)")
        }
    }
}
