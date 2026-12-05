import SwiftUI

/// What the Library and Custody tabs show until a snapshot is installed.
struct OnboardingView: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                hero
                if case .failed(let message) = app.snapshot {
                    failure(message)
                }
                step1
                waysToArrive
                importButton
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 24)
            .frame(maxWidth: 560)
            .frame(maxWidth: .infinity)
        }
        .overlay {
            if app.isWorking { ProgressView("Opening snapshot…").padding().background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12)) }
        }
        .accessibilityIdentifier("onboarding.view")
    }

    private var hero: some View {
        VStack(alignment: .leading, spacing: 10) {
            Image(systemName: "books.vertical")
                .font(.system(size: 40, weight: .light))
                .foregroundStyle(.tint)
                .accessibilityHidden(true)
            Text("Scrolls")
                .font(.largeTitle.weight(.semibold))
                .fontDesign(.serif)
                .accessibilityAddTraits(.isHeader)
            Text("A reading companion for your Mac's Scrolls library. It opens a snapshot of what you saved, shows how well each scroll is held, and queues new links for your Mac to capture. The Mac stays the only custodian, and this app never goes online by itself.")
                .font(.body)
                .foregroundStyle(.secondary)
        }
    }

    private func failure(_ message: String) -> some View {
        Label {
            Text(message)
        } icon: {
            Image(systemName: "exclamationmark.triangle")
                .foregroundStyle(.orange)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var step1: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("1. Write a snapshot on your Mac")
                .font(.headline)
            CommandBlock(command: SnapshotCommand.export)
        }
    }

    private var waysToArrive: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("2. Get the file onto this phone")
                .font(.headline)
            way("square.and.arrow.down", "Import from Files", "Tap Import below and pick the .scrollsnap file from iCloud Drive, a USB drive or any Files location.")
            way("antenna.radiowaves.left.and.right", "AirDrop it", "AirDrop the file to this phone, then choose Scrolls to open it.")
            way("folder", "Drop it in the app folder", "Copy it into the Scrolls folder under On My iPhone in Files, or with Finder's file sharing. It installs the next time the app opens.")
        }
    }

    private func way(_ symbol: String, _ title: String, _ detail: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: symbol)
                .frame(width: 28)
                .foregroundStyle(.tint)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.weight(.semibold))
                Text(detail).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var importButton: some View {
        Button {
            app.showsImporter = true
        } label: {
            Label("Import snapshot…", systemImage: "square.and.arrow.down")
                .frame(maxWidth: .infinity, minHeight: 44)
        }
        .prominentAction()
        .accessibilityIdentifier("onboarding.importButton")
    }
}

/// The Mac-side commands the app tells the user to run.
enum SnapshotCommand {
    static let export = "scrolls export snapshot ~/Desktop/library.scrollsnap"
}
