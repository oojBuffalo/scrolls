import SwiftUI
import UniformTypeIdentifiers

/// The three tabs, the snapshot importer and the alert every arrival route shares.
struct RootView: View {
    @Environment(AppModel.self) private var app

    private static let snapshotTypes: [UTType] = {
        var types: [UTType] = []
        if let snapshot = UTType("dev.scrolls.snapshot") { types.append(snapshot) }
        return types + [.database, .data]
    }()

    var body: some View {
        @Bindable var app = app
        TabView(selection: $app.selectedTab) {
            Tab("Library", systemImage: "books.vertical", value: AppModel.Tab.library) {
                LibraryScreen()
            }
            Tab("Custody", systemImage: "checkmark.shield", value: AppModel.Tab.custody) {
                CustodyScreen()
            }
            Tab("Inbox", systemImage: "tray", value: AppModel.Tab.inbox) {
                InboxScreen()
            }
            .badge(app.unheldCaptures.count)
        }
        .fileImporter(
            isPresented: $app.showsImporter,
            allowedContentTypes: Self.snapshotTypes,
            allowsMultipleSelection: false
        ) { result in
            switch result {
            case .success(let urls):
                guard let url = urls.first else { return }
                Task { await app.importSnapshot(from: url) }
            case .failure(let error):
                app.notice = AppModel.Notice(title: "Could not open the file", message: error.localizedDescription)
            }
        }
        .alert(
            app.notice?.title ?? "",
            isPresented: Binding(get: { app.notice != nil }, set: { if !$0 { app.notice = nil } }),
            presenting: app.notice
        ) { _ in
            Button("OK", role: .cancel) {}
        } message: { notice in
            Text(notice.message)
        }
    }
}
