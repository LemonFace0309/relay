import AppKit
import RelayHostKit
import SwiftUI

/* ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
 * SETTINGS
 *
 * The places Claude runs, and Relay's own few settings: one window, one sidebar, no tabs.
 *
 *   ┌──────────────┬──────────────────────────────────────────┐  720 × 540, no title bar
 *   │ ● ● ●        │                                          │
 *   │ General      │  [drawn Mac]  Mac mini                   │  a Mac's page: setup's drawing of it, its light
 *   │ Claude app   │               Runs your chats in gleam…  │  on while it's connected, and what runs there
 *   │ Macs         │                                          │
 *   │ ▭ This Mac   │  Accounts                                │  each group on one quiet card, its rows apart by
 *   │ ▭ Mac mini ▤ │  ● Personal  pe•••@example.com · In use    │  space alone: no rules between them
 *   │ + Add a Mac… │  …                                       │
 *   └──────────────┴──────────────────────────────────────────┘
 *
 * ▤ marks the Mac the menu bar shows. A Mac it doesn't show offers to show it, as its settings come from there.
 * ───────────────────────────────────────────────────────────────────────────────────────────────────────────────── */

enum SettingsMetrics {
    static let width: CGFloat = 720
    static let height: CGFloat = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETTINGS_HEIGHT"]
        .flatMap { Double($0) }.map { CGFloat($0) } ?? 540
    static let sidebar: CGFloat = 196
    static let gutter: CGFloat = 28
    static let title = Font.system(size: 20, weight: .semibold)
}

/// What the window shows: Relay's own settings, Claude as each account, or one Mac.
enum SettingsPane: Hashable {
    case general, claude
    case mac(String)
}

/// Relay's settings: General, Claude as each account, and the Macs where Claude runs, each with its own.
struct SettingsWindow: View {
    let model: AppModel
    @State private var pane: SettingsPane?

