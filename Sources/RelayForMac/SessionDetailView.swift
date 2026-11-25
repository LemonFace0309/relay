import RelayHostKit
import SwiftUI

/// One session: its timeline, and the composer under it.
struct SessionDetailView: View {
    let store: HostStore
    let session: Session
    @Binding var draft: String

    var body: some View {
        VStack(spacing: 0) {
            TimelineList(store: store, session: session)
            Divider()
            Composer(store: store, session: session, text: $draft)
        }
        .task { await store.loadHistory(for: session.id) }
    }
}

private struct TimelineList: View {
    let store: HostStore
    let session: Session
    /// Whether the end of the timeline is on screen, so new lines should keep it there.
    @State private var atEnd = true
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private let endID = "end"

    var body: some View {
        let items = store.timeline(for: session.id)
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 16) {
                    HistoryHeader(history: store.history(for: session.id), empty: items.isEmpty,
                                  earlier: { Task { await store.loadEarlier(for: session.id) } },
                                  retry: { Task { await store.loadHistory(for: session.id) } })
                    ForEach(items) { item in
                        TimelineRow(item: item, store: store)
                    }
                    Color.clear
                        .frame(height: 1)
                        .id(endID)
                        .onAppear { atEnd = true }
                        .onDisappear { atEnd = false }
                }
                // A readable measure, on the same leading edge as the usage strip and the composer.
                .frame(maxWidth: 760, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .defaultScrollAnchor(.bottom)
            .onChange(of: items.last) {
                guard atEnd else { return }
                if reduceMotion {
                    proxy.scrollTo(endID, anchor: .bottom)
                } else {
                    withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo(endID, anchor: .bottom) }
                }
            }
        }
    }
}

private struct HistoryHeader: View {
    let history: HostStore.History
    let empty: Bool
    let earlier: () -> Void
    let retry: () -> Void

    var body: some View {
        Group {
            if history.loading {
                ProgressView().controlSize(.small)
            } else if let error = history.error {
                HStack(spacing: 8) {
                    Text("Couldn't load the history. \(error)").foregroundStyle(.secondary)
                    Button("Try Again", action: retry).buttonStyle(.link)
                }
            } else if history.more {
                Button("Show Earlier", action: earlier).buttonStyle(.link)
            } else if history.loaded && empty {
                Text("Nothing here yet. Send the first prompt below.").foregroundStyle(.secondary)
            }
        }
        .font(.system(size: 12))
        .frame(maxWidth: .infinity)
    }
}

/// A multi-line box: Return adds a line, Command-Return sends.
private struct Composer: View {
    let store: HostStore
    let session: Session
    @Binding var text: String
    @FocusState private var focused: Bool
    @State private var stopping = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // The hidden copy of the text sets the height, one to eight lines; past that the editor scrolls.
            Text(text.isEmpty ? " " : text + " ")
                .font(.system(size: 13))
                .lineLimit(1...8)
                .padding(.horizontal, 5)
                .padding(.vertical, 2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .hidden()
                .overlay(alignment: .topLeading) {
                    TextEditor(text: $text)
                        .font(.system(size: 13))
                        .scrollContentBackground(.hidden)
                        .focused($focused)
                        .accessibilityLabel("Message Claude")
                }
                .overlay(alignment: .topLeading) {
                    if text.isEmpty {
                        Text("Message Claude…")
                            .font(.system(size: 13))
                            .foregroundStyle(.tertiary)
                            .padding(.leading, 5)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
            .padding(8)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(nsColor: .textBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color(nsColor: .separatorColor)))
            HStack(spacing: 10) {
                Text(note).font(.system(size: 11)).foregroundStyle(.secondary)
                Spacer(minLength: 8)
                if working {
                    Button("Stop", action: stop)
                        .keyboardShortcut(".", modifiers: .command)
                        .disabled(stopping)
                        .help("Stop Claude's current turn (⌘.)")
                }
                Button("Send", action: send)
                    .keyboardShortcut(.return, modifiers: .command)
                    .buttonStyle(.borderedProminent)
                    .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .help("Send (⌘↩). Return adds a new line.")
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .onAppear { focused = true }
    }

    private var working: Bool {
        [.running, .needsYou, .starting].contains(session.state)
    }

    /// "1 queued", and whether it waits for the host to come back.
    private var note: String {
        let waiting = store.outbox.filter { $0.session == session.id && $0.status < .sent }.count
        let live = store.connection == .live
        return switch (waiting, live) {
        case (0, true): ""
        case (0, false): "Offline. Prompts wait here and send when the host is back."
        case (let count, true): "\(count) queued"
        case (let count, false): "\(count) queued. Sends when the host is back."
        }
    }

    private func send() {
        guard store.send(text, to: session.id) != nil else { return }
        text = ""
    }

    private func stop() {
        stopping = true
        Task {
            await store.interrupt(session.id)
            stopping = false
        }
    }
}
