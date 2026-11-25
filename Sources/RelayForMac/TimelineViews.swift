import RelayHostKit
import SwiftUI

struct TimelineRow: View {
    let item: TimelineItem
    let store: HostStore

    var body: some View {
        switch item {
        case .prompt(let prompt): PromptView(prompt: prompt, store: store)
        case .reply(let reply): ReplyView(reply: reply)
        case .tool(let tool): ToolStepView(tool: tool)
        case .request(let card): RequestView(card: card, store: store)
        case .marker(let marker): MarkerView(marker: marker)
        }
    }
}

private struct Speaker: View {
    let name: String

    var body: some View {
        Text(name).font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)
    }
}

// MARK: Prompts and replies

private struct PromptView: View {
    let prompt: PromptItem
    let store: HostStore

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Speaker(name: "You")
                if let status = prompt.status {
                    Text(label(status))
                        .font(.system(size: 11))
                        .foregroundStyle(status == .failed ? AnyShapeStyle(.red) : AnyShapeStyle(.tertiary))
                        .help(help(status))
                }
            }
            Text(prompt.text)
                .font(.system(size: 13))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            if prompt.status == .failed, let id = prompt.promptID {
                HStack(spacing: 12) {
                    Button("Send Again") { store.retry(id) }
                    Button("Remove") { store.discard(id) }
                }
                .buttonStyle(.link)
                .font(.system(size: 12))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    private func label(_ status: OutboxPrompt.Status) -> String {
        switch status {
        case .unsent, .queued: "Queued"
        case .sent: "Sent"
        case .delivered: "Delivered"
        case .failed: "Not delivered"
        }
    }

    private func help(_ status: OutboxPrompt.Status) -> String {
        switch status {
        case .unsent: ["Waiting for the host. It goes out as soon as the host answers.", prompt.lastError].compactMap { $0 }.joined(separator: "\n")
        case .queued: "The host has it, and pastes it in once Claude is ready."
        case .sent: "Pasted into Claude's terminal."
        case .delivered: "Claude received it."
        case .failed: prompt.lastError ?? "The host couldn't deliver it."
        }
    }
}

private struct ReplyView: View {
    let reply: ReplyItem

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Speaker(name: "Claude")
            MarkdownView(text: reply.text)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// MARK: Tool steps

/// One folded line per step, tool and summary, that opens to its details.
private struct ToolStepView: View {
    let tool: ToolItem
    @State private var expanded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button(action: toggle) {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(.tertiary)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                        .frame(width: 10)
                    Text(tool.tool).font(.system(size: 12, weight: .medium))
                    Text(tool.summary)
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 8)
                    outcome
                }
                .frame(minHeight: 20)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("\(tool.tool) \(tool.summary)")
            .accessibilityValue(result)
            .accessibilityHint(expanded ? "Hides the step's details" : "Shows the step's details")
            if expanded {
                details.padding(.leading, 16)
            }
        }
    }

    private func toggle() {
        if reduceMotion {
            expanded.toggle()
        } else {
            withAnimation(.easeOut(duration: 0.15)) { expanded.toggle() }
        }
    }

    @ViewBuilder private var outcome: some View {
        if tool.isRunning {
            ProgressView().controlSize(.mini)
        } else if tool.ok == false {
            Text("Failed").font(.system(size: 11, weight: .medium)).foregroundStyle(.red)
        } else if let duration = tool.duration {
            Text(Self.format(duration)).font(.system(size: 11)).monospacedDigit().foregroundStyle(.tertiary)
        } else if tool.finished == nil {
            Text("Stopped").font(.system(size: 11)).foregroundStyle(.tertiary)
        }
    }

    private var result: String {
        if tool.isRunning { return "Running" }
        if tool.ok == false { return "Failed" + (tool.error.map { ": \($0)" } ?? "") }
        if tool.finished == nil { return "Stopped before it finished" }
        return "Succeeded"
    }

    private var details: some View {
        Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 12, verticalSpacing: 4) {
            if !tool.summary.isEmpty {
                GridRow {
                    DetailLabel(text: "Input")
                    Text(tool.summary).font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            GridRow {
                DetailLabel(text: "Result")
                Text(result).foregroundStyle(tool.ok == false ? AnyShapeStyle(.red) : AnyShapeStyle(.primary))
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let duration = tool.duration {
                GridRow {
                    DetailLabel(text: "Took")
                    Text(Self.format(duration)).monospacedDigit()
                }
            }
            GridRow {
                DetailLabel(text: "ID")
                Text(tool.toolUseId).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary).textSelection(.enabled)
            }
        }
        .font(.system(size: 12))
    }

    static func format(_ seconds: Double) -> String {
        if seconds < 60 { return String(format: "%.1f s", seconds) }
        let whole = Int(seconds.rounded())
        return "\(whole / 60)m \(String(format: "%02d", whole % 60))s"
    }
}

