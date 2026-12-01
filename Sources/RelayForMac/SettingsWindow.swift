import AppKit
import RelayHostKit
import SwiftUI

/// Relay's settings: General, the Macs it knows, where each one's own settings live, and Claude as each account.
struct SettingsWindow: View {
    let model: AppModel
    @State private var tab = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETTINGS_TAB"] ?? "general"

    var body: some View {
        TabView(selection: $tab) {
            GeneralSettings(model: model)
                .tabItem { Label("General", systemImage: "gearshape") }
                .tag("general")
            MacsSettings(model: model)
                .tabItem { Label("Macs", systemImage: "macmini") }
                .tag("macs")
            ClaudeSettings(model: model)
                .tabItem { Label("Claude", systemImage: "macwindow.on.rectangle") }
                .tag("claude")
        }
        .frame(width: 680)
        .onAppear { RelayEnvironment.applyAppearance() }
    }
}

// MARK: General

private struct GeneralSettings: View {
    let model: AppModel

    var body: some View {
        Form {
            Section {
                Toggle("Open Relay at login", isOn: Binding(get: { model.openAtLogin.isOn },
                                                            set: { model.openAtLogin.set($0) }))
                    .disabled(model.environment.isSandbox)
            } footer: {
                Text("Relay lives in the menu bar. Your chats keep running on their Mac whether or not it's open.")
                    .font(.system(size: 11.5)).foregroundStyle(.secondary)
            }
            Section {
                Toggle("Notify me when a chat finishes", isOn: Binding(get: { model.chatNotifySetting.isOn },
                                                                       set: { model.chatNotifySetting.set($0) }))
                if model.chatNotifier.permission == .denied {
                    HStack {
                        Text("Notifications for Relay are turned off in System Settings.")
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("Open Notification Settings…") { model.chatNotifier.openSystemSettings() }
                    }
                }
            } footer: {
                Text("Relay says when a chat finishes, needs you or stops, so one that moves to Idle doesn't go unseen. Click it to open your chats in Claude.")
                    .font(.system(size: 11.5)).foregroundStyle(.secondary)
            }
            Section("About") {
                LabeledContent("Relay", value: Self.version)
                if let claude = model.store?.claude?.version {
                    LabeledContent("Claude Code on \(model.activeName)", value: claude)
                }
                if let sandbox = model.environment.sandbox {
                    LabeledContent("Trial run in", value: tilde(sandbox.path))
                }
            }
        }
        .formStyle(.grouped)
        .frame(height: 440)
        .task { await model.chatNotifier.refresh() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.chatNotifier.refresh() }
        }
    }

    static var version: String {
        let info = Bundle.main.infoDictionary
        let short = info?["CFBundleShortVersionString"] as? String ?? "development"
        let build = info?["CFBundleVersion"] as? String
        return build.map { "\(short) (\($0))" } ?? short
    }
}

// MARK: Macs

private struct MacsSettings: View {
    let model: AppModel
    @Environment(\.openWindow) private var openWindow
    @State private var selection: String?

