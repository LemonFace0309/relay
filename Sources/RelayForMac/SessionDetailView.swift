import RelayHostKit
import SwiftUI

/// One session: its timeline in a readable column, and the composer floating over its end.
struct SessionDetailView: View {
    let store: HostStore
    let session: Session
    @Binding var draft: String
    /// Whether the timeline is taller than its view, so a scroll bar that takes room is showing beside it.
    @State private var overflows = false

    var body: some View {
        let blocks = TimelineBlock.fold(store.timeline(for: session.id))
        TimelineList(store: store, session: session, blocks: blocks, overflows: $overflows)
            .safeAreaInset(edge: .bottom, spacing: 0) {
                Composer(store: store, session: session, request: store.requests.first { $0.session == session.id },
                         text: $draft, scrollBar: overflows ? Scrollers.shared.width : 0)
            }
            .task { await store.loadHistory(for: session.id) }
    }
}

private struct TimelineList: View {
    let store: HostStore
    let session: Session
    let blocks: [TimelineBlock]
    @Binding var overflows: Bool
    /// Whether the end of the timeline is on screen, so new blocks should keep it there.
    @State private var atEnd = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private let endID = "end"

    /// Claude is working on this session's current turn.
    private var active: Bool { [.running, .starting].contains(session.state) }

    /// While Claude works and its first step hasn't started, a line says so where the work will appear.
    private var thinking: Bool {
        guard active else { return false }
        if case .work = blocks.last { return false }
        return true
    }

    var body: some View {
        GeometryReader { viewport in
            timeline(filling: viewport.size.height)
        }
    }

    private func timeline(filling height: CGFloat) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    HistoryHeader(history: store.history(for: session.id),
                                  earlier: { Task { await store.loadEarlier(for: session.id) } },
                                  retry: { Task { await store.loadHistory(for: session.id) } })
                    ForEach(Array(blocks.enumerated()), id: \.element.id) { index, block in
                        TimelineBlockView(block: block, store: store, session: session,
                                          live: active && index == blocks.count - 1)
                            .padding(.top, index == 0 ? 0 : TimelineBlockView.gap(after: blocks[index - 1], before: block))
                            // Each block is its own stop for VoiceOver, not run together with its neighbours.
                            .accessibilityElement(children: .contain)
                            .transition(.opacity.combined(with: .offset(y: 6)))
                    }
                    if thinking {
                        ThinkingLine(starting: session.state == .starting)
                            .padding(.top, blocks.isEmpty ? 0 : 20)
                            .transition(.roll)
                    }
                    Color.clear
                        .frame(height: 1)
                        .id(endID)
                        .onAppear { atEnd = true }
                        .onDisappear { atEnd = false }
                }
                .frame(maxWidth: Theme.column, alignment: .leading)
                .padding(.horizontal, 32)
                .padding(.top, 20)
                .padding(.bottom, 24)
                .onGeometryChange(for: Bool.self) { $0.size.height > height } action: { overflows = $0 }
                // A short timeline still fills the view, resting at its foot, so the page is all one surface.
                .frame(maxWidth: .infinity, minHeight: height, alignment: .bottom)
                .background(Theme.page)
                .animation(reduceMotion ? nil : Theme.spring, value: blocks)
                .animation(reduceMotion ? nil : Theme.spring, value: thinking)
            }
            .defaultScrollAnchor(.bottom)
            .overlay {
                // While Claude starts, the Thinking line says so; "ready" waits until it is.
                if blocks.isEmpty, store.history(for: session.id).loaded, !active {
                    EmptyTimeline(session: session)
                }
            }
            .onChange(of: [blocks.last?.id, thinking ? "thinking" : nil]) {
                guard atEnd else { return }
                if reduceMotion {
                    proxy.scrollTo(endID, anchor: .bottom)
                } else {
                    withAnimation(Theme.spring) { proxy.scrollTo(endID, anchor: .bottom) }
                }
            }
        }
    }
}

private struct HistoryHeader: View {
    let history: HostStore.History
    let earlier: () -> Void
    let retry: () -> Void

    var body: some View {
        Group {
            if history.loading {
                ProgressView().controlSize(.small)
            } else if let error = history.error {
                HStack(spacing: 8) {
                    Text("Couldn't load the history.").foregroundStyle(Theme.muted)
                        .help(error)
                    Button("Try Again", action: retry).buttonStyle(.link)
                }
            } else if history.more {
                Button("Show earlier", action: earlier)
                    .buttonStyle(.plain)
                    .foregroundStyle(Theme.muted)
            }
        }
        .font(Theme.meta)
        .frame(maxWidth: .infinity)
        .padding(.bottom, history.loading || history.error != nil || history.more ? 24 : 0)
    }
}

/// A session with nothing in it yet: where Claude is, and an invitation to start.
private struct EmptyTimeline: View {
    let session: Session

