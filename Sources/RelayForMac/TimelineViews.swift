import RelayHostKit
import SwiftUI

struct TimelineBlockView: View {
    let block: TimelineBlock
    let store: HostStore
    let session: Session
    /// The block Claude is working on now: the last one, while its turn runs.
    let live: Bool

    var body: some View {
        switch block {
        case .prompt(let prompt): PromptBubble(prompt: prompt, store: store)
        case .reply(let reply): MarkdownView(text: reply.text)
        case .work(let work): WorkView(work: work, cwd: session.cwd, live: live)
        case .request(let card): RequestCard(card: card, store: store, session: session)
        case .decision(let card): DecisionLine(card: card)
        case .marker(let marker): MarkerLine(marker: marker)
        }
    }

    /// Room between two blocks: a new turn gets the most, a reply sits close to the work it reports.
    static func gap(after previous: TimelineBlock, before block: TimelineBlock) -> CGFloat {
        switch (previous, block) {
        case (_, .prompt): 40
        case (.marker, _), (_, .marker): 28
        case (.prompt, _): 20
        default: 14
        }
    }
}

// MARK: Your prompts

private struct PromptBubble: View {
    let prompt: PromptItem
    let store: HostStore

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            Text(prompt.text)
                .font(Theme.body)
                .lineSpacing(3)
                .foregroundStyle(Theme.primary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(Theme.raised, in: .rect(cornerRadius: Theme.radiusBubble, style: .continuous))
            status
        }
        .frame(maxWidth: 540, alignment: .trailing)
        .frame(maxWidth: .infinity, alignment: .trailing)
    }

    @ViewBuilder private var status: some View {
        switch prompt.status {
        case .unsent?:
            Label("Waiting for the host", systemImage: "clock")
                .modifier(PromptStatusStyle())
                .help(prompt.lastError ?? "It goes out as soon as the host answers.")
        case .queued?:
            Label("Queued", systemImage: "clock")
                .modifier(PromptStatusStyle())
                .help("The host has it, and gives it to Claude once this turn is over.")
        case .sent?:
            Text("Sending…").modifier(PromptStatusStyle())
        case .failed?:
            HStack(spacing: 10) {
                Text("Didn't send").foregroundStyle(Theme.problem)
                    .help(prompt.lastError ?? "The host couldn't deliver it.")
                if let id = prompt.promptID {
                    Button("Try Again") { store.retry(id) }
                    Button("Remove") { store.discard(id) }
                }
            }
            .font(Theme.small)
            .buttonStyle(.link)
        default:
            EmptyView()
        }
    }
}

private struct PromptStatusStyle: ViewModifier {
    func body(content: Content) -> some View {
        content
            .labelStyle(.titleAndIcon)
            .font(Theme.small)
            .foregroundStyle(Theme.muted)
            .transition(.opacity)
    }
}

// MARK: Claude's work

