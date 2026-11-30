import Foundation

extension String {
    /// This string lowercased the way Python's `str.lower()` does.
    ///
    /// Swift's `lowercased()` maps every scalar on its own. Python also applies
    /// the one context-sensitive rule in Unicode's default lowercasing: a capital
    /// sigma that ends a word becomes the final form `ς`, not `σ`. The snapshot's
    /// `item_tags.tag` keys come from Python, so a tag filter must lowercase the
    /// same way to find them.
    var pythonLowercased: String {
        let scalars = Array(unicodeScalars)
        var out = String.UnicodeScalarView()
        for (index, scalar) in scalars.enumerated() {
            if scalar == "\u{03A3}" {
                out.append(Self.isFinalSigma(at: index, in: scalars) ? "\u{03C2}" : "\u{03C3}")
            } else {
                out.append(contentsOf: String(scalar).lowercased().unicodeScalars)
            }
        }
        return String(out)
    }

    /// Unicode's Final_Sigma condition: a cased letter (skipping case-ignorable
    /// marks) before the sigma, and no cased letter after it.
    private static func isFinalSigma(at index: Int, in scalars: [Unicode.Scalar]) -> Bool {
        var before = index - 1
        while before >= 0, scalars[before].properties.isCaseIgnorable { before -= 1 }
        guard before >= 0, scalars[before].properties.isCased else { return false }
        var after = index + 1
        while after < scalars.count, scalars[after].properties.isCaseIgnorable { after += 1 }
        return after >= scalars.count || !scalars[after].properties.isCased
    }
}
