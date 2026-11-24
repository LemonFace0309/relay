import AppKit
import Combine
import Foundation
import OSLog
import RelayCore

@MainActor
final class AppModel: ObservableObject {
    private static let handoffLogger = Logger(subsystem: "com.charles.clauderelay", category: "Handoff")
    @Published var snapshot: Snapshot? { didSet { onSnapshot?() } }
    @Published var error: String?
    @Published var toast: String?
    /// Why Switch at usage limit is holding off, shown quietly under the Moves line.
    @Published var holdReason: String?
    /// What the last switch paused or left behind, and why.
    @Published var notice: String?
    /// The engine's reason the last automatic attempt waited, shown until the source is no longer limited.
    private var automaticWait: String?
    @Published var isBusy = false
    @Published var isRefreshing = false
    @Published var handoffStatus: String?
    @Published private(set) var activeAccountID = "default" { didSet { onSnapshot?() } }
    @Published var now = Date()
    let isPreview: Bool
    let bridge: Bridge
    let desktopAccess = DesktopAccess()
    let engine: URL
    var onSnapshot: (() -> Void)?
    var closePopover: (() -> Void)?
    var showPreferences: (() -> Void)?
    var showPanel: (() -> Void)?
    private var monitor: Task<Void, Never>?
    private var activationObserver: AnyCancellable?
    private var automaticFailures = 0
    private enum HandoffOutcome { case moved, waiting, failed }
    private var desktopCheck = 0
    private var handoffInProgress = false
    private var lastAutomaticAttempt: Date = .distantPast
    private var initialized = false
    private var openQueue = AppOpenQueue()
    private var rejectedDestinations: [String: Date] = [:]
    private var launchInProgress = false
    private var workspaceOpenRetry: Task<Void, Never>?
    private var workspaceOpenStarted: ContinuousClock.Instant?

