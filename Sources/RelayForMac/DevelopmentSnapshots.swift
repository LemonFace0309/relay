import AppKit

/// A development aid. With RELAY_FOR_MAC_SNAPSHOTS set to a folder, the app writes a PNG of each
/// of its windows there every 1.5 seconds (RELAY_FOR_MAC_SNAPSHOT_SECONDS for another pace), drawn by
/// the app itself. It lets a build be checked by eye from a shell that can't record the screen.
/// `label`, when set, goes after each window's name, so a tour through states keeps one file per state.
/// Without the variable it does nothing.
///
///     RELAY_FOR_MAC_SNAPSHOT_FRAMES=1   numbers every capture instead of writing over the last
///     RELAY_FOR_MAC_SNAPSHOT_SCALE=2    draws at twice the points, as a Retina screen shows them
///     RELAY_FOR_MAC_SNAPSHOT_VIDEO=1    numbers every capture and lists each in frames.jsonl with the moment it was
///                                       taken and each window's frame, for scripts/tour-video.py
enum DevelopmentSnapshots {
    private static var started = false
    static var label: String?
    private static let environment = ProcessInfo.processInfo.environment
    private static let frames = environment["RELAY_FOR_MAC_SNAPSHOT_FRAMES"] == "1"
    private static let video = environment["RELAY_FOR_MAC_SNAPSHOT_VIDEO"] == "1"
    private static let scale = max(1, environment["RELAY_FOR_MAC_SNAPSHOT_SCALE"].flatMap(Double.init) ?? 1)
    private static var frame = 0
    /// Encodes and writes each PNG off the main thread, in order, so captures barely hold up what they capture.
    private static let writer = DispatchQueue(label: "dev.relay.snapshots", qos: .userInitiated)
    static var requested: Bool { folder != nil }
    static var folder: URL? {
        environment["RELAY_FOR_MAC_SNAPSHOTS"].map { URL(fileURLWithPath: $0, isDirectory: true) }
    }

    static func startIfRequested() {
        guard !started, let folder else { return }
        started = true
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let pace = environment["RELAY_FOR_MAC_SNAPSHOT_SECONDS"].flatMap(Double.init) ?? 1.5
        let timer = Timer(timeInterval: pace, repeats: true) { _ in
            MainActor.assumeIsolated { capture(into: folder) }
        }
        // In the common modes too, so captures go on while a menu or an alert holds the run loop.
        RunLoop.main.add(timer, forMode: .common)
    }

    static func capture(into folder: URL) {
        frame += 1
        let moment = Date.now.timeIntervalSince1970
        var listed: [[String: Any]] = []
        // The menu bar item's own window is the icon alone; a window a tour faded out is closed, to the eye; and a
        // tooltip is the Mac's own pointer resting somewhere, not anything the app shows.
        for window in NSApp.windows where window.isVisible && window.alphaValue > 0.01
            && !window.className.contains("StatusBar") && !window.className.contains("ToolTip") {
            // The frame view draws the title bar and toolbar too.
            guard let view = window.contentView?.superview ?? window.contentView,
                  let bitmap = bitmap(for: view) else { continue }
            view.cacheDisplay(in: view.bounds, to: bitmap)
            var name = window.isSheet ? "sheet" : window.title.isEmpty ? "window-\(window.windowNumber)" : window.title
            if let label { name += " - " + label }
            let file = video ? String(format: "%06d ", frame) + name + ".png"
                : name + (frames ? String(format: " %04d", frame) : "") + ".png"
            let url = folder.appending(path: file.replacingOccurrences(of: "/", with: "-"))
            listed.append(["title": window.title, "file": url.lastPathComponent, "sheet": window.isSheet,
                           "key": window.isKeyWindow, "x": window.frame.minX, "y": window.frame.minY,
                           "w": window.frame.width, "h": window.frame.height])
            nonisolated(unsafe) let image = bitmap
            writer.async { try? image.representation(using: .png, properties: [:])?.write(to: url) }
        }
        guard video else { return }
        let line: [String: Any] = ["n": frame, "t": moment, "scale": scale, "windows": listed]
        guard let data = try? JSONSerialization.data(withJSONObject: line) else { return }
        let list = folder.appending(path: "frames.jsonl")
        writer.async { append(data + Data("\n".utf8), to: list) }
    }

    /// A bitmap of the view at the capture's scale.
    private static func bitmap(for view: NSView) -> NSBitmapImageRep? {
        guard scale != 1 else { return view.bitmapImageRepForCachingDisplay(in: view.bounds) }
        let size = view.bounds.size
        guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width * scale),
                                            pixelsHigh: Int(size.height * scale), bitsPerSample: 8,
                                            samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else {
            return nil
        }
        bitmap.size = size
        return bitmap
    }

    nonisolated private static func append(_ data: Data, to file: URL) {
        if let handle = try? FileHandle(forWritingTo: file) {
            handle.seekToEndOfFile()
            handle.write(data)
            try? handle.close()
        } else {
            try? data.write(to: file)
        }
    }
}
