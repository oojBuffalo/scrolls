import SwiftUI

/// Lays children out left to right, wrapping to a new row when one does not fit.
///
/// Used for badges and chips, which must reflow at large Dynamic Type sizes.
struct FlowLayout: Layout {
    var spacing: CGFloat = 8
    var rowSpacing: CGFloat?

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(width: proposal.width, subviews: subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let arrangement = arrange(width: bounds.width, subviews: subviews)
        for (index, origin) in arrangement.origins.enumerated() {
            subviews[index].place(
                at: CGPoint(x: bounds.minX + origin.x, y: bounds.minY + origin.y),
                proposal: ProposedViewSize(arrangement.sizes[index]))
        }
    }

    private struct Arrangement {
        var origins: [CGPoint] = []
        var sizes: [CGSize] = []
        var size: CGSize = .zero
    }

    private func arrange(width proposedWidth: CGFloat?, subviews: Subviews) -> Arrangement {
        let limit = (proposedWidth?.isFinite ?? false) ? proposedWidth : nil
        let lineGap = rowSpacing ?? spacing
        var result = Arrangement()
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var usedWidth: CGFloat = 0
        for subview in subviews {
            var size = subview.sizeThatFits(ProposedViewSize(width: limit, height: nil))
            if let limit, size.width > limit { size.width = limit }
            if let limit, x > 0, x + size.width > limit + 0.5 {
                x = 0
                y += rowHeight + lineGap
                rowHeight = 0
            }
            result.origins.append(CGPoint(x: x, y: y))
            result.sizes.append(size)
            x += size.width + spacing
            usedWidth = max(usedWidth, x - spacing)
            rowHeight = max(rowHeight, size.height)
        }
        result.size = CGSize(width: usedWidth, height: subviews.isEmpty ? 0 : y + rowHeight)
        return result
    }
}
