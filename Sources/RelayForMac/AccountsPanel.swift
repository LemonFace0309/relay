import AppKit
import RelayHostKit
import SwiftUI

/// The windows the panel opens. Pairing and signing in both send you to another app (Terminal on the mini, a
/// browser), and the panel closes as soon as you switch, so each opens in a small window of its own.
enum PanelWindow {
    static let pairing = "pairing"
    static let addPlan = "add-plan"
    static let checks = "checks"
}

/// Where the panel's text starts and its trailing controls end.
private let edge: CGFloat = 16
/// The room the panel leaves below itself, so it never runs to the screen's foot.
private let screenMargin: CGFloat = 40
/// The share of the panel's room its messages take at most. Past that they scroll, and the sections keep the rest.
private let messageShare: CGFloat = 0.4

/// Relay for Mac's menu bar panel: the accounts and their usage, the folders the mini serves, the Claude Code it runs,
/// and the connection.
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
            if let store = model.store {
                if store.isLoaded {
                    PanelSections(store: store, openings: openings, overflows: $overflows,
                                  messageRoom: (screenHeight - screenMargin) * messageShare, open: open)
                } else {
                    Connecting(store: store) { open(PanelWindow.pairing) }
                }
            } else {
                Unpaired { open(PanelWindow.pairing) }
            }
            Foot(store: model.store, open: open)
                .padding(.trailing, overflows && model.store?.isLoaded == true ? Scrollers.shared.width : 0)
        }
        .frame(width: 360)
        // As tall as what it shows, up to what the screen has room for. Past that the sections scroll, and the
        // message and the foot, with its menu and Quit, stay in view.
        .frame(maxHeight: screenHeight - screenMargin)
        .fixedSize(horizontal: false, vertical: true)
        .background(PanelOpenings { screen in
            openings += 1
            if let screen { screenHeight = screen.visibleFrame.height }
        })
    }

    private func open(_ window: String) {
        openWindow(id: window)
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
                    AccountsSection(store: store, now: context.date) { open(PanelWindow.addPlan) }
                }
                Hairline()
                FoldersSection(store: store, openings: openings)
                Hairline()
                TimelineView(.periodic(from: .now, by: 30)) { context in
                    ClaudeCodeRow(store: store, now: context.date)
                }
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
        // A scroll bar that takes room shows beside overflowing sections; the message and the foot leave the same
        // room, so every row still ends on their edge.
        Hairline()
            .padding(.trailing, scrollBar)
    }

    private var scrollBar: CGFloat { overflows ? Scrollers.shared.width : 0 }

    private func measure() {
        overflows = contentHeight > visibleHeight + 0.5
    }
}

private struct SectionLabel: View {
    let title: String

    var body: some View {
        Text(title)
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(Theme.muted)
            .padding(.top, 12)
            .padding(.bottom, 6)
            .accessibilityAddTraits(.isHeader)
    }
}

private struct Hairline: View {
    var body: some View {
        Rectangle().fill(Theme.hairline).frame(height: 1).padding(.horizontal, edge)
    }
}

/// "+ Add folder…": the plus on the spine of the folders' status marks, the words where their states start.
private struct AddLabel: View {
    let title: String

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "plus")
                .font(.system(size: 10, weight: .semibold))
                .frame(width: 8)
                .accessibilityHidden(true)
            Text(title)
        }
    }
}

/// Text that acts, for adding: secondary at rest, primary under the pointer.
private struct QuietButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        Quiet(label: configuration.label, pressed: configuration.isPressed)
    }

    struct Quiet<Label: View>: View {
        let label: Label
        var pressed = false
        @Environment(\.isEnabled) private var isEnabled
        @State private var hovering = false

        var body: some View {
            label
                .font(Theme.control)
                .foregroundStyle(hovering && isEnabled ? Theme.primary : Theme.secondary)
                .opacity(isEnabled ? (pressed ? 0.7 : 1) : 0.4)
                .contentShape(Rectangle())
                .onHover { hovering = $0 }
                .animation(.easeOut(duration: 0.15), value: hovering)
        }
    }
}