/// One sentence for a run of steps ("Read 2 files and ran bun test"), live while it runs, opening to every step.
private struct WorkView: View {
    let work: WorkBlock
    let cwd: String
    /// Claude is still working on this block, so between two steps it reads "Thinking…", not a finished sentence.
    let live: Bool
    @State private var expanded = false
    @State private var hovering = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button(action: toggle) { header }
                .buttonStyle(.plain)
                .accessibilityLabel(liveLine ?? work.summary(in: cwd))
                .accessibilityValue(expanded ? "Steps shown" : "Steps hidden")
                .accessibilityHint(expanded ? "Hides each step" : "Shows each step")
            if expanded {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(work.steps) { step in
                        StepRow(step: step, cwd: cwd)
                    }
                }
                .padding(.top, 4)
                .padding(.bottom, 2)
                .transition(.opacity.combined(with: .offset(y: -4)))
            }
        }
    }

    private var header: some View {
        ZStack(alignment: .leading) {
            if let live = liveLine {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    LiveText(text: live)
                        .lineLimit(1)
                        .id(live)
                        .transition(.roll)
                    Spinner(size: 9).centeredOnCapHeight(of: 13)
                }
                .transition(.roll)
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(work.summary(in: cwd))
                        .foregroundStyle(hovering ? Theme.primary : Theme.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                    notes
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(Theme.muted)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                        .centeredOnCapHeight(of: 13)
                }
                .transition(.roll)
            }
        }
        .font(Theme.control)
        .padding(.vertical, 5)
        .padding(.horizontal, 8)
        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
            .fill(Theme.primary.opacity(hovering ? 0.05 : 0)))
        // The hover fill reaches past the column; the words stay on its edge.
        .padding(.horizontal, -8)
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
        .animation(Theme.quick, value: hovering)
    }

    private var liveLine: String? {
        work.liveLine(in: cwd) ?? (live ? "Thinking…" : nil)
    }

    @ViewBuilder private var notes: some View {
        if let duration = work.duration {
            Text("· " + Durations.short(duration)).foregroundStyle(Theme.muted).monospacedDigit().fixedSize()
        }
        if work.failed > 0 {
            Text("· \(work.failed) failed").foregroundStyle(Theme.problem).fixedSize()
        }
        if work.declined > 0 {
            Text("· \(work.declined) declined").foregroundStyle(Theme.muted).fixedSize()
        }
    }

    private func toggle() {
        if reduceMotion {
            expanded.toggle()
        } else {
            withAnimation(Theme.spring) { expanded.toggle() }
        }
    }
}

/// One step: what it did, to what, and how long it took.
private struct StepRow: View {
    let step: WorkStep
    let cwd: String

    var body: some View {
        let line = step.line(in: cwd)
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: symbol)
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(Theme.muted)
                    .frame(width: 14)
                    .centeredOnCapHeight(of: 12)
                Text(line.action)
                    .foregroundStyle(Theme.secondary)
                    .fixedSize()
                Text(line.subject)
                    .font(Theme.code)
                    .foregroundStyle(Theme.primary.opacity(0.82))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                    .help(line.subject)
                Spacer(minLength: 12)
                trailing
            }
            if let error = step.tool?.error, step.tool?.ok == false {
                Text(error)
                    .font(Theme.small)
                    .foregroundStyle(Theme.problem)
                    .lineLimit(3)
                    .textSelection(.enabled)
                    .padding(.leading, 22)
            }
        }
        .font(Theme.meta)
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var trailing: some View {
        HStack(spacing: 8) {
            if step.permission?.answer?.behavior == "allow", step.tool != nil {
                Text("Allowed").foregroundStyle(Theme.muted)
            }
            if step.tool?.isRunning == true {
                Spinner(size: 8)
            } else if step.tool?.ok == false {
                Text("Failed").foregroundStyle(Theme.problem)
            } else if let duration = step.tool?.duration {
                Text(Durations.short(duration)).foregroundStyle(Theme.muted).monospacedDigit()
            }
        }
        .font(Theme.small)
        .fixedSize()
    }

    private var symbol: String {
        guard let tool = step.tool?.tool else {
            return step.declined ? "hand.raised" : "terminal"
        }
        return switch tool {
        case "Read", "NotebookRead": "doc.text"
        case "Edit", "MultiEdit", "NotebookEdit": "pencil"
        case "Write": "doc.badge.plus"
        case "Bash", "BashOutput": "terminal"
        case "Grep", "Glob", "LS": "magnifyingglass"
        case "WebFetch", "WebSearch": "globe"
        case "Task", "Agent": "person.2"
        case "TodoWrite": "checklist"
        default: "puzzlepiece.extension"
        }
    }
}

// MARK: What Claude needs from you

