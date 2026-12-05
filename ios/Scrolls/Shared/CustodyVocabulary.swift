import ScrollsCore
import SwiftUI

/// How one custody value reads on screen: a word, a symbol, a tint and a sentence.
///
/// A badge is always symbol plus text; the tint only reinforces them.
struct CustodyStyle: Hashable {
    let label: String
    let symbol: String
    let tint: Color
    let sentence: String
}

/// The one place where custody values become words.
///
/// Values this version does not know are shown verbatim, never dropped.
enum CustodyVocabulary {
    static func fidelity(_ raw: String) -> CustodyStyle {
        switch FidelityTier(rawValue: raw) {
        case .full:
            CustodyStyle(
                label: "Held in full", symbol: "checkmark.seal", tint: .green,
                sentence: "The whole captured content of this scroll is held on your Mac.")
        case .partial:
            CustodyStyle(
                label: "Partly held", symbol: "circle.lefthalf.filled", tint: .orange,
                sentence: "Only part of this scroll was captured. What is held is exact, but it is not the whole.")
        case .reference:
            CustodyStyle(
                label: "Reference only", symbol: "link", tint: .secondary,
                sentence: "Only the link and its metadata are held. The content itself was not captured.")
        case nil:
            unknown(raw, sentence: "This fidelity value is newer than this app understands.")
        }
    }

    static func drift(_ raw: String) -> CustodyStyle {
        switch DriftPosture(rawValue: raw) {
        case .verified:
            CustodyStyle(
                label: "Verified", symbol: "checkmark.shield", tint: .green,
                sentence: "The live source was re-checked and still matches what was captured.")
        case .unverified:
            CustodyStyle(
                label: "Not yet checked", symbol: "questionmark.circle", tint: .secondary,
                sentence: "The live source has not been re-checked since capture, so nothing is known about whether it changed.")
        case .drifted:
            CustodyStyle(
                label: "Drifted", symbol: "arrow.triangle.branch", tint: .orange,
                sentence: "The live source no longer matches what was captured. Your copy is unchanged.")
        case .rotted:
            CustodyStyle(
                label: "Source gone", symbol: "xmark.octagon", tint: .red,
                sentence: "The live source can no longer be reached or has been removed. Your copy is unchanged.")
        case .error:
            CustodyStyle(
                label: "Check failed", symbol: "exclamationmark.triangle", tint: .orange,
                sentence: "The last re-check could not finish, so the state of the live source is unknown.")
        case nil:
            unknown(raw, sentence: "This drift value is newer than this app understands.")
        }
    }

    /// The human label for one ledger event status.
    static func ledgerLabel(_ status: String) -> String {
        switch status {
        case "unchanged": "Checked — unchanged"
        case "drifted": "Source drifted"
        case "rotted": "Source gone"
        case "error": "Check failed"
        case "conflict": "Import conflict"
        case "resolved": "Conflict resolved — held copy kept"
        case "superseded": "Replaced by an import"
        case "saved_upstream": "Still saved upstream"
        case "unsaved_upstream": "Removed upstream — still held here"
        default: status
        }
    }

    /// A symbol for a ledger event, by status.
    static func ledgerSymbol(_ status: String) -> String {
        switch status {
        case "unchanged": "checkmark.shield"
        case "drifted": "arrow.triangle.branch"
        case "rotted": "xmark.octagon"
        case "error": "exclamationmark.triangle"
        case "conflict": "exclamationmark.2"
        case "resolved": "checkmark.circle"
        case "superseded": "arrow.triangle.2.circlepath"
        case "saved_upstream": "bookmark"
        case "unsaved_upstream": "bookmark.slash"
        default: "circle.dotted"
        }
    }

    /// The name of the custody axis an event belongs to.
    static func axisName(_ axis: LedgerAxis) -> String {
        switch axis {
        case .verify: "Re-check"
        case .conflict: "Import"
        case .membership: "Collection"
        case .unknown: "Other"
        }
    }