private struct DetailLabel: View {
    let text: String

    var body: some View {
        Text(text).foregroundStyle(.secondary).gridColumnAlignment(.trailing)
    }
}

// MARK: Requests

/// A permission, question or plan: answered right here while it's open, one quiet line after.
private struct RequestView: View {
    let card: RequestItem
    let store: HostStore
    @State private var sending = false
    @State private var error: String?

    var body: some View {
        if card.isOpen {
            GroupBox {
                VStack(alignment: .leading, spacing: 10) {
                    switch card.request.kind {
                    case .question: QuestionForm(request: card.request, sending: sending, submit: answer)
                    case .plan: PlanReview(request: card.request, sending: sending, submit: answer)
                    default: PermissionPrompt(request: card.request, sending: sending, submit: answer)
                    }
                    if let error {
                        Text(error).font(.system(size: 12)).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(6)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        } else {
            ClosedRequestLine(card: card)
        }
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

private struct PermissionPrompt: View {
    let request: Request
    let sending: Bool
    let submit: (RequestAnswer) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(RequestText.action(request)).font(.system(size: 13, weight: .semibold))
            if let description = request.input?["description"]?.stringValue {
                Text(description).font(.system(size: 12)).foregroundStyle(.secondary)
            }
            Text(RequestText.subject(request))
                .font(.system(size: 12, design: .monospaced))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Spacer()
                Button("Deny") { submit(.deny(message: nil)) }
                Button("Allow") { submit(.allow) }.buttonStyle(.borderedProminent)
            }
            .disabled(sending)
        }
    }
}

/// Claude's multiple-choice questions. One single-choice question answers on the first click;
/// several, or a multiple choice, collect the choices and send them together.
private struct QuestionForm: View {
    let request: Request
    let sending: Bool
    let submit: (RequestAnswer) -> Void
    @State private var chosen: [Int: Set<String>] = [:]

    var body: some View {
        let questions = request.questions
        VStack(alignment: .leading, spacing: 12) {
            Text(RequestText.headline(request)).font(.system(size: 13, weight: .semibold))
            ForEach(Array(questions.enumerated()), id: \.offset) { index, question in
                VStack(alignment: .leading, spacing: 6) {
                    if let header = question.header, questions.count > 1 {
                        Text(header).font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)
                    }
                    Text(question.question).font(.system(size: 13)).fixedSize(horizontal: false, vertical: true)
                    ForEach(question.options, id: \.label) { option in
                        choice(option, of: question, at: index)
                    }
                }
            }
            if !answersAtOnce {
                HStack {
                    Spacer()
                    Button("Send Answers") { submit(.answers(answers)) }
                        .buttonStyle(.borderedProminent)
                        .disabled(!complete)
                }
            }
        }
        .disabled(sending)
    }

    @ViewBuilder private func choice(_ option: Question.Option, of question: Question, at index: Int) -> some View {
        if answersAtOnce {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Button { submit(.answers([option.label])) } label: {
                    Text(option.label).frame(minWidth: 88)
                }
                if let description = option.description {
                    Text(description).font(.system(size: 12)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        } else {
            Toggle(isOn: Binding(
                get: { chosen[index]?.contains(option.label) == true },
                set: { on in choose(option.label, on: on, question: index, multiple: question.multiSelect) })) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(option.label).font(.system(size: 13))
                    if let description = option.description {
                        Text(description).font(.system(size: 12)).foregroundStyle(.secondary)
                    }
                }
            }
            .toggleStyle(.checkbox)
        }
    }

    private var answersAtOnce: Bool {
        request.questions.count == 1 && request.questions.first?.multiSelect == false
    }

    private func choose(_ label: String, on: Bool, question: Int, multiple: Bool) {
        if multiple {
            var labels = chosen[question] ?? []
            if on { labels.insert(label) } else { labels.remove(label) }
            chosen[question] = labels
        } else {
            chosen[question] = on ? [label] : []
        }
    }

    /// One answer per question, in order; a multiple choice joins its labels with commas.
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

private struct PlanReview: View {
    let request: Request
    let sending: Bool
    let submit: (RequestAnswer) -> Void

    /// What Claude reads when you choose Keep Planning.
    static let keepPlanning = "Keep planning. I'm not ready to approve this plan yet."

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(RequestText.headline(request)).font(.system(size: 13, weight: .semibold))
            MarkdownView(text: request.planMarkdown ?? "")
            HStack(spacing: 8) {
                Spacer()
                Button("Keep Planning") { submit(.deny(message: Self.keepPlanning)) }
                Button("Approve") { submit(.allow) }.buttonStyle(.borderedProminent)
            }
            .disabled(sending)
        }
    }
}

