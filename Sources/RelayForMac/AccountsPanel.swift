import AppKit
import RelayHostKit
import SwiftUI

/// The windows the panel opens. Setting up and signing in both send you to another app (Terminal, a browser), and
/// the panel closes as soon as you switch, so each opens in a small window of its own.
enum PanelWindow {
    /// Setting Relay up: a first Mac, another Mac, or pairing again.
    static let setup = "setup"
    static let addAccount = "add-account"
    /// Signing an account in again, by its plan's ID.
    static let signIn = "sign-in"
    static let checks = "checks"
    static let settings = "settings"
}

/// The panel's grid: every mark (an account's dot, the plus of Add…, what needs you) sits on one spine, and every
/// word starts on one edge after it.
enum PanelGrid {
    static let width: CGFloat = 320
    /// From the panel's sides to its marks on the left and its last glyphs on the right.
    static let edge: CGFloat = 16
    /// From the marks' side to the words.
    static let spine: CGFloat = 14
    /// A mark's own width, centred where the account dots sit.
    static let mark: CGFloat = 7
    /// A row of one line, as a menu's: also its height to click.
    static let row: CGFloat = 28
}

/// The room the panel leaves below itself, so it never runs to the screen's foot.
private let screenMargin: CGFloat = 40
/// The share of the panel's room its messages take at most. Past that they scroll, and the sections keep the rest.
private let messageShare: CGFloat = 0.4

/// Relay for Mac's menu bar panel: what needs you, the accounts and their usage, the folders the Mac it follows
/// serves, and a line for that Mac and the Claude Code it runs, with the menu that switches between Macs. Above that
/// line, while macOS won't show Relay's notifications, the way to allow them.
struct AccountsPanel: View {
    let model: AppModel
    @Environment(\.openWindow) private var openWindow
    /// Counts the panel's openings, so the folder list is read afresh each time.
    @State private var openings = 0
    /// The room below the menu bar on the panel's screen, as of its last opening.
    @State private var screenHeight = NSScreen.main?.visibleFrame.height ?? 760
    /// Whether the sections are taller than their room, so a scroll bar that takes room shows beside them.
    @State private var overflows = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // The Mac whose accounts and folders these are, which runs their chats: the panel's one heading.
            if model.activeHost != nil || model.store != nil {
                MacHeader(model: model, setUp: setUp)
            }
            if let store = model.store {
                if store.isLoaded {
                    PanelSections(store: store, openings: openings, overflows: $overflows,
                                  messageRoom: (screenHeight - screenMargin) * messageShare, open: open,
                                  signIn: signIn)
                } else {
                    Connecting(store: store) { setUp(.pair(nil)) }
                }
            } else if let host = model.activeHost {
                NotRunning(host: host) { setUp(host.isLocal ? .place : .pair(nil)) }
            } else {
                Unpaired { setUp(.welcome) }
            }
            if model.store?.isLoaded == true,
               let ask = NotificationAsk(wanted: model.chatNotifySetting.isOn, permission: model.chatNotifier.permission,
                                         asking: model.chatNotifier.asking) {
                NotificationRow(notifier: model.chatNotifier, ask: ask)
                    .padding(.trailing, overflows ? Scrollers.shared.width : 0)
            }
            Foot(model: model, open: open, setUp: setUp)
                .padding(.trailing, overflows && model.store?.isLoaded == true ? Scrollers.shared.width : 0)
        }
        // With the rows' own padding, the first and last words sit as far from the panel's top and foot.
        .padding(.top, 6)
        .padding(.bottom, 7)
        .frame(width: PanelGrid.width)
        // As tall as what it shows, up to what the screen has room for. Past that the sections scroll, and the
        // messages and the foot, with its menu and Quit, stay in view.
        .frame(maxHeight: screenHeight - screenMargin)
        .fixedSize(horizontal: false, vertical: true)
        .background(PanelOpenings { screen in
            openings += 1
            if let screen { screenHeight = screen.visibleFrame.height }
            // System Settings can turn it, or Relay's notifications, on or off meanwhile.
            model.openAtLogin.refresh()
            Task { await model.chatNotifier.refresh() }
            // Relay Host on this Mac may have started since, or come back with a new token.
            if model.store == nil || model.store?.connection == .unauthorized { model.connectActive() }
        })
    }

    private func open(_ window: String) {
        openWindow(id: window)
        NSApp.activate()
    }

    private func setUp(_ start: SetupFlow.Start) {
        model.setupStart = start
        open(PanelWindow.setup)
    }

    private func signIn(_ plan: Plan) {
        openWindow(id: PanelWindow.signIn, value: plan.id)
        NSApp.activate()
    }
}

