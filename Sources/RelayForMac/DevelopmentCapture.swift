import AppKit
import RelayHostKit
import SwiftUI

/// A development aid for capturing Relay's windows from a shell that can't click, with DevelopmentSnapshots:
///
///     RELAY_FOR_MAC_TOUR_LINK=<a pairing link>   pairs with that Mac first, as Add a Mac does
///     RELAY_FOR_MAC_CAPTURE=settings             opens Settings (RELAY_FOR_MAC_SETTINGS_TAB=macs for the Macs tab)
///     RELAY_FOR_MAC_CAPTURE=panel                opens the menu bar panel
///     RELAY_FOR_MAC_CAPTURE=window:<id>          opens one of the panel's windows: add-account, checks
///
/// Without RELAY_FOR_MAC_CAPTURE it does nothing.
@MainActor
enum DevelopmentCapture {
    /// A window to open. SwiftUI opens Settings and the panel's windows only from a view, so the setup window's view
    /// takes these from here (SetupWindow).
    enum Request {
        case settings
        case window(String)
    }

    private static var requests: [Request] = []

    /// A capture or a tour is under way, so the setup window takes requests.
    static var active: Bool { ProcessInfo.processInfo.environment["RELAY_FOR_MAC_CAPTURE"] != nil || SetupTour.requested }

    static func ask(_ request: Request) { requests.append(request) }

    static func take() -> Request? { requests.isEmpty ? nil : requests.removeFirst() }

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
                NSApp.activate()
                ask(.settings)
            case "panel":
                showPanel(model)
            case let window where window.hasPrefix("window:"):
                NSApp.activate()
                ask(.window(String(window.dropFirst("window:".count))))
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

    /// The panel as the menu bar shows it, in a window of its own: a status item can't be clicked from code, and
    /// SwiftUI draws the menu bar's panel only on a click. Borderless, on about the menu's own grey, and as tall as
    /// what it shows.
    @discardableResult
    static func showPanel(_ model: AppModel) -> NSWindow {
        let controller = NSHostingController(rootView: AccountsPanel(model: model).fixedSize())
        controller.sizingOptions = [.preferredContentSize]
        let window = NSWindow(contentViewController: controller)
        window.styleMask = [.borderless]
        window.title = "Panel"
        window.backgroundColor = NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? NSColor(white: 0.2, alpha: 1)
                : NSColor(white: 0.925, alpha: 1)
        }
        window.isReleasedWhenClosed = false
        // Away from the Mac's own pointer, wherever it rests, so nothing in it shows a hover or a tooltip unasked.
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let left = NSEvent.mouseLocation.x > screen.midX
        window.setFrameTopLeftPoint(NSPoint(x: left ? screen.minX + 40 : screen.maxX - 400, y: screen.maxY - 20))
        window.orderFrontRegardless()
        // As the menu bar's panel opens: no control has focus until Tab gives it one (PanelOpenings).
        DispatchQueue.main.async { window.makeFirstResponder(nil) }
        return window
    }
}
