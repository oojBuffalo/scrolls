import SwiftUI

@main
struct ScrollsApp: App {
    @State private var model = AppModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .task { await model.start() }
                .onOpenURL { url in
                    Task { await model.handleIncoming(url) }
                }
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        Task { await model.sceneBecameActive() }
                    }
                }
        }
    }
}
