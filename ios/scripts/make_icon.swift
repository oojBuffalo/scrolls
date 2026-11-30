import AppKit

// Renders the Scrolls app icon: a cream scroll glyph on a deep ink field.
// Usage: swift make_icon.swift <out.png>
let size = 1024
let ctx = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
                    space: CGColorSpace(name: CGColorSpace.sRGB)!,
                    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: false)
let rect = NSRect(x: 0, y: 0, width: size, height: size)
NSGradient(colors: [NSColor(srgbRed: 0.15, green: 0.19, blue: 0.29, alpha: 1),
                    NSColor(srgbRed: 0.05, green: 0.06, blue: 0.10, alpha: 1)])!.draw(in: rect, angle: -90)
let config = NSImage.SymbolConfiguration(pointSize: 520, weight: .regular)
    .applying(.init(paletteColors: [NSColor(srgbRed: 0.96, green: 0.91, blue: 0.80, alpha: 1)]))
let symbol = NSImage(systemSymbolName: "scroll.fill", accessibilityDescription: nil)!.withSymbolConfiguration(config)!
let s = symbol.size
symbol.draw(in: NSRect(x: (CGFloat(size) - s.width) / 2, y: (CGFloat(size) - s.height) / 2, width: s.width, height: s.height))
NSGraphicsContext.current?.flushGraphics()
let rep = NSBitmapImageRep(cgImage: ctx.makeImage()!)
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