    var body: some View {
        HStack(spacing: 0) {
            SettingsSidebar(model: model, pane: $pane)
                .frame(width: SettingsMetrics.sidebar)
            Group {
                switch pane ?? .general {
                case .general: GeneralPane(model: model)
                case .claude: ClaudeSettings(model: model)
                case .mac(let id):
                    if let host = model.hosts.host(id) {
                        MacPane(model: model, host: host).id(host.id)
                    } else {
                        GeneralPane(model: model)
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        }
        .frame(width: SettingsMetrics.width, height: SettingsMetrics.height)
        .background(Color(nsColor: .windowBackgroundColor).ignoresSafeArea())
        .onAppear {
            RelayEnvironment.applyAppearance()
            if pane == nil { pane = asked(SetupTour.state.settingsTab) ?? first }
        }
        .onChange(of: SetupTour.state.settingsTab) { _, tab in if let tab = asked(tab) { pane = tab } }
        .onChange(of: model.hosts.hosts) { _, _ in
            if case .mac(let id) = pane, model.hosts.host(id) == nil { pane = first }
        }
    }

    /// The Mac the menu bar shows, where most settings are; else General.
    private var first: SettingsPane {
        let environment = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETTINGS_TAB"]
        return asked(environment) ?? model.activeHost.map { .mac($0.id) } ?? .general
    }

    /// A pane a development capture or tour asks for: general, claude, or macs for the Mac the menu bar shows.
    private func asked(_ tab: String?) -> SettingsPane? {
        switch tab {
        case "general": .general
        case "claude": .claude
        case "macs": model.activeHost.map { .mac($0.id) }
        case "local": model.hosts.local.map { .mac($0.id) }
        default: nil
        }
    }
}

// MARK: The sidebar

private struct SettingsSidebar: View {
    let model: AppModel
    @Binding var pane: SettingsPane?
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            SidebarRow(title: "General", selected: pane == .general) {
                Image(systemName: "gearshape")
            } choose: { pane = .general }
            .tourTarget("settings.general")
            SidebarRow(title: "Claude app", selected: pane == .claude) {
                if let claude = model.claudeApps.claude {
                    Image(nsImage: NSWorkspace.shared.icon(forFile: claude.path)).resizable().frame(width: 17, height: 17)
                } else {
                    Image(systemName: "macwindow")
                }
            } choose: { pane = .claude }
            .tourTarget("settings.claude")
            Text("Macs")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(Theme.muted)
                .padding(.leading, 8)
                .padding(.top, 16)
                .padding(.bottom, 4)
                .accessibilityAddTraits(.isHeader)
            ForEach(model.hosts.hosts) { host in
                // Which Mac the menu bar shows matters only once there's a choice.
                SidebarRow(title: host.name, selected: pane == .mac(host.id),
                           shown: model.hosts.hosts.count > 1 && model.activeHost?.id == host.id) {
                    Image(systemName: MacKind(host.model).symbol)
                } choose: { pane = .mac(host.id) }
                .tourTarget("settings.mac.\(host.isLocal ? "local" : host.name)")
            }
            Button {
                model.setupStart = .place
                openWindow(id: PanelWindow.setup)
                NSApp.activate()
            } label: {
                Label("Add a Mac…", systemImage: "plus")
                    .labelStyle(SidebarLabelStyle())
                    .padding(.horizontal, 8)
                    .frame(height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(QuietButtonStyle(font: .system(size: 13), rest: Theme.secondary))
            .help("Set Relay up on this Mac, or pair with another with a link")
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 10)
        .padding(.top, 20)
        .frame(maxHeight: .infinity, alignment: .top)
        // Up under the window's buttons, as a sidebar runs.
        .background(Theme.primary.opacity(0.035).ignoresSafeArea())
    }
}

/// A sidebar row: its symbol in one column, its name on one edge, and, for the Mac the menu bar shows, its mark.
private struct SidebarRow<Icon: View>: View {
    let title: String
    let selected: Bool
    var shown = false
    @ViewBuilder let icon: Icon
    let choose: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: choose) {
            HStack(spacing: 8) {
                icon
                    .font(.system(size: 13))
                    .foregroundStyle(selected ? Color.accentColor : Theme.secondary)
                    .frame(width: 20)
                Text(title).font(.system(size: 13)).foregroundStyle(Theme.primary).lineLimit(1)
                Spacer(minLength: 4)
                if shown {
                    Image(systemName: "menubar.rectangle")
                        .font(.system(size: 11))
                        .foregroundStyle(Theme.muted)
                        .help("The menu bar shows this Mac")
                        .accessibilityLabel("In the menu bar")
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 28)
            .background(RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(selected ? Color.accentColor.opacity(0.14) : Theme.primary.opacity(hovering ? 0.05 : 0)))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .animation(.easeOut(duration: 0.15), value: hovering)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }
}

private struct SidebarLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 8) {
            configuration.icon.font(.system(size: 11, weight: .medium)).frame(width: 20)
            configuration.title
        }
    }
}

// MARK: What every pane shares

/// A pane: its header, then its groups, in one column that scrolls when it must.
struct PaneLayout<Header: View, Content: View>: View {
    @ViewBuilder let header: Header
    @ViewBuilder let content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                header
                content
            }
            .padding(.horizontal, SettingsMetrics.gutter)
            .padding(.top, 14)
            .padding(.bottom, 28)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollBounceBehavior(.basedOnSize)
    }
}

/// A pane's title, and what it's for when it needs saying.
struct PaneTitle: View {
    let title: String
    var subtitle: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(SettingsMetrics.title).tracking(-0.2).foregroundStyle(Theme.primary)
                .accessibilityAddTraits(.isHeader)
            if let subtitle {
                Text(subtitle).font(.system(size: 12.5)).foregroundStyle(Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// A group of rows on one quiet card, under a quiet label: its rows apart by space, not by rules.
struct SettingsGroup<Content: View>: View {
    var title: String?
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            if let title {
                Text(title)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Theme.muted)
                    .padding(.leading, 14)
                    .accessibilityAddTraits(.isHeader)
            }
            VStack(alignment: .leading, spacing: 0) { content }
                .padding(.horizontal, 14)
                .padding(.vertical, 5)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.primary.opacity(0.035)))
        }
    }
}