// MARK: Sections

private struct PanelSections: View {
    let store: HostStore
    let openings: Int
    /// Whether the sections are taller than their room, so a scroll bar that takes room shows beside them.
    @Binding var overflows: Bool
    /// The most the messages take.
    let messageRoom: CGFloat
    let open: (String) -> Void
    let signIn: (Plan) -> Void
    @State private var contentHeight: CGFloat = 0
    @State private var visibleHeight: CGFloat = 0
    @State private var messagesHeight: CGFloat = 0

    var body: some View {
        // As tall as the messages, up to their room; past that they scroll on their own.
        ScrollView {
            Messages(store: store)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { messagesHeight = $0 }
        }
        .scrollBounceBehavior(.basedOnSize)
        .frame(height: min(messagesHeight, messageRoom))
        // Scrolling, they have a scroll bar of their own where the sections' is.
        .padding(.trailing, messagesHeight > messageRoom ? 0 : scrollBar)
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                TimelineView(.periodic(from: .now, by: 30)) { context in
                    AccountsSection(store: store, now: context.date, signIn: signIn) { open(PanelWindow.addAccount) }
                }
                FoldersSection(store: store, openings: openings)
            }
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: {
                contentHeight = $0
                measure()
            }
        }
        .scrollBounceBehavior(.basedOnSize)
        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: {
            visibleHeight = $0
            measure()
        }
    }

    private var scrollBar: CGFloat { overflows ? Scrollers.shared.width : 0 }

    private func measure() {
        overflows = contentHeight > visibleHeight + 0.5
    }
}

/// A mark on the panel's spine: centred where the account dots sit, before the words' edge. Empty, it keeps the
/// words on their edge.
struct SpineMark<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        Color.clear
            .frame(width: PanelGrid.mark, height: PanelGrid.mark)
            .overlay { content }
            .frame(width: PanelGrid.spine, alignment: .leading)
    }
}

/// "+ Add account…": the plus on the spine, the words on the edge, the whole row the button.
private struct AddLabel: View {
    let title: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            SpineMark {
                Image(systemName: "plus")
                    .font(.system(size: 10, weight: .medium))
                    .accessibilityHidden(true)
            }
            .centeredOnCapHeight(of: 13)
            Text(title)
            Spacer(minLength: 0)
        }
        .frame(height: PanelGrid.row)
        .contentShape(Rectangle())
    }
}

// MARK: Accounts

private struct AccountsSection: View {
    let store: HostStore
    let now: Date
    let signIn: (Plan) -> Void
    let addAccount: () -> Void
    /// The current account's dot travels between rows in here.
    @Namespace private var dots
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if store.plans.isEmpty {
                Text("No accounts yet")
                    .font(Theme.control)
                    .foregroundStyle(Theme.secondary)
                    .padding(.leading, PanelGrid.spine)
                    .frame(height: PanelGrid.row)
            }
            ForEach(store.plans) { plan in
                AccountRow(store: store, plan: plan, now: now, dots: dots) { signIn(plan) }
            }
            Button(action: addAccount) { AddLabel(title: "Add account…") }
                .buttonStyle(QuietButtonStyle(rest: Theme.muted))
                .disabled(store.connection != .live)
                .help("Sign another Claude account in, to switch to when one runs out")
        }
        .padding(.horizontal, PanelGrid.edge)
        // When the host says a switch landed, from this Mac or another, the dot travels to its account. With Reduce
        // Motion it's there at once.
        .motion(Theme.spring, value: store.currentPlan?.id, reduce: reduceMotion)
        .motion(Theme.quick, value: store.move?.target, reduce: reduceMotion)
    }
}