// MARK: Accounts

private struct AccountsSection: View {
    let store: HostStore
    let now: Date
    let addPlan: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SectionLabel(title: "Accounts")
            if store.plans.isEmpty {
                Text("No plans on the mini yet")
                    .font(Theme.control)
                    .foregroundStyle(Theme.secondary)
                    .padding(.vertical, 8)
            }
            ForEach(store.plans) { plan in
                PlanRow(store: store, plan: plan, now: now)
            }
            Button(action: addPlan) { AddLabel(title: "Add plan…") }
                .buttonStyle(QuietButtonStyle())
                .disabled(store.connection != .live)
                .padding(.top, 4)
                .padding(.bottom, 10)
                .help("Name a new plan, then sign it in with its Claude account")
        }
        .padding(.horizontal, edge)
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
            SectionLabel(title: "Folders")
            let rows = rows
            if rows.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    Text("No folders yet").font(Theme.control).foregroundStyle(Theme.secondary)
                    Text("Add one to start chats in it from Claude on any device.")
                        .font(Theme.meta)
                        .foregroundStyle(Theme.muted)
                }
                .padding(.vertical, 8)
            }
            ForEach(rows, id: \.path) { folder in
                FolderRow(folder: folder, pending: !store.folders.contains { $0.path == folder.path },
                          waitReason: store.waitReason) {
                    Task { await store.removeFolder(name: folder.name) }
                }
            }
            AddFolderMenu(store: store, list: list, problem: listProblem, add: add, retry: { Task { await loadList() } })
                .disabled(store.waitReason != nil)
                .help(store.waitReason ?? listProblem ?? "Serve another of the mini's folders")
                .padding(.top, 4)
                .padding(.bottom, 10)
        }
        .padding(.horizontal, edge)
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

/// One served folder: its name, how its server is doing and why, and Remove. While it serves, the row is a button that
/// opens it in Claude, as a menu's items act.
private struct FolderRow: View {
    let folder: ServedFolder
    /// On its way to the host, which hasn't answered yet.
    let pending: Bool
    /// Why it can't be removed right now.
    let waitReason: String?
    let remove: () -> Void
    @Environment(\.openURL) private var openURL
    /// The pointer is on the button, not on ⋯ beside it.
    @State private var hovering = false
    @State private var hoveringMenu = false

