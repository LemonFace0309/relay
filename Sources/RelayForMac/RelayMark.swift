import AppKit

/// Relay's mark: an R whose leg is a stroke of light, set a little apart from the stem and bowl, as the light is
/// handed from one account to the next. The app icon (scripts/make-icon.swift, compiled with this file) and the badge
/// on Claude · Relay's icon both draw it from here. The shapes are measured in a 100-unit box with y down, the way
/// the launch film draws them.
enum RelayMark {
    /// The stem and bowl's white.
    static var bodyColor: NSColor { NSColor(srgbRed: 0xF7 / 255, green: 0xF8 / 255, blue: 0xF6 / 255, alpha: 1) }
    /// The leg's yellow.
    static var legColor: NSColor { NSColor(srgbRed: 0xF7 / 255, green: 0xE2 / 255, blue: 0x57 / 255, alpha: 1) }
    /// The ground the mark sits on: near-black at the foot, a little lighter at the head.
    static var groundColors: (top: NSColor, bottom: NSColor) {
        (NSColor(srgbRed: 0x20 / 255, green: 0x20 / 255, blue: 0x23 / 255, alpha: 1),
         NSColor(srgbRed: 0x07 / 255, green: 0x07 / 255, blue: 0x07 / 255, alpha: 1))
    }

    /// The stem and bowl, with the counter cut out (filled even-odd). The stem is 12.5 units wide, the bowl's top and
    /// bottom 10.5 and its round 12.
    static func body(in box: NSRect) -> NSBezierPath {
        let point = mapper(box)
        let path = NSBezierPath()
        path.windingRule = .evenOdd
        // The outline: across the top, round the bowl (a circle of radius 21 about 52,33), back to the stem and down.
        path.move(to: point(22, 12))
        path.line(to: point(52, 12))
        quarterArcs(path, point, centre: (52, 33), radii: (21, 21), from: -90, clockwise: true)
        path.line(to: point(34.5, 54))
        path.line(to: point(34.5, 88))
        path.line(to: point(22, 88))
        path.close()
        // The counter: up the stem's inner edge, then round the inner bowl (an ellipse 9 by 10.5) the other way.
        path.move(to: point(34.5, 22.5))
        path.line(to: point(34.5, 43.5))
        path.line(to: point(52, 43.5))
        quarterArcs(path, point, centre: (52, 33), radii: (9, 10.5), from: 90, clockwise: false)
        path.close()
        return path
    }

    /// The leg: cut flat 3 units under the bowl and on the baseline, 12 units thick across its slant.
    static func leg(in box: NSRect) -> NSBezierPath {
        let point = mapper(box)
        let path = NSBezierPath()
        path.move(to: point(41.1, 57))
        path.line(to: point(55.9, 57))
        path.line(to: point(78.4, 88))
        path.line(to: point(63.6, 88))
        path.close()
        return path
    }

    /// Draws the mark into its 100-unit box, the leg lit by a soft glow of its own colour.
    static func draw(in box: NSRect, glow: CGFloat = 0.45) {
        if glow > 0 {
            NSGraphicsContext.saveGraphicsState()
            let light = NSShadow()
            light.shadowColor = legColor.withAlphaComponent(glow)
            light.shadowBlurRadius = box.width * 0.06
            light.shadowOffset = .zero
            light.set()
            legColor.setFill()
            leg(in: box).fill()
            NSGraphicsContext.restoreGraphicsState()
        }
        bodyColor.setFill()
        body(in: box).fill()
        legColor.setFill()
        leg(in: box).fill()
    }

    /// Maps a point in the mark's 100-unit, y-down box to the drawing's y-up coordinates.
    private static func mapper(_ box: NSRect) -> (CGFloat, CGFloat) -> NSPoint {
        { x, y in NSPoint(x: box.minX + x / 100 * box.width, y: box.maxY - y / 100 * box.height) }
    }

    /// Two quarter arcs of an ellipse, as cubic curves, starting at the angle `from` (in the y-down box, degrees:
    /// -90 is the top, 90 the bottom) and turning through the right-hand side.
    private static func quarterArcs(_ path: NSBezierPath, _ point: (CGFloat, CGFloat) -> NSPoint,
                                    centre: (x: CGFloat, y: CGFloat), radii: (x: CGFloat, y: CGFloat),
                                    from: CGFloat, clockwise: Bool) {
        let k: CGFloat = 0.552_284_75
        let turn: CGFloat = clockwise ? 90 : -90
        for step in 0..<2 {
            let a0 = (from + turn * CGFloat(step)) * .pi / 180
            let a1 = (from + turn * CGFloat(step + 1)) * .pi / 180
            let sign: CGFloat = clockwise ? 1 : -1
            // The tangent at each end, scaled by k, gives the control points.
            let c1 = point(centre.x + radii.x * (cos(a0) - sign * k * sin(a0)),
                           centre.y + radii.y * (sin(a0) + sign * k * cos(a0)))
            let c2 = point(centre.x + radii.x * (cos(a1) + sign * k * sin(a1)),
                           centre.y + radii.y * (sin(a1) - sign * k * cos(a1)))
            path.curve(to: point(centre.x + radii.x * cos(a1), centre.y + radii.y * sin(a1)),
                       controlPoint1: c1, controlPoint2: c2)
        }
    }
}