    var body: some View {
        VStack(spacing: 6) {
            Text(session.project.map { "Claude is ready in \($0)" } ?? "Claude is ready")
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(Theme.primary)
            Text(SessionText.folder(session))
                .font(Theme.code)
                .foregroundStyle(Theme.muted)
        }
        .multilineTextAlignment(.center)
        .padding(.bottom, 40)
    }
}

// MARK: The composer

/// One field to talk to Claude. While Claude works its button stops the turn, and when Claude needs you it
/// becomes the answer: Allow or Deny, or what to do instead.
private struct Composer: View {
    let store: HostStore
    let session: Session
    let request: Request?
    @Binding var text: String
    /// The room a scroll bar takes beside the timeline, so the composer centres under the same column.
    let scrollBar: CGFloat
    @FocusState private var focused: Bool
    @State private var busy = false
    @State private var error: String?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// What Claude reads when you choose Keep Planning without saying why.
    private static let keepPlanning = "Keep planning. I'm not ready to approve this plan yet."

    private enum Mode: Equatable {
        case message, permission(Request), question(Request), plan(Request)
    }

    private var mode: Mode {
        guard let request else { return .message }
        return switch request.kind {
        case .question: .question(request)
        case .plan: .plan(request)
        default: .permission(request)
        }
    }

    private var typed: Bool { !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    private var working: Bool { [.running, .starting].contains(session.state) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let note {
                Text(note.text)
                    .font(Theme.small)
                    .foregroundStyle(note.problem ? Theme.problem : Theme.muted)
                    .padding(.leading, 16)
                    .transition(.opacity)
            }
            HStack(alignment: .bottom, spacing: 8) {
                editor
                actions
            }
            .padding(.leading, 16)
            .padding(.trailing, 6)
            .padding(.vertical, 6)
            .glassSurface(cornerRadius: 20)
            .overlay {
                // While Claude waits on you, a warm ring marks the place to answer.
                RoundedRectangle(cornerRadius: 20, style: .continuous)
                    .strokeBorder(Theme.signalEdge.opacity(request == nil ? 0 : 1), lineWidth: 1)
                    .allowsHitTesting(false)
            }
            .contentShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            .onTapGesture { focused = true }
        }
        // The glass lines up with the column's edges, like the cards and code above it, and keeps clear of a
        // scroll bar that takes room the way the timeline does.
        .frame(maxWidth: Theme.column)
        .padding(.horizontal, 32)
        .padding(.trailing, scrollBar)
        .padding(.top, 8)
        .padding(.bottom, 16)
        .frame(maxWidth: .infinity)
        .background(alignment: .bottom) { fade }
        .animation(reduceMotion ? nil : Theme.spring, value: mode)
        .animation(reduceMotion ? nil : Theme.quick, value: typed)
        .animation(reduceMotion ? nil : Theme.quick, value: working)
        .onAppear { focused = true }
        .onChange(of: request?.id) { error = nil }
    }

    // MARK: Field