/// One setting: its name, a line about it when that helps, and its control on the right.
struct SettingRow<Control: View>: View {
    let title: String
    var detail: String?
    var warns = false
    @ViewBuilder let control: Control

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13)).foregroundStyle(Theme.primary)
                if let detail {
                    Text(detail).font(.system(size: 11.5)).foregroundStyle(warns ? Theme.signal : Theme.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
            Spacer(minLength: 12)
            control
        }
        .padding(.vertical, 8)
        .frame(minHeight: 38)
    }
}

/// A switch for a row, in the size the rows use.
struct RowSwitch: View {
    let label: String
    let isOn: Binding<Bool>

    var body: some View {
        Toggle(label, isOn: isOn).labelsHidden().toggleStyle(.switch).controlSize(.small)
    }
}

/// Text that acts, inside a row: the accent at rest, as a link reads.
struct RowButtonStyle: ButtonStyle {
    var tone = Color.accentColor

    func makeBody(configuration: Configuration) -> some View {
        // Clicks land 6 points above and below the words too, a hit area 28 tall, as the panel's rows have.
        QuietButtonStyle.Quiet(label: configuration.label.padding(.vertical, 6), font: .system(size: 12.5), rest: tone,
                               pressed: configuration.isPressed)
            .padding(.vertical, -6)
    }
}

// MARK: General

private struct GeneralPane: View {
    let model: AppModel

    var body: some View {
        PaneLayout {
            PaneTitle(title: "General")
        } content: {
            SettingsGroup {
                SettingRow(title: "Open Relay at login") {
                    RowSwitch(label: "Open Relay at login",
                              isOn: Binding(get: { model.openAtLogin.isOn }, set: { model.openAtLogin.set($0) }))
                        .disabled(model.environment.isSandbox && !SetupTour.requested)
                }
                SettingRow(title: "Notify me when a chat finishes", detail: notifyDetail,
                           warns: model.chatNotifier.permission == .denied) {
                    HStack(spacing: 10) {
                        if model.chatNotifier.permission == .denied {
                            Button("Open Settings…") { model.chatNotifier.openSystemSettings() }
                                .buttonStyle(RowButtonStyle())
                        } else if NotificationAsk(wanted: model.chatNotifySetting.isOn,
                                                  permission: model.chatNotifier.permission) == .allow {
                            // As the panel's: macOS asks from this click, with Relay in front, once.
                            Button(NotificationAsk.allow.action) { Task { await model.chatNotifier.requestPermission() } }
                                .buttonStyle(RowButtonStyle())
                                .disabled(model.chatNotifier.asking)
                                .help("macOS asks once whether Relay may show notifications")
                        }
                        RowSwitch(label: "Notify me when a chat finishes",
                                  isOn: Binding(get: { model.chatNotifySetting.isOn },
                                                set: { model.chatNotifySetting.set($0) }))
                    }
                }
                SettingRow(title: "Version") {
                    Text(Self.version).font(.system(size: 12.5)).monospacedDigit().foregroundStyle(Theme.muted)
                }
                if let sandbox = model.environment.sandbox, !SetupTour.requested {
                    SettingRow(title: "Trial run in", detail: tilde(sandbox.path)) { EmptyView() }
                }
            }
        }
        .task { await model.chatNotifier.refresh() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.chatNotifier.refresh() }
        }
    }

    /// What a notification is for; where macOS asks while it does; or that they're off.
    private var notifyDetail: String {
        if model.chatNotifier.permission == .denied { return "Notifications for Relay are off in System Settings." }
        if model.chatNotifier.asking, model.chatNotifier.permission == .undecided { return NotificationAsk.asking.text }
        return "When a chat finishes, needs you or stops, so one that moves to Idle isn't missed."
    }

    static var version: String {
        let info = Bundle.main.infoDictionary
        let short = info?["CFBundleShortVersionString"] as? String ?? "development"
        let build = info?["CFBundleVersion"] as? String
        return build.map { "\(short) (\($0))" } ?? short
    }
}