// MARK: Folders

private struct FoldersSection: View {
    let store: HostStore
    let openings: Int
    /// The mini's folders, for Add folder.
    @State private var list: ProjectList?
    @State private var listProblem: String?
    /// Folders on their way to the host, shown until it answers.
    @State private var adding: [Project] = []

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Folders")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(Theme.muted)
                .padding(.leading, PanelGrid.spine)
                // As far from Add account… as the foot is from Add folder…, and closer to its own rows.
                .padding(.top, 12.5)
                .accessibilityAddTraits(.isHeader)
            let rows = rows
            if rows.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    Text("No folders yet").font(Theme.control).foregroundStyle(Theme.secondary)
                    Text("Add one to start chats in it from Claude on any device.")
                        .font(Theme.small)
                        .foregroundStyle(Theme.muted)
                }
                .padding(.leading, PanelGrid.spine)
                .padding(.vertical, 6)
            }
            ForEach(rows, id: \.path) { folder in
                FolderRow(folder: folder, pending: !store.folders.contains { $0.path == folder.path },
                          waitReason: store.waitReason) {
                    Task { await store.removeFolder(name: folder.name) }
                }
            }
            AddFolderMenu(store: store, list: list, problem: listProblem, add: add, retry: { Task { await loadList() } })
                .disabled(store.waitReason != nil)
                .help(store.waitReason ?? listProblem ?? "Serve another folder to Claude")
        }
        .padding(.horizontal, PanelGrid.edge)
        .task(id: openings) { await loadList() }
    }

    /// The host's folders and those on their way, by name.
    private var rows: [ServedFolder] {
        let pending = adding.filter { project in !store.folders.contains { $0.path == project.path } }.map {
            ServedFolder(name: $0.name, path: $0.path, spawn: "same-dir", state: "starting", url: nil, detail: nil)
        }
        return (store.folders + pending).sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }

    private func add(_ project: Project) {
        adding.append(project)
        Task {
            await store.addFolder(path: project.path)
            adding.removeAll { $0.path == project.path }
        }
    }

    private func loadList() async {
        do {
            list = try await store.projects()
            listProblem = nil
        } catch {
            if list == nil { listProblem = error.localizedDescription }
        }
    }
}

/// One served folder: just its name while it serves, and the whole row opens it in Claude, as a menu's items act.
/// Otherwise its mark and what's going on, under the name. ⋯ shows under the pointer, in room kept for it.
private struct FolderRow: View {
    let folder: ServedFolder
    /// On its way to the host, which hasn't answered yet.
    let pending: Bool
    /// Why it can't be removed right now.
    let waitReason: String?
    let remove: () -> Void
    @Environment(\.openURL) private var openURL
    @State private var hovering = false
    @State private var hoveringMenu = false
    @FocusState private var menuFocused: Bool

    var body: some View {
        // ⋯ sits on the name's line, so what's going on has the row's whole width.
        ZStack(alignment: .topTrailing) {
            // The environment changes each time the folder's server starts, so this is always the latest one.
            if let url = folder.environmentURL {
                Button { openURL(url) } label: { label }
                    .buttonStyle(.plain)
                    .help("Start a chat in \(folder.name) from Claude")
                    .accessibilityLabel("Open \(folder.name) in Claude")
                    .accessibilityValue(folder.stateLabel)
            } else {
                label
                    .accessibilityElement(children: .combine)
            }
            menu
        }
        // Every point of the fill opens the folder, and nothing outside it does.
        .background {
            RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                .fill(Theme.primary.opacity(hovering && folder.environmentURL != nil ? 0.06 : 0))
        }
        // The row reaches past the marks and the last glyph, as a menu's highlight does.
        .padding(.horizontal, -8)
        .onHover { hovering = $0 }
        .animation(.easeOut(duration: 0.15), value: hovering)
        .animation(Theme.quick, value: folder.state)
    }

