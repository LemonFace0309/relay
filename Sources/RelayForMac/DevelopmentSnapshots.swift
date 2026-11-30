import AppKit

/// A development aid. With RELAY_FOR_MAC_SNAPSHOTS set to a folder, the app writes a PNG of each
/// of its windows there every 1.5 seconds (RELAY_FOR_MAC_SNAPSHOT_SECONDS for another pace), drawn by
/// the app itself. It lets a build be checked by eye from a shell that can't record the screen.
/// `label`, when set, goes after each window's name, so a tour through states keeps one file per state.
/// Without the variable it does nothing.
enum DevelopmentSnapshots {
    private static var started = false
    static var label: String?
    /// RELAY_FOR_MAC_SNAPSHOT_FRAMES=1 numbers every capture instead of writing over the last, for reading motion
    /// frame by frame.
    private static let frames = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SNAPSHOT_FRAMES"] == "1"
    private static var frame = 0
    static var requested: Bool { ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SNAPSHOTS"] != nil }

    static func startIfRequested() {
        let environment = ProcessInfo.processInfo.environment
        guard !started, let folder = environment["RELAY_FOR_MAC_SNAPSHOTS"] else { return }
        started = true
        let url = URL(fileURLWithPath: folder, isDirectory: true)
        let pace = environment["RELAY_FOR_MAC_SNAPSHOT_SECONDS"].flatMap(Double.init) ?? 1.5
        Timer.scheduledTimer(withTimeInterval: pace, repeats: true) { _ in
            MainActor.assumeIsolated { capture(into: url) }
        }
    }

    static func capture(into folder: URL) {
        frame += 1
        // The menu bar item's own window is the icon alone.
        for window in NSApp.windows where window.isVisible && !window.className.contains("StatusBar") {
            // The frame view draws the title bar and toolbar too.
            guard let view = window.contentView?.superview ?? window.contentView,
                  let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { continue }
            view.cacheDisplay(in: view.bounds, to: bitmap)
            var name = window.isSheet ? "sheet" : window.title.isEmpty ? "window-\(window.windowNumber)" : window.title
            if let label { name += " - " + label }
            if frames { name += String(format: " %04d", frame) }
            try? bitmap.representation(using: .png, properties: [:])?
                .write(to: folder.appending(path: name.replacingOccurrences(of: "/", with: "-") + ".png"))
        }
    }
}