/// The one thing waiting on you. Permissions and plans are answered in the composer below; a question's
/// choices are answered here.
private struct RequestCard: View {
    let card: RequestItem
    let store: HostStore
    let session: Session
    @State private var sending = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Dot(color: Theme.signal, size: 6)
                Text(RequestText.headline(card.request))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(Theme.secondary)
            }
            switch card.request.kind {
            case .question:
                QuestionChoices(request: card.request, sending: sending, submit: answer)
            case .plan:
                MarkdownView(text: card.request.planMarkdown ?? "")
            default:
                PermissionSubject(request: card.request, cwd: session.cwd)
            }
            if let error {
                Text(error)
                    .font(Theme.meta)
                    .foregroundStyle(Theme.problem)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.raised, in: .rect(cornerRadius: Theme.radiusCard, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(RequestText.headline(card.request))
    }

    private func answer(_ answer: RequestAnswer) {
        sending = true
        error = nil
        Task {
            do {
                try await store.answer(card.request, with: answer)
            } catch {
                self.error = "Couldn't send your answer. \(error.localizedDescription)"
            }
            sending = false
        }
    }
}

private struct PermissionSubject: View {
    let request: Request
    let cwd: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(PathText.shorten(request.subject, in: cwd))
                .font(.system(size: 13, design: .monospaced))
                .foregroundStyle(Theme.primary)
                .lineSpacing(2)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            if let description = request.input?["description"]?.stringValue {
                Text(description)
                    .font(Theme.meta)
                    .foregroundStyle(Theme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// Claude's choices. A single question with one answer goes on the first click (or ⌘1, ⌘2…); several questions,
/// or one that takes more than one answer, collect the choices and send them together.
private struct QuestionChoices: View {
    let request: Request
    let sending: Bool
    let submit: (RequestAnswer) -> Void
    @State private var chosen: [Int: Set<String>] = [:]

    var body: some View {
        let questions = request.questions
        VStack(alignment: .leading, spacing: 16) {
            ForEach(Array(questions.enumerated()), id: \.offset) { index, question in
                VStack(alignment: .leading, spacing: 8) {
                    if let header = question.header, questions.count > 1 {
                        Text(header).font(Theme.small).foregroundStyle(Theme.muted)
                    }
                    Text(question.question)
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(Theme.primary)
                        .fixedSize(horizontal: false, vertical: true)
                    let labelWidth = ChoiceRow.labelWidth(for: question.options)
                    VStack(spacing: 2) {
                        ForEach(Array(question.options.enumerated()), id: \.offset) { position, option in
                            ChoiceRow(option: option, shortcut: answersAtOnce && position < 9 ? position + 1 : nil,
                                      labelWidth: labelWidth, selected: chosen[index]?.contains(option.label) == true,
                                      marks: !answersAtOnce, multiple: question.multiSelect) {
                                choose(option.label, in: index, multiple: question.multiSelect)
                            }
                        }
                    }
                    .padding(.horizontal, -8)
                }
            }
            if !answersAtOnce {
                Button("Send Answers") { submit(.answers(answers)) }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .disabled(!complete)
            }
        }
        .disabled(sending)
    }

    private var answersAtOnce: Bool {
        request.questions.count == 1 && request.questions.first?.multiSelect == false
    }

    private func choose(_ label: String, in question: Int, multiple: Bool) {
        if answersAtOnce {
            submit(.answers([label]))
        } else if multiple {
            chosen[question, default: []].formSymmetricDifference([label])
        } else {
            chosen[question] = [label]
        }
    }

    /// One answer per question, in order; several choices join with commas.
    private var answers: [String] {
        request.questions.indices.map { index in
            request.questions[index].options.map(\.label)
                .filter { chosen[index]?.contains($0) == true }
                .joined(separator: ", ")
        }
    }

    private var complete: Bool {
        request.questions.indices.allSatisfy { !(chosen[$0] ?? []).isEmpty }
    }
}

private struct ChoiceRow: View {
    let option: Question.Option
    let shortcut: Int?
    /// The widest label among its question's choices, so every description starts on one line.
    let labelWidth: CGFloat
    let selected: Bool
    /// Whether the row shows a check, for questions that collect choices before sending.
    let marks: Bool
    let multiple: Bool
    let action: () -> Void
    @State private var hovering = false

    private static let labelFont = NSFont.systemFont(ofSize: 13, weight: .medium)

    /// The column the labels need, up to a limit past which a long label wraps instead.
    static func labelWidth(for options: [Question.Option]) -> CGFloat {
        let widest = options.map { ($0.label as NSString).size(withAttributes: [.font: labelFont]).width }.max() ?? 0
        return min(ceil(widest) + 1, 200)
    }

    var body: some View {
        Button(action: action) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                if let shortcut {
                    Text("\(shortcut)")
                        .font(.system(size: 11, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(hovering ? Theme.primary : Theme.secondary)
                        .frame(width: 20, height: 20)
                        .background(RoundedRectangle(cornerRadius: 5, style: .continuous)
                            .fill(Theme.primary.opacity(hovering ? 0.12 : 0.07)))
                        .centeredOnCapHeight(of: 13)
                } else if marks {
                    Image(systemName: selected ? (multiple ? "checkmark.square.fill" : "largecircle.fill.circle")
                                               : (multiple ? "square" : "circle"))
                        .font(.system(size: 13))
                        .foregroundStyle(selected ? AnyShapeStyle(Color.accentColor) : AnyShapeStyle(Theme.muted))
                        .frame(width: 20)
                        .centeredOnCapHeight(of: 13)
                }
                Text(option.label)
                    .font(Font(Self.labelFont))
                    .foregroundStyle(Theme.primary)
                    .frame(width: labelWidth, alignment: .leading)
                if let description = option.description {
                    Text(description)
                        .font(Theme.meta)
                        .foregroundStyle(Theme.muted)
                        .lineLimit(2)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                .fill(Theme.primary.opacity(hovering ? 0.06 : 0)))
            .contentShape(Rectangle())
        }
        .buttonStyle(PressStyle(scale: 0.99))
        .onHover { hovering = $0 }
        .animation(Theme.quick, value: hovering)
        .modifier(NumberShortcut(number: shortcut))
        .help(shortcut.map { "Choose \(option.label) (⌘\($0))" } ?? option.label)
        .accessibilityHint(option.description ?? "")
    }
}

/// ⌘1 to ⌘9 for a question's first nine choices.
private struct NumberShortcut: ViewModifier {
    let number: Int?

    func body(content: Content) -> some View {
        if let number, let key = "\(number)".first {
            content.keyboardShortcut(KeyEquivalent(key), modifiers: .command)
        } else {
            content
        }
    }
}

/// A question you answered, or a plan you approved or sent back: one quiet line.
private struct DecisionLine: View {
    let card: RequestItem

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: card.answer == nil ? "terminal" : "checkmark")
                .font(.system(size: 9, weight: .semibold))
                .foregroundStyle(Theme.muted)
                .centeredOnCapHeight(of: 12)
            Text(outcome).foregroundStyle(Theme.secondary).fixedSize()
            if let subject {
                Text(subject).foregroundStyle(Theme.muted).lineLimit(1).truncationMode(.tail)
            }
        }
        .font(Theme.meta)
        .accessibilityElement(children: .combine)
    }

    private var outcome: String {
        let plan = card.request.kind == .plan
        switch (card.answer?.behavior, card.answer?.answers) {
        case ("allow", _): return plan ? "You approved the plan" : "You allowed it"
        case ("deny", _): return plan ? "You asked Claude to keep planning" : "You declined"
        case (_, let answers?): return "You chose " + answers.joined(separator: ", ")
        default: return "Answered in the terminal"
        }
    }

    private var subject: String? {
        card.request.kind == .question ? card.request.questions.first?.question : nil
    }
}

// MARK: Lines across the timeline

/// A move to another plan, a notice, a turn that stopped.
private struct MarkerLine: View {
    let marker: MarkerItem

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol)
                .font(.system(size: 9, weight: .semibold))
                .centeredOnCapHeight(of: 11)
            Text(marker.text)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .font(Theme.small)
        .foregroundStyle(marker.level == .warn ? Theme.signal : Theme.muted)
        .frame(maxWidth: .infinity)
        .accessibilityElement(children: .combine)
    }

    private var symbol: String {
        switch marker.kind {
        case .moved: "arrow.left.arrow.right"
        case .problem: "exclamationmark.triangle"
        case .notice: marker.level == .warn ? "exclamationmark.triangle" : "info.circle"
        }
    }
}