// MARK: A Mac

/// One Mac: setup's drawing of it, what runs there, and, for the one the menu bar shows, its own settings.
private struct MacPane: View {
    let model: AppModel
    let host: SavedHost
    @State private var access: Access?
    @State private var devices: DeviceList?
    @State private var problem: String?
    @State private var pairing = false
    @State private var turningOff = false
    @State private var enabling = false
    /// The account whose name is a field, one at a time.
    @State private var renaming: AccountRename?
    /// Which account's name field has focus, by its plan.
    @FocusState private var naming: String?
    @Environment(\.openWindow) private var openWindow

    private var active: Bool { model.activeHost?.id == host.id }
    private var store: HostStore? { active ? model.store : nil }
    private var live: Bool { store?.connection == .live }
    /// "this Mac", or the Mac's name.
    private var place: String { host.isLocal ? "this Mac" : host.name }

    var body: some View {
        PaneLayout {
            header
        } content: {
            if let problem { ProblemText(text: problem) }
            if !active {
                Button("Show in Menu Bar") { model.activate(host.id) }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .tourTarget("settings.show")
            } else if let store, store.isLoaded {
                accounts(store)
                running(store)
                reach(store)
            }
            ending
        }
        .task(id: active && model.store?.isLoaded == true) { await loadReach() }
        .sheet(isPresented: $pairing) {
            if let store { PairSheet(store: store, hostName: host.isLocal ? ThisMac.current.name : host.name) }
        }
        .onChange(of: SetupTour.state.pairSheet) { _, open in pairing = open }
    }

    // MARK: Its header

