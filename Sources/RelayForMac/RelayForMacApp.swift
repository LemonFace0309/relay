import AppKit
import RelayHostKit
import SwiftUI

@main
struct RelayForMacApp: App {
    @State private var model = AppModel()

    init() {
        DevelopmentSnapshots.startIfRequested()
        DevelopmentRun.quitWhenDue()
    }

    var body: some Scene {
        MenuBarExtra("Relay", systemImage: "macmini") {
            AccountsPanel(model: model)
        }
        .menuBarExtraStyle(.window)

        // Setting Relay up: on a first launch it opens by itself (relay://setup on macOS 14), and a relay://pair
        // link opens it at pairing.
        Window("Set Up Relay", id: PanelWindow.setup) {
            SetupWindow(model: model)
                .onAppear { RelayEnvironment.applyAppearance() }
        }
        .utilityWindow(opensAtLaunch: model.needsSetup || SetupTour.requested)
        .handlesExternalEvents(matching: ["pair", "setup"])

        Window("Add an account", id: PanelWindow.addAccount) {
            HostWindow(model: model) { AddPlanView(store: $0) }
        }
        .utilityWindow()

        WindowGroup("Sign in again", id: PanelWindow.signIn, for: String.self) { $plan in
            HostWindow(model: model) { AddPlanView(store: $0, again: plan) }
        }
        .utilityWindow()

        Window("Host checks", id: PanelWindow.checks) {
            HostWindow(model: model) { HostChecksView(store: $0) }
        }
        .utilityWindow()

        // A window of its own rather than SwiftUI's Settings scene, so it has a sidebar, no tabs and no title bar, as
        // setup has. The panel's gear menu opens it, with ⌘, there.
        Window("Settings", id: PanelWindow.settings) {
            SettingsWindow(model: model)
        }
        .utilityWindow()
    }
}

extension Scene {
    /// A small window for one task, opened from the panel: centred and sized to what it shows.
    func utilityWindow(opensAtLaunch: Bool = false) -> some Scene {
        let window = windowStyle(.hiddenTitleBar).windowResizability(.contentSize).defaultPosition(.center)
        if #available(macOS 15, *) {
            return window.restorationBehavior(.disabled).defaultLaunchBehavior(opensAtLaunch ? .presented : .suppressed)
        } else {
            return window
        }
    }
}

/// A window about the Mac the panel follows. It closes if that Mac is forgotten while it's open.
private struct HostWindow<Content: View>: View {
    let model: AppModel
    @ViewBuilder let content: (HostStore) -> Content
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        if let store = model.store {
            content(store)
        } else {
            Color.clear.frame(width: 1, height: 1).onAppear { dismiss() }
        }
    }
}

extension DevelopmentRun {
    /// Quits a development run once its time is up (`lifetime`), saying so on standard error.
    static func quitWhenDue() {
        // An app, as the login item tells one from a build run bare (MainAppLoginItem).
        let isApp = Bundle.main.bundleURL.pathExtension == "app"
        guard let lifetime = lifetime(environment: ProcessInfo.processInfo.environment, isApp: isApp) else { return }
        Task {
            // On the continuous clock, which counts the time the Mac sleeps too.
            do { try await Task.sleep(for: .seconds(lifetime)) } catch { return }
            let line = "Relay for Mac: a development run quits after \(Int(lifetime)) s; RELAY_FOR_MAC_QUIT_AFTER=0 keeps it\n"
            FileHandle.standardError.write(Data(line.utf8))
            NSApp.terminate(nil)
        }
    }
}