    var body: some View {
        HStack(alignment: .center, spacing: 4) {
            // The environment changes each time the folder's server starts, so this is always the latest one.
            if let url = folder.environmentURL {
                Button { openURL(url) } label: {
                    row(opens: true)
                        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                            .fill(Theme.primary.opacity(hovering ? 0.05 : 0)))
                        // Every point of the fill opens the folder, and nothing outside it does.
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .onHover { hovering = $0 }
                .help("Start a chat in \(folder.name) from Claude")
                .accessibilityLabel("Open \(folder.name) in Claude")
                .accessibilityValue(folder.stateLabel)
            } else {
                row(opens: false)
                    .accessibilityElement(children: .combine)
            }
            if !pending {
                Menu {
                    Button("Remove from Relay", role: .destructive, action: remove)
                        .help("Stops serving \(folder.name). Its chats stay in Claude, archived.")
                } label: {
                    Image(systemName: "ellipsis")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(hoveringMenu && waitReason == nil ? Theme.secondary : Theme.muted)
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .menuStyle(.button)
                .buttonStyle(.plain)
                .menuIndicator(.hidden)
                .fixedSize()
                .onHover { hoveringMenu = $0 }
                // The glyph, not its hit area, ends on the panel's edge.
                .padding(.trailing, -6)
                .disabled(waitReason != nil)
                .opacity(waitReason == nil ? 1 : 0.4)
                .help(waitReason ?? "Remove \(folder.name) from Relay")
                .accessibilityLabel("\(folder.name) options")
            }
        }
        // A folder the mini's Claude app took stands out from those that move with the plan, ⋯ and all, reaching as
        // far past the edge on the right as on the left. Two in a row stay two.
        .background {
            if folder.tone == .blocked {
                RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                    .fill(Theme.signalEdge.opacity(0.2))
                    .padding(.vertical, 1)
                    .padding(.trailing, -8)
            }
        }
        // The row's fill reaches past the text edge, as a menu's highlight does.
        .padding(.leading, -8)
        .animation(.easeOut(duration: 0.15), value: hovering)
        .animation(.easeOut(duration: 0.15), value: hoveringMenu)
        .animation(Theme.quick, value: folder.state)
    }

    /// The name, how it's doing, and while it serves the sign that it opens, padded out to the edges of its fill.
    private func row(opens: Bool) -> some View {
        HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(folder.name)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Theme.primary)
                    .lineLimit(1)
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    StatusMark(kind: mark).centeredOnCapHeight(of: 12)
                    HostWords(lead: Text(folder.stateLabel).foregroundStyle(stateColor), text: note)
                        .font(Theme.meta)
                        .foregroundStyle(Theme.secondary)
                }
            }
            Spacer(minLength: 8)
            if opens {
                HStack(spacing: 4) {
                    Text("Open in Claude").opacity(hovering ? 1 : 0)
                    Image(systemName: "arrow.up.forward")
                }
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(hovering ? Theme.primary : Theme.muted)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 7)
    }

    /// The host's words after its state: "Blocked · The Claude app on the mini serves gleam. Turn Remote Control off
    /// for it there, and Relay serves it again within 5 minutes."
    private var note: HostText? {
        guard var text = folder.note.map(HostText.init) else { return nil }
        // A path wraps whole rather than at one of its slashes.
        text.prose = text.prose.replacingOccurrences(of: "/", with: "/\u{2060}")
        return text
    }

    private var stateColor: Color {
        switch folder.tone {
        case .blocked: Theme.signal
        case .error: Theme.problem
        default: Theme.secondary
        }
    }

    private var mark: StatusMark.Kind {
        switch folder.tone {
        case .serving: .on
        case .starting: .working
        case .blocked: .attention
        case .error: .problem
        case .stopped: .off
        }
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
                Text("Couldn't list the mini's folders")
                Button("Try again", action: retry)
            } else {
                Text("Reading the mini's folders…")
            }
        } label: {
            QuietButtonStyle.Quiet(label: AddLabel(title: "Add folder…"))
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize()
    }

    /// "~/Developer".
    private func root(of list: ProjectList) -> String {
        list.root.replacing(/^\/Users\/[^\/]+/, with: "~")
    }
}

// MARK: Claude Code

/// "Claude Code 2.1.332" and when Relay last looked for a newer release, then what that look found when it's news: a
/// release that didn't pass Relay's checks, one Charles went back from, or a check that couldn't run.
private struct ClaudeCodeRow: View {
    let store: HostStore
    let now: Date

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                title
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                    .textSelection(.enabled)
                Spacer(minLength: 8)
                if let checked {
                    Text(checked)
                        .font(Theme.small)
                        .foregroundStyle(Theme.muted)
                        .lineLimit(1)
                }
            }
            // "2.1.340 didn't pass Relay's checks: moving a chat to another plan · The chat resumed under Plan B
            // didn't reply within 60 seconds."
            if let news = store.claude?.news {
                let attention = news.tone == .attention
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    StatusMark(kind: attention ? .attention : .off).centeredOnCapHeight(of: 12)
                    HostWords(lead: Text(news.headline).foregroundStyle(attention ? Theme.signal : Theme.secondary),
                              text: news.detail.map(HostText.init))
                        .font(Theme.meta)
                        .foregroundStyle(Theme.secondary)
                        .textSelection(.enabled)
                }
            }
        }
        .padding(.horizontal, edge)
        .padding(.vertical, 12)
        .accessibilityElement(children: .combine)
    }

    private var version: String? { store.claude?.version ?? store.host?.claudeVersion }

    /// "Claude Code 2.1.332", the version a step quieter than the name.
    private var title: Text {
        let name = Text("Claude Code").foregroundStyle(Theme.primary)
        guard let version else { return name }
        return Text("\(name) \(Text(version).foregroundStyle(Theme.secondary).monospacedDigit())")
    }

    /// When Relay last looked, or "Not reported" from a host that says nothing of its Claude Code.
    private var checked: String? {
        if let claude = store.claude { return claude.lastCheck(at: now) }
        return version == nil ? "Not reported" : nil
    }
}

