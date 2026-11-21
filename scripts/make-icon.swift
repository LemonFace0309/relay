import AppKit

let image = NSImage(size: NSSize(width: 1024, height: 1024))
image.lockFocus()
let shadow = NSShadow()
shadow.shadowColor = NSColor.black.withAlphaComponent(0.15)
shadow.shadowBlurRadius = 24
shadow.shadowOffset = NSSize(width: 0, height: -8)
shadow.set()
NSColor(srgbRed: 0.97, green: 0.955, blue: 0.93, alpha: 1).setFill()
NSBezierPath(roundedRect: NSRect(x: 64, y: 64, width: 896, height: 896), xRadius: 204, yRadius: 204).fill()
NSShadow().set()
let copper = NSColor(srgbRed: 0.70, green: 0.36, blue: 0.25, alpha: 1)
let mark = NSImage(systemSymbolName: "arrow.triangle.swap", accessibilityDescription: nil)!
    .withSymbolConfiguration(.init(pointSize: 460, weight: .medium))!
    .withSymbolConfiguration(.init(paletteColors: [copper]))!
mark.draw(in: NSRect(x: 250, y: 238, width: 524, height: 548))
image.unlockFocus()
let bitmap = NSBitmapImageRep(data: image.tiffRepresentation!)!
try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
