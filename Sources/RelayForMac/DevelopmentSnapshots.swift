import AppKit

/// A development aid. With RELAY_FOR_MAC_SNAPSHOTS set to a folder, the app writes a PNG of each
/// of its windows there every 1.5 seconds, drawn by the app itself. It lets a build be checked by
/// eye from a shell that can't record the screen. Without the variable it does nothing.
enum DevelopmentSnapshots {
    private static var started = false

    static func startIfRequested() {
        guard !started, let folder = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SNAPSHOTS"] else { return }
        started = true
        let url = URL(fileURLWithPath: folder, isDirectory: true)
        Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { _ in
            MainActor.assumeIsolated { capture(into: url) }
        }
    }

    private static func capture(into folder: URL) {
        for window in NSApp.windows where window.isVisible {
            // The frame view draws the title bar and toolbar too.
            guard let view = window.contentView?.superview ?? window.contentView,
                  let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { continue }
            view.cacheDisplay(in: view.bounds, to: bitmap)
            let name = window.isSheet ? "sheet" : window.title.isEmpty ? "window-\(window.windowNumber)" : window.title
            try? bitmap.representation(using: .png, properties: [:])?
                .write(to: folder.appending(path: name.replacingOccurrences(of: "/", with: "-") + ".png"))
        }
    }
}