    var body: some View {
        HStack(spacing: 0) {
            VStack(spacing: 0) {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(model.hosts.hosts) { host in
                            Button { selection = host.id } label: {
                                MacListRow(host: host, active: model.activeHost?.id == host.id,
                                           selected: selection == host.id)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(8)
                }
                HStack(spacing: 0) {
                    Button {
                        model.setupStart = .place
                        openWindow(id: PanelWindow.setup)
                        NSApp.activate()
                    } label: {
                        Image(systemName: "plus").frame(width: 24, height: 22)
                    }
                    .help("Add a Mac: this one, or another with a pairing link")
                    Divider().frame(height: 14)
                    Button {
                        if let selection { confirmForget(selection) }
                    } label: {
                        Image(systemName: "minus").frame(width: 24, height: 22)
                    }
                    .disabled(selection == nil || localStillInstalled)
                    .help(localStillInstalled ? "Relay Host runs on this Mac. Turn it off first, below."
                          : "Forget the Mac chosen. Relay keeps running on it.")
                    Spacer()
                }
                .buttonStyle(.borderless)
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
            }
            .frame(width: 210)
            .background(Color.primary.opacity(0.025))
            Divider()
            Group {
                if let host = model.hosts.host(selection) {
                    MacDetail(model: model, host: host)
                        .id(host.id)
                } else {
                    ContentUnavailableView("No Mac yet", systemImage: "macmini",
                                           description: Text("Add this Mac, or another one with a pairing link."))
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(height: ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETTINGS_HEIGHT"].flatMap { Double($0) } ?? 540)
        .onAppear { selection = selection ?? model.activeHost?.id ?? model.hosts.hosts.first?.id }
        .onChange(of: model.hosts.hosts) { _, hosts in
            if model.hosts.host(selection) == nil { selection = model.activeHost?.id ?? hosts.first?.id }
        }
    }

    /// This Mac is chosen and its Relay Host is installed: it would join the list again at once.
    private var localStillInstalled: Bool {
        model.hosts.host(selection)?.isLocal == true && LocalHost.existing(model.environment) != .none
    }

    private func confirmForget(_ id: String) {
        guard let host = model.hosts.host(id) else { return }
        let alert = NSAlert()
        alert.alertStyle = .warning
        if host.isLocal {
            alert.messageText = "Remove This Mac from Relay's list?"
            alert.informativeText = "Relay Host is turned off here. Set it up again any time with Add a Mac."
        } else {
            alert.messageText = "Forget \(host.name)?"
            alert.informativeText = "This Mac stops following it, and its token is removed from the Keychain. Relay keeps running there, with its accounts and chats."
        }
        alert.addButton(withTitle: host.isLocal ? "Remove" : "Forget")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn { model.forget(id) }
    }
}

private struct MacListRow: View {
    let host: SavedHost
    let active: Bool
    let selected: Bool
    @State private var hovering = false

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: MacKind(host.model).symbol)
                .font(.system(size: 15, weight: .light))
                .foregroundStyle(selected ? Color.white : Theme.primary)
                .frame(width: 26)
            VStack(alignment: .leading, spacing: 1) {
                Text(host.name).font(.system(size: 13)).lineLimit(1)
                    .foregroundStyle(selected ? Color.white : Theme.primary)
                Text(active ? "In the menu bar" : host.isLocal ? "Relay Host on this Mac" : HostStore.shortName(of: host.url))
                    .font(.system(size: 11)).lineLimit(1)
                    .foregroundStyle(selected ? Color.white.opacity(0.8) : Theme.secondary)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 8)
        .frame(height: 40)
        .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
            .fill(selected ? Color.accentColor : Theme.primary.opacity(hovering ? 0.05 : 0)))
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? [.isSelected, .isButton] : .isButton)
    }
}

/// One Mac: what it is, following it in the menu bar, and, for the one the menu bar follows, its own settings.
private struct MacDetail: View {
    let model: AppModel
    let host: SavedHost
    @State private var access: Access?
    @State private var devices: DeviceList?
    @State private var problem: String?
    @State private var pairing = false
    @State private var turningOff = false
    @State private var enabling = false
    @Environment(\.openWindow) private var openWindow

    private var active: Bool { model.activeHost?.id == host.id }
    private var store: HostStore? { active ? model.store : nil }

    var body: some View {
        Form {
            Section {
                HStack(spacing: 14) {
                    Image(systemName: MacKind(host.model).symbol)
                        .font(.system(size: 34, weight: .ultraLight))
                        .frame(width: 52)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Text(host.name).font(.system(size: 15, weight: .semibold)).lineLimit(1)
                            if !host.isLocal {
                                Button(action: rename) {
                                    Image(systemName: "pencil").font(.system(size: 11, weight: .medium))
                                }
                                .buttonStyle(.borderless)
                                .help("Rename it here. Its own name stays on that Mac.")
                                .accessibilityLabel("Rename \(host.name)")
                            }
                        }
                        Text(host.isLocal ? ThisMac.current.name : host.url.absoluteString)
                            .font(.system(size: 11.5)).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                    Spacer()
                    if active {
                        Label(connectionWords, systemImage: "circle.fill")
                            .labelStyle(StatusLabelStyle(color: connectionColor))
                            .font(.system(size: 11.5))
                    } else {
                        Button("Show in Menu Bar") { model.activate(host.id) }
                    }
                }
                .padding(.vertical, 4)
            }
            if !active {
                Section {
                    Text("Relay shows one Mac at a time. Show \(host.name) in the menu bar to see its accounts and change its settings. Each Mac keeps running whichever one shows.")
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
            } else if let store, store.isLoaded {
                accounts(store)
                running(store)
                reach(store)
            }
            if let problem {
                Section { Text(problem).font(.system(size: 12)).foregroundStyle(Theme.problem).textSelection(.enabled) }
            }
            ending
        }
        .formStyle(.grouped)
        .task(id: active && model.store?.isLoaded == true) { await loadReach() }
        .sheet(isPresented: $pairing) {
            if let store { PairSheet(store: store, hostName: host.isLocal ? ThisMac.current.name : host.name) }
        }
    }