    init(preview: String? = nil) {
        isPreview = preview != nil
        engine = Bundle.main.resourceURL!.appending(path: "Engine/relay.py")
        bridge = Bridge(engine: engine)
        if let preview {
            snapshot = Self.sample(preview)
            if preview == "switching" {
                isBusy = true
                handoffStatus = "Moving to Studio…"
            } else if preview == "failed" {
                error = "Studio didn’t open the conversation. Try switching again; your original is still in Personal."
            }
        } else {
            activationObserver = NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didActivateApplicationNotification)
                .sink { [weak self] notification in
                    guard let app = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else { return }
                    let pid = app.processIdentifier
                    Task { @MainActor [weak self] in
                        guard let self, let account = self.snapshot?.accounts.first(where: { $0.desktopPid == pid }) else { return }
                        if !self.handoffInProgress {
                            self.activeAccountID = account.id
                            if !self.launchInProgress { await self.rememberForeground(account) }
                        }
                    }
                }
            monitor = Task { [weak self] in
                guard let self else { return }
                await perform("initialize")
                activeAccountID = snapshot?.workspace?.accountId ?? snapshot?.preferredAccountId ?? "default"
                if let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier,
                   let account = snapshot?.accounts.first(where: { $0.desktopPid == pid }) {
                    activeAccountID = account.id
                }
                initialized = true
                drainWorkspaceOpen()
                while !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(3))
                    guard !Task.isCancelled else { return }
                    now = Date()
                    if !isBusy, let path = snapshot?.root {
                        do { snapshot = try await bridge.loadLocal(directory: URL(fileURLWithPath: path)) }
                        catch { self.error = "Relay couldn’t read its local state. Choose Refresh to try again." }
                    }
                    desktopCheck += 1
                    if desktopCheck.isMultiple(of: 2), !isBusy { await observeDesktop() }
                    drainWorkspaceOpen()
                }
            }
        }
    }

    func perform(_ action: String, values: [String: Any] = [:]) async {
        guard !isBusy, !isPreview else { return }
        isBusy = true
        error = nil
        defer { isBusy = false; drainWorkspaceOpen() }
        do {
            let data = try JSONSerialization.data(withJSONObject: values)
            let result = try await bridge.request(action == "install-cli" ? action : "desktop-" + action, payload: data)
            if action != "install-cli" { snapshot = result }
            else { showToast("Installed. Type relay in a new terminal.") }
        } catch { self.error = error.localizedDescription }
    }

    func refresh() {
        guard !isRefreshing, !isBusy, !isPreview else { return }
        Task {
            isRefreshing = true
            error = nil
            defer { isRefreshing = false; drainWorkspaceOpen() }
            if snapshot == nil { await perform("initialize") }
            else {
                do { snapshot = try await bridge.request("desktop-refresh"); await observeDesktop() }
                catch { self.error = error.localizedDescription }
            }
        }
    }
    func select(_ account: Account) {
        Task {
            await perform("select", values: ["id": account.id])
        }
    }
    func automatic(_ enabled: Bool) {
        automaticFailures = 0
        rejectedDestinations = [:]
        Task { await perform("automatic", values: ["enabled": enabled]) }
    }

    func syncSharedTools(from accountID: String) {
        Task {
            await perform("shared-tools", values: ["sourceAccountId": accountID])
            if error == nil { showToast("Tools synced across your accounts") }
        }
    }

    func setSharedTool(_ tool: SharedTool, enabled: Bool) {
        Task { await perform("shared-tool-enabled", values: ["id": tool.id, "enabled": enabled]) }
    }

    func remove(_ account: Account) {
        let alert = NSAlert()
        alert.messageText = "Remove \(account.label) from Relay?"
        alert.informativeText = "Its Claude sign-in and saved conversations will stay on your Mac."
        alert.addButton(withTitle: "Remove")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            Task { await perform("remove", values: ["id": account.id]) }
        }
    }

    func addAccount() {
        Task {
            await perform("add", values: ["label": "Account \((snapshot?.accounts.count ?? 0) + 1)"])
            if let id = snapshot?.createdAccountId { launchLogin(id) }
        }
    }

    func rename(_ account: Account) {
        let alert = NSAlert()
        alert.messageText = "Name this account"
        alert.informativeText = "Choose a name you’ll recognize in the menu bar."
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        let input = NSTextField(string: account.label)
        input.frame = NSRect(x: 0, y: 0, width: 260, height: 24)
        alert.accessoryView = input
        alert.window.initialFirstResponder = input
        NSApp.activate()
        if alert.runModal() == .alertFirstButtonReturn {
            Task { await perform("rename", values: ["id": account.id, "label": input.stringValue]) }
        }
    }

    func installCommand() {
        Task {
            await perform("install-cli")
            if snapshot?.installedCommand != nil { showToast("Installed. Type relay in a new terminal.") }
        }
    }

    func showToast(_ message: String) {
        toast = message
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
            userInfo: [.announcement: message, .priority: NSAccessibilityPriorityLevel.medium.rawValue])
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(5))
            if self?.toast == message { self?.toast = nil }
        }
    }

    func launchLogin(_ id: String) {
        guard !isPreview, !isBusy, !handoffInProgress else { return }
        Task {
            await perform("open", values: ["id": id])
            if let pid = snapshot?.accounts.first(where: { $0.id == id })?.desktopPid {
                closePopover?()
                NSRunningApplication(processIdentifier: pid)?.activate(options: [])
                activeAccountID = id
            }
        }
    }

    func requestWorkspaceOpen() {
        guard !isPreview else { return }
        if workspaceOpenStarted == nil { workspaceOpenStarted = .now }
        openQueue.request()
        if snapshot?.handoff?.phase == "preparing", !handoffInProgress { showPanel?() }
        drainWorkspaceOpen()
    }

    private func drainWorkspaceOpen() {
        guard openQueue.takeIfReady(initialized: initialized, busy: isBusy || isRefreshing,
                                   moving: handoffInProgress) else { return }
        let started = workspaceOpenStarted ?? .now
        let directory = snapshot.map { URL(fileURLWithPath: $0.root) } ?? WorkspaceLaunchRouter.defaultDirectory
        switch WorkspaceLaunch.open(directory: directory, source: "relay-warm", started: started) {
        case .focused(let id):
            workspaceOpenStarted = nil
            closePopover?()
            activeAccountID = id
            return
        case .waiting:
            queueWorkspaceOpenRetry()
            return
        case .fallback:
            if snapshot?.handoff?.phase == "preparing" {
                queueWorkspaceOpenRetry()
                return
            }
        }
        isBusy = true
        Task {
            defer { launchInProgress = false; isBusy = false; drainWorkspaceOpen() }
            do {
                launchInProgress = true
                if let account = currentDesktopAccount, account.desktopPid != nil {
                    await rememberForeground(account)
                }
                let result = try await bridge.request("desktop-workspace-open")
                snapshot = result
                guard let id = result.launchAccountId,
                      let account = result.accounts.first(where: { $0.id == id }), let pid = account.desktopPid,
                      NSRunningApplication(processIdentifier: pid) != nil else {
                    throw BridgeError.message("Claude is still opening. Try your shortcut again in a moment.")
                }
                if result.launchSessionId != nil {
                    if result.launchNeedsReady == true {
                        var ready = false
                        let deadline = ContinuousClock.now.advanced(by: .seconds(20))
                        while ContinuousClock.now < deadline {
                            let reading = await desktopAccess.observe([account]).first
                            if reading?.signedIn == true, let hasDraft = reading?.hasDraft {
                                guard !hasDraft else {
                                    throw BridgeError.message("Claude has an unsent draft. Open that account in Relay to keep the draft intact.")
                                }
                                ready = true
                                break
                            }
                            try await Task.sleep(for: .milliseconds(300))
                        }
                        guard ready else { throw BridgeError.message("Claude is still restoring its window. Your conversation remains saved.") }
                    }
                }
                try WorkspaceLaunchRouter(directory: URL(fileURLWithPath: result.root)).withDecision(restoringAccountID: id) { decision in
                    if decision == .waiting { queueWorkspaceOpenRetry(); return }
                    guard case .focus(let target) = decision, target.accountID == id, target.pid == pid,
                          let app = WorkspaceLaunch.application(for: target) else {
                        throw BridgeError.message("Claude’s account or app instance changed while opening. Try your shortcut again.")
                    }
                    if let session = result.launchSessionId {
                        guard UUID(uuidString: session) == target.workspaceSessionID.flatMap(UUID.init(uuidString:)) else {
                            throw BridgeError.message("The selected conversation changed while Claude was opening. Try your shortcut again.")
                        }
                        try DesktopAccess.open(URL(string: "claude://resume?session=" + session)!, in: pid)
                    }
                    closePopover?()
                    activeAccountID = id
                    app.activate(options: [])
                    WorkspaceLaunch.measureCold(pid: pid, started: started)
                    workspaceOpenStarted = nil
                }
            } catch {
                workspaceOpenStarted = nil
                self.error = error.localizedDescription
                showPanel?()
            }
        }
    }

    private func queueWorkspaceOpenRetry() {
        openQueue.request()
        guard workspaceOpenRetry == nil else { return }
        workspaceOpenRetry = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .milliseconds(100))
            guard let self, !Task.isCancelled else { return }
            workspaceOpenRetry = nil
            drainWorkspaceOpen()
        }
    }

    /// Read every usage window from the destination's Usage dialog while a switch has that window in front
    /// and nothing is being typed there. Its Usage button shows only one window.
    private func readUsage(_ account: Account) async {
        let lastRead = snapshot?.usage[account.id]?.dialog?.values.compactMap(\.observedAt).max()
        guard let reading = await desktopAccess.readUsageDialog(account, lastRead: lastRead) else { return }
        try? await post([reading])
    }

    private func rememberForeground(_ account: Account) async {
        guard DesktopAccess.isTrusted, !handoffInProgress else { return }
        let observations = await desktopAccess.observe([account])
        guard activeAccountID == account.id, !handoffInProgress else { return }
        try? await post(observations, foreground: account.id)
    }

    /// Hands what Relay read from Claude's windows to the engine and keeps the snapshot it returns.
    private func post(_ observations: [DesktopObservation], foreground: String? = nil) async throws {
        struct Payload: Encodable { let accessibilityEnabled: Bool; let profiles: [DesktopObservation]; let activeAccountId: String? }
        let data = try JSONEncoder().encode(Payload(accessibilityEnabled: true, profiles: observations, activeAccountId: foreground))
        snapshot = try await bridge.request("desktop-observe", payload: data)
    }

    func reloadHistory(_ account: Account) {
        guard !isPreview, !isBusy, !handoffInProgress else { return }
        Task {
            isBusy = true
            error = nil
            defer { isBusy = false }
            do {
                closePopover?()
                guard let reopened = try await relaunch(account, resume: true), let pid = reopened.desktopPid else { return }
                NSRunningApplication(processIdentifier: pid)?.activate(options: [])
                activeAccountID = account.id
                showToast("Reopening Claude…")
            } catch { self.error = error.localizedDescription }
        }
    }

    /// Quit one Claude app through its normal Quit flow and open it again, so it lists the
    /// shared history Relay synced while it ran. Claude's own active-work prompt stays in
    /// charge; Relay never force-quits. With `resume`, the conversation that was open returns.
    private func relaunch(_ account: Account, resume: Bool) async throws -> Account? {
        snapshot = try await bridge.request("desktop-refresh")
        let current = snapshot?.accounts.first(where: { $0.id == account.id })
        let resumeID = resume ? current?.historyResumeSessionId : nil
        if let current {
            guard try await quitClaude(current) else {
                throw BridgeError.waiting("Claude in \(account.label) is asking before it quits. Answer it, then try again.")
            }
        }
        let payload = try JSONSerialization.data(withJSONObject: ["id": account.id])
        snapshot = try await bridge.request("desktop-open", payload: payload)
        guard let reopened = snapshot?.accounts.first(where: { $0.id == account.id }), let pid = reopened.desktopPid else { return nil }
        guard let resumeID else { return try await waitUntilSignedIn(reopened) ? reopened : nil }
        // A process can receive Apple Events before Claude has a main window to route a URI into.
        var ready = false
        let deadline = ContinuousClock.now.advanced(by: .seconds(20))
        while ContinuousClock.now < deadline {
            let observed = await desktopAccess.observe([reopened]).first
            if observed?.signedIn == true, observed?.hasDraft != nil { ready = true; break }
            try await Task.sleep(for: .milliseconds(500))
        }
        guard ready else { throw BridgeError.message("Claude is still loading. Your saved conversation is available in its sidebar.") }
        try DesktopAccess.open(URL(string: "claude://resume?session=" + resumeID)!, in: pid)
        return reopened
    }

    /// Wait until a Claude window shows a signed-in Code tab.
    private func waitUntilSignedIn(_ account: Account) async throws -> Bool {
        for _ in 0..<60 {
            if await desktopAccess.observe([account]).first?.signedIn == true { return true }
            try await Task.sleep(for: .milliseconds(333))
        }
        return false
    }

    func chooseProject() {
        requestWorkspaceOpen()
    }

    func resume(_ run: SessionRun) {
        guard let id = run.sessionId, !isPreview else { return }
        guard !run.isActive else { showToast("This conversation is already open in its terminal."); return }
        openTerminal(["run", "--cwd", run.cwd, "--resume", id])
    }

    var desktopPermissionNeeded: Bool {
        isPreview ? snapshot?.desktop?.accessibilityEnabled == false : !DesktopAccess.isTrusted
    }
    var desktopVerified: Bool { snapshot?.desktop?.handoffVerified == true }
    var currentDesktopAccount: Account? {
        snapshot?.accounts.first(where: { $0.id == activeAccountID }) ??
            snapshot?.accounts.first(where: { $0.id == snapshot?.preferredAccountId }) ?? snapshot?.accounts.first
    }
    var nextDesktopAccount: Account? {
        guard let snapshot else { return nil }
        return AccountRouting.destination(accounts: snapshot.accounts, usage: snapshot.usage,
            source: currentDesktopAccount?.id, preferred: snapshot.preferredAccountId, at: now)
    }

    private var automaticDestination: Account? {
        guard let snapshot else { return nil }
        let excluded = Set(rejectedDestinations.filter { $0.value > Date() }.keys)
        return AccountRouting.destination(accounts: snapshot.accounts, usage: snapshot.usage,
            source: currentDesktopAccount?.id, preferred: snapshot.preferredAccountId, excluded: excluded, at: Date())
    }

    func enableDesktopAccess() {
        guard !isPreview else { return }
        DesktopAccess.requestPermission()
        Task { await perform("configure") }
    }

    private func observeDesktop() async {
        guard !isPreview, let accounts = snapshot?.accounts else { return }
        if let front = NSWorkspace.shared.frontmostApplication,
           let account = accounts.first(where: { $0.desktopPid == front.processIdentifier }) {
            if !handoffInProgress { activeAccountID = account.id }
        }
        guard DesktopAccess.isTrusted else {
            if let result = try? await bridge.request("desktop-refresh") { snapshot = result }
            holdReason = nil
            return
        }
        let observations = await desktopAccess.observe(accounts)
        let front = NSWorkspace.shared.frontmostApplication?.processIdentifier
        let focused = handoffInProgress ? nil : accounts.first(where: { $0.desktopPid == front })?.id
        do { try await post(observations, foreground: focused) } catch { self.error = error.localizedDescription }
        if let snapshot, snapshot.automaticSwitching, desktopVerified, automaticDestination != nil,
           let source = currentDesktopAccount, snapshot.usage[source.id]?.isLimited(at: Date()) == true {
            holdReason = SwitchHold.reason(source: source) ?? automaticWait.map(SwitchHold.waiting)
        } else {
            holdReason = nil
            automaticWait = nil
        }
        guard let snapshot, snapshot.automaticSwitching, desktopVerified, !handoffInProgress,
              Date().timeIntervalSince(lastAutomaticAttempt) > 30,
              let source = currentDesktopAccount,
              source.selectedSessionId != nil, source.unsentDraft != true,
              snapshot.usage[source.id]?.isLimited(at: Date()) == true,
              snapshot.usage[source.id]?.isStale(at: Date()) == false,
              let target = automaticDestination,
              snapshot.usage[target.id]?.isLimited(at: Date()) != true else { return }
        let frontID = NSWorkspace.shared.frontmostApplication?.bundleIdentifier
        guard frontID == "com.anthropic.claudefordesktop" || frontID == "com.charles.clauderelay" else { return }
        lastAutomaticAttempt = Date()
        switch await handoff(from: source, to: target, automatic: true) {
        case .moved: automaticFailures = 0; rejectedDestinations = [:]; automaticWait = nil
        case .waiting: break
        case .failed:
            automaticFailures += 1
            rejectedDestinations[target.id] = Date().addingTimeInterval(120)
            if automaticFailures >= max(2, snapshot.accounts.count - 1) {
                let reason = error ?? "The switch didn’t finish."
                // "paused" lets the engine turn it back on after the next successful move.
                await perform("automatic", values: ["enabled": false, "paused": true])
                error = reason + "\nAutomatic switching is paused. It turns back on after your next successful switch to an account with usage left."
            }
        }
    }

    func firstDesktopHandoff() {
        guard !isPreview else { return }
        guard let source = currentDesktopAccount, let target = nextDesktopAccount else {
            error = "Sign in to both accounts first."
            return
        }
        Task { _ = await handoff(from: source, to: target) }
    }

    /// The account menu's Switch here: the same switch, to that account.
    func switchAccounts(to target: Account) {
        guard !isPreview, let source = currentDesktopAccount, source.id != target.id else { return }
        Task { _ = await handoff(from: source, to: target) }
    }

    /// Swap subscriptions: move every conversation the old account runs, replies in progress included, quit
    /// that account's Claude app, then open the new one with the conversation that was on screen.
    /// Charles, 24 Nov 2026: "Literally pause an active conversations and move EVERYTHING to the other subscription."
    /// Only one Claude app runs afterwards ("let's do the cleaner fix"): an app left open in the background
    /// warms copies of conversations that moved, and a copy re-saves what it loaded when it closes.
    private func handoff(from source: Account, to target: Account, automatic: Bool = false) async -> HandoffOutcome {
        guard !handoffInProgress, !isBusy else { return .waiting }
        // Every entry point (button, account menu, automatic) stops here when this switch involves an
        // unchecked Claude build; the panel's notice says why.
        if let snapshot, HandoffGate.blockedByUnvalidatedClaude(snapshot, source: source.id, target: target.id) {
            return .waiting
        }
        if automatic, snapshot?.usage[target.id]?.isLimited(at: Date()) == true { return .waiting }
        handoffInProgress = true
        error = nil
        notice = nil
        defer {
            handoffInProgress = false
            isBusy = false
            handoffStatus = nil
            drainWorkspaceOpen()
        }
        do {
            guard DesktopAccess.isTrusted else { throw BridgeError.message("Allow desktop access before switching accounts.") }
            if snapshot?.desktop?.integrationInstalled != true { await perform("configure") }
            isBusy = true
            handoffStatus = "Moving everything to \(target.label)…"
            // The conversation on screen now is the one the new account opens.
            try await post(await desktopAccess.observe([source]))
            let source = snapshot?.accounts.first(where: { $0.id == source.id }) ?? source
            let pair = try JSONSerialization.data(withJSONObject: ["source": source.id, "target": target.id])
            snapshot = try await bridge.request("desktop-switch", payload: pair)
            let switched = snapshot?.switched
            // Everything has moved. What follows closes the old app and opens the new one; a problem there
            // names what to do by hand and never undoes the switch.
            activeAccountID = target.id
            automaticFailures = 0
            rejectedDestinations = [:]
            // The old app closes before the new one opens: once it has, nothing can save over what the new
            // account goes on to write. It stays in front until then, and its copies close without saving.
            handoffStatus = "Closing Claude in \(source.label)…"
            let closed = (try? await quitClaude(snapshot?.accounts.first(where: { $0.id == source.id }) ?? source)) ?? false
            handoffStatus = "Opening \(target.label)…"
            var reopenIssue: String?
            switch await openTarget(target, title: source.selectedTitle) {
            case .success(let (destination, pid)):
                // Only the conversation this switch moved: the journal can still name one from an earlier switch.
                if let opened = switched?.opened, let journal = snapshot?.handoff, journal.id == opened {
                    do {
                        try await openMoved(journal, in: destination, pid: pid, label: target.label, title: source.selectedTitle)
                    } catch let issue as ReopenIssue {
                        reopenIssue = issue.message
                    } catch {
                        Self.handoffLogger.error("opening the moved conversation failed: \(error.localizedDescription, privacy: .public)")
                        reopenIssue = SwitchResult.reopenFailed(target: target.label, title: source.selectedTitle)
                    }
                    await readUsage(destination)
                    if let verified = try? await bridge.request("desktop-verified") { snapshot = verified }
                } else {
                    _ = NSRunningApplication(processIdentifier: pid)?.activate(options: [])
                }
            case .failure(let issue):
                reopenIssue = issue.message
            }
            showToast(switched?.toast(target: target.label) ?? "Now in \(target.label)")
            let later = snapshot?.accounts.first(where: { $0.id == target.id })?.historyPendingReload == true
                ? "\(target.label) lists newer conversations after it reloads: choose Reload shared history… in its ··· menu." : nil
            let lines = [closed ? nil : SwitchResult.sourceStillOpen(source: source.label, target: target.label),
                         reopenIssue, switched?.pausedNotice, switched?.keptNotice(source: source.label), later].compactMap { $0 }
            notice = lines.isEmpty ? nil : lines.joined(separator: "\n")
            return .moved
        } catch {
            if let current = try? await bridge.request("desktop-snapshot") { snapshot = current }
            if case BridgeError.waiting = error {
                if automatic { automaticWait = error.localizedDescription } else { self.error = error.localizedDescription }
                return .waiting
            }
            self.error = error.localizedDescription
            return .failed
        }
    }

    /// Quit one account's Claude app through its normal Quit, once the engine has closed the copies it holds of
    /// other accounts' conversations without letting them save. True once its process has exited, or when it
    /// wasn't running. False when it's still running 30 s later (its quit prompt is up, or an installed app keeps
    /// it up out of sight), or when more than one Claude uses its profile. Throws, and doesn't quit it, when the
    /// copies couldn't be closed.
    private func quitClaude(_ account: Account) async throws -> Bool {
        let running = await desktopAccess.applications(of: account)
        guard !running.isEmpty else { return true }
        guard running.count == 1, let app = NSRunningApplication(processIdentifier: running[0]) else {
            Self.handoffLogger.error("quit \(account.label, privacy: .public): \(running.count) Claude apps use its profile")
            return false
        }
        let payload = try JSONSerialization.data(withJSONObject: ["id": account.id])
        snapshot = try await bridge.request("desktop-close-copies", payload: payload)
        let clock = ContinuousClock()
        let asked = clock.now
        // Claude cancels the first request and quits by itself once it has cleaned up, so terminate() can answer
        // false for a quit that goes ahead: only the process exiting counts.
        let accepted = app.terminate()
        let exited = await ProcessExit.wait(pid: app.processIdentifier, timeout: .seconds(30))
        let waited = String(describing: asked.duration(to: clock.now))
        Self.handoffLogger.notice("quit \(account.label, privacy: .public): terminate() \(accepted), exited \(exited) after \(waited, privacy: .public)")
        return exited
    }

    /// The target's Claude app, signed in. Closed, it launches fresh and lists every conversation. Already
    /// running with an older list, it reloads when nothing runs in it. Fails with what to tell you.
    private func openTarget(_ target: Account, title: String?) async -> Result<(Account, Int32), ReopenIssue> {
        let unopened = ReopenIssue(message: SwitchResult.reopenFailed(target: target.label, title: title))
        do {
            let opening = try JSONSerialization.data(withJSONObject: ["id": target.id])
            snapshot = try await bridge.request("desktop-open", payload: opening)
            guard var destination = snapshot?.accounts.first(where: { $0.id == target.id }) else { return .failure(unopened) }
            if destination.historyPendingReload == true {
                // It would import the moved conversation, and Claude's import drops the effort and turns Bypass
                // into Accept edits. After a reload it opens Relay's copy, which keeps them.
                let check = try JSONSerialization.data(withJSONObject: ["id": target.id])
                if (try await bridge.request("desktop-reload-blockers", payload: check).reloadBlockers ?? []).isEmpty {
                    handoffStatus = "Loading newer conversations in \(target.label)…"
                    do {
                        if let reopened = try await relaunch(destination, resume: false) { destination = reopened }
                    } catch BridgeError.waiting {
                        // Still running 30 s after Relay asked it to quit. One that quit late opens fresh below.
                        let stillRunning = await desktopAccess.applications(of: destination)
                        if !stillRunning.isEmpty {
                            return .failure(ReopenIssue(message: SwitchResult.targetAskingToQuit(target: target.label, title: title)))
                        }
                    } catch {
                        // Carry on with whichever copy of the app is running.
                        Self.handoffLogger.error("reloading the new account failed: \(error.localizedDescription, privacy: .public)")
                    }
                }
            }
            if destination.desktopPid.flatMap({ NSRunningApplication(processIdentifier: $0) }) == nil {
                // A reload quit it and didn't bring it back.
                snapshot = try await bridge.request("desktop-open", payload: opening)
                destination = snapshot?.accounts.first(where: { $0.id == target.id }) ?? destination
            }
            guard let pid = destination.desktopPid, try await waitUntilSignedIn(destination) else { return .failure(unopened) }
            return .success((destination, pid))
        } catch {
            Self.handoffLogger.error("opening the new account failed: \(error.localizedDescription, privacy: .public)")
            return .failure(unopened)
        }
    }

    /// What to tell you when the conversation that moved couldn't be opened or repaired in its new account.
    private struct ReopenIssue: Error { let message: String }

    /// Open the conversation that was on screen in the account it moved to, then put back the effort and
    /// permission mode Claude's import drops.
    private func openMoved(_ journal: DesktopHandoff, in destination: Account, pid: Int32, label: String,
                           title: String?) async throws {
        let place = title.map { "“\($0)”" } ?? "the conversation"
        handoffStatus = "Opening \(place) in \(label)…"
        try DesktopAccess.open(URL(string: "claude://resume?session=" + journal.sessionId)!, in: pid)
        let status = try JSONSerialization.data(withJSONObject: ["id": journal.id])
        var imported = false
        for _ in 0..<40 {
            try await Task.sleep(for: .milliseconds(300))
            if await desktopAccess.observe([destination]).first?.sessionId == journal.nativeSessionId,
               try await bridge.request("desktop-import-status", payload: status).handoff?.importReady == true {
                imported = true
                break
            }
        }
        guard imported else { throw ReopenIssue(message: SwitchResult.reopenFailed(target: label, title: title)) }
        handoffStatus = "Refreshing saved history…"
        try await desktopAccess.refreshConversation(destination, sessionID: journal.nativeSessionId)
        var refreshed = false
        for _ in 0..<40 {
            try await Task.sleep(for: .milliseconds(300))
            let observation = await desktopAccess.observe([destination]).first
            if observation?.sessionId == journal.nativeSessionId, observation?.hasDraft != nil { refreshed = true; break }
        }
        guard refreshed else { throw ReopenIssue(message: "Everything moved to \(label). Claude is still loading \(place) there.") }
        let check = try await bridge.request("desktop-import-status", payload: status)
        snapshot = check
        if check.handoff?.settingsReady != true {
            let differs = check.handoff?.settingsMismatch
            if let effort = journal.effort, SettingsRepair.needsEffort(differs) {
                handoffStatus = "Restoring conversation settings…"
                try await desktopAccess.restoreEffort(destination, sessionID: journal.nativeSessionId, effort: effort)
            }
            if let mode = journal.permissionMode, SettingsRepair.needsPermissionMode(differs) {
                handoffStatus = "Restoring conversation settings…"
                do {
                    try await desktopAccess.restorePermissionMode(destination, sessionID: journal.nativeSessionId, mode: mode)
                } catch {
                    // The check below names the mode to pick by hand.
                    Self.handoffLogger.error("permission restore failed: \(error.localizedDescription, privacy: .public)")
                }
            }
        }
        var mismatch: [String]?
        for _ in 0..<40 {
            let result = try await bridge.request("desktop-import-status", payload: status)
            snapshot = result
            mismatch = result.handoff?.settingsMismatch
            if result.handoff?.settingsReady == true { return }
            try await Task.sleep(for: .milliseconds(200))
        }
        if SettingsRepair.needsPermissionMode(mismatch) {
            throw ReopenIssue(message: SettingsRepair.permissionMessage(mode: journal.permissionMode, target: label, title: title))
        }
        throw ReopenIssue(message: "Everything moved to \(label). Check the effort level of \(place) there.")
    }

    private func openTerminal(_ args: [String]) {
        closePopover?()
        let command = (["/usr/bin/python3", engine.path] + args).map(Self.shellQuote).joined(separator: " ")
        let escaped = command.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"")
        let script = NSAppleScript(source: "tell application \"Terminal\"\nactivate\ndo script \"\(escaped)\"\nend tell")
        var info: NSDictionary?
        script?.executeAndReturnError(&info)
        if info != nil {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
            error = "macOS couldn’t open Terminal. The launch command was copied; paste it into a terminal."
        }
    }

    nonisolated static func shellQuote(_ text: String) -> String {
        "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    static func sample(_ scenario: String) -> Snapshot {
        let time = Date().timeIntervalSince1970
        var accounts: [[String: Any]] = [
            ["id": "personal", "label": "Personal", "configDir": "/preview/personal", "loggedIn": true,
             "email": "charles@example.com", "subscriptionType": "max", "plan": "Max",
             "selectedSessionId": "local_770bd673-2f91-44b0-a26f-724777aaca7c",
             "selectedTitle": "Remote relay service on Mac mini"],
            ["id": "studio", "label": "Studio", "configDir": "/preview/studio", "loggedIn": scenario != "connect",
             "email": "studio@example.com", "subscriptionType": "max", "plan": "Max"]
        ]
        var usage: [String: Any] = ["empty", "connect", "unreported"].contains(scenario) ? [:] : [
            "personal": ["accountId": "personal", "updatedAt": time - (scenario == "stale" ? 3600 : 15),
                "five_hour": ["used_percentage": scenario == "limited" ? 100 : 68, "resets_at": time + 8100],
                "seven_day": ["used_percentage": 42, "resets_at": time + 183600]],
            "studio": ["accountId": "studio", "updatedAt": time - 120,
                "five_hour": ["used_percentage": scenario == "limited" ? 100 : 23, "resets_at": time + 14520],
                "seven_day": ["used_percentage": scenario == "limited" ? 100 : 16, "resets_at": time + 310000]]
        ]
        if scenario == "five" {
            for index in 3...5 {
                let id = "account\(index)"
                accounts.append(["id": id, "label": ["Work", "Research", "Studio 2"][index - 3],
                    "configDir": "/preview/\(id)", "loggedIn": true, "email": "account\(index)@example.com", "plan": "Max"])
                usage[id] = ["accountId": id, "updatedAt": time - 30,
                    "five_hour": ["used_percentage": index * 12, "resets_at": time + 8100],
                    "seven_day": ["used_percentage": index * 7, "resets_at": time + 183600]]
            }
        }
        var object: [String: Any] = ["accounts": scenario == "empty" ? [] : accounts,
            "preferredAccountId": "personal", "automaticSwitching": true, "usage": usage,
            "runs": scenario == "connect" || scenario == "empty" ? [] : [["id": "sample", "cwd": "/Projects/Pathlete",
                "sessionId": "fbb726cc-2f4a-43c9-b004-8229ebcb914a", "phase": scenario == "limited" ? "limited" : "working",
                "accountId": "personal", "updatedAt": time - 5, "switchCount": 1]],
            "claudeInstalled": true, "root": "/preview",
            "desktop": ["accessibilityEnabled": scenario != "permission",
                        "handoffVerified": scenario != "unverified",
                        "integrationInstalled": true]]
        if scenario == "paused" {
            object["automaticSwitching"] = false
            object["automaticSwitchingPaused"] = true
        }
        if scenario == "update" {
            object["desktopVersionIssue"] = "Claude 6.29001.1 hasn’t been checked with Relay yet, so moves and shared history are paused until Relay is updated. Your conversations are safe."
        }
        if scenario == "switching" {
            object["handoff"] = ["id": "preview", "phase": "preparing", "sessionId": "770bd673-2f91-44b0-a26f-724777aaca7c",
                "nativeSessionId": "local_770bd673-2f91-44b0-a26f-724777aaca7c", "source": "personal", "target": "studio"]
        }
        return try! JSONDecoder().decode(Snapshot.self, from: JSONSerialization.data(withJSONObject: object))
    }
}
