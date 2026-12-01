import AppKit
import Observation
import RelayHostKit
import UserNotifications

/// Posts the macOS notification for a chat that finished, asks permission the first time one is about to be posted,
/// and opens Claude's chats when one is clicked. A build run bare, from swift run, has no app around it for macOS to
/// notify from, so there it does nothing.
///
/// RELAY_FOR_MAC_NOTIFY_PERMISSION (`undecided`, `allowed` or `denied`) shows Settings as with that permission, for
/// capturing it. It posts nothing then.
@MainActor
@Observable
final class ChatNotifier: NSObject, UNUserNotificationCenterDelegate {
    enum Permission: Equatable {
        /// No app around the build, so no notifications.
        case unavailable
        /// macOS hasn't been asked yet: it will be, with the first notification.
        case undecided
        case allowed
        case denied
    }

    /// Relay doesn't know each chat's own link yet, so a click opens the list of chats.
    static let destination = URL(string: "https://claude.ai/code")!
    static let settingsURL = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension")!

    private(set) var permission: Permission = .undecided
    @ObservationIgnored private let forced: Permission?
    @ObservationIgnored private let center: UNUserNotificationCenter?

    override init() {
        forced = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_NOTIFY_PERMISSION"].flatMap {
            ["undecided": Permission.undecided, "allowed": .allowed, "denied": .denied][$0]
        }
        center = Bundle.main.bundleURL.pathExtension == "app" ? UNUserNotificationCenter.current() : nil
        super.init()
        center?.delegate = self
        permission = forced ?? (center == nil ? .unavailable : .undecided)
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

    /// Posts `notification`, asking for permission first if macOS hasn't been asked. A later one for the same chat
    /// replaces the earlier, and the chat's notifications group together.
    func post(_ notification: ChatNotification) async {
        guard forced == nil, let center else { return }
        await refresh()
        if permission == .undecided {
            let granted = (try? await center.requestAuthorization(options: [.alert])) ?? false
            permission = granted ? .allowed : .denied
        }
        guard permission == .allowed else { return }
        let content = UNMutableNotificationContent()
        content.title = notification.title
        if let subtitle = notification.subtitle { content.subtitle = subtitle }
        content.body = notification.body
        content.threadIdentifier = notification.chat
        try? await center.add(UNNotificationRequest(identifier: notification.chat, content: content, trigger: nil))
    }

    func openSystemSettings() {
        NSWorkspace.shared.open(Self.settingsURL)
    }

    // MARK: UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier else { return }
        await MainActor.run { _ = NSWorkspace.shared.open(Self.destination) }
    }

    /// Relay is a menu bar app that is "in front" whenever its Settings is open: show the banner then too.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list]
    }
}