// MARK: Messages

/// What this Mac asked for that failed, then the host's notices, newest first, the chats that wait for Charles among
/// them: one place for what needs him. A problem or a warning waits to be dismissed, however many come after it; any
/// other notice leaves on its own.
private struct Messages: View {
    let store: HostStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 6) {
            if let problem = store.problem {
                MessageRow(text: HostText(prose: problem, command: nil), warn: true) { store.dismissProblem() }
            }
            ForEach(store.notices) { notice in
                MessageRow(text: HostText(notice.text), warn: notice.level == .warn) { store.dismissNotice(notice.id) }
                    .task(id: notice.id) {
                        guard notice.level != .warn else { return }
                        try? await Task.sleep(for: .seconds(6))
                        if !Task.isCancelled { store.dismissNotice(notice.id) }
                    }
            }
        }
        .padding(.horizontal, 8)
        .padding(.top, shown.isEmpty ? 0 : 8)
        .motion(Theme.quick, value: shown, reduce: reduceMotion)
    }

    /// What's showing: the problem, then each notice.
    private var shown: [String] {
        (store.problem.map { [$0] } ?? []) + store.notices.map { String($0.id) }
    }
}

/// One message, with what it says to run on the mini set as code, and its dismiss button.
private struct MessageRow: View {
    let text: HostText
    let warn: Bool
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: warn ? "exclamationmark.triangle.fill" : "info.circle")
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(warn ? Theme.signal : Theme.secondary)
                .centeredOnCapHeight(of: 12)
            HostWords(text: text)
                .font(Theme.meta)
                .foregroundStyle(Theme.primary)
                .textSelection(.enabled)
            Spacer(minLength: 0)
            Button(action: dismiss) {
                Image(systemName: "xmark")
                    .font(.system(size: 9, weight: .bold))
                    .foregroundStyle(Theme.muted)
                    .frame(width: 18, height: 18)
                    .contentShape(Rectangle())
            }
            .buttonStyle(PressStyle())
            .accessibilityLabel("Dismiss")
            .centeredOnCapHeight(of: 12)
        }
        .padding(.leading, edge - 8)
        .padding(.trailing, 4)
        .padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
            .fill(Theme.primary.opacity(0.05)))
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

private struct Unpaired: View {
    let pair: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Pair with your Mac mini")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Theme.primary)
                Text("See your Claude accounts and the folders the mini serves. Pair once with Relay Host on the mini.")
                    .font(Theme.meta)
                    .foregroundStyle(Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button("Pair…", action: pair)
                .buttonStyle(PillButtonStyle(prominent: true))
        }
        .padding(.horizontal, edge)
        .padding(.top, 16)
        .padding(.bottom, 16)
        .frame(maxWidth: .infinity, alignment: .leading)
        Hairline()
    }
}

/// Before the first state arrives: connecting, still trying, or refused.
private struct Connecting: View {
    let store: HostStore
    let pairAgain: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    StatusMark(kind: ConnectionLine.mark(for: store.connection)).centeredOnCapHeight(of: 13)
                    Text(store.connection.summary(host: store.hostName))
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Theme.primary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                if let detail {
                    Text(detail)
                        .font(Theme.meta)
                        .foregroundStyle(Theme.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
            if store.connection == .unauthorized {
                Button("Pair again…", action: pairAgain)
                    .buttonStyle(PillButtonStyle(prominent: true))
            }
        }
        .padding(.horizontal, edge)
        .padding(.vertical, 16)
        .frame(maxWidth: .infinity, alignment: .leading)
        Hairline()
    }