    /// The name, and what's going on when it isn't serving, padded out to the row's height to click.
    private var label: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            SpineMark { mark }
                .centeredOnCapHeight(of: 13)
            VStack(alignment: .leading, spacing: 2) {
                Text(folder.name)
                    .font(Theme.control)
                    .foregroundStyle(Theme.primary)
                    .lineLimit(1)
                    .padding(.trailing, pending ? 0 : PanelGrid.row)
                if let status = folder.status {
                    HostWords(lead: Text(status.label).foregroundStyle(status.warns ? Theme.signal : Theme.muted),
                              text: note(status))
                        .font(Theme.small)
                        .foregroundStyle(Theme.secondary)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 8)
        .frame(minHeight: PanelGrid.row)
        .contentShape(Rectangle())
    }

    /// Nothing while it serves; the spinner while it starts; amber when it's blocked or failed.
    @ViewBuilder private var mark: some View {
        switch folder.tone {
        case .serving: EmptyView()
        case .starting: Spinner(size: 8)
        case .blocked, .error: Dot(color: Theme.signal, size: PanelGrid.mark)
        case .stopped: Circle().strokeBorder(Theme.muted, lineWidth: 1).frame(width: 6, height: 6)
        }
    }

    /// "Remove from Relay", and "Open in Claude" while it serves.
    @ViewBuilder private var menu: some View {
        if !pending {
            Menu {
                if let url = folder.environmentURL {
                    Button("Open in Claude") { openURL(url) }
                }
                Button("Remove from Relay", role: .destructive, action: remove)
                    .disabled(waitReason != nil)
                    .help(waitReason ?? "Stops serving \(folder.name). Its chats stay in Claude, archived.")
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(hoveringMenu ? Theme.secondary : Theme.muted)
                    .frame(width: PanelGrid.row, height: PanelGrid.row)
                    .contentShape(Rectangle())
            }
            .menuStyle(.button)
            .buttonStyle(.plain)
            .menuIndicator(.hidden)
            .fixedSize()
            .focused($menuFocused)
            .onHover { hoveringMenu = $0 }
            .opacity(hovering || menuFocused ? 1 : 0)
            .help(waitReason ?? "Open \(folder.name) in Claude, or remove it from Relay")
            .accessibilityLabel("\(folder.name) options")
        }
    }

    /// The host's words after its state: "Blocked · The Claude app on the mini serves gleam. Turn Remote Control off
    /// for it there, and Relay serves it again within 5 minutes."
    private func note(_ status: FolderStatus) -> HostText? {
        guard var text = status.note.map(HostText.init) else { return nil }
        // A path wraps whole rather than at one of its slashes.
        text.prose = text.prose.replacingOccurrences(of: "/", with: "/\u{2060}")
        return text
    }
}

/// Add folder…: the mini's folders Relay doesn't serve yet, read each time the panel opens.
private struct AddFolderMenu: View {
    let store: HostStore
    let list: ProjectList?
    let problem: String?
    let add: (Project) -> Void
    let retry: () -> Void

