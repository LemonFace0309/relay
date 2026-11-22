import AppKit
import Carbon
import SwiftUI
import RelayCore

@main
struct RelayApplication {
    static func main() {
        let application = NSApplication.shared
        let delegate: any NSApplicationDelegate = Bundle.main.bundleIdentifier == "com.charles.clauderelay.launcher" ? WorkspaceLauncher() : AppDelegate()
        application.delegate = delegate
        withExtendedLifetime(delegate) { application.run() }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    private var statusItem: NSStatusItem!
    private let popover = NSPopover()
    private var preferences: NSWindow?
    private var previewWindow: NSWindow?
    private var showedInitialSetup = false
    private var loginItemLaunch = false
    let model: AppModel

    override init() {
        let arguments = ProcessInfo.processInfo.arguments
        let scenario = arguments.firstIndex(of: "--preview").flatMap { $0 + 1 < arguments.count ? arguments[$0 + 1] : nil }
        model = AppModel(preview: scenario)
        super.init()
    }

    func applicationWillFinishLaunching(_ notification: Notification) {
        let event = NSAppleEventManager.shared().currentAppleEvent
        loginItemLaunch = event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem ||
            event?.paramDescriptor(forKeyword: keyAELaunchedAsLogInItem)?.booleanValue == true ||
            event?.paramDescriptor(forKeyword: keyAELaunchedAsServiceItem)?.booleanValue == true
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        let launchArguments = ProcessInfo.processInfo.arguments
        if let index = launchArguments.firstIndex(of: "--probe-remote-control"), index + 2 < launchArguments.count {
            model.probeRemoteControl(accountID: launchArguments[index + 1], sessionID: launchArguments[index + 2])
        }
        if ProcessInfo.processInfo.arguments.contains("--dark") {
            NSApp.appearance = NSAppearance(named: .darkAqua)
        } else if model.isPreview {
            NSApp.appearance = NSAppearance(named: .aqua)
        }
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = statusItem.button {
            button.image = NSImage(systemSymbolName: "arrow.triangle.swap", accessibilityDescription: "Relay")
            button.image?.isTemplate = true
            button.imagePosition = .imageLeading
            button.font = .monospacedDigitSystemFont(ofSize: 11, weight: .medium)
            button.target = self
            button.action = #selector(togglePopover)
            button.setAccessibilityLabel("Relay, Claude Code accounts")
        }
        let controller = NSHostingController(rootView: PopoverView(model: model))
        controller.sizingOptions = [.preferredContentSize]
        popover.contentViewController = controller
        popover.behavior = .transient
        popover.animates = false
        popover.delegate = self
        model.closePopover = { [weak self] in self?.popover.performClose(nil) }
        model.showPreferences = { [weak self] in self?.openPreferences() }
        model.showPanel = { [weak self] in self?.showPopover() }
        model.onSnapshot = { [weak self] in
            guard let self else { return }
            updateStatus()
            if !model.isPreview, model.snapshot != nil, !showedInitialSetup {
                showedInitialSetup = true
                if ProcessInfo.processInfo.arguments.contains("--show") ||
                    !model.desktopVerified && !UserDefaults.standard.bool(forKey: "didShowSetup") {
                    UserDefaults.standard.set(true, forKey: "didShowSetup")
                    showPopover()
                }
            }
        }
        updateStatus()
        if model.isPreview { openPreview() }
        else if LaunchIntent.opensWorkspace(arguments: ProcessInfo.processInfo.arguments, loginItem: loginItemLaunch) {
            model.requestWorkspaceOpen()
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !model.isPreview {
            if ProcessInfo.processInfo.arguments.contains("--show") { showPopover() }
            else { model.requestWorkspaceOpen() }
        }
        return true
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        if urls.contains(where: LaunchIntent.accepts) { model.requestWorkspaceOpen() }
    }

    @objc private func togglePopover() {
        if popover.isShown { popover.performClose(nil) }
        else { showPopover() }
    }

    private func showPopover() {
        guard let button = statusItem.button else { return }
        NSApp.activate()
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        if let window = popover.contentViewController?.view.window {
            window.makeKey()
            // AppKit otherwise auto-focuses the last native menu control.
            // Start at the window; Tab still reaches controls with focus rings.
            window.makeFirstResponder(nil)
        }
        // Sign-in completion is checked on opening; no background network polling.
        if model.snapshot?.accounts.contains(where: { !$0.loggedIn }) == true { model.refresh() }
    }

    private func updateStatus() {
        guard let button = statusItem?.button, let snapshot = model.snapshot else { return }
        let displayedAccounts = snapshot.accounts.count > 2 ? [model.currentDesktopAccount].compactMap { $0 } : snapshot.accounts
        let labels = displayedAccounts.map { account -> String in
            guard account.isReady else { return "—" }
            let usage = snapshot.usage[account.id]
            let windows = [usage?.fiveHour?.current(at: Date()), usage?.sevenDay?.current(at: Date())].compactMap { $0 }
            guard let value = windows.max() else { return "—" }
            let initial = account.label.prefix(1).uppercased()
            return initial + " \(Int(floor(value)))%"
        }
        button.title = labels.isEmpty ? "" : " " + labels.joined(separator: " · ")
        if snapshot.accounts.count > 2 { button.title += " +\(snapshot.accounts.count - 1)" }
        var tooltip = ["Relay · Claude Code"]
        for account in snapshot.accounts {
            let usage = snapshot.usage[account.id]
            let five = usage?.fiveHour?.current(at: Date()).map { "\(Int(floor($0)))%" } ?? "unknown"
            let week = usage?.sevenDay?.current(at: Date()).map { "\(Int(floor($0)))%" } ?? "unknown"
            let used = "5h \(five) · 7d \(week)"
            tooltip.append("\(account.label): \(account.isReady ? used : "Sign-in needed")")
        }
        button.toolTip = tooltip.joined(separator: "\n")
        button.setAccessibilityValue(tooltip.dropFirst().joined(separator: ". "))
    }

    private func openPreferences() {
        if preferences == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 480, height: 520),
                styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
            window.title = "Relay Settings"
            window.contentViewController = NSHostingController(rootView: PreferencesView(model: model))
            window.isReleasedWhenClosed = false
            window.center()
            preferences = window
        }
        NSApp.activate()
        preferences?.makeKeyAndOrderFront(nil)
    }

    private func openPreview() {
        let host = NSHostingView(rootView: PopoverView(model: model))
        host.sizingOptions = [.intrinsicContentSize]
        let size = host.fittingSize
        let window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                              styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = "Relay · Design preview"
        window.contentView = host
        window.center()
        window.makeKeyAndOrderFront(nil)
        previewWindow = window
        NSApp.activate(ignoringOtherApps: true)
        let args = ProcessInfo.processInfo.arguments
        if let index = args.firstIndex(of: "--capture-preview"), index + 1 < args.count {
            let path = args[index + 1]
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                host.layoutSubtreeIfNeeded()
                if let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                    host.cacheDisplay(in: host.bounds, to: bitmap)
                    if let data = bitmap.representation(using: .png, properties: [:]) {
                        try? data.write(to: URL(fileURLWithPath: path))
                    }
                }
                NSApp.terminate(nil)
            }
        }
    }
}
