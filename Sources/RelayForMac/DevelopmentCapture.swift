import AppKit
import RelayHostKit
import SwiftUI

/// A development aid for capturing Relay's windows from a shell that can't click, with DevelopmentSnapshots:
///
///     RELAY_FOR_MAC_TOUR_LINK=<a pairing link>   pairs with that Mac first, as Add a Mac does
///     RELAY_FOR_MAC_CAPTURE=settings             opens Settings (RELAY_FOR_MAC_SETTINGS_TAB=macs for the Macs tab)
///     RELAY_FOR_MAC_CAPTURE=panel                opens the menu bar panel
///
/// Without RELAY_FOR_MAC_CAPTURE it does nothing.
@MainActor
enum DevelopmentCapture {
    /// Settings was asked for: the setup window, a SwiftUI view, opens it.
    static var wantsSettings = false

    static func runIfRequested(_ model: AppModel) {
        let environment = ProcessInfo.processInfo.environment
        guard let what = environment["RELAY_FOR_MAC_CAPTURE"] else { return }
        Task {
            if let text = environment["RELAY_FOR_MAC_TOUR_LINK"], let link = PairingLink(text) {
                do {
                    try await model.pair(link)
                } catch {
                    FileHandle.standardError.write(Data("capture: pairing failed: \(error)\n".utf8))
                }
            }
            if let store = model.store { try? await model.waitUntilLoaded(store) }
            try? await Task.sleep(for: .seconds(1))
            switch what {
            case "settings":
                // SwiftUI opens Settings only through openSettings, from a view: the setup window asks for it.
                NSApp.activate()
                wantsSettings = true
            case "panel":
                // The panel as the menu bar shows it, in a window of its own: a status item can't be clicked from
                // code, and SwiftUI draws the menu bar's panel only on a click.
                let window = NSWindow(contentRect: NSRect(x: 80, y: 80, width: 320, height: 640),
                                      styleMask: [.titled, .fullSizeContentView], backing: .buffered, defer: false)
                window.title = "Panel"
                window.titlebarAppearsTransparent = true
                window.isReleasedWhenClosed = false
                window.contentView = NSHostingView(rootView: AccountsPanel(model: model).fixedSize())
                window.setContentSize(window.contentView?.fittingSize ?? window.frame.size)
                window.orderFrontRegardless()
            default:
                break
            }
            try? await Task.sleep(for: .seconds(1.5))
            for window in NSApp.windows {
                let line = "capture: window \(window.className) '\(window.title)' visible=\(window.isVisible)\n"
                FileHandle.standardError.write(Data(line.utf8))
            }
        }
    }

    private static func statusButton(in view: NSView?) -> NSStatusBarButton? {
        guard let view else { return nil }
        if let button = view as? NSStatusBarButton { return button }
        for child in view.subviews {
            if let found = statusButton(in: child) { return found }
        }
        return nil
    }
}