    var body: some View {
        Menu {
            if let list {
                let addable = store.addableProjects(in: list)
                if addable.isEmpty {
                    Text("Relay serves every folder in \(root(of: list))")
                } else {
                    Section("In \(root(of: list))") {
                        ForEach(addable) { project in
                            Button(project.name) { add(project) }
                        }
                    }
                }
            } else if problem != nil {
                Text("Couldn't list the folders")
                Button("Try again", action: retry)
            } else {
                Text("Reading the folders…")
            }
        } label: {
            QuietButtonStyle.Quiet(label: AddLabel(title: "Add folder…"), rest: Theme.muted)
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
    }

    /// "~/Developer".
    private func root(of list: ProjectList) -> String {
        list.root.replacing(/^\/Users\/[^\/]+/, with: "~")
    }
}

// MARK: Messages

/// What this Mac asked for that failed, then the host's notices, newest first, the chats that wait for Charles among
/// them, then what's news about Claude Code: one place for what needs him. A problem, a warning or news waits to be
/// dismissed; any other notice leaves on its own.
private struct Messages: View {
    let store: HostStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let problem = store.problem {
                MessageRow(text: HostText(prose: problem, command: nil), warn: true) { store.dismissProblem() }
            }
            ForEach(store.notices) { notice in
                MessageRow(text: HostText(notice.text), warn: notice.level == .warn,
                           action: notice.action == "restart"
                               ? MessageAction(title: store.restarting.contains(notice.id) ? "Restarting…" : "Restart now",
                                               busy: store.restarting.contains(notice.id)) {
                                   Task { await store.restartNow(notice.id) }
                               }
                               : nil) { store.dismissNotice(notice.id) }
                    .task(id: notice.id) {
                        guard notice.level != .warn else { return }
                        try? await Task.sleep(for: .seconds(6))
                        if !Task.isCancelled { store.dismissNotice(notice.id) }
                    }
            }
            if let news = store.releaseNews {
                MessageRow(lead: news.headline, text: news.detail.map(HostText.init), warn: news.tone == .attention) {
                    store.dismissReleaseNews()
                }
            }
        }
        .padding(.horizontal, PanelGrid.edge)
        // The first message's words start as far down as the first account's would.
        .padding(.top, shown.isEmpty ? 0 : 6.5)
        .padding(.bottom, shown.isEmpty ? 0 : 14)
        .motion(Theme.quick, value: shown, reduce: reduceMotion)
    }

    /// What's showing: the problem, each notice, and the news.
    private var shown: [String] {
        (store.problem.map { [$0] } ?? []) + store.notices.map { String($0.id) }
            + (store.releaseNews.map { [$0.headline] } ?? [])
    }
}

/// The button a message comes with, under its words: Restart now, on the warning that asks whether to restart.
private struct MessageAction {
    let title: String
    /// Chosen, while the host does it: the button stays, dimmed, until the message leaves.
    let busy: Bool
    let run: () -> Void
}

/// One message: amber on the spine when it's a warning, its words, what it says to run set as code, the button it
/// comes with, and dismiss.
private struct MessageRow: View {
    var lead: String?
    let text: HostText?
    let warn: Bool
    var action: MessageAction?
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            SpineMark {
                if warn { Dot(color: Theme.signal, size: PanelGrid.mark) }
            }
            .centeredOnCapHeight(of: 11)
            VStack(alignment: .leading, spacing: 7) {
                HostWords(lead: lead.map { Text($0) }, text: text)
                    .font(Theme.small)
                    .foregroundStyle(warn ? Theme.primary : Theme.secondary)
                    .textSelection(.enabled)
                if let action {
                    Button(action.title, action: action.run)
                        .buttonStyle(PillButtonStyle(compact: true))
                        .fixedSize()
                        .disabled(action.busy)
                }
            }
            Spacer(minLength: 8)
            Button(action: dismiss) {
                Image(systemName: "xmark")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(Theme.muted)
                    .frame(width: 24, height: 24)
                    .contentShape(Rectangle())
            }
            .buttonStyle(PressStyle())
            // Laid out as tall as the words' line and 14 points wide, so a one-line message is no taller than its words
            // and they keep their room; it takes a click 24 points square, past both.
            .padding(.vertical, -5.5)
            .padding(.leading, -2)
            .padding(.trailing, -8)
            .centeredOnCapHeight(of: 11)
            .accessibilityLabel("Dismiss")
        }
        .transition(.opacity)
    }
}