    /// The drawing, lit while Relay there is connected, its name, and the one line that says what runs there.
    private var header: some View {
        HStack(alignment: .center, spacing: 18) {
            DeviceArt(kind: DeviceArt.Kind(host.model ?? (host.isLocal ? ThisMac.current.model : nil)), width: 82,
                      lit: 0, tone: Theme.primary, shadow: true, light: live)
                .frame(width: 92, height: 64)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(host.name).font(SettingsMetrics.title).tracking(-0.2).foregroundStyle(Theme.primary)
                        .lineLimit(1)
                        .accessibilityAddTraits(.isHeader)
                    if !host.isLocal {
                        Button(action: rename) {
                            Image(systemName: "pencil").font(.system(size: 11, weight: .medium))
                                .frame(width: 22, height: 22).contentShape(Rectangle())
                        }
                        .buttonStyle(QuietButtonStyle(rest: Theme.muted))
                        .help("Rename it here. Its own name stays on that Mac.")
                        .accessibilityLabel("Rename \(host.name)")
                    }
                }
                Text(what.text).font(.system(size: 12.5)).foregroundStyle(what.warns ? Theme.signal : Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// Where chats run: on this Mac, in its folders. Or why its settings can't show.
    private var what: (text: String, warns: Bool) {
        guard active else {
            return ("The menu bar shows \(model.activeHost?.name ?? "another Mac"). Show this one there to change its settings.",
                    false)
        }
        guard let store, store.isLoaded else {
            switch model.store?.connection {
            case .unauthorized?: return ("It refused this Mac's token. Pair again.", true)
            case .offline?, nil: return (host.isLocal ? "Relay Host isn't running here." : "Not connected.", true)
            default: return ("Connecting…", false)
            }
        }
        let names = store.folders.map(\.name).sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        if names.isEmpty { return ("Runs your chats. No folders yet: add them from the menu bar.", false) }
        let shown = names.count > 3 ? Array(names.prefix(3)) + ["\(names.count - 3) more"] : names
        return ("Runs your chats in " + ListFormatter.localizedString(byJoining: shown), false)
    }

    // MARK: Its groups

    private func accounts(_ store: HostStore) -> some View {
        SettingsGroup(title: "Accounts") {
            ForEach(store.plans) { plan in
                AccountSettingRow(plan: plan, rename: $renaming, naming: $naming, save: { saveRename(store) },
                                  signIn: { signIn(plan) }, remove: { confirmRemove(plan, store: store) })
            }
            Button {
                openWindow(id: PanelWindow.addAccount)
                NSApp.activate()
            } label: {
                Label("Add account…", systemImage: "plus").labelStyle(AddLabelStyle())
            }
            .buttonStyle(QuietButtonStyle(font: .system(size: 12.5), rest: Theme.secondary))
            .padding(.vertical, 9)
            .help("Sign another Claude account in, to switch to when one runs out")
        }
    }

    private func running(_ store: HostStore) -> some View {
        SettingsGroup(title: "Chats on \(place)") {
            SettingRow(title: "Ask before running commands", detail: "Claude asks in its apps first") {
                RowSwitch(label: "Ask before running commands",
                          isOn: Binding(get: { store.settings?.approvals == .ask },
                                        set: { confirmApprovals($0 ? .ask : .bypass, store: store) }))
                    .disabled(store.settings == nil || store.waitReason != nil)
                    .help(store.waitReason ?? "For every chat on \(place)")
            }
            SettingRow(title: "Keep awake while plugged in", detail: "Chats stop while it sleeps") {
                RowSwitch(label: "Keep awake while plugged in", isOn: Binding(get: { store.settings?.keepAwake ?? false },
                                                                               set: { on in setKeepAwake(on, store) }))
                    .disabled(store.settings == nil)
            }
            if let claude = store.claude?.version {
                SettingRow(title: "Claude Code") {
                    Text(claude).font(.system(size: 12.5)).monospacedDigit().foregroundStyle(Theme.muted)
                }
            }
        }
    }

    private func reach(_ store: HostStore) -> some View {
        SettingsGroup(title: "Access to \(place)") {
            if let access {
                SettingRow(title: "Remote access", detail: reachDetail(access), warns: access.state == .unavailable) {
                    switch access.state {
                    case .on:
                        Text("On").font(.system(size: 12.5)).foregroundStyle(Theme.muted)
                    case .ready:
                        Button(enabling ? "Turning On…" : "Turn On") { enable(store) }
                            .buttonStyle(PillButtonStyle(compact: true))
                            .disabled(enabling)
                    default:
                        EmptyView()
                    }
                }
                if access.state == .on {
                    SettingRow(title: "Give another Mac access", detail: "A one-time link to paste into Relay on that Mac") {
                        Button("Make Link…") { pairing = true }
                            .buttonStyle(RowButtonStyle())
                            .tourTarget("settings.pair")
                    }
                }
            } else {
                SettingRow(title: "Remote access") { Spinner(size: 10) }
            }
            if let devices {
                ForEach(devices.devices.filter { !$0.local }) { device in
                    SettingRow(title: device.name, detail: device.id == devices.you ? "This Mac" : seen(device)) {
                        if device.id != devices.you {
                            Button("Remove") { forget(device, store: store) }
                                .buttonStyle(RowButtonStyle(tone: Theme.secondary))
                                .help("\(device.name) can no longer reach Relay here")
                        }
                    }
                }
            }
        }
    }

    /// The way out: turning Relay Host off here, pairing again, or forgetting the Mac.
    @ViewBuilder private var ending: some View {
        HStack(spacing: 20) {
            if host.isLocal, model.localHost.existing == .ours {
                Button(turningOff ? "Turning Off…" : "Turn Off Relay Host…") { confirmTurnOff() }
                    .buttonStyle(RowButtonStyle(tone: Theme.problem))
                    .disabled(turningOff)
                    .help("Stops its folders and chats, and keeps it from starting at login. Its accounts stay.")
            } else if host.isLocal, model.localHost.existing == .none {
                Button("Remove from List…") { confirmForget() }
                    .buttonStyle(RowButtonStyle(tone: Theme.problem))
            }
            if !host.isLocal {
                if !active || model.store == nil || model.store?.connection == .unauthorized {
                    // Only when this Mac's token for it is gone or refused: otherwise there's nothing to pair again.
                    Button("Pair Again…") {
                        model.setupStart = .pair(nil)
                        openWindow(id: PanelWindow.setup)
                        NSApp.activate()
                    }
                    .buttonStyle(RowButtonStyle())
                }
                Button("Forget \(host.name)…") { confirmForget() }
                    .buttonStyle(RowButtonStyle(tone: Theme.problem))
                    .help("This Mac stops following it. Relay keeps running there.")
            }
        }
        .padding(.leading, 14)
    }

    // MARK: Words

    private func reachDetail(_ access: Access) -> String? {
        if access.state == .on, let address = access.address {
            return "On your tailnet at \(URL(string: address)?.host() ?? address)"
        }
        return access.detail
    }

    private func seen(_ device: Device) -> String {
        guard let last = device.lastSeen else { return "Paired, not seen yet" }
        return "Seen " + Date(timeIntervalSince1970: last).formatted(.relative(presentation: .named))
    }

    // MARK: Acting

    private func signIn(_ plan: Plan) {
        openWindow(id: PanelWindow.signIn, value: plan.id)
        NSApp.activate()
    }

    /// Return, or a click away: the name typed goes to the host, once (AccountRename.save). The field stays, dimmed,
    /// until the host answers: taken, the row shows the name, and every other screen through its plan.status; refused,
    /// the field stays, with the host's words under it. Left as it opened, it closes and sends nothing.
    private func saveRename(_ store: HostStore) {
        guard var sent = renaming else { return }
        switch sent.save {
        case .stay:
            return
        case .close:
            renaming = nil
        case .send(let name):
            sent.send()
            renaming = sent
            Task {
                do {
                    try await store.renamePlan(sent.plan, to: name)
                    if renaming?.plan == sent.plan { renaming = nil }
                } catch {
                    guard renaming?.plan == sent.plan else {
                        // Another account's name is a field by now: this one's refusal goes at the top.
                        problem = "\(store.plan(sent.plan)?.displayName ?? "That account") kept its name. "
                            + error.localizedDescription
                        return
                    }
                    renaming?.refuse(error.localizedDescription)
                    naming = sent.plan
                }
            }
        }
    }

    private func setKeepAwake(_ on: Bool, _ store: HostStore) {
        Task {
            do { try await store.setKeepAwake(on) } catch { problem = error.localizedDescription }
        }
    }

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
        alert.messageText = approvals == .ask ? "Ask before Claude runs commands?" : "Let Claude run commands without asking?"
        alert.informativeText = "Relay starts every folder and chat on \(place) again with it. Chats from the last three days carry on, replies under way included. Background work Claude is running stops."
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
        alert.informativeText = "Relay signs it out on \(place) and stops showing it. Its Claude account and chats aren't touched."
        alert.addButton(withTitle: "Remove")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        Task {
            do { try await store.removePlan(plan.id) } catch { problem = error.localizedDescription }
        }
    }

    private func confirmForget() {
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
        if alert.runModal() == .alertFirstButtonReturn { model.forget(host.id) }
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

/// An account as the panel shows it, its dot filled for the one in use, with what can be done to it. Rename… or a
/// double-click makes its name a field.
private struct AccountSettingRow: View {
    let plan: Plan
    @Binding var rename: AccountRename?
    var naming: FocusState<String?>.Binding
    let save: () -> Void
    let signIn: () -> Void
    let remove: () -> Void

    /// This row's rename, while its name is a field.
    private var editing: AccountRename? { rename?.plan == plan.id ? rename : nil }

    var body: some View {
        let note = plan.note(at: .now)
        let warns = editing?.problem != nil || note?.warns == true
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            ZStack {
                Circle().strokeBorder(Theme.muted, lineWidth: 1).opacity(plan.current ? 0 : 1)
                if plan.current { Circle().fill(Theme.primary) }
            }
            .frame(width: 7, height: 7)
            .centeredOnCapHeight(of: 13)
            .frame(width: 20, alignment: .leading)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                if let editing {
                    AccountNameField(plan: plan.id,
                                     text: Binding(get: { rename?.text ?? editing.text }, set: { rename?.type($0) }),
                                     weight: weight, saving: editing.saving, focus: naming, save: save,
                                     cancel: { if rename?.cancels == true { rename = nil } })
                } else {
                    Text(plan.displayName).font(.system(size: 13, weight: weight))
                        .foregroundStyle(Theme.primary)
                        .onTapGesture(count: 2, perform: startRenaming)
                        .background(RenameStarter())
                }
                // Who it is stays in view under the field, unless the host refused the name: then why.
                Text(editing?.problem ?? line(note)).font(.system(size: 11.5))
                    .foregroundStyle(warns ? Theme.signal : Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 12)
            if note?.warns == true {
                Button("Sign In…", action: signIn)
                    .buttonStyle(RowButtonStyle())
                    .padding(.trailing, 14)
            }
            Menu {
                Button("Rename…", action: startRenaming)
                Button("Sign In Again…", action: signIn)
                Button("Remove…", role: .destructive, action: remove)
                    .disabled(plan.current)
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(Theme.muted)
                    .frame(width: 24, height: 20)
                    .contentShape(Rectangle())
            }
            .menuStyle(.button)
            .buttonStyle(.plain)
            .menuIndicator(.hidden)
            .fixedSize()
            .background(RenameStarter())
            .help(plan.current ? "Rename \(plan.displayName) or sign it in again. Everything runs on it, so switch to "
                    + "another account to remove it."
                  : "Rename \(plan.displayName), sign it in again, or remove it")
            .accessibilityLabel("\(plan.displayName) options")
        }
        .padding(.vertical, 8)
        .accessibilityElement(children: .contain)
    }

    private var weight: Font.Weight { plan.current ? .medium : .regular }

    /// Its name becomes the field, in place of another's, which gets its name back. Already the field, it keeps
    /// what's typed and takes focus again.
    private func startRenaming() {
        if rename?.plan != plan.id { rename = AccountRename(plan) }
        naming.wrappedValue = plan.id
    }

    private func line(_ note: AccountNote?) -> String {
        if let note, note.replacesUsage { return note.text }
        return [plan.account, plan.current ? "In use" : nil].compactMap { $0 }.joined(separator: " · ")
    }
}

/// An account's name as a field, where its name was: the same size and weight, all of it selected, to type over.
/// Return, or a click anywhere else, saves it; Esc gives the old name back. While the host answers it stays, dimmed,
/// and takes neither typing nor Esc.
private struct AccountNameField: View {
    let plan: String
    @Binding var text: String
    let weight: Font.Weight
    let saving: Bool
    var focus: FocusState<String?>.Binding
    let save: () -> Void
    let cancel: () -> Void

    var body: some View {
        TextField("Account name", text: $text)
            .textFieldStyle(.plain)
            .font(.system(size: 13, weight: weight))
            .foregroundStyle(Theme.primary)
            .disabled(saving)
            .focused(focus, equals: plan)
            .onSubmit(save)
            .onExitCommand(perform: cancel)
            .frame(maxWidth: 260, alignment: .leading)
            // The field reaches a little past the words, so they stay where the name was.
            .background {
                ZStack {
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .fill(Color(nsColor: .textBackgroundColor))
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .strokeBorder(Color.accentColor.opacity(0.75), lineWidth: 1)
                    ClickOutside(action: save)
                }
                .padding(.horizontal, -5)
                .padding(.vertical, -2)
            }
            .opacity(saving ? 0.8 : 1)
            .animation(.easeOut(duration: 0.15), value: saving)
            // As the field comes in, whether from a double-click or from the menu as it closes.
            .task { focus.wrappedValue = plan }
    }
}

/// Calls `action` when a click lands in this view's window anywhere outside it, as clicking away from a field does,
/// except on what starts another account's rename (RenameStarter): that one takes the field's place instead.
private struct ClickOutside: NSViewRepresentable {
    let action: () -> Void

    func makeNSView(context: Context) -> Watcher { Watcher(action: action) }

    func updateNSView(_ watcher: Watcher, context: Context) { watcher.action = action }

    final class Watcher: NSView {
        var action: () -> Void
        private var monitor: Any?

        init(action: @escaping () -> Void) {
            self.action = action
            super.init(frame: .zero)
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) { nil }

        /// Clicks go through to whatever is under it.
        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] event in
                if let self, let window = self.window, event.window === window,
                   !self.bounds.contains(self.convert(event.locationInWindow, from: nil)),
                   !RenameStarter.contains(event) {
                    self.action()
                }
                return event
            }
        }
    }
}