    private var editor: some View {
        // The hidden copy of the text sets the height, one line to eight; past that the editor scrolls.
        Text(text.isEmpty ? " " : text + " ")
            .font(Theme.body)
            .lineLimit(1...8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .hidden()
            .overlay(alignment: .topLeading) {
                TextEditor(text: $text)
                    .font(Theme.body)
                    .foregroundStyle(Theme.primary)
                    .scrollContentBackground(.hidden)
                    .scrollIndicators(.never)
                    .focused($focused)
                    .padding(.horizontal, -5)
                    .onKeyPress(.return, phases: .down, action: handleReturn)
                    .accessibilityLabel(placeholder)
            }
            .overlay(alignment: .topLeading) {
                if text.isEmpty {
                    Text(placeholder)
                        .font(Theme.body)
                        .foregroundStyle(Theme.muted)
                        .lineLimit(1)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                        .id(placeholder)
                        .transition(.roll)
                }
            }
            .padding(.vertical, 5)
    }

    private var placeholder: String {
        switch mode {
        case .message: "Message Claude"
        case .permission: "Or tell Claude what to do instead"
        case .question: "Or type your own answer"
        case .plan: "Or say what to change"
        }
    }

    /// Return sends; Shift- or Option-Return starts a new line.
    private func handleReturn(_ press: KeyPress) -> KeyPress.Result {
        if !press.modifiers.isDisjoint(with: [.shift, .option, .command]) { return .ignored }
        submit()
        return .handled
    }

    // MARK: Actions

    /// Allow and Deny (or Approve and Keep Planning) while a permission or plan waits and nothing's typed.
    private var answerPair: Request? {
        switch mode {
        case .permission(let request), .plan(let request): typed ? nil : request
        default: nil
        }
    }

    /// The round button stops Claude's turn while it works and there's nothing to send.
    private var stops: Bool { mode == .message && working && !typed }

    private var actions: some View {
        ZStack(alignment: .trailing) {
            if let request = answerPair {
                HStack(spacing: 6) {
                    Button(request.kind == .plan ? "Keep Planning" : "Deny") {
                        answer(request, .deny(message: request.kind == .plan ? Self.keepPlanning : nil))
                    }
                    .buttonStyle(PillButtonStyle())
                    Button { answer(request, .allow) } label: {
                        HStack(spacing: 6) {
                            Text(request.kind == .plan ? "Approve" : "Allow")
                            Text("⌘↩").opacity(0.7)
                        }
                    }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .keyboardShortcut(.return, modifiers: .command)
                }
                .disabled(busy)
                .transition(.swap(anchor: .trailing))
            } else {
                RoundButton(symbol: stops ? "stop.fill" : "arrow.up", label: stops ? "Stop" : sendLabel,
                            style: stops ? .stop : typed ? .send : .idle, action: stops ? stop : submit)
                    .keyboardShortcut(stops ? "." : .return, modifiers: .command)
                    .disabled(busy || !(stops || typed))
                    .help(stops ? "Stop Claude's turn (⌘.)" : sendHelp)
                    .transition(.swap(anchor: .center))
            }
        }
    }

    private var sendLabel: String {
        switch mode {
        case .message: "Send"
        case .question: "Send answer"
        case .permission, .plan: "Send instead"
        }
    }

    private var sendHelp: String {
        switch mode {
        case .message: working ? "Send. Claude reads it once this turn is over." : "Send (Return). Shift-Return adds a line."
        case .question: "Answer with what you typed"
        case .permission: "Deny, and tell Claude what to do instead"
        case .plan: "Keep planning, with what you typed"
        }
    }

    private func submit() {
        let message = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty, !busy else { return }
        switch mode {
        case .message:
            if store.send(text, to: session.id) != nil { text = "" }
        case .permission(let request), .plan(let request):
            answer(request, .deny(message: message), clearing: true)
        case .question(let request):
            guard request.questions.count == 1 else { return }
            answer(request, .answers([message]), clearing: true)
        }
    }

    private func answer(_ request: Request, _ answer: RequestAnswer, clearing: Bool = false) {
        busy = true
        error = nil
        Task {
            do {
                try await store.answer(request, with: answer)
                if clearing { text = "" }
            } catch {
                self.error = "Couldn't send your answer. \(error.localizedDescription)"
            }
            busy = false
        }
    }

    private func stop() {
        busy = true
        Task {
            await store.interrupt(session.id)
            busy = false
        }
    }

    // MARK: Notes

    /// A failed answer, or what's waiting to go out.
    private var note: (text: String, problem: Bool)? {
        if let error { return (error, true) }
        let waiting = store.outbox.filter { $0.session == session.id && $0.status < .sent }.count
        switch (waiting, store.connection == .live || store.connection == .connecting) {
        case (0, true): return nil
        case (0, false): return ("Offline. Messages wait here and send when the host is back.", false)
        case (let count, true): return (count == 1 ? "1 message waiting to send" : "\(count) messages waiting to send", false)
        case (let count, false): return ("\(count) waiting. They send when the host is back.", false)
        }
    }

    /// Before Liquid Glass, a fade keeps the timeline from running hard into the composer.
    @ViewBuilder private var fade: some View {
        if #available(macOS 26, *) {
            EmptyView()
        } else {
            LinearGradient(colors: [Theme.page.opacity(0), Theme.page], startPoint: .top, endPoint: .init(x: 0.5, y: 0.4))
                .padding(.top, -24)
                .allowsHitTesting(false)
        }
    }
}

/// The composer's round button: the accent to send, the ink colour to stop, quiet while there's nothing to send.
private struct RoundButton: View {
    enum Style { case send, stop, idle }

    let symbol: String
    let label: String
    let style: Style
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: style == .stop ? 10 : 13, weight: .bold))
                .foregroundStyle(foreground)
                .contentTransition(.symbolEffect(.replace))
                .frame(width: 28, height: 28)
                .background(Circle().fill(fill))
                .contentShape(Circle())
        }
        .buttonStyle(PressStyle(scale: 0.9))
        .accessibilityLabel(label)
    }

    private var fill: Color {
        switch style {
        case .send: Color.accentColor
        case .stop: Theme.primary
        case .idle: Theme.primary.opacity(0.08)
        }
    }

    private var foreground: Color {
        switch style {
        case .send: .white
        case .stop: Theme.page
        case .idle: Theme.muted
        }
    }
}

/// "Thinking…" where Claude's work will appear, until its first step starts.
private struct ThinkingLine: View {
    let starting: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            LiveText(text: starting ? "Starting Claude…" : "Thinking…")
            Spinner(size: 9).centeredOnCapHeight(of: 13)
        }
        .font(Theme.control)
        .padding(.vertical, 5)
        .accessibilityElement(children: .combine)
    }
}