    // MARK: Sections

    private func accounts(_ store: HostStore) -> some View {
        Section {
            ForEach(store.plans) { plan in
                HStack(spacing: 10) {
                    Circle().fill(plan.current ? Color.primary : .clear)
                        .overlay(Circle().strokeBorder(Color.secondary, lineWidth: plan.current ? 0 : 1))
                        .frame(width: 7, height: 7)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(plan.displayName).font(.system(size: 13, weight: plan.current ? .medium : .regular))
                        Text(accountLine(plan)).font(.system(size: 11))
                            .foregroundStyle(plan.note(at: .now)?.warns == true ? Theme.signal : .secondary)
                    }
                    Spacer()
                    // As the panel has it: a signed-out account, or one about to be, offers its sign-in at once.
                    if plan.note(at: .now)?.warns == true {
                        Button("Sign In…") {
                            openWindow(id: PanelWindow.signIn, value: plan.id)
                            NSApp.activate()
                        }
                    }
                    Menu {
                        Button("Sign In Again…") {
                            openWindow(id: PanelWindow.signIn, value: plan.id)
                            NSApp.activate()
                        }
                        Button("Remove…", role: .destructive) { confirmRemove(plan, store: store) }
                            .disabled(plan.current)
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .fixedSize()
                    .help(plan.current ? "Everything runs on \(plan.displayName). Switch to another account to remove it."
                          : "Sign \(plan.displayName) in again, or remove it")
                }
            }
            Button("Add Account…") {
                openWindow(id: PanelWindow.addAccount)
                NSApp.activate()
            }
        } header: {
            Text("Claude accounts")
        } footer: {
            Text("Every chat runs on one account at a time. Switch moves them all, from the menu bar.")
                .font(.system(size: 11.5)).foregroundStyle(.secondary)
        }
    }