private struct ClosedRequestLine: View {
    let card: RequestItem

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol).font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary)
            Text(outcome).font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary)
            Text(subject)
                .font(.system(size: 12, design: card.request.kind == .permission ? .monospaced : .default))
                .foregroundStyle(.tertiary)
                .lineLimit(1)
                .truncationMode(.middle)
        }
        .help(card.answer == nil ? "Answered elsewhere, or the wait ran out and Claude asked in its terminal." : "")
        .accessibilityElement(children: .combine)
    }

    private var symbol: String {
        switch card.answer?.behavior {
        case "allow": "checkmark"
        case "deny": "xmark"
        default: card.answer?.answers == nil ? "minus" : "checkmark"
        }
    }

    private var outcome: String {
        let plan = card.request.kind == .plan
        switch (card.answer?.behavior, card.answer?.answers) {
        case ("allow", _): return plan ? "Plan approved" : "Allowed"
        case ("deny", _): return plan ? "Kept planning" : "Denied"
        case (_, let answers?): return "Answered " + answers.joined(separator: " · ")
        default: return "No longer open"
        }
    }

    private var subject: String {
        switch card.request.kind {
        case .question: card.request.questions.first?.question ?? ""
        case .plan: ""
        default: [card.request.tool, RequestText.subject(card.request)].compactMap { $0 }.joined(separator: " · ")
        }
    }
}

// MARK: Lines

/// A thin line across the timeline: a transfer, a notice, a turn that failed.
private struct MarkerView: View {
    let marker: MarkerItem

    var body: some View {
        HStack(spacing: 10) {
            rule
            Text(marker.text)
                .font(.system(size: 11))
                .foregroundStyle(marker.level == .warn ? AnyShapeStyle(.orange) : AnyShapeStyle(.secondary))
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .layoutPriority(1)
            rule
        }
        .padding(.vertical, 2)
        .accessibilityElement(children: .combine)
    }

    private var rule: some View {
        Rectangle().fill(Color(nsColor: .separatorColor)).frame(height: 1).frame(maxWidth: .infinity)
    }
}
