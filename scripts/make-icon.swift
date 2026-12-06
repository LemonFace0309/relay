import AppKit

/// Draws Relay for Mac's icon, 1024 pixels square, to the PNG named on the command line: Relay's mark
/// (Sources/RelayForMac/RelayMark.swift, compiled with this file) on a near-black rounded square, in sRGB.
@main
struct MakeIcon {
    static func main() throws {
        let side = 1024
        guard CommandLine.arguments.count == 2,
              let space = CGColorSpace(name: CGColorSpace.sRGB),
              let canvas = CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0,
                                     space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
            FileHandle.standardError.write(Data("usage: make-icon <icon.png>\n".utf8))
            exit(2)
        }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: canvas, flipped: false)
        let square = NSBezierPath(roundedRect: NSRect(x: 64, y: 64, width: 896, height: 896), xRadius: 204, yRadius: 204)
        // The square, lifted by a soft shadow, then shaded a little lighter at the head.
        NSGraphicsContext.saveGraphicsState()
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(0.15)
        shadow.shadowBlurRadius = 24
        shadow.shadowOffset = NSSize(width: 0, height: -8)
        shadow.set()
        RelayMark.groundColors.bottom.setFill()
        square.fill()
        NSGraphicsContext.restoreGraphicsState()
        NSGradient(starting: RelayMark.groundColors.bottom, ending: RelayMark.groundColors.top)?.draw(in: square, angle: 90)
        // The mark's box, centred: the R stands 520 pixels, 58% of the square.
        RelayMark.draw(in: NSRect(x: 170, y: 170, width: 684, height: 684))
        NSGraphicsContext.restoreGraphicsState()
        guard let image = canvas.makeImage(),
              let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else { exit(1) }
        try png.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
    }
}
