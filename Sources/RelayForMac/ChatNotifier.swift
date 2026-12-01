import AppKit
import Observation
import os
import RelayHostKit
import UserNotifications

/// Posts the macOS notification for a chat that finished, once macOS allows them, and asks macOS for them when Allow…
/// is clicked. A click on one opens Claude. A build run bare, from swift run, has no app around it for macOS to notify
/// from, so there it does nothing.
///
/// RELAY_FOR_MAC_NOTIFY_PERMISSION (`undecided`, `asking`, `allowed` or `denied`) shows the panel and Settings as with
/// that permission, `asking` as while macOS asks, for capturing them. It posts and asks nothing then.
@MainActor
@Observable
final class ChatNotifier: NSObject, UNUserNotificationCenterDelegate {
    /// Claude's chats on the web, which a click opens unless Claude opens as the account in use.
    static let destination = URL(string: "https://claude.ai/code")!
    static let settingsURL = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension")!

    private(set) var permission: NotificationPermission = .undecided
    /// macOS is asking, after Allow…, in a notification banner: Allow… waits, so a second click never asks again.
    private(set) var asking = false
    /// Opens Claude as the account in use, as Claude · Relay does, and says whether it did: false while Open Claude
    /// when you switch is off.
    @ObservationIgnored var openClaude: (@MainActor () async -> Bool)?
    @ObservationIgnored private let forced: NotificationPermission?
    @ObservationIgnored private let center: UNUserNotificationCenter?
    /// The permission, the decision and its reason for each chat that finishes, never the chat's words. At notice,
    /// so macOS keeps them for a later `log show`.
    nonisolated private static let log = Logger(subsystem: "com.charles.relayformac", category: "notifications")

    override init() {
        let forcing = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_NOTIFY_PERMISSION"]
        forced = forcing.flatMap {
            ["undecided": NotificationPermission.undecided, "asking": .undecided, "allowed": .allowed,
             "denied": .denied][$0]
        }
        center = Bundle.main.bundleURL.pathExtension == "app" ? UNUserNotificationCenter.current() : nil
        super.init()
        center?.delegate = self
        permission = forced ?? (center == nil ? .unavailable : .undecided)
        asking = forcing == "asking"
        Task { await refresh() }
    }

    /// Reads what macOS has: Charles can change it in System Settings at any time.
    func refresh() async {
        guard forced == nil, let center else { return }
        let status = await center.notificationSettings().authorizationStatus
        permission = switch status {
        case .notDetermined: .undecided
        case .denied: .denied
        default: .allowed
        }
    }

    /// Posts `notification` if macOS allows it, and never asks: a question asked as a chat finishes would come up
    /// with no one there to answer it. A later one for the same chat replaces the earlier, and the chat's
    /// notifications group together.
    func post(_ notification: ChatNotification) async {
        let chat = notification.chat
        guard forced == nil else {
            return Self.log.notice("Skipped chat \(chat, privacy: .public): RELAY_FOR_MAC_NOTIFY_PERMISSION is set")
        }
        await refresh()
        let seen = permission
        let decision = NotificationPost(permission: seen)
        guard decision == .post, let center else {
            if case .skip(let why) = decision {
                Self.log.notice("Permission \(String(describing: seen), privacy: .public). Skipped chat \(chat, privacy: .public): \(why, privacy: .public)")
            }
            return
        }
        let content = UNMutableNotificationContent()
        content.title = notification.title
        if let subtitle = notification.subtitle { content.subtitle = subtitle }
        content.body = notification.body
        content.threadIdentifier = chat
        do {
            try await center.add(UNNotificationRequest(identifier: chat, content: content, trigger: nil))
            Self.log.notice("Permission allowed. Posted chat \(chat, privacy: .public)")
        } catch {
            Self.log.error("Permission allowed. macOS didn't take chat \(chat, privacy: .public): \(error.localizedDescription, privacy: .public)")
        }
    }

    /// Asks macOS for notifications, from Allow…: with Relay in front, its question shows at once, as a notification
    /// banner. Once, until it's answered.
    func requestPermission() async {
        guard forced == nil, let center else { return }
        guard !asking else { return Self.log.notice("Allow… again while macOS is asking: not asked twice") }
        asking = true
        defer { asking = false }
        NSApp.activate()
        Self.log.notice("Asking macOS for notifications")
        do {
            let granted = try await center.requestAuthorization(options: [.alert])
            Self.log.notice("macOS answered: \(granted ? "allowed" : "not allowed", privacy: .public)")
        } catch {
            Self.log.error("macOS didn't ask: \(error.localizedDescription, privacy: .public)")
        }
        await refresh()
    }

    func openSystemSettings() {
        NSWorkspace.shared.open(Self.settingsURL)
    }

    /// Claude as the account in use, through Claude · Relay's way in, while Open Claude when you switch is on;
    /// otherwise Claude's chats on the web.
    private func openClicked() async {
        if let openClaude, await openClaude() {
            return Self.log.notice("Clicked: opened Claude as the account in use")
        }
        NSWorkspace.shared.open(Self.destination)
        Self.log.notice("Clicked: opened \(Self.destination.absoluteString, privacy: .public)")
    }

    // MARK: UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier else { return }
        await openClicked()
    }

    /// Relay is a menu bar app that is "in front" whenever its Settings is open: show the banner then too.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list]
    }
}
