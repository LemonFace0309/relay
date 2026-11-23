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
    /// Conversations a move left behind, and why.
    @Published var notice: String?
    /// The switch whose wait message is on screen; rechecked so the message clears once its cause does.
    private var waitingSwitch: WaitingSwitch?
    /// The engine's reason the last automatic attempt waited, shown until the source is no longer limited.
    private var automaticWait: String?
    private var retryTask: Task<Void, Never>?
    @Published var isBusy = false
    @Published var isRefreshing = false
    @Published var handoffStatus: String?
    @Published var canCancelHandoff = false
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
    private var cancelRequested = false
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
                canCancelHandoff = true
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

    func remoteAccess(_ enabled: Bool) {
        guard !isBusy, !isPreview, !handoffInProgress else { return }
        Task {
            isBusy = true
            error = nil
            defer { isBusy = false; drainWorkspaceOpen() }
            do {
                let payload = try JSONSerialization.data(withJSONObject: ["enabled": enabled])
                snapshot = try await bridge.request("desktop-remote-access", payload: payload)
                for account in snapshot?.accounts ?? [] where account.desktopPid != nil {
                    try await desktopAccess.setRemoteControlDefault(account, enabled: enabled)
                }
                snapshot = try await bridge.request("desktop-refresh")
            } catch { self.error = error.localizedDescription }
        }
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
        struct Payload: Encodable {
            let accessibilityEnabled: Bool
            let profiles: [DesktopObservation]
        }
        if let data = try? JSONEncoder().encode(Payload(accessibilityEnabled: true, profiles: [reading])),
           let result = try? await bridge.request("desktop-observe", payload: data) {
            snapshot = result
        }
    }

    private func rememberForeground(_ account: Account) async {
        guard DesktopAccess.isTrusted, !handoffInProgress else { return }
        let observations = await desktopAccess.observe([account])
        guard activeAccountID == account.id, !handoffInProgress else { return }
        struct Payload: Encodable {
            let accessibilityEnabled: Bool
            let profiles: [DesktopObservation]
            let activeAccountId: String
        }
        if let data = try? JSONEncoder().encode(Payload(accessibilityEnabled: true, profiles: observations, activeAccountId: account.id)),
           let result = try? await bridge.request("desktop-observe", payload: data) {
            snapshot = result
        }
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
        if let pid = current?.desktopPid, let app = NSRunningApplication(processIdentifier: pid) {
            guard app.terminate() else {
                throw BridgeError.message("Claude kept its window open. Quit that account normally, then choose Open in Relay.")
            }
            for _ in 0..<60 {
                if app.isTerminated { break }
                if cancelRequested { throw CancellationError() }
                try await Task.sleep(for: .milliseconds(500))
            }
            guard app.isTerminated else {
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
            if cancelRequested { throw CancellationError() }
            if await desktopAccess.observe([account]).first?.signedIn == true { return true }
            try await Task.sleep(for: .milliseconds(333))
        }
        return false
    }

    /// Restart `account`'s Claude app when it hasn't listed newer shared history and nothing
    /// runs in it. Returns the reopened account, or nil when it was left alone.
    private func loadNewerHistory(_ account: Account, resume: Bool) async -> Account? {
        guard let current = snapshot?.accounts.first(where: { $0.id == account.id }),
              current.historyPendingReload == true,
              let check = try? JSONSerialization.data(withJSONObject: ["id": account.id]),
              let blockers = try? await bridge.request("desktop-reload-blockers", payload: check).reloadBlockers,
              blockers.isEmpty else { return nil }
        return try? await relaunch(current, resume: resume)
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
    func cancelHandoff() { if canCancelHandoff { cancelRequested = true } }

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
        struct Payload: Encodable { let accessibilityEnabled: Bool; let profiles: [DesktopObservation]; let activeAccountId: String? }
        do {
            let front = NSWorkspace.shared.frontmostApplication?.processIdentifier
            let focused = handoffInProgress ? nil : accounts.first(where: { $0.desktopPid == front })?.id
            let data = try JSONEncoder().encode(Payload(accessibilityEnabled: true, profiles: observations, activeAccountId: focused))
            snapshot = try await bridge.request("desktop-observe", payload: data)
        } catch { self.error = error.localizedDescription }
        if let snapshot, snapshot.automaticSwitching, desktopVerified, automaticDestination != nil,
           let source = currentDesktopAccount, snapshot.usage[source.id]?.isLimited(at: Date()) == true {
            holdReason = SwitchHold.reason(source: source) ?? automaticWait.map(SwitchHold.waiting)
        } else {
            holdReason = nil
            automaticWait = nil
        }
        await recheckWaitingSwitch()
        guard let snapshot, snapshot.automaticSwitching, desktopVerified, !handoffInProgress,
              snapshot.handoff?.phase != "preparing",
              Date().timeIntervalSince(lastAutomaticAttempt) > 30,
              let source = currentDesktopAccount,
              source.selectedSessionId != nil, source.backgroundWork != true, source.unsentDraft != true,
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

    /// Developer probe for a Claude UI change; see DesktopAccess.probeRemoteControl.
    func probeRemoteControl(accountID: String, sessionID: String) {
        Task {
            for _ in 0..<40 where snapshot == nil { try? await Task.sleep(for: .milliseconds(250)) }
            guard let account = snapshot?.accounts.first(where: { $0.id == accountID }) else { return }
            await desktopAccess.probeRemoteControl(account, expectedSessionID: sessionID)
        }
    }

    /// A switch's wait message stays only while its cause does: the same read-only
    /// checks run again, and the message clears or updates to the current reason.
    private func recheckWaitingSwitch() async {
        guard let waiting = waitingSwitch,
              waiting.stillShown(current: waitingSwitch, error: error, busy: isBusy || handoffInProgress) else { return }
        let outcome = await preflightWait(source: waiting.source, target: waiting.target)
        // A switch, Move all or another message may have replaced this one while the check ran.
        guard waiting.stillShown(current: waitingSwitch, error: error, busy: isBusy || handoffInProgress) else { return }
        if let outcome {
            error = outcome
            waitingSwitch = WaitingSwitch(source: waiting.source, target: waiting.target, message: outcome)
        } else {
            error = nil
            waitingSwitch = nil
        }
    }

    /// The reason the read-only switch checks would wait now, or nil when they pass.
    private func preflightWait(source: String, target: String) async -> String? {
        do {
            let payload = try JSONSerialization.data(withJSONObject: ["source": source, "target": target])
            snapshot = try await bridge.request("desktop-handoff-preflight", payload: payload)
            return nil
        } catch BridgeError.waiting(let reason) {
            return reason
        } catch {
            return nil
        }
    }

    /// Conversations kept for running work can usually move a few minutes later; try once more.
    private func retryKept(from sourceID: String, to targetID: String) {
        retryTask?.cancel()
        retryTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(330))
            guard let self, !Task.isCancelled, !self.isBusy, !self.handoffInProgress,
                  let payload = try? JSONSerialization.data(withJSONObject: ["source": sourceID, "target": targetID]),
                  let result = try? await self.bridge.request("desktop-move-all", payload: payload) else { return }
            self.snapshot = result
            guard let summary = result.moveAll,
                  let source = result.accounts.first(where: { $0.id == sourceID }),
                  let target = result.accounts.first(where: { $0.id == targetID }) else { return }
            if !summary.moved.isEmpty { self.showToast(summary.summary(target: target.label)) }
            self.notice = summary.keptNotice(source: source.label)
        }
    }

    /// Hand every idle conversation in the other accounts to `target`.
    func moveAll(to target: Account) {
        guard !isPreview, !isBusy, !handoffInProgress, let accounts = snapshot?.accounts else { return }
        let sources = accounts.filter { $0.id != target.id && $0.desktopProfileDir != nil }
        guard !sources.isEmpty else { return }
        Task {
            isBusy = true
            error = nil
            notice = nil
            waitingSwitch = nil
            handoffStatus = "Moving conversations to \(target.label)…"
            defer { isBusy = false; handoffStatus = nil }
            var moved = 0
            var kept: [String] = []
            do {
                for source in sources {
                    let payload = try JSONSerialization.data(withJSONObject: ["source": source.id, "target": target.id])
                    let result = try await bridge.request("desktop-move-all", payload: payload)
                    snapshot = result
                    guard let summary = result.moveAll else { continue }
                    moved += summary.moved.count
                    if let line = summary.keptNotice(source: source.label) {
                        kept.append(line)
                        retryKept(from: source.id, to: target.id)
                    }
                }
                showToast(MoveAllResult.summary(count: moved, target: target.label))
                notice = kept.isEmpty ? nil : kept.joined(separator: "\n")
                if snapshot?.accounts.first(where: { $0.id == target.id })?.historyPendingReload == true {
                    handoffStatus = "Loading newer conversations in \(target.label)…"
                    if await loadNewerHistory(target, resume: true) == nil {
                        let later = "\(target.label) lists newer conversations after it reloads: choose Reload shared history… in its ··· menu when nothing is running there."
                        notice = [notice, later].compactMap { $0 }.joined(separator: "\n")
                    }
                }
            } catch { self.error = error.localizedDescription }
        }
    }

    /// After a switch, hand the source's other idle conversations over as well.
    private func carryOver(from source: Account, to target: Account) async {
        handoffStatus = "Moving \(source.label)’s other conversations…"
        do {
            let payload = try JSONSerialization.data(withJSONObject: ["source": source.id, "target": target.id])
            let result = try await bridge.request("desktop-move-all", payload: payload)
            snapshot = result
            if let summary = result.moveAll {
                showToast(summary.afterSwitch(target: target.label))
                notice = summary.keptNotice(source: source.label)
                if !summary.kept.isEmpty { retryKept(from: source.id, to: target.id) }
            } else {
                showToast("Now in \(target.label)")
            }
        } catch {
            showToast("Now in \(target.label)")
            notice = "The conversation moved, but \(source.label)’s other conversations stayed: \(error.localizedDescription)"
        }
        if snapshot?.accounts.first(where: { $0.id == target.id })?.historyPendingReload == true {
            let later = "\(target.label) lists newer conversations after it reloads: choose Reload shared history… in its ··· menu when nothing is running there."
            notice = [notice, later].compactMap { $0 }.joined(separator: "\n")
        }
    }

    func moveConversation(to target: Account) {
        guard !isPreview, let source = currentDesktopAccount, source.id != target.id else { return }
        // An explicit one-conversation move leaves the account's other conversations where they are.
        Task { _ = await handoff(from: source, to: target, carryOthers: false) }
    }

    func firstDesktopHandoff() {
        guard !isPreview else { return }
        guard let source = currentDesktopAccount, let target = nextDesktopAccount else {
            error = "Sign in to both accounts and open a local Code conversation in the source account first."
            return
        }
        Task { _ = await handoff(from: source, to: target) }
    }

    private func handoff(from source: Account, to target: Account, automatic: Bool = false,
                         carryOthers: Bool = true) async -> HandoffOutcome {
        guard !handoffInProgress, !isBusy else { return .waiting }
        // Every entry point (button, account menu, automatic) stops here before opening the
        // other app when this move involves an unchecked Claude build; the panel's notice says why.
        if let snapshot, HandoffGate.blockedByUnvalidatedClaude(snapshot, source: source.id, target: target.id) {
            return .waiting
        }
        handoffInProgress = true
        cancelRequested = false
        canCancelHandoff = true
        error = nil
        notice = nil
        waitingSwitch = nil
        defer {
            handoffInProgress = false
            isBusy = false
            canCancelHandoff = false
            handoffStatus = nil
            drainWorkspaceOpen()
        }
        var transactionID: String?
        var transactionSessionID: String?
        var reconnectRemote = false
        var disconnectedRemote = false
        var sourceNativeID: String?
        do {
            guard DesktopAccess.isTrusted else { throw BridgeError.message("Allow desktop access before switching accounts.") }
            if snapshot?.desktop?.integrationInstalled != true { await perform("configure") }
            isBusy = true
            handoffStatus = "Opening \(target.label)…"
            let opening = try JSONSerialization.data(withJSONObject: ["id": target.id])
            snapshot = try await bridge.request("desktop-open", payload: opening)
            guard var destination = snapshot?.accounts.first(where: { $0.id == target.id }),
                  var pid = destination.desktopPid else { throw BridgeError.message("Claude could not open \(target.label). Try its Open button.") }
            var signedIn = false
            for _ in 0..<40 {
                if cancelRequested { throw CancellationError() }
                let observations = await desktopAccess.observe([source, destination])
                struct ObservationPayload: Encodable { let accessibilityEnabled: Bool; let profiles: [DesktopObservation] }
                let data = try JSONEncoder().encode(ObservationPayload(accessibilityEnabled: true, profiles: observations))
                snapshot = try await bridge.request("desktop-observe", payload: data)
                if observations.first(where: { $0.id == destination.id })?.signedIn == true { signedIn = true; break }
                try await Task.sleep(for: .milliseconds(300))
            }
            guard signedIn else { throw BridgeError.message("Sign in to \(target.label) in its Claude window, then try again.") }
            if automatic, snapshot?.usage[target.id]?.isLimited(at: Date()) == true { return .waiting }
            if snapshot?.remoteAccess != nil {
                let preflight = try JSONSerialization.data(withJSONObject: ["source": source.id, "target": target.id])
                snapshot = try await bridge.request("desktop-handoff-preflight", payload: preflight)
                guard let nativeID = snapshot?.accounts.first(where: { $0.id == source.id })?.selectedSessionId else {
                    throw BridgeError.message("Open the source Code conversation before switching accounts.")
                }
                sourceNativeID = nativeID
                // Claude 6.28899.x hides this switch; the engine checks its Remote Control log instead.
                reconnectRemote = source.readsRemoteControlSwitch
                    ? try await desktopAccess.remoteControlState(source, sessionID: nativeID) : false
                if reconnectRemote {
                    handoffStatus = "Reconnecting Remote Control…"
                    disconnectedRemote = true
                    try await desktopAccess.setRemoteControl(source, sessionID: nativeID, enabled: false)
                }
                try await recordHandoffObservation([source, destination])
            }
            if snapshot?.accounts.first(where: { $0.id == target.id })?.historyPendingReload == true {
                if snapshot?.remoteAccess == nil {
                    // Restart nothing for a switch that can't go ahead.
                    let preflight = try JSONSerialization.data(withJSONObject: ["source": source.id, "target": target.id])
                    snapshot = try await bridge.request("desktop-handoff-preflight", payload: preflight)
                }
                let check = try JSONSerialization.data(withJSONObject: ["id": target.id])
                let blockers = try await bridge.request("desktop-reload-blockers", payload: check).reloadBlockers ?? []
                if blockers.isEmpty {
                    // A destination that never loaded this conversation imports it, and Claude's
                    // import drops the effort and turns Bypass into Accept edits. After a reload it
                    // opens Relay's copy, which keeps them.
                    handoffStatus = "Loading newer conversations in \(target.label)…"
                    do {
                        _ = try await relaunch(destination, resume: false)
                    } catch let failure as BridgeError {
                        if case .waiting = failure { throw failure }  // Claude's quit prompt is still on screen.
                    } catch is CancellationError {
                        throw CancellationError()
                    } catch {}
                    // Carry on with whichever copy of the app is running now; open it again if the old one quit.
                    snapshot = try await bridge.request("desktop-refresh")
                    var current = snapshot?.accounts.first(where: { $0.id == target.id })
                    if current?.desktopPid.flatMap({ NSRunningApplication(processIdentifier: $0) }) == nil {
                        snapshot = try await bridge.request("desktop-open", payload: opening)
                        current = snapshot?.accounts.first(where: { $0.id == target.id })
                    }
                    guard let current, let currentPid = current.desktopPid, try await waitUntilSignedIn(current) else {
                        throw BridgeError.message("Claude could not open \(target.label) again. Try its Open button.")
                    }
                    destination = current
                    pid = currentPid
                }
            }
            handoffStatus = "Moving to \(target.label)…"
            var preparation: [String: Any] = ["source": source.id, "target": target.id]
            if sourceNativeID != nil { preparation["sourceRemoteWasEnabled"] = reconnectRemote }
            let data = try JSONSerialization.data(withJSONObject: preparation)
            snapshot = try await bridge.request("desktop-prepare", payload: data)
            guard let transaction = snapshot?.handoff else {
                throw BridgeError.message("Claude did not create a handoff. The original session is still available.")
            }
            transactionID = transaction.id
            transactionSessionID = transaction.sessionId
            try DesktopAccess.open(URL(string: "claude://resume?session=" + transaction.sessionId)!, in: pid)
            var imported = false
            for _ in 0..<40 {
                try await Task.sleep(for: .milliseconds(300))
                if cancelRequested { throw CancellationError() }
                let observations = await desktopAccess.observe([destination])
                if observations.first?.sessionId == transaction.nativeSessionId {
                    let status = try JSONSerialization.data(withJSONObject: ["id": transaction.id])
                    let result = try await bridge.request("desktop-import-status", payload: status)
                    if result.handoff?.importReady == true { imported = true; break }
                }
            }
            guard imported else { throw BridgeError.message("Claude hasn’t shown the imported conversation yet. Your original session is still available.") }
            if transaction.targetToolsNeedRefresh == true {
                handoffStatus = "Refreshing shared tools…"
                // Only this guarded, idle destination SDK is refreshed. Other
                // conversations and both Claude applications keep running.
                if destination.readsRemoteControlSwitch {
                    try await desktopAccess.setRemoteControl(destination, sessionID: transaction.nativeSessionId, enabled: false)
                }
                try await recordHandoffObservation([source, destination])
                let refresh = try JSONSerialization.data(withJSONObject: ["id": transaction.id])
                snapshot = try await bridge.request("desktop-refresh-target-tools", payload: refresh)
                try DesktopAccess.open(URL(string: "claude://resume?session=" + transaction.sessionId)!, in: pid)
            }
            handoffStatus = "Refreshing saved history…"
            try await desktopAccess.refreshConversation(destination, sessionID: transaction.nativeSessionId)
            var refreshed = false
            for _ in 0..<40 {
                try await Task.sleep(for: .milliseconds(300))
                if cancelRequested { throw CancellationError() }
                let observations = await desktopAccess.observe([destination])
                if observations.first?.sessionId == transaction.nativeSessionId,
                   observations.first?.hasDraft != nil { refreshed = true; break }
            }
            guard refreshed else { throw BridgeError.message("Claude is still loading the saved history. Try the switch again.") }
            let settingsRequest = try JSONSerialization.data(withJSONObject: ["id": transaction.id])
            let settingsCheck = try await bridge.request("desktop-import-status", payload: settingsRequest)
            snapshot = settingsCheck
            if settingsCheck.handoff?.settingsReady != true {
                let differs = settingsCheck.handoff?.settingsMismatch
                if let effort = transaction.effort, SettingsRepair.needsEffort(differs) {
                    handoffStatus = "Restoring conversation settings…"
                    try await desktopAccess.restoreEffort(destination, sessionID: transaction.nativeSessionId, effort: effort)
                }
                if let mode = transaction.permissionMode, SettingsRepair.needsPermissionMode(differs) {
                    handoffStatus = "Restoring conversation settings…"
                    do {
                        try await desktopAccess.restorePermissionMode(destination, sessionID: transaction.nativeSessionId, mode: mode)
                    } catch let error as BridgeError {
                        // A wait still waits. Otherwise the check below names the mode to pick by hand.
                        if case .waiting = error { throw error }
                        Self.handoffLogger.error("permission restore failed: \(error.localizedDescription, privacy: .public)")
                    }
                }
            }
            var settingsSaved = false
            var mismatch: [String]?
            for _ in 0..<40 {
                if cancelRequested { throw CancellationError() }
                let status = try JSONSerialization.data(withJSONObject: ["id": transaction.id])
                let result = try await bridge.request("desktop-import-status", payload: status)
                snapshot = result
                mismatch = result.handoff?.settingsMismatch
                if result.handoff?.settingsReady == true { settingsSaved = true; break }
                try await Task.sleep(for: .milliseconds(200))
            }
            guard settingsSaved else {
                if SettingsRepair.needsPermissionMode(mismatch) {
                    throw BridgeError.message(SettingsRepair.permissionMessage(mode: transaction.permissionMode,
                        target: target.label, title: source.selectedTitle))
                }
                throw BridgeError.message("Claude hasn’t saved the conversation settings yet. Your original session is still available.")
            }
            if cancelRequested { throw CancellationError() }
            await readUsage(destination)
            if cancelRequested { throw CancellationError() }
            canCancelHandoff = false
            handoffStatus = "Finishing the switch…"
            if snapshot?.remoteAccess != nil {
                guard let sourceNativeID else { throw BridgeError.message("The original conversation changed during the switch.") }
                if source.readsRemoteControlSwitch,
                   try await desktopAccess.remoteControlState(source, sessionID: sourceNativeID) != false {
                    throw BridgeError.waiting("Remote Control reconnected in the source account. Relay kept it open.")
                }
                try await recordHandoffObservation([source, destination])
            }
            let commit = try JSONSerialization.data(withJSONObject: ["id": transaction.id])
            snapshot = try await bridge.request("desktop-commit", payload: commit)
            // Ownership is committed. A later preference/connection error must
            // never reopen the retired source or roll the conversation back.
            transactionID = nil
            disconnectedRemote = false
            activeAccountID = target.id
            do { snapshot = try await bridge.request("desktop-verified") }
            catch { self.error = "The conversation moved to \(target.label). Refresh Relay to finish verifying automatic switching." }
            if sourceNativeID != nil, destination.readsRemoteControlSwitch {
                do {
                    try await desktopAccess.setRemoteControl(destination, sessionID: transaction.nativeSessionId, enabled: reconnectRemote)
                } catch {
                    self.error = "The conversation moved to \(target.label). Review Remote Control in that Claude window to restore this conversation’s setting."
                }
            }
            disconnectedRemote = false
            automaticFailures = 0
            rejectedDestinations = [:]
            if carryOthers { await carryOver(from: source, to: target) } else { showToast("Now in \(target.label)") }
            return .moved
        } catch {
            let failure = error
            var recovered: Snapshot?
            if let transactionID {
                let cancel = try? JSONSerialization.data(withJSONObject: ["id": transactionID])
                if let cancel { recovered = try? await bridge.request("desktop-cancel", payload: cancel) }
            }
            if recovered == nil { recovered = try? await bridge.request("desktop-snapshot") }
            var recoveryID = transactionID
            if recoveryID == nil, let journal = recovered?.handoff, sourceNativeID != nil,
               journal.source == source.id, journal.target == target.id,
               journal.sourceNativeSessionId == sourceNativeID {
                recoveryID = journal.id
                if journal.phase == "preparing",
                   let cancel = try? JSONSerialization.data(withJSONObject: ["id": journal.id]) {
                    recovered = (try? await bridge.request("desktop-cancel", payload: cancel)) ?? recovered
                }
            }
            if let recovered { snapshot = recovered }
            let owner = recoveryID.map {
                HandoffRecovery.owner(transactionID: $0, source: source.id, target: target.id, observed: recovered?.handoff)
            } ?? (recovered != nil && recovered?.handoff?.phase != "preparing" ? .source : .unresolved)
            if owner == .destination {
                disconnectedRemote = false
                activeAccountID = target.id
                self.error = "The conversation moved to \(target.label). Refresh Relay to finish verifying the switch."
                if let destination = recovered?.accounts.first(where: { $0.id == target.id }),
                   destination.readsRemoteControlSwitch,
                   let journal = recovered?.handoff, sourceNativeID != nil {
                    do {
                        try await desktopAccess.setRemoteControl(destination, sessionID: journal.nativeSessionId, enabled: reconnectRemote)
                    } catch {
                        self.error = "The conversation moved to \(target.label). Review Remote Control in that Claude window."
                    }
                }
                automaticFailures = 0
                rejectedDestinations = [:]
                if carryOthers { await carryOver(from: source, to: target) } else { showToast("Now in \(target.label)") }
                return .moved
            }
            guard owner == .source else {
                disconnectedRemote = false
                // Show the underlying failure; this message used to hide it.
                let cause = failure is CancellationError ? "" : " Last error: " + failure.localizedDescription
                self.error = "Relay couldn’t confirm the conversation’s account. Refresh Relay before continuing." + cause
                return .waiting
            }
            if recoveryID != nil, let resume = transactionSessionID ?? recovered?.handoff?.sessionId,
               let pid = source.desktopPid {
                try? DesktopAccess.open(URL(string: "claude://resume?session=" + resume)!, in: pid)
                activeAccountID = source.id
            }
            var remoteRecoveryIssue: String?
            if disconnectedRemote, let sourceNativeID {
                do { try await desktopAccess.setRemoteControl(source, sessionID: sourceNativeID, enabled: true) }
                catch { remoteRecoveryIssue = "Turn Remote Control back on in \(source.label)." }
            }
            if failure is CancellationError { showToast("Switch cancelled") }
            else if case BridgeError.waiting = failure {
                if let remoteRecoveryIssue { self.error = remoteRecoveryIssue }
                else if !automatic {
                    let message = failure.localizedDescription
                    self.error = message
                    // Only a wait the read-only checks can see again is rechecked; others stay until the next try.
                    let reproduced = await preflightWait(source: source.id, target: target.id) == message
                    waitingSwitch = reproduced ? WaitingSwitch(source: source.id, target: target.id, message: message) : nil
                } else {
                    automaticWait = failure.localizedDescription
                }
                return .waiting
            }
            else { self.error = failure.localizedDescription }
            if let remoteRecoveryIssue { self.error = (self.error.map { $0 + " " } ?? "") + remoteRecoveryIssue }
            return failure is CancellationError ? .waiting : .failed
        }
    }

    private func recordHandoffObservation(_ accounts: [Account]) async throws {
        struct Payload: Encodable { let accessibilityEnabled: Bool; let profiles: [DesktopObservation] }
        let observations = await desktopAccess.observe(accounts)
        let data = try JSONEncoder().encode(Payload(accessibilityEnabled: true, profiles: observations))
        snapshot = try await bridge.request("desktop-observe", payload: data)
    }

    func recoverHandoff() {
        guard !isBusy, !isPreview, !handoffInProgress,
              let handoff = snapshot?.handoff, handoff.phase == "preparing" else { return }
        Task {
            isBusy = true
            error = nil
            defer { isBusy = false; drainWorkspaceOpen() }
            do {
                let cancel = try JSONSerialization.data(withJSONObject: ["id": handoff.id])
                var recovered = try? await bridge.request("desktop-cancel", payload: cancel)
                if recovered == nil { recovered = try? await bridge.request("desktop-snapshot") }
                guard let recovered else {
                    throw BridgeError.message("Relay couldn’t read the conversation’s account. Refresh Relay before continuing.")
                }
                snapshot = recovered
                let owner = HandoffRecovery.owner(transactionID: handoff.id, source: handoff.source,
                    target: handoff.target, observed: recovered.handoff)
                guard owner != .unresolved else {
                    throw BridgeError.message("The switch is still protected. Refresh Relay before returning to an account.")
                }
                let accountID = owner == .source ? handoff.source : handoff.target
                let opening = try JSONSerialization.data(withJSONObject: ["id": accountID])
                snapshot = try await bridge.request("desktop-open", payload: opening)
                guard let account = snapshot?.accounts.first(where: { $0.id == accountID }),
                      let pid = account.desktopPid,
                      NSRunningApplication(processIdentifier: pid)?.activate(options: []) == true else {
                    throw BridgeError.message("The conversation’s account is saved. Open it from Relay to continue.")
                }
                activeAccountID = accountID
                closePopover?()
                if let restore = recovered.handoff?.sourceRemoteWasEnabled, account.readsRemoteControlSwitch,
                   let sessionID = owner == .source ? recovered.handoff?.sourceNativeSessionId : recovered.handoff?.nativeSessionId {
                    do { try await desktopAccess.setRemoteControl(account, sessionID: sessionID, enabled: restore) }
                    catch { self.error = "Returned to \(account.label). Review Remote Control in the saved conversation." }
                }
                showToast("Continue in \(account.label)")
            } catch { self.error = error.localizedDescription }
        }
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
