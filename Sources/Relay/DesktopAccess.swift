import AppKit
@preconcurrency import ApplicationServices
import Carbon
import Foundation
import OSLog
import RelayCore

struct DesktopObservation: Codable, Sendable {
    var id: String
    var signedIn: Bool?
    var sessionId: String?
    var backgroundWork: Bool
    var usage: [String: UsageWindow]?
    var plan: String?
    var hasDraft: Bool?
    /// Every limit window Claude's Usage dialog lists, when the dialog was open; `usage` then holds all of them.
    var usageListed: [String]? = nil
}

actor DesktopAccess {
    private var usageReadings: [String: DesktopUsageReading] = [:]
    private static let effortLogger = Logger(subsystem: "com.charles.clauderelay", category: "NativeEffort")
    nonisolated static var isTrusted: Bool { AXIsProcessTrusted() }

    @MainActor static func requestPermission() {
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
        if !isTrusted {
            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")!)
        }
    }

    func observe(_ accounts: [Account]) -> [DesktopObservation] {
        guard Self.isTrusted else { return [] }
        return accounts.compactMap { (account: Account) -> DesktopObservation? in
            guard let pid = account.desktopPid, matchesProfile(account, pid: pid) else { return nil }
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, 0.4)
            // A background local window must never mask a focused cloud/SSH conversation.
            let focused = attribute(app, kAXFocusedWindowAttribute) ?? attribute(app, kAXMainWindowAttribute)
            guard let focused else { return nil }
            guard CFGetTypeID(focused) == AXUIElementGetTypeID() else { return nil }
            let window = unsafeDowncast(focused, to: AXUIElement.self)
            var stack: [(AXUIElement, Bool, Bool, Bool)] = [(window, false, false, false)]
            var deferredSidebar: [(AXUIElement, Bool, Bool, Bool)] = []
            var visited = 0
            var codeSurface = false
            var signingIn = false
            var selectedSessions = Set<String>()
            var windows: [String: UsageWindow] = [:]
            var dialogItems: [UsageDialogItem] = []
            var background = false
            var plan: String?
            var hasDraft: Bool?
            let deadline = ContinuousClock.now.advanced(by: .seconds(2))
            while visited < 9_000, ContinuousClock.now < deadline,
                  let (element, inheritedTrust, inheritedPrimary, inheritedDialog) = stack.popLast() ?? deferredSidebar.popLast() {
                visited += 1
                let role = string(element, kAXRoleAttribute) ?? ""
                var trusted = inheritedTrust
                var primary = inheritedPrimary
                var usageDialog = inheritedDialog
                let label = [kAXGroupRole, kAXButtonRole, kAXPopUpButtonRole, kAXRadioButtonRole, kAXTextAreaRole].contains(role) ? controlLabel(element) : ""
                // Read only controls and the selected local URL. No chat contents are collected.
                if role == "AXWebArea" {
                    if let url = attribute(element, kAXURLAttribute) {
                        let text = String(describing: url)
                        let address = URL(string: text)
                        trusted = NativeReading.isTrustedFrame(text)
                        primary = false
                        usageDialog = false
                        if let session = NativeReading.localSessionID(frameURL: text) { selectedSessions.insert(session) }
                        // Preview/browser frames are untrusted; they cannot impersonate usage controls.
                        if address?.scheme != "file" && !trusted { continue }
                    } else { continue }
                }
                if trusted && label == "Primary pane" { primary = true }
                if role == kAXGroupRole && ["Chat messages", "Artifacts", "Browser", "Terminal", "Files"].contains(label) { continue }
                // Claude's Usage dialog, when open, lists every limit window; its button shows only one.
                if trusted && primary && role == kAXGroupRole && label == "Usage",
                   string(element, kAXSubroleAttribute) == "AXApplicationDialog" { usageDialog = true }
                if usageDialog && role == "AXStaticText", let text = string(element, kAXValueAttribute) {
                    dialogItems.append(UsageDialogItem(kind: .text, value: text))
                }
                if usageDialog && role == "AXLevelIndicator", let raw = attribute(element, kAXValueAttribute) {
                    func text(_ value: CFTypeRef?) -> String? { (value as? String) ?? (value as? NSNumber)?.stringValue }
                    dialogItems.append(UsageDialogItem(kind: .meter, label: controlLabel(element), value: text(raw) ?? "",
                                                       maximum: text(attribute(element, kAXMaxValueAttribute))))
                }
                if trusted && [kAXButtonRole, kAXPopUpButtonRole, kAXRadioButtonRole].contains(role) {
                    if primary && role == kAXPopUpButtonRole && label.hasPrefix("Usage:") {
                        codeSurface = true
                        let identity = account.id + ":" + (account.desktopAccountUuid ?? "unknown")
                        var reading = usageReadings[identity] ?? DesktopUsageReading()
                        for (key, value) in reading.update(label) { windows[key] = value }
                        usageReadings[identity] = reading
                    }
                    if label == "Code" || label == "New session" || label.hasPrefix("Model:") { codeSurface = true }
                    if role == kAXPopUpButtonRole, !label.hasPrefix("More options"), !label.hasPrefix("Model:"),
                       let tier = ["Pro", "Max", "Ultra", "Team", "Enterprise"].first(where: { label.hasSuffix(" " + $0) }) {
                        plan = tier
                    }
                    if label.contains("Continue with Google") || label == "Log in" || label == "Sign in" { signingIn = true }
                    let lower = label.lowercased()
                    let runningStatus = #"^(?:background (?:tasks?|agents?|commands?)\b.*(?:running|[1-9]\d*)|[1-9]\d*\s+background (?:tasks?|agents?|commands?)\b|running (?:tasks?|agents?|commands?)\b|(?:tasks?|agents?|commands?)\b.*\brunning\b)"#
                    if primary && lower.range(of: runningStatus, options: .regularExpression) != nil {
                        background = true
                    }
                }
                if trusted && role == kAXTextAreaRole {
                    if label == "Prompt", let value = string(element, kAXValueAttribute) {
                        hasDraft = !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    }
                }
                if let children = attribute(element, kAXChildrenAttribute) as? [AXUIElement] {
                    if role == kAXGroupRole && label == "Sidebar" {
                        deferredSidebar.append(contentsOf: children.reversed().map { ($0, trusted, primary, usageDialog) })
                    } else {
                        stack.append(contentsOf: children.reversed().map { ($0, trusted, primary, usageDialog) })
                    }
                }
            }
            var listed: [String]?
            // Only a full read of the window counts: a cut-off walk could miss a row and seem to say it isn't listed.
            if stack.isEmpty && deferredSidebar.isEmpty, let reading = UsageDialogParser.parse(dialogItems) {
                let merged = reading.merged(withButton: windows)
                windows = merged.windows
                listed = merged.listed
            }
            return DesktopObservation(id: account.id, signedIn: signingIn ? false : codeSurface ? true : nil,
                sessionId: selectedSessions.count == 1 ? selectedSessions.first : nil,
                backgroundWork: background, usage: windows.isEmpty ? nil : windows, plan: plan, hasDraft: hasDraft,
                usageListed: listed)
        }
    }

    /// The running Claude apps that use this account's profile. Every copy of Claude has the same bundle ID,
    /// so a pid alone can't say whose app it is.
    func applications(of account: Account) async -> [Int32] {
        let candidates = await MainActor.run {
            NSWorkspace.shared.runningApplications
                .filter { $0.bundleIdentifier == "com.anthropic.claudefordesktop" && !$0.isTerminated }
                .map(\.processIdentifier)
        }
        return candidates.filter { matchesProfile(account, pid: $0) }
    }

    private func matchesProfile(_ account: Account, pid: Int32) -> Bool {
        guard let directory = account.desktopProfileDir, let context = WorkspaceProcessContext.read(pid: pid),
              context.executablePath.hasSuffix("/Claude.app/Contents/MacOS/Claude") else { return false }
        func canonical(_ path: String) -> String {
            URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath().path
        }
        guard context.arguments.first.map(canonical) == canonical(context.executablePath) else { return false }
        if account.isDefault == true {
            guard context.configDirectory == nil || context.configDirectory.map(canonical) == canonical(account.configDir) else { return false }
        } else {
            guard context.configDirectory.map(canonical) == canonical(account.configDir) else { return false }
        }
        let original = FileManager.default.homeDirectoryForCurrentUser
            .appending(path: "Library/Application Support/Claude").path
        return NativeReading.matchesProfile(arguments: context.arguments, expectedDirectory: directory,
            defaultDirectory: original, isDefault: account.isDefault == true)
    }

    private func verifiedApplication(_ account: Account) async throws -> AXUIElement {
        guard Self.isTrusted, let pid = account.desktopPid,
              await MainActor.run(body: { NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == "com.anthropic.claudefordesktop" }),
              matchesProfile(account, pid: pid) else {
            throw BridgeError.message("The selected Claude account’s app profile could not be verified. Open it again in Relay.")
        }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.4)
        return app
    }

    private struct EffortControl {
        var element: AXUIElement
        var choice: EffortReading.Choice
    }

    private struct ModelControl {
        var element: AXUIElement
        var label: String
        var enabled: Bool
    }

    private struct EffortScan {
        var sessions = Set<String>()
        var frames: [AXUIElement] = []
        var prompts: [AXUIElement] = []
        var models: [ModelControl] = []
        var modelMenus: [AXUIElement] = []
        var effortOpeners: [AXUIElement] = []
        /// "Effort Max": the Model menu's Effort item and the submenu it opens. Claude 6.28899.6 marks no
        /// effort choice as checked, so this label is how it says which level is current.
        var effortLabels: [String] = []
        var choices: [EffortControl] = []
        var permissionButtons: [ModelControl] = []
        var permissionMenus: [AXUIElement] = []
        var permissionItems: [ModelControl] = []
        var usageButtons: [AXUIElement] = []
        var usageDialogs: [AXUIElement] = []
        var drafts: [Bool] = []
        var busy = false
        var background = false
        var focusedMatchesMain: Bool?

        func selection(sessionID: String) -> EffortReading.Selection? {
            EffortReading.selection(choices: choices.map(\.choice), selectedSessionIDs: sessions,
                expectedSessionID: sessionID, currentLabel: Set(effortLabels).count == 1 ? effortLabels.first : nil)
        }
    }

    private func effortScan(_ app: AXUIElement) throws -> EffortScan {
        let focused = attribute(app, kAXFocusedWindowAttribute)
        let main = attribute(app, kAXMainWindowAttribute)
        guard let raw = focused ?? main,
              CFGetTypeID(raw) == AXUIElementGetTypeID() else {
            throw BridgeError.message("Open the destination Claude conversation before restoring its effort.")
        }
        var stack: [(AXUIElement, String?, Bool, Bool, Bool, Bool, Bool)] = [
            (unsafeDowncast(raw, to: AXUIElement.self), nil, false, false, false, false, false)
        ]
        var scan = EffortScan()
        if let focused, let main { scan.focusedMatchesMain = CFEqual(focused, main) }
        var visited = 0
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while visited < 9_000, ContinuousClock.now < deadline,
              let (element, inheritedURL, inheritedTrust, inheritedPrimary, inheritedModel, inheritedEffort, inheritedPermission) = stack.popLast() {
            visited += 1
            let role = string(element, kAXRoleAttribute) ?? ""
            let label = [kAXGroupRole, kAXButtonRole, kAXPopUpButtonRole, kAXMenuItemRole,
                         kAXRadioButtonRole, kAXTextAreaRole].contains(role) ? controlLabel(element) : ""
            var frameURL = inheritedURL
            var trusted = inheritedTrust
            var primary = inheritedPrimary
            var modelMenu = inheritedModel
            var effortMenu = inheritedEffort
            var permissionMenu = inheritedPermission
            if role == "AXWebArea" {
                guard let address = attribute(element, kAXURLAttribute).map(String.init(describing:)) else { continue }
                frameURL = address
                trusted = false
                primary = false
                modelMenu = false
                effortMenu = false
                permissionMenu = false
                if !NativeReading.isTrustedFrame(address) {
                    if URL(string: address)?.scheme != "file" { continue }
                } else if let session = NativeReading.localSessionID(frameURL: address) {
                    trusted = true
                    scan.sessions.insert(session)
                    scan.frames.append(element)
                }
            }
            if role == kAXGroupRole && ["Chat messages", "Sidebar", "Settings", "Browser", "Artifacts", "Terminal", "Files"].contains(label) {
                continue
            }
            if trusted && role == kAXGroupRole && label == "Primary pane" { primary = true }
            if trusted && primary && role == kAXPopUpButtonRole && label.hasPrefix("Model:") && !modelMenu {
                scan.models.append(ModelControl(element: element, label: label,
                    enabled: (attribute(element, kAXEnabledAttribute) as? NSNumber)?.boolValue == true))
            }
            if trusted && primary && role == kAXGroupRole && label.hasPrefix("Model:") && !modelMenu {
                modelMenu = true
                scan.modelMenus.append(element)
            }
            if trusted && modelMenu && role == kAXGroupRole && label.hasPrefix("Effort ") {
                effortMenu = true
            }
            if trusted && modelMenu && !effortMenu && role == kAXMenuItemRole && label.hasPrefix("Effort ") {
                scan.effortOpeners.append(element)
            }
            if trusted && modelMenu && [kAXGroupRole, kAXMenuItemRole].contains(role) && label.hasPrefix("Effort ") {
                scan.effortLabels.append(label)
            }
            // The permission button is named for the current mode; its open menu is a group of the same name.
            if trusted && primary && !modelMenu && role == kAXPopUpButtonRole && PermissionReading.mode(label: label) != nil {
                scan.permissionButtons.append(ModelControl(element: element, label: label,
                    enabled: (attribute(element, kAXEnabledAttribute) as? NSNumber)?.boolValue == true))
            }
            if trusted && primary && !modelMenu && role == kAXGroupRole && PermissionReading.isMenuGroup(label: label) {
                permissionMenu = true
                scan.permissionMenus.append(element)
            }
            if trusted && permissionMenu && role == kAXMenuItemRole && PermissionReading.mode(menuItem: label) != nil {
                scan.permissionItems.append(ModelControl(element: element, label: label,
                    enabled: (attribute(element, kAXEnabledAttribute) as? NSNumber)?.boolValue == true))
            }
            if trusted && primary && role == kAXPopUpButtonRole && label.hasPrefix("Usage:") { scan.usageButtons.append(element) }
            if trusted && primary && role == kAXGroupRole && label == "Usage",
               string(element, kAXSubroleAttribute) == "AXApplicationDialog" { scan.usageDialogs.append(element) }
            if trusted && effortMenu && [kAXMenuItemRole, kAXRadioButtonRole].contains(role),
               EffortReading.choiceLevel(label: label) != nil {
                let choice = EffortReading.Choice(role: role, label: label,
                    value: attribute(element, kAXValueAttribute).map(String.init(describing:)),
                    enabled: (attribute(element, kAXEnabledAttribute) as? NSNumber)?.boolValue == true,
                    frameURL: frameURL, inEffortMenu: true)
                scan.choices.append(EffortControl(element: element, choice: choice))
            }
            if trusted && primary && !modelMenu {
                if role == kAXTextAreaRole && label == "Prompt", let value = string(element, kAXValueAttribute) {
                    scan.drafts.append(!value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    scan.prompts.append(element)
                }
                if role == kAXButtonRole {
                    if ["Stop", "Stop generating", "Stop response", "Interrupt", "Stop Claude"].contains(label) { scan.busy = true }
                    let running = #"^(?:background (?:tasks?|agents?|commands?)\b.*(?:running|[1-9]\d*)|[1-9]\d*\s+background (?:tasks?|agents?|commands?)\b|running (?:tasks?|agents?|commands?)\b|(?:tasks?|agents?|commands?)\b.*\brunning\b)"#
                    if label.lowercased().range(of: running, options: .regularExpression) != nil { scan.background = true }
                }
            }
            if let children = attribute(element, kAXChildrenAttribute) as? [AXUIElement] {
                stack.append(contentsOf: children.reversed().map { ($0, frameURL, trusted, primary, modelMenu, effortMenu, permissionMenu) })
            }
        }
        guard stack.isEmpty else { throw BridgeError.message("Claude’s native effort controls could not be fully verified. The source conversation was kept open.") }
        return scan
    }

    private enum EffortPhase: String {
        case initial, selectionMenu, modelMenu, effortMenu, selectionVerify, closing
    }

    private func checkedEffortScan(_ account: Account, sessionID: String, model: String? = nil,
                                   phase: EffortPhase = .initial) async throws -> EffortScan {
        try Task.checkCancellation()
        let app = try await verifiedApplication(account)
        var scan = try effortScan(app)
        func decision(_ reading: EffortScan) -> EffortReading.GuardDecision {
            EffortReading.guardDecision(selectedSessionIDs: reading.sessions, expectedSessionID: sessionID,
                modelLabels: reading.models.map(\.label), expectedModel: model, initialReadiness: phase == .initial)
        }
        let readinessDeadline = ContinuousClock.now.advanced(by: .seconds(2))
        while decision(scan) == .retry, ContinuousClock.now < readinessDeadline {
            try await Task.sleep(for: .milliseconds(150))
            let current = try await verifiedApplication(account)
            scan = try effortScan(current)
        }
        let sessionMatches = scan.sessions == [sessionID]
        let actual = scan.models.count == 1 ? EffortReading.modelIdentity(label: scan.models[0].label) : nil
        let modelMatches = actual != nil && (model == nil || model == actual)
        guard decision(scan) == .ready else {
            let staticModel = #"^Model: (?:Opus|Sonnet|Fable|Haiku) [0-9]+(?:\.[0-9]+)*(?: (?:Low|Medium|High|Extra|Max)(?: Less usage| [0-9]+(?:\.[0-9]+)?[×x](?: or more)? usage)?)?$"#
            let labels = scan.models.map { control in
                control.label.count <= 160 && control.label.range(of: staticModel, options: .regularExpression) != nil
                    ? control.label : "<nonstandard native model label>"
            }.joined(separator: " | ")
            let focusedRelation = scan.focusedMatchesMain.map(String.init) ?? "unavailable"
            Self.effortLogger.error("guard failed phase=\(phase.rawValue, privacy: .public) sessions=\(scan.sessions.count) sessionMatch=\(sessionMatches) models=\(scan.models.count) modelMatch=\(modelMatches) nativeModels=\(labels, privacy: .public) menus=\(scan.modelMenus.count) choices=\(scan.choices.count) focusedMatchesMain=\(focusedRelation, privacy: .public)")
            if decision(scan) == .retry {
                throw BridgeError.waiting("Claude’s Model control is still loading. The source conversation was kept open.")
            }
            throw BridgeError.message("The destination conversation or model changed before its effort could be restored. The source was kept open.")
        }
        guard scan.drafts == [false], !scan.busy, !scan.background else {
            throw BridgeError.waiting("The destination has work or a draft in progress. Relay will wait before restoring its settings.")
        }
        return scan
    }

    private func effortAction(_ element: AXUIElement, phase: EffortPhase, showMenuFallback: Bool = false,
                              control: String = "effort") throws {
        guard (attribute(element, kAXEnabledAttribute) as? NSNumber)?.boolValue != false else {
            Self.effortLogger.error("action disabled phase=\(phase.rawValue, privacy: .public)")
            throw BridgeError.waiting("Claude’s conversation controls are still loading. The source conversation was kept open.")
        }
        let result = AXUIElementPerformAction(element, kAXPressAction as CFString)
        if result == .success { return }
        var names: CFArray?
        _ = AXUIElementCopyActionNames(element, &names)
        if showMenuFallback, (names as? [String])?.contains(kAXShowMenuAction) == true,
           AXUIElementPerformAction(element, kAXShowMenuAction as CFString) == .success { return }
        Self.effortLogger.error("action failed phase=\(phase.rawValue, privacy: .public) result=\(result.rawValue)")
        throw BridgeError.message("Claude’s native \(control) control could not be selected. The source conversation was kept open.")
    }

    private func openEffortMenu(_ account: Account, sessionID: String, model: String? = nil,
                                phase: EffortPhase = .initial) async throws -> EffortScan {
        var scan = try await checkedEffortScan(account, sessionID: sessionID, model: model, phase: phase)
        let identity = model ?? EffortReading.modelIdentity(label: scan.models[0].label)
        if scan.selection(sessionID: sessionID) != nil { return scan }
        if !scan.choices.isEmpty {
            throw BridgeError.message("Claude’s native effort selection is ambiguous. No effort choice was changed.")
        }
        if scan.modelMenus.isEmpty {
            try effortAction(scan.models[0].element, phase: .modelMenu, showMenuFallback: true)
            for _ in 0..<12 {
                try await Task.sleep(for: .milliseconds(120))
                scan = try await checkedEffortScan(account, sessionID: sessionID, model: identity, phase: .modelMenu)
                if !scan.modelMenus.isEmpty { break }
            }
        }
        guard scan.modelMenus.count == 1, scan.effortOpeners.count == 1 else {
            throw BridgeError.message("Claude did not expose one native Effort submenu for this model. The source conversation was kept open.")
        }
        try effortAction(scan.effortOpeners[0], phase: .effortMenu, showMenuFallback: true)
        for _ in 0..<12 {
            try await Task.sleep(for: .milliseconds(120))
            scan = try await checkedEffortScan(account, sessionID: sessionID, model: identity, phase: .effortMenu)
            if scan.selection(sessionID: sessionID) != nil { return scan }
        }
        throw BridgeError.message("Claude’s supported effort choices could not be verified. The source conversation was kept open.")
    }

    private func chooseEffort(_ account: Account, sessionID: String, model: String,
                              level: EffortReading.Level) async throws {
        let scan = try await openEffortMenu(account, sessionID: sessionID, model: model, phase: .selectionMenu)
        guard let selection = scan.selection(sessionID: sessionID), selection.available.contains(level) else {
            throw BridgeError.message("The destination model does not offer the saved effort level. The source conversation was kept open.")
        }
        let choices = scan.choices.filter { EffortReading.choiceLevel(label: $0.choice.label) == level && $0.choice.enabled }
        guard choices.count == 1 else {
            throw BridgeError.message("Claude exposed an ambiguous effort choice. No effort control was selected.")
        }
        try Task.checkCancellation()
        try effortAction(choices[0].element, phase: .selectionVerify)
        for _ in 0..<15 {
            try await Task.sleep(for: .milliseconds(120))
            let observed = try await checkedEffortScan(account, sessionID: sessionID, model: model, phase: .selectionVerify)
            let current = Set(observed.effortLabels).count == 1 ? observed.effortLabels.first : nil
            if EffortReading.confirms(level: level, modelLabel: observed.models[0].label, choices: observed.choices.map(\.choice),
                                      selectedSessionIDs: observed.sessions, expectedSessionID: sessionID,
                                      currentLabel: current) { return }
        }
        throw BridgeError.message("Claude did not confirm the restored effort in its Model control. The source conversation was kept open.")
    }

    private func closeEffortMenu(_ account: Account, sessionID: String, model: String) async throws {
        for _ in 0..<2 {
            let scan = try await checkedEffortScan(account, sessionID: sessionID, model: model, phase: .closing)
            if scan.modelMenus.isEmpty { return }
            guard scan.modelMenus.count == 1,
                  AXUIElementPerformAction(scan.modelMenus[0], kAXCancelAction as CFString) == .success else {
                throw BridgeError.message("The effort was restored, but Claude’s Model menu could not be closed.")
            }
            try await Task.sleep(for: .milliseconds(120))
        }
        let scan = try await checkedEffortScan(account, sessionID: sessionID, model: model, phase: .closing)
        guard scan.modelMenus.isEmpty else { throw BridgeError.message("The effort was restored, but Claude’s Model menu stayed open.") }
    }

    /// Restore through the selected conversation's native Model menu. The engine
    /// must still confirm the saved record's effort before committing a handoff.
    func restoreEffort(_ account: Account, sessionID: String, effort: String) async throws {
        guard let desired = EffortReading.Level(rawValue: effort.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) else {
            throw BridgeError.message("Claude’s native menu does not support the saved effort value. The source conversation was kept open.")
        }
        let initial = try await openEffortMenu(account, sessionID: sessionID)
        guard let selection = initial.selection(sessionID: sessionID),
              let model = EffortReading.modelIdentity(label: initial.models[0].label),
              let steps = EffortReading.restorationSteps(requested: desired.rawValue, selection: selection) else {
            throw BridgeError.message("Claude cannot save this effort through its available native choices. The source conversation was kept open.")
        }
        var intermediate = false
        do {
            for level in steps {
                if level != desired { intermediate = true }
                try await chooseEffort(account, sessionID: sessionID, model: model, level: level)
                if level == desired { intermediate = false }
            }
            try await closeEffortMenu(account, sessionID: sessionID, model: model)
        } catch {
            if intermediate && !Task.isCancelled {
                try? await chooseEffort(account, sessionID: sessionID, model: model, level: desired)
            }
            try? await closeEffortMenu(account, sessionID: sessionID, model: model)
            throw error
        }
    }

    /// Choose the saved permission mode in the destination conversation's own mode menu. Choosing
    /// "Bypass permissions" there is also what makes Claude keep Bypass (`bypassChosenInApp`).
    /// Whatever happens after the menu opens, it is closed again.
    func restorePermissionMode(_ account: Account, sessionID: String, mode: String) async throws {
        guard let name = PermissionReading.name(mode: mode) else {
            throw BridgeError.message("Claude’s menu doesn’t offer the saved permission mode. The source conversation was kept open.")
        }
        var scan = try await checkedEffortScan(account, sessionID: sessionID)
        guard scan.permissionButtons.count == 1 else {
            throw BridgeError.message("Claude’s permission control wasn’t found in the destination conversation. The source conversation was kept open.")
        }
        if PermissionReading.mode(label: scan.permissionButtons[0].label) == mode { return }
        if scan.permissionItems.isEmpty {
            try effortAction(scan.permissionButtons[0].element, phase: .modelMenu, showMenuFallback: true, control: "permission")
        }
        do {
            for _ in 0..<12 where scan.permissionItems.isEmpty {
                try await Task.sleep(for: .milliseconds(120))
                scan = try await checkedEffortScan(account, sessionID: sessionID, phase: .modelMenu)
            }
            let choices = scan.permissionItems.filter { PermissionReading.mode(menuItem: $0.label) == mode && $0.enabled }
            guard choices.count == 1 else {
                throw BridgeError.message("Claude didn’t offer “\(name)” in the destination’s permission menu. The source conversation was kept open.")
            }
            try Task.checkCancellation()
            try effortAction(choices[0].element, phase: .selectionVerify, control: "permission")
            for _ in 0..<15 {
                try await Task.sleep(for: .milliseconds(120))
                let observed = try await checkedEffortScan(account, sessionID: sessionID, phase: .selectionVerify)
                if observed.permissionButtons.count == 1, PermissionReading.mode(label: observed.permissionButtons[0].label) == mode {
                    await closePermissionMenu(account)
                    return
                }
            }
            throw BridgeError.message("Claude didn’t confirm “\(name)” in the destination conversation. The source conversation was kept open.")
        } catch {
            await closePermissionMenu(account)
            throw error
        }
    }

    /// Close the permission menu if it's still open: Cancel on its outer group, then a second press of its button.
    private func closePermissionMenu(_ account: Account) async {
        for attempt in 0..<4 {
            guard let app = try? await verifiedApplication(account), let scan = try? effortScan(app),
                  !scan.permissionItems.isEmpty else { return }
            if attempt == 3 { break }
            if attempt < 2, let menu = scan.permissionMenus.first {
                _ = AXUIElementPerformAction(menu, kAXCancelAction as CFString)
            } else if let button = scan.permissionButtons.first {
                _ = AXUIElementPerformAction(button.element, kAXPressAction as CFString)
            }
            try? await Task.sleep(for: .milliseconds(150))
        }
        Self.effortLogger.error("permission menu stayed open")
    }

    /// Open Claude's Usage dialog in a window a switch has just brought forward, read every window it lists
    /// through the normal observation, and close it again. A background window doesn't draw the dialog.
    /// It opens only in a Claude window in front with an empty composer and nothing running, by a real press,
    /// and not again within two minutes of the last reading. A dialog the person opened is read and left open.
    func readUsageDialog(_ account: Account, lastRead: Double?) async -> DesktopObservation? {
        guard let pid = account.desktopPid, let app = try? await verifiedApplication(account),
              let scan = try? effortScan(app), scan.usageButtons.count == 1 else { return nil }
        var opened = false
        if scan.usageDialogs.isEmpty {
            let active = await MainActor.run { NSRunningApplication(processIdentifier: pid)?.isActive == true }
            let button = scan.usageButtons[0]
            var names: CFArray?
            _ = AXUIElementCopyActionNames(button, &names)
            guard UsageDialogPolicy.mayOpen(appActive: active, drafts: scan.drafts, busy: scan.busy, background: scan.background,
                                            offersPress: (names as? [String])?.contains(kAXPressAction) == true,
                                            lastReadAge: lastRead.map { Date().timeIntervalSince1970 - $0 }),
                  AXUIElementPerformAction(button, kAXPressAction as CFString) == .success else { return nil }
            opened = true
        }
        var previous: UsageDialogReading?
        var settled: DesktopObservation?
        for _ in 0..<10 {
            try? await Task.sleep(for: .milliseconds(150))
            guard let observed = observe([account]).first, let listed = observed.usageListed, let usage = observed.usage else {
                previous = nil
                continue
            }
            let reading = UsageDialogReading(windows: usage, listed: listed)
            if UsageDialogPolicy.settled(previous: previous, current: reading) != nil { settled = observed; break }
            previous = reading
        }
        if opened { await closeUsageDialog(account) }
        return settled
    }

    /// Close what `readUsageDialog` opened, including a press that left the button expanded with nothing drawn.
    private func closeUsageDialog(_ account: Account) async {
        for attempt in 0..<5 {
            guard let app = try? await verifiedApplication(account), let scan = try? effortScan(app),
                  let button = scan.usageButtons.first else { return }
            let expanded = (attribute(button, "AXExpanded") as? NSNumber)?.boolValue == true
            guard UsageDialogPolicy.needsClosing(openedByRelay: true, expanded: expanded,
                                                 dialogPresent: !scan.usageDialogs.isEmpty) else { return }
            if attempt == 4 { break }
            if attempt.isMultiple(of: 2) || scan.usageDialogs.isEmpty {
                _ = AXUIElementPerformAction(button, kAXPressAction as CFString)
            } else {
                for dialog in scan.usageDialogs { _ = AXUIElementPerformAction(dialog, kAXCancelAction as CFString) }
            }
            try? await Task.sleep(for: .milliseconds(150))
        }
        Self.effortLogger.error("usage dialog stayed open after reading it")
    }

    func refreshConversation(_ account: Account, sessionID: String) async throws {
        let initial = try await checkedEffortScan(account, sessionID: sessionID)
        guard initial.frames.count == 1, initial.prompts.count == 1,
              let identity = EffortReading.modelIdentity(label: initial.models[0].label) else {
            throw BridgeError.message("Claude’s conversation could not be verified before refreshing it.")
        }
        let originalFrame = initial.frames[0]
        let prompt = initial.prompts[0]
        let app = try await verifiedApplication(account)
        // Focusing the conversation keeps View → Reload from targeting a Browser pane.
        guard AXUIElementSetAttributeValue(prompt, kAXFocusedAttribute as CFString, kCFBooleanTrue) == .success,
              let rawMenuBar = attribute(app, kAXMenuBarAttribute),
              CFGetTypeID(rawMenuBar) == AXUIElementGetTypeID() else {
            throw BridgeError.message("Claude could not refresh the saved history. Your original account can still continue.")
        }
        let menuBar = unsafeDowncast(rawMenuBar, to: AXUIElement.self)
        guard let menus = attribute(menuBar, kAXChildrenAttribute) as? [AXUIElement],
              let view = menus.first(where: { string($0, kAXTitleAttribute) == "View" }) else {
            throw BridgeError.message("Claude could not refresh the saved history. Your original account can still continue.")
        }
        guard AXUIElementPerformAction(view, kAXPressAction as CFString) == .success else {
            throw BridgeError.message("Claude’s View menu could not be opened. Try the switch again.")
        }
        let submenus = attribute(view, kAXChildrenAttribute) as? [AXUIElement] ?? []
        let items = submenus.flatMap { attribute($0, kAXChildrenAttribute) as? [AXUIElement] ?? [] }
        guard let reload = items.first(where: { string($0, kAXTitleAttribute) == "Reload" }),
              AXUIElementPerformAction(reload, kAXPressAction as CFString) == .success else {
            throw BridgeError.message("Claude’s Reload action is unavailable. The original conversation was kept.")
        }
        // Reload is queued by Electron. The old page can still look ready for
        // several hundred milliseconds; touching its Model menu races the reload.
        let deadline = ContinuousClock.now.advanced(by: .seconds(12))
        var lastSeen = "nothing observed"
        while ContinuousClock.now < deadline {
            try Task.checkCancellation()
            try await Task.sleep(for: .milliseconds(150))
            let current = try await verifiedApplication(account)
            let observed = try effortScan(current)
            guard observed.sessions.isEmpty || observed.sessions == [sessionID] else {
                throw BridgeError.message("The destination conversation changed while Claude refreshed. The source was kept open.")
            }
            let replaced = observed.frames.count == 1 && !CFEqual(originalFrame, observed.frames[0])
            let decision = ConversationReloadReading.decision(
                selectedSessionIDs: observed.sessions, expectedSessionID: sessionID,
                modelLabels: observed.models.map(\.label), expectedModel: identity,
                modelControlEnabled: observed.models.count == 1 && observed.models[0].enabled,
                frameReplaced: replaced, promptStates: observed.drafts,
                busy: observed.busy, background: observed.background)
            if decision == .reject {
                throw BridgeError.waiting("The destination changed or started work while refreshing. The source was kept open.")
            }
            if decision == .ready {
                Self.effortLogger.info("reload confirmed frameReplaced=true modelMatch=true promptCount=1")
                return
            }
            // Shapes only, never conversation text: which readiness signal is still missing.
            lastSeen = "frameReplaced=\(replaced) frames=\(observed.frames.count) sessionMatch=\(observed.sessions == [sessionID]) " +
                "sessions=\(observed.sessions.count) models=\(observed.models.map(\.label)) " +
                "modelEnabled=\(observed.models.map(\.enabled)) prompts=\(observed.drafts) busy=\(observed.busy) " +
                "background=\(observed.background)"
        }
        Self.effortLogger.error("reload not confirmed after 12s: \(lastSeen, privacy: .public)")
        throw BridgeError.waiting("Claude hasn’t finished refreshing the conversation. The source was kept open.")
    }

    private func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
    }

    private func string(_ element: AXUIElement, _ name: String) -> String? { attribute(element, name) as? String }
    private func controlLabel(_ element: AXUIElement) -> String {
        [string(element, kAXTitleAttribute), string(element, kAXDescriptionAttribute)].compactMap { $0 }.first(where: { !$0.isEmpty }) ?? ""
    }

    @MainActor static func open(_ url: URL, in pid: Int32) throws {
        guard let application = NSRunningApplication(processIdentifier: pid),
              application.bundleIdentifier == "com.anthropic.claudefordesktop" else {
            throw BridgeError.message("The selected Claude app instance is no longer running. Open it again.")
        }
        let event = NSAppleEventDescriptor(eventClass: AEEventClass(kInternetEventClass), eventID: AEEventID(kAEGetURL),
            targetDescriptor: NSAppleEventDescriptor(processIdentifier: pid), returnID: AEReturnID(kAutoGenerateReturnID),
            transactionID: AETransactionID(kAnyTransactionID))
        event.setParam(NSAppleEventDescriptor(string: url.absoluteString), forKeyword: AEKeyword(keyDirectObject))
        do { _ = try event.sendEvent(options: .waitForReply, timeout: 5) }
        catch {
            throw BridgeError.message("macOS needs permission for Relay to open conversations in Claude. Enable Claude under System Settings → Privacy & Security → Automation → Relay.")
        }
        application.activate(options: [])
    }
}
