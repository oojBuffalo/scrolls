import SwiftUI

/// A selectable monospaced command, for things the user types on their Mac.
struct CommandBlock: View {
    let command: String

    var body: some View {
        Text(verbatim: command)
            .font(.system(.callout, design: .monospaced))
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .accessibilityLabel("Command: \(command)")
    }
}

extension View {
    /// A filled call-to-action that stays legible on both the navy and the parchment accent.
    func prominentAction() -> some View {
        buttonStyle(.borderedProminent)
            .foregroundStyle(Color(uiColor: .systemBackground))
            .controlSize(.large)
    }
}