/// The host's words, after what leads them on their line ("Blocked · …"), and the command they end with on a line of
/// its own, in code, so it reads and copies whole.
private struct HostWords: View {
    var lead: Text?
    var text: HostText?

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            line.fixedSize(horizontal: false, vertical: true)
            if let command = text?.command {
                Text(command)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(Theme.primary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// The first line, its last two words kept together, so it never ends on a lone "with:" or "minutes.".
    private var line: Text {
        let prose = text.map(\.prose).flatMap { $0.isEmpty ? nil : $0.joiningItsLastTwoWords() }
        switch (lead, prose) {
        case let (lead?, prose?): return Text("\(lead) · \(prose)")
        case let (lead?, nil): return lead
        case let (nil, prose?): return Text(prose)
        case (nil, nil): return Text(verbatim: "")
        }
    }
}

// MARK: Before there's anything to show

/// Nothing set up yet: the way into setup.
private struct Unpaired: View {
    let setUp: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Set up Relay")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Theme.primary)
                Text("Run your Claude Code chats on a Mac that stays on, under each of your Claude accounts.")
                    .font(Theme.small)
                    .foregroundStyle(Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button("Get Started…", action: setUp)
                .buttonStyle(PillButtonStyle(prominent: true))
        }
        .padding(.leading, PanelGrid.spine)
        .padding(.horizontal, PanelGrid.edge)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The Mac the panel follows can't be reached with what this Mac has: Relay Host on this Mac isn't running, or a
/// paired Mac's token is gone.
private struct NotRunning: View {
    let host: SavedHost
    let setUp: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 0) {
                SpineMark { Dot(color: Theme.signal, size: PanelGrid.mark) }
                    .centeredOnCapHeight(of: 13)
                VStack(alignment: .leading, spacing: 4) {
                    Text(host.isLocal ? "Relay Host isn't running here" : "\(host.name) needs pairing again")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Theme.primary)
                        .lineLimit(1)
                    Text(host.isLocal ? "Set it up again, or choose another Mac above."
                         : "This Mac's token for it is gone. Make a new pairing link on that Mac.")
                        .font(Theme.small)
                        .foregroundStyle(Theme.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Button(host.isLocal ? "Set Up Again…" : "Pair Again…", action: setUp)
                .buttonStyle(PillButtonStyle(prominent: true))
                .padding(.leading, PanelGrid.spine)
        }
        .padding(.horizontal, PanelGrid.edge)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Before the first state arrives: connecting, still trying, or refused.
private struct Connecting: View {
    let store: HostStore
    let pairAgain: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 0) {
                SpineMark { mark }
                    .centeredOnCapHeight(of: 13)
                VStack(alignment: .leading, spacing: 4) {
                    Text(store.connection.summary(host: store.hostName))
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Theme.primary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if let detail {
                        Text(detail)
                            .font(Theme.small)
                            .foregroundStyle(Theme.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    }
                }
            }
            if store.connection == .unauthorized {
                Button("Pair again…", action: pairAgain)
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .padding(.leading, PanelGrid.spine)
            }
        }
        .padding(.horizontal, PanelGrid.edge)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var mark: some View {
        switch store.connection {
        case .connecting, .reconnecting, .live: Spinner(size: 8)
        case .offline, .unauthorized: Dot(color: Theme.signal, size: PanelGrid.mark)
        }
    }

    /// Why the last attempt failed, then what to do.
    private var detail: String? {
        let words = [store.connection == .unauthorized ? nil : store.connectionDetail, store.connectionAdvice]
        let detail = words.compactMap { $0 }.joined(separator: " ")
        return detail.isEmpty ? nil : detail
    }
}

// MARK: Notifications

/// One quiet row above the foot, while a notification when a chat finishes is wanted and macOS won't show one: Allow…
/// while macOS hasn't asked, so its question comes from a click, with Relay in front; where it asks while it does,
/// as a Focus can hide its banner, with Open Settings… instead of Allow…; Open Settings… once they're off.
private struct NotificationRow: View {
    let notifier: ChatNotifier
    let ask: NotificationAsk

    var body: some View {
        HStack(spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 0) {
                SpineMark {
                    Image(systemName: ask == .turnedOff ? "bell.slash" : "bell")
                        .font(.system(size: 9.5, weight: .medium))
                        .foregroundStyle(Theme.muted)
                        .fixedSize()
                        .accessibilityHidden(true)
                }
                .centeredOnCapHeight(of: 11)
                Text(words)
                    .font(Theme.small)
                    .foregroundStyle(Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
            Button(ask.action) {
                switch ask {
                case .allow: Task { await notifier.requestPermission() }
                case .asking, .turnedOff: notifier.openSystemSettings()
                }
            }
            .buttonStyle(PillButtonStyle(compact: true))
            .fixedSize()
            .help(help)
        }
        .padding(.horizontal, PanelGrid.edge)
        .padding(.top, 7)
        .frame(minHeight: PanelGrid.row)
    }

    /// Its words for a narrow row: each sentence on a line of its own, "a" never at a line's end, and never one word
    /// alone on the last line.
    private var words: String {
        ask.text.replacingOccurrences(of: ". ", with: ".\n").replacingOccurrences(of: " a ", with: " a\u{00A0}")
            .joiningItsLastTwoWords()
    }

    private var help: String {
        switch ask {
        case .allow: "macOS asks once whether Relay may show notifications"
        case .asking: "If the banner doesn't show, allow Relay for Mac in System Settings › Notifications"
        case .turnedOff: "Turn them on for Relay for Mac in System Settings › Notifications, or turn off Notify me when "
            + "a chat finishes in Relay's settings"
        }
    }
}

// MARK: The foot

/// One quiet line for the Mac the panel follows and the Claude Code it runs, and the menu: the Macs to switch between,
/// adding one, the host's checks, opening at login, settings and quitting.
private struct Foot: View {
    let model: AppModel
    let open: (String) -> Void
    let setUp: (SetupFlow.Start) -> Void
    @State private var hoveringGear = false

    private var store: HostStore? { model.store }

    var body: some View {
        HStack(spacing: 0) {
            if let store, store.isLoaded {
                TimelineView(.periodic(from: .now, by: 30)) { context in
                    FootText(line: line(store, at: context.date), short: store.connection == .unauthorized)
                }
            }
            Spacer(minLength: 8)
            if let store, store.isLoaded, store.connection == .unauthorized {
                Button("Pair Again…") { setUp(.pair(nil)) }
                    .buttonStyle(PillButtonStyle(compact: true))
                    .padding(.trailing, 8)
            }
            Menu {
                if store != nil {
                    Button("Host Checks…") { open(PanelWindow.checks) }
                }
                Toggle("Open at Login", isOn: Binding(get: { model.openAtLogin.isOn },
                                                      set: { model.openAtLogin.set($0) }))
                Divider()
                Button("Settings…") { open(PanelWindow.settings) }
                    .keyboardShortcut(",")
                Divider()
                Button("Quit Relay") { NSApp.terminate(nil) }
                    .keyboardShortcut("q")
            } label: {
                Image(systemName: "gearshape")
                    .font(.system(size: 12))
                    .foregroundStyle(hoveringGear ? Theme.secondary : Theme.muted)
                    .frame(width: PanelGrid.row, height: PanelGrid.row)
                    .contentShape(Rectangle())
            }
            .menuStyle(.button)
            .buttonStyle(.plain)
            .menuIndicator(.hidden)
            .fixedSize()
            .onHover { hoveringGear = $0 }
            .animation(.easeOut(duration: 0.15), value: hoveringGear)
            // The glyph, not its hit area, ends on the panel's edge.
            .offset(x: 8)
            .help("The host's checks, opening at login, settings and quitting")
            .accessibilityLabel("Relay menu")
            .tourTarget("panel.gear")
        }
        .padding(.horizontal, PanelGrid.edge)
        .padding(.top, 7)
        .frame(minHeight: PanelGrid.row)
    }

    /// The host's line, its Claude Code alone while it's connected: the heading already names the Mac.
    private func line(_ store: HostStore, at date: Date) -> FootLine {
        var line = store.footLine(at: date, name: model.activeHost?.name)
        if store.connection == .live, let version = store.claude?.version ?? store.host?.claudeVersion {
            line.text = "Claude Code \(version)"
        }
        return line
    }
}

/// The Mac the panel shows, which runs the chats in its folders: its name, and the menu that shows another Mac
/// instead, or adds one.
private struct MacHeader: View {
    let model: AppModel
    let setUp: (SetupFlow.Start) -> Void
    @State private var hovering = false

    var body: some View {
        Menu {
            if model.hosts.hosts.count > 1 {
                ForEach(model.hosts.hosts) { host in
                    Toggle(isOn: Binding(get: { model.activeHost?.id == host.id },
                                         set: { if $0 { model.activate(host.id) } })) {
                        Label(host.name, systemImage: MacKind(host.model).symbol)
                    }
                }
                Divider()
            }
            Button("Add a Mac…") { setUp(.place) }
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 0) {
                SpineMark {
                    Image(systemName: symbol)
                        .font(.system(size: 10.5, weight: .medium))
                        .fixedSize()
                        .accessibilityHidden(true)
                }
                .centeredOnCapHeight(of: 13)
                Text(model.activeName)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Theme.primary)
                    .lineLimit(1)
                Image(systemName: "chevron.down")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(hovering ? Theme.secondary : Theme.muted)
                    .padding(.leading, 5)
                Spacer(minLength: 0)
            }
            .frame(height: PanelGrid.row)
            .contentShape(Rectangle())
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .onHover { hovering = $0 }
        .animation(.easeOut(duration: 0.15), value: hovering)
        .padding(.horizontal, PanelGrid.edge)
        .padding(.bottom, 2)
        .help("Chats in these folders run on \(model.activeName). Show another Mac, or add one.")
        .accessibilityLabel("\(model.activeName), the Mac these chats run on")
        .tourTarget("panel.mac")
    }

    private var symbol: String {
        MacKind(model.activeHost?.model ?? (model.activeHost?.isLocal == true ? ThisMac.current.model : nil)).symbol
    }
}

/// "Mini connected · Claude Code 2.1.332", quiet; amber with a mark on the spine when the host is out of reach.
private struct FootText: View {
    let line: FootLine
    /// Beside Pair again…, in a word or two when the whole line has no room.
    let short: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            SpineMark { mark }
                .centeredOnCapHeight(of: 11)
            Group {
                if short {
                    ViewThatFits(in: .horizontal) {
                        Text(line.text)
                        Text(line.short)
                    }
                } else {
                    Text(line.text)
                        .truncationMode(.middle)
                }
            }
            .font(Theme.small)
            .monospacedDigit()
            .foregroundStyle(line.tone == .warning ? Theme.signal : Theme.muted)
            .lineLimit(1)
        }
        .help(line.help)
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var mark: some View {
        switch line.tone {
        case .quiet: EmptyView()
        case .working: Spinner(size: 8)
        case .warning: Dot(color: Theme.signal, size: PanelGrid.mark)
        }
    }
}

// MARK: Openings

/// Calls `opened` with the panel's screen each time the panel opens. The panel's window lives on between openings,
/// so `onAppear` would run only the first time.
private struct PanelOpenings: NSViewRepresentable {
    let opened: (NSScreen?) -> Void

    func makeNSView(context: Context) -> Watcher { Watcher(opened: opened) }

    func updateNSView(_ watcher: Watcher, context: Context) { watcher.opened = opened }

    final class Watcher: NSView {
        var opened: (NSScreen?) -> Void

        init(opened: @escaping (NSScreen?) -> Void) {
            self.opened = opened
            super.init(frame: .zero)
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            NotificationCenter.default.removeObserver(self, name: NSWindow.didBecomeKeyNotification, object: nil)
            guard let window else { return }
            NotificationCenter.default.addObserver(self, selector: #selector(windowBecameKey),
                                                   name: NSWindow.didBecomeKeyNotification, object: window)
            if window.isKeyWindow { clearFocus() }
        }

        @objc private func windowBecameKey(_ notification: Notification) {
            clearFocus()
            opened(window?.screen)
        }

        /// AppKit hands the first control keyboard focus as the panel opens, and its ring reads as a stray box.
        /// Tab still reaches every control.
        private func clearFocus() {
            DispatchQueue.main.async { [weak self] in self?.window?.makeFirstResponder(nil) }
        }
    }
}
