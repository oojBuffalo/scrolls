import ScrollsCore
import SwiftUI

/// One scroll in a list: title, where it is from, a snippet when searching, and its custody badges.
struct ItemRowView: View {
    let row: ItemRow

    private var title: String {
        if let title = row.title, !title.isEmpty { return title }
        return DisplayURL.hostAndPath(row.url)
    }

    private var secondaryLine: String {
        var parts = [row.source, SnapshotDates.day(row.savedAt)]
        if let author = row.author, !author.isEmpty { parts.append(author) }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.headline)
                .fontDesign(.serif)
                .lineLimit(2)
            Text(secondaryLine)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .lineLimit(2)
            if row.snippet != nil {
                SnippetText(segments: row.snippetSegments)
                    .font(.subheadline)
                    .lineLimit(3)
                if let strength = row.matchStrength {
                    Text(Self.matchWord(strength))
                        .font(.caption2.weight(.semibold))
                        .textCase(.uppercase)
                        .foregroundStyle(.secondary)
                }
            }
            CustodyBadgeRow(
                fidelity: row.fidelity, drift: row.drift, conflict: row.conflict,
                contentDuplicate: row.contentDuplicate)
        }
        .padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    static func matchWord(_ strength: MatchStrength) -> String {
        switch strength {
        case .strong: "title match"
        case .moderate: "summary match"
        case .weak: "body match"
        }
    }
}

/// A search snippet with its matched terms in bold and the accent colour.
struct SnippetText: View {
    let segments: [SnippetSegment]

    var body: some View {
        Text(attributed)
            .foregroundStyle(.secondary)
    }

    private var attributed: AttributedString {
        var result = AttributedString()
        for segment in segments {
            var piece = AttributedString(segment.text)
            if segment.isHighlighted {
                piece.inlinePresentationIntent = .stronglyEmphasized
                piece.foregroundColor = .primary
            }
            result += piece
        }
        return result
    }
}