    /// The label, symbol and tint of a library-level posture verdict.
    static func verdict(_ raw: String) -> (label: String, symbol: String, tint: Color) {
        switch raw {
        case "sound": ("Sound", "checkmark.shield.fill", .green)
        case "attention": ("Needs attention", "exclamationmark.triangle.fill", .orange)
        case "at_risk": ("At risk", "xmark.octagon.fill", .red)
        default: (raw, "questionmark.circle", .secondary)
        }
    }

    /// A plain-language reading of one posture reason slug.
    static func reason(_ slug: String) -> String {
        switch slug {
        case "custody_integrity": "A held copy no longer reproduces its fingerprint, or is missing a scroll or its provenance."
        case "at_risk_works": "Every representation of at least one work is degraded or has moved."
        case "archive_integrity": "The archive holds content under a different fingerprint than advertised."
        case "open_conflicts": "An imported capture disagrees with the held copy and awaits a decision."
        case "source_drift": "Some live sources have drifted or disappeared since capture. Your copies are unchanged."
        default: slug.replacingOccurrences(of: "_", with: " ").capitalizedFirst
        }
    }

    private static func unknown(_ raw: String, sentence: String) -> CustodyStyle {
        CustodyStyle(
            label: raw.isEmpty ? "Unknown" : raw, symbol: "questionmark.diamond", tint: .secondary,
            sentence: sentence)
    }
}

extension String {
    /// The string with only its first character upper-cased.
    var capitalizedFirst: String {
        prefix(1).uppercased() + dropFirst()
    }
}

// MARK: - Badges

/// A symbol-plus-text capsule for one custody value.
struct CustodyBadge: View {
    enum Kind {
        case fidelity, drift

        var noun: String {
            switch self {
            case .fidelity: "Fidelity"
            case .drift: "Drift"
            }
        }
    }

    let kind: Kind
    let raw: String
    var prominent = false

    private var style: CustodyStyle {
        switch kind {
        case .fidelity: CustodyVocabulary.fidelity(raw)
        case .drift: CustodyVocabulary.drift(raw)
        }
    }

    var body: some View {
        BadgeCapsule(text: style.label, symbol: style.symbol, tint: style.tint, prominent: prominent)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(kind.noun): \(style.label)")
    }
}

/// A "Conflict" or "Duplicate" mark on a row.
struct MarkBadge: View {
    enum Kind {
        case conflict, duplicate
    }

    let kind: Kind

    var body: some View {
        switch kind {
        case .conflict:
            BadgeCapsule(text: "Conflict", symbol: "exclamationmark.2", tint: .orange, prominent: false)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Open import conflict")
        case .duplicate:
            BadgeCapsule(text: "Duplicate", symbol: "doc.on.doc", tint: .secondary, prominent: false)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Content duplicate of another scroll")
        }
    }
}

struct BadgeCapsule: View {
    let text: String
    let symbol: String
    let tint: Color
    var prominent: Bool

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .imageScale(.small)
            Text(text)
                .foregroundStyle(.primary)
        }
        .font(prominent ? .subheadline.weight(.medium) : .caption.weight(.medium))
        .padding(.horizontal, prominent ? 10 : 8)
        .padding(.vertical, prominent ? 5 : 3)
        .background(tint.opacity(0.14), in: Capsule())
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// The custody badges of one item: fidelity and drift always, conflict and duplicate when set.
struct CustodyBadgeRow: View {
    let fidelity: String
    let drift: String
    let conflict: Bool
    let contentDuplicate: Bool
    var prominent = false

    var body: some View {
        FlowLayout(spacing: 6) {
            CustodyBadge(kind: .fidelity, raw: fidelity, prominent: prominent)
            CustodyBadge(kind: .drift, raw: drift, prominent: prominent)
            if conflict { MarkBadge(kind: .conflict) }
            if contentDuplicate { MarkBadge(kind: .duplicate) }
        }
    }
}