/// Marks where a click starts an account's rename, its name and its … button, so that click isn't one away from the
/// name being changed: the new rename takes its place, and it gets its name back, unsent.
private struct RenameStarter: NSViewRepresentable {
    func makeNSView(context: Context) -> Marker { Marker() }

    func updateNSView(_ marker: Marker, context: Context) {}

    /// Whether `event` lands on one, in its window.
    static func contains(_ event: NSEvent) -> Bool {
        Marker.shown.allObjects.contains { marker in
            marker.window === event.window && marker.bounds.contains(marker.convert(event.locationInWindow, from: nil))
        }
    }

    final class Marker: NSView {
        /// Every marker in a window now.
        static let shown = NSHashTable<Marker>.weakObjects()

        /// Clicks go through to whatever is under it.
        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if window == nil { Self.shown.remove(self) } else { Self.shown.add(self) }
        }
    }
}

/// "+ Add account…", its plus where the account dots sit.
private struct AddLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 0) {
            configuration.icon.font(.system(size: 10, weight: .medium)).frame(width: 20, alignment: .leading)
            configuration.title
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
                Text("Give another Mac access to \(hostName)").font(Theme.title).foregroundStyle(Theme.primary)
                    .fixedSize(horizontal: false, vertical: true)
                Text("Paste this link into Relay on your other Mac. Copying it here is enough with Universal Clipboard.")
                    .font(Theme.control).foregroundStyle(Theme.secondary).lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let link = pairing?.link {
                VStack(alignment: .leading, spacing: 8) {
                    Text(link)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(Theme.primary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                        .padding(.horizontal, 12)
                        .frame(maxWidth: .infinity, minHeight: 36, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                            .fill(Theme.primary.opacity(0.06)))
                    if let expires = pairing?.expiresAt {
                        TimelineView(.periodic(from: .now, by: 1)) { context in
                            Text(left(until: expires, now: context.date))
                                .font(.system(size: 11.5)).monospacedDigit().foregroundStyle(Theme.muted)
                        }
                    }
                }
            } else if let problem {
                ProblemText(text: problem)
            } else {
                ProgressView().controlSize(.small)
            }
            HStack {
                Spacer()
                Button("Done") { dismiss() }.buttonStyle(PillButtonStyle()).tourTarget("sheet.done")
                Button(copied ? "Copied" : "Copy Link") { copy() }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .keyboardShortcut(.defaultAction)
                    .disabled(pairing?.link == nil)
            }
        }
        .padding(24)
        .frame(width: 440)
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