    private func running(_ store: HostStore) -> some View {
        Section("While Relay runs") {
            Picker(selection: Binding(get: { store.settings?.approvals ?? .bypass },
                                      set: { confirmApprovals($0, store: store) })) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Run without asking")
                    Text("Claude works while you're away. Its questions and plans still come to you.")
                        .font(.system(size: 11)).foregroundStyle(.secondary)
                }
                .tag(HostSettings.Approvals.bypass)
                VStack(alignment: .leading, spacing: 1) {
                    Text("Ask in Claude's apps")
                    Text("Claude asks before it runs a command or changes a file.")
                        .font(.system(size: 11)).foregroundStyle(.secondary)
                }
                .tag(HostSettings.Approvals.ask)
            } label: {
                Text("When Claude wants to use a tool")
            }
            .pickerStyle(.radioGroup)
            .disabled(store.settings == nil || store.waitReason != nil)
            .help(store.waitReason ?? "For every chat on \(host.isLocal ? "this Mac" : host.name)")
            Toggle(isOn: Binding(get: { store.settings?.keepAwake ?? false }, set: { on in
                Task {
                    do { try await store.setKeepAwake(on) } catch { problem = error.localizedDescription }
                }
            })) {
                Text("Keep \(host.isLocal ? "this Mac" : host.name) awake while it's plugged in")
                Text("Chats stop while a Mac sleeps. The display can still turn off.")
            }
            .disabled(store.settings == nil)
            if let claude = store.claude?.version {
                LabeledContent("Claude Code", value: claude)
            }
        }
    }

    private func reach(_ store: HostStore) -> some View {
        Section {
            if let access {
                LabeledContent("Remote access") {
                    switch access.state {
                    case .on:
                        Text("On").foregroundStyle(.secondary)
                    case .ready:
                        Button(enabling ? "Turning On…" : "Turn On") { enable(store) }.disabled(enabling)
                    default:
                        Text("Unavailable").foregroundStyle(.secondary)
                    }
                }
                if let detail = access.detail ?? access.address.map({ "Other Macs reach it at \($0), over Tailscale: your tailnet only, nothing on the internet." }) {
                    Text(detail).font(.system(size: 11.5)).foregroundStyle(.secondary).textSelection(.enabled)
                }
                Button("Pair a Mac…") { pairing = true }
                    .disabled(access.state != .on)
                    .help(access.state == .on ? "Make a one-time link that pairs another Mac with this one"
                          : "Turn on remote access first")
            } else {
                LabeledContent("Remote access") { ProgressView().controlSize(.small) }
            }
            if let devices, devices.devices.contains(where: { !$0.local }) {
                ForEach(devices.devices.filter { !$0.local }) { device in
                    HStack {
                        Image(systemName: "link").foregroundStyle(.secondary).frame(width: 20)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(device.name + (device.id == devices.you ? " (this Mac)" : ""))
                            Text(seen(device)).font(.system(size: 11)).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if device.id != devices.you {
                            Button("Remove") { forget(device, store: store) }
                                .help("\(device.name) can no longer reach Relay here")
                        }
                    }
                }
            }
        } header: {
            Text("Other Macs")
        }
    }

    @ViewBuilder private var ending: some View {
        Section {
            if host.isLocal {
                Button(turningOff ? "Turning Off…" : "Turn Off Relay Host…", role: .destructive) { confirmTurnOff() }
                    .disabled(turningOff || model.localHost.existing != .ours)
                    .help(model.localHost.existing == .ours ? "Stops its folders and chats, and keeps it from starting at login. Its accounts stay."
                          : "Relay Host here was installed outside Relay, so it's turned off where it was installed.")
            } else if !active || model.store == nil || model.store?.connection == .unauthorized {
                // Only when this Mac's token for it is gone or refused: otherwise there's nothing to pair again.
                Button("Pair Again…") {
                    model.setupStart = .pair(nil)
                    openWindow(id: PanelWindow.setup)
                    NSApp.activate()
                }
            }
        }
    }

    // MARK: Words

    private var connectionWords: String {
        switch model.store?.connection {
        case .live: "Connected"
        case .connecting, .reconnecting: "Connecting…"
        case .unauthorized: "Token refused"
        default: host.isLocal ? "Not running" : "Not connected"
        }
    }

    private var connectionColor: Color {
        switch model.store?.connection {
        case .live: .green
        case .connecting, .reconnecting: .secondary
        default: Theme.signal
        }
    }

    private func accountLine(_ plan: Plan) -> String {
        if let note = plan.note(at: .now), note.replacesUsage { return note.text }
        return [plan.account, plan.current ? "Everything runs on it" : nil].compactMap { $0 }.joined(separator: " · ")
    }

    private func seen(_ device: Device) -> String {
        guard let last = device.lastSeen else { return "Paired, not seen yet" }
        return "Last seen " + Date(timeIntervalSince1970: last).formatted(.relative(presentation: .named))
    }

    // MARK: Acting

    private func rename() {
        let alert = NSAlert()
        alert.messageText = "Rename \(host.name)"
        alert.informativeText = "What Relay calls it on this Mac. Leave it empty for its own name."
        let field = NSTextField(string: host.customName ? host.name : "")
        field.placeholderString = model.store?.host?.name ?? host.name
        field.frame = NSRect(x: 0, y: 0, width: 260, height: 24)
        alert.accessoryView = field
        alert.addButton(withTitle: "Rename")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        model.hosts.rename(host.id, to: field.stringValue, own: model.store?.host?.name)
    }

    private func loadReach() async {
        guard let store = model.store, active, store.isLoaded else { return }
        async let reach = try? store.access()
        async let paired = try? store.devices()
        (access, devices) = await (reach, paired)
    }

    private func enable(_ store: HostStore) {
        enabling = true
        problem = nil
        Task {
            do { access = try await store.enableAccess() } catch { problem = error.localizedDescription }
            enabling = false
        }
    }

    private func forget(_ device: Device, store: HostStore) {
        Task {
            do {
                try await store.forgetDevice(device.id)
                devices = try? await store.devices()
            } catch {
                problem = error.localizedDescription
            }
        }
    }

    /// A change starts every folder and chat on the Mac again, so it's asked first.
    private func confirmApprovals(_ approvals: HostSettings.Approvals, store: HostStore) {
        guard approvals != (store.settings?.approvals ?? .bypass) else { return }
        let alert = NSAlert()
        alert.messageText = approvals == .ask ? "Ask before Claude uses a tool?" : "Let Claude use tools without asking?"
        alert.informativeText = "Relay starts every folder and chat on \(host.isLocal ? "this Mac" : host.name) again with it. Chats from the last day carry on, replies under way included."
        alert.addButton(withTitle: "Start Again")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        Task {
            do { try await store.setApprovals(approvals) } catch { problem = error.localizedDescription }
        }
    }

    private func confirmRemove(_ plan: Plan, store: HostStore) {
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "Remove \(plan.displayName)?"
        alert.informativeText = "Relay signs it out on \(host.isLocal ? "this Mac" : host.name) and stops showing it. Its Claude account and chats aren't touched."
        alert.addButton(withTitle: "Remove")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        Task {
            do { try await store.removePlan(plan.id) } catch { problem = error.localizedDescription }
        }
    }

    private func confirmTurnOff() {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = "Turn off Relay Host on this Mac?"
        alert.informativeText = "Its folders stop serving, the chats it runs stop, and it no longer starts at login. Its accounts stay, for when you set it up again."
        alert.addButton(withTitle: "Turn Off")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        turningOff = true
        Task {
            do { try await model.turnOffHere() } catch { problem = error.localizedDescription }
            turningOff = false
        }
    }
}

