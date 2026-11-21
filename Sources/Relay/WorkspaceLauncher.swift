import AppKit
import OSLog
import RelayCore

/// Stay resident so launchers that only activate an existing app still route each press.
@MainActor
final class WorkspaceLauncher: NSObject, NSApplicationDelegate {
    private var forwarding = false
    private var scheduled = false

    func applicationDidFinishLaunching(_ notification: Notification) { scheduleForward() }
    func applicationDidBecomeActive(_ notification: Notification) { scheduleForward() }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        scheduleForward()
        return true
    }

    private func scheduleForward() {
        guard !scheduled, !forwarding else { return }
        scheduled = true
        let started = ContinuousClock.now
        // Launch, activation and reopen events can arrive in the same run loop.
        Task { @MainActor [weak self] in
            guard let self else { return }
            scheduled = false
            await forward(started: started)
        }
    }

    private func forward(started: ContinuousClock.Instant) async {
        guard !forwarding else { return }
        forwarding = true
        defer { forwarding = false }
        var result = WorkspaceLaunch.open(source: "helper", started: started)
        for _ in 0..<4 {
            guard case .waiting = result else { break }
            // Routine engine refreshes briefly take the same journal lock.
            // Yield a few frames before paying the cold forwarding cost.
            try? await Task.sleep(for: .milliseconds(10))
            result = WorkspaceLaunch.open(source: "helper", started: started)
        }
        if case .focused = result { return }
        let relay = Bundle.main.bundleURL.deletingLastPathComponent().appending(path: "Claude Relay.app")
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = false
        do {
            _ = try await NSWorkspace.shared.open([URL(string: "claude-relay://open")!], withApplicationAt: relay,
                                                 configuration: configuration)
            WorkspaceLaunch.logForward(started: started, failed: false)
        } catch {
            WorkspaceLaunch.logForward(started: started, failed: true)
            let alert = NSAlert()
            alert.messageText = "Claude Workspace couldn't open Relay"
            alert.informativeText = "Keep Claude Workspace and Claude Relay together in your Applications folder."
            alert.runModal()
        }
    }
}

@MainActor
enum WorkspaceLaunch {
    enum Result { case focused(String), waiting, fallback }
    private static let logger = Logger(subsystem: "com.charles.clauderelay", category: "WorkspaceLaunch")
    private static var measurements: [UUID: FocusMeasurement] = [:]

    static func open(directory: URL = WorkspaceLaunchRouter.defaultDirectory, source: String,
                     started: ContinuousClock.Instant = .now) -> Result {
        WorkspaceLaunchRouter(directory: directory).withDecision { decision in
            switch decision {
            case .waiting: return .waiting
            case .fallback: return .fallback
            case .focus(let target):
                guard let app = application(for: target) else { return .fallback }
                let measurement = FocusMeasurement(pid: target.pid, launched: app.launchDate, started: started, source: source)
                measurements[measurement.id] = measurement
                measurement.observe()
                guard app.activate(options: []) else {
                    measurement.finish(confirmed: false)
                    return .fallback
                }
                measurement.requested()
                return .focused(target.accountID)
            }
        }
    }

    /// Bundle IDs are shared by the vendor's app copies; path and runtime
    /// namespaces must agree before using a cached process identifier.
    static func application(for target: WorkspaceLaunchTarget) -> NSRunningApplication? {
        guard let app = NSRunningApplication(processIdentifier: target.pid), !app.isTerminated,
              app.bundleIdentifier == "com.anthropic.claudefordesktop",
              let executable = app.executableURL?.resolvingSymlinksInPath(),
              executable == URL(fileURLWithPath: target.executablePath).resolvingSymlinksInPath(),
              app.bundleURL?.resolvingSymlinksInPath() == executable.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent(),
              let context = WorkspaceProcessContext.read(pid: target.pid), target.matches(context) else { return nil }
        return app
    }

    static func logForward(started: ContinuousClock.Instant, failed: Bool) {
        logger.notice("source=helper route=forwarded failed=\(failed) route_ms=\(milliseconds(since: started), format: .fixed(precision: 2))")
    }

    static func measureCold(pid: Int32, started: ContinuousClock.Instant) {
        let measurement = FocusMeasurement(pid: pid, launched: NSRunningApplication(processIdentifier: pid)?.launchDate,
            started: started, source: "relay-cold")
        measurements[measurement.id] = measurement
        measurement.observe()
        measurement.requested()
    }

    private static func milliseconds(since started: ContinuousClock.Instant) -> Double {
        let components = started.duration(to: .now).components
        return Double(components.seconds) * 1_000 + Double(components.attoseconds) / 1_000_000_000_000_000
    }

    private final class FocusMeasurement {
        let id = UUID()
        let pid: Int32
        let launched: Date?
        let started: ContinuousClock.Instant
        let source: String
        private var observer: NSObjectProtocol?
        private var timeout: Task<Void, Never>?

        init(pid: Int32, launched: Date?, started: ContinuousClock.Instant, source: String) {
            self.pid = pid
            self.launched = launched
            self.started = started
            self.source = source
        }

        func observe() {
            observer = NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didActivateApplicationNotification,
                object: nil, queue: .main) { [weak self] notification in
                let activatedPID = (notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)?.processIdentifier
                Task { @MainActor [weak self] in
                    guard let self, activatedPID == pid,
                          NSRunningApplication(processIdentifier: pid)?.launchDate == launched else { return }
                    finish(confirmed: true)
                }
            }
            timeout = Task { @MainActor [weak self] in
                try? await Task.sleep(for: .seconds(2))
                guard !Task.isCancelled else { return }
                self?.finish(confirmed: false)
            }
        }

        func requested() {
            logger.notice("request=\(self.id.uuidString, privacy: .public) source=\(self.source, privacy: .public) route=activated route_ms=\(milliseconds(since: self.started), format: .fixed(precision: 2)) pid=\(self.pid)")
            if NSWorkspace.shared.frontmostApplication?.processIdentifier == pid {
                finish(confirmed: true)
            }
        }

        func finish(confirmed: Bool) {
            guard measurements.removeValue(forKey: id) != nil else { return }
            if let observer { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
            timeout?.cancel()
            observer = nil
            timeout = nil
            logger.notice("request=\(self.id.uuidString, privacy: .public) source=\(self.source, privacy: .public) confirmed=\(confirmed) focus_ms=\(milliseconds(since: self.started), format: .fixed(precision: 2)) pid=\(self.pid)")
        }
    }
}
