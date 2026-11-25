import AppKit
import RelayHostKit
import UserNotifications

/// Posts a notification for each request that opens while Relay for Mac isn't frontmost,
/// and brings its session forward when you click one.
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    var onOpen: ((String) -> Void)?

    /// Notifications need an app bundle; a bare `swift run` has none.
    private let center: UNUserNotificationCenter? = Bundle.main.bundleIdentifier == nil ? nil : .current()

    override init() {
        super.init()
        center?.delegate = self
    }

    func requestAuthorization() async {
        _ = try? await center?.requestAuthorization(options: [.alert, .sound, .badge])
    }

    func requestOpened(_ request: Request, in store: HostStore) {
        guard let center else { return }
        Task {
            // A replay after a reconnect can open and close a request in one burst: post only what's still open.
            try? await Task.sleep(for: .seconds(1))
            guard !NSApp.isActive, store.requests.contains(where: { $0.id == request.id }) else { return }
            let session = store.session(request.session)
            let content = UNMutableNotificationContent()
            content.title = session?.title ?? session?.project ?? "Claude"
            content.subtitle = RequestText.headline(request)
            content.body = RequestText.detail(request)
            content.sound = .default
            content.userInfo = ["session": request.session]
            try? await center.add(UNNotificationRequest(identifier: request.id, content: content, trigger: nil))
        }
    }

    func requestClosed(_ id: String) {
        center?.removeDeliveredNotifications(withIdentifiers: [id])
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
        let session = response.notification.request.content.userInfo["session"] as? String
        await MainActor.run {
            NSApp.activate()
            if let session { onOpen?(session) }
        }
    }
}

/// How a request reads, in its card and in its notification.
enum RequestText {
    static func headline(_ request: Request) -> String {
        switch request.kind {
        case .question: "Claude has a question"
        case .plan: "Claude has a plan for you to review"
        default: action(request)
        }
    }

    /// "Claude wants to run", for a permission.
    static func action(_ request: Request) -> String {
        switch request.tool {
        case "Bash": "Claude wants to run"
        case "Edit", "MultiEdit", "NotebookEdit": "Claude wants to edit"
        case "Write": "Claude wants to write"
        case "Read": "Claude wants to read"
        case "WebFetch": "Claude wants to fetch"
        case let tool?: "Claude wants to use \(tool)"
        case nil: "Claude wants permission"
        }
    }

    /// What a session in the sidebar's Needs you section is waiting for: "Wants to run git push".
    static func need(_ request: Request, in cwd: String) -> String {
        switch request.kind {
        case .question: request.questions.first?.question ?? "Has a question"
        case .plan: "Has a plan for you to review"
        default: action(request).replacingOccurrences(of: "Claude wants", with: "Wants") + " "
            + PathText.shorten(request.subject, in: cwd)
        }
    }

    static func detail(_ request: Request) -> String {
        switch request.kind {
        case .question: request.questions.map(\.question).joined(separator: "\n")
        case .plan: request.planMarkdown?.split(separator: "\n").first.map(String.init) ?? ""
        default: subject(request)
        }
    }

    /// The part of a tool's input that says what it will do: the command, the file or the address.
    static func subject(_ request: Request) -> String {
        request.subject
    }
}