private struct StatusLabelStyle: LabelStyle {
    let color: Color
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 5) {
            configuration.icon.font(.system(size: 6)).foregroundStyle(color)
            configuration.title.foregroundStyle(.secondary)
        }
    }
}

// MARK: Pairing another Mac

/// A one-time link that pairs another Mac, made the moment the sheet opens: copy it, and paste it into Relay there.
private struct PairSheet: View {
    let store: HostStore
    let hostName: String
    @Environment(\.dismiss) private var dismiss
    @State private var pairing: Pairing?
    @State private var problem: String?
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Pair a Mac with \(hostName)").font(Theme.title).foregroundStyle(Theme.primary)
                Text("Copy this link, then paste it into Relay on the other Mac, at Add a Mac. With Universal Clipboard, copying here is enough.")
                    .font(Theme.control).foregroundStyle(Theme.secondary).lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let link = pairing?.link {
                Text(link)
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(Theme.primary)
                    .lineLimit(3)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                        .fill(Theme.primary.opacity(0.06)))
                if let expires = pairing?.expiresAt {
                    TimelineView(.periodic(from: .now, by: 1)) { context in
                        Text(left(until: expires, now: context.date))
                            .font(.system(size: 11.5)).monospacedDigit().foregroundStyle(Theme.muted)
                    }
                }
            } else if let problem {
                ProblemText(text: problem)
            } else {
                ProgressView().controlSize(.small)
            }
            HStack {
                Spacer()
                Button("Done") { dismiss() }.buttonStyle(PillButtonStyle())
                Button(copied ? "Copied" : "Copy Link") { copy() }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .keyboardShortcut(.defaultAction)
                    .disabled(pairing?.link == nil)
            }
        }
        .padding(24)
        .frame(width: 460)
        .task {
            do {
                let made = try await store.createPairing()
                pairing = made.pairing
                if made.pairing.link == nil { problem = made.access.detail ?? "Turn on remote access first." }
            } catch {
                problem = error.localizedDescription
            }
        }
    }

    private func copy() {
        guard let link = pairing?.link else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(link, forType: .string)
        withAnimation(Theme.quick) { copied = true }
    }

    private func left(until expires: Double, now: Date) -> String {
        let seconds = Int(expires - now.timeIntervalSince1970)
        guard seconds > 0 else { return "This link has run out. Close this and make another." }
        return "Works once, for \(seconds / 60):\(String(format: "%02d", seconds % 60)) more."
    }
}