    private var detail: String? {
        switch store.connection {
        case .connecting, .live: nil
        case .reconnecting, .offline:
            [store.connectionDetail, "Check that the mini is awake and on your tailnet. Relay for Mac keeps trying."]
                .compactMap { $0 }.joined(separator: " ")
        case .unauthorized: "Pair again with a new token from the mini."
        }
    }
}

// MARK: The foot

/// The connection, and the menu for pairing, the host's checks, settings and quitting.
private struct Foot: View {
    let store: HostStore?
    let open: (String) -> Void
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        HStack(spacing: 8) {
            if let store, store.isLoaded {
                ConnectionLine(store: store)
            }
            Spacer(minLength: 8)
            if let store, store.isLoaded, store.connection == .unauthorized {
                Button("Pair again…") { open(PanelWindow.pairing) }
                    .buttonStyle(PillButtonStyle(compact: true))
            }
            Menu {
                Button(store == nil ? "Pair…" : "Pair again…") { open(PanelWindow.pairing) }
                if store != nil {
                    Button("Host checks…") { open(PanelWindow.checks) }
                }
                Divider()
                Button("Settings…") {
                    openSettings()
                    NSApp.activate()
                }
                .keyboardShortcut(",")
                Divider()
                Button("Quit Relay for Mac") { NSApp.terminate(nil) }
                    .keyboardShortcut("q")
            } label: {
                Image(systemName: "gearshape")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(Theme.secondary)
                    .frame(width: 24, height: 24)
                    .contentShape(Rectangle())
            }
            .menuStyle(.button)
            .buttonStyle(.plain)
            .menuIndicator(.hidden)
            .fixedSize()
            .padding(.trailing, -5)
            .help("Pairing, the host's checks, settings and quitting")
            .accessibilityLabel("Relay for Mac menu")
        }
        .padding(.horizontal, edge)
        .frame(height: 40)
    }
}

private struct ConnectionLine: View {
    let store: HostStore

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            StatusMark(kind: Self.mark(for: store.connection)).centeredOnCapHeight(of: 12)
            // The host's name when there's room for it; beside Pair again there isn't.
            ViewThatFits(in: .horizontal) {
                Text(store.connection.summary(host: store.hostName))
                Text(store.connection.label)
            }
            .font(Theme.meta)
            .foregroundStyle(store.connection == .live ? Theme.muted : Theme.secondary)
            .lineLimit(1)
        }
        .help([store.hostURL.absoluteString, store.connectionDetail].compactMap { $0 }.joined(separator: "\n"))
        .accessibilityElement(children: .combine)
    }

    static func mark(for connection: HostStore.Connection) -> StatusMark.Kind {
        switch connection {
        case .live: .on
        case .connecting, .reconnecting: .working
        case .offline: .off
        case .unauthorized: .problem
        }
    }
}

/// How something is doing, in one mark: a dot while it runs, a ring when it's off, the spinner while it starts, amber
/// when it needs you and red when it failed.
private struct StatusMark: View {
    enum Kind { case on, working, off, attention, problem }
    let kind: Kind

    var body: some View {
        Group {
            switch kind {
            case .on: Dot(color: Theme.secondary, size: 6)
            case .working: Spinner(size: 8)
            case .off: Circle().strokeBorder(Theme.muted, lineWidth: 1).frame(width: 6, height: 6)
            case .attention: Dot(color: Theme.signal, size: 6)
            case .problem: Dot(color: Theme.problem, size: 6)
            }
        }
        .frame(width: 8, height: 8)
        .accessibilityHidden(true)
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
