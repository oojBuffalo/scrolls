import ScrollsCore
import SwiftUI

/// Queues one URL, with an optional title and tags.
struct AddCaptureSheet: View {
    @Environment(AppModel.self) private var app
    @Environment(\.dismiss) private var dismiss

    @State private var url = ""
    @State private var title = ""
    @State private var tags = ""
    @State private var errorMessage: String?
    @State private var isSaving = false
    @FocusState private var urlFocused: Bool

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://example.com/article", text: $url)
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .focused($urlFocused)
                        .submitLabel(.done)
                        .accessibilityIdentifier("inbox.urlField")
                        .onChange(of: url) { errorMessage = nil }
                    PasteButton(payloadType: String.self) { strings in
                        if let first = strings.first {
                            url = first.trimmingCharacters(in: .whitespacesAndNewlines)
                        }
                    }
                    .accessibilityIdentifier("inbox.pasteButton")
                } header: {
                    Text("Link")
                } footer: {
                    if let errorMessage {
                        Label {
                            Text(errorMessage).foregroundStyle(.primary)
                        } icon: {
                            Image(systemName: "exclamationmark.triangle").foregroundStyle(.red)
                        }
                            // One element for icon and text: the identifier otherwise lands
                            // on the icon alone, whose label is just "Warning".
                            .accessibilityElement(children: .combine)
                            .accessibilityIdentifier("inbox.error")
                    }
                }
                Section {
                    TextField("Title (optional)", text: $title)
                    TextField("Tags, comma-separated (optional)", text: $tags)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } footer: {
                    Text("Your Mac captures the page itself. A title and tags only help you find it later.")
                }
            }
            .navigationTitle("Add a link")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { Task { await save() } }
                        .disabled(url.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isSaving)
                        .accessibilityIdentifier("inbox.saveButton")
                }
            }
            .onAppear { urlFocused = true }
        }
        .presentationDetents([.medium, .large])
    }

    private func save() async {
        isSaving = true
        defer { isSaving = false }
        let tagList = tags.split(separator: ",").map { String($0) }
        do {
            try await app.addCapture(url: url, title: title, tags: tagList)
            dismiss()
        } catch {
            errorMessage = error.localizedDescription
            AccessibilityNotification.Announcement(error.localizedDescription).post()
        }
    }
}
