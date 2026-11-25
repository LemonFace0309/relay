import Foundation
import Testing
@testable import RelayHostKit

// MARK: A session's timeline, folded into the blocks Relay for Mac draws

private let gleam = "/Users/charles/Developer/gleam"

private func tool(_ id: String, _ name: String, _ summary: String, from started: Double = 10, to finished: Double = 11,
                  ok: Bool = true, running: Bool = false) -> TimelineItem {
    .tool(ToolItem(toolUseId: id, tool: name, summary: summary, started: started, finished: running ? nil : finished,
                   ok: running ? nil : ok, error: ok ? nil : "exit 1", isRunning: running))
}

private func read(_ id: String) -> TimelineItem { tool(id, "Read", gleam + "/src/\(id).ts") }
private func edit(_ id: String, _ file: String) -> TimelineItem { tool(id, "Edit", gleam + "/src/\(file).ts") }
private func bash(_ id: String, _ command: String) -> TimelineItem { tool(id, "Bash", command) }

private func permission(_ id: String, command: String, open: Bool = false, behavior: String? = "allow",
                        answeredAt: Double? = nil) -> TimelineItem {
    let request = Request(id: id, session: "s", kind: .permission, tool: "Bash", input: .object(["command": .string(command)]),
                          status: open ? .open : .answered, opened: 0)
    return .request(RequestItem(request: request, isOpen: open,
                                answer: open || behavior == nil ? nil : RequestAnswered(id: id, behavior: behavior, answers: nil),
                                answeredAt: answeredAt))
}

private func question(_ id: String, open: Bool) -> TimelineItem {
    let input: JSONValue = .object(["questions": .array([.object([
        "question": .string("Which tone should the welcome screen use?"),
        "options": .array([.object(["label": .string("Warm")]), .object(["label": .string("Direct")])])
    ])])])
    let request = Request(id: id, session: "s", kind: .question, tool: "AskUserQuestion", input: input,
                          status: open ? .open : .answered, opened: 0)
    return .request(RequestItem(request: request, isOpen: open,
                                answer: open ? nil : RequestAnswered(id: id, behavior: nil, answers: ["Warm"])))
}

private func prompt(_ id: String) -> TimelineItem { .prompt(PromptItem(id: id, text: "Fix the coupon bug", status: nil, promptID: nil)) }
private func reply(_ id: String) -> TimelineItem { .reply(ReplyItem(id: id, text: "Fixed.")) }

private func work(_ items: [TimelineItem]) -> WorkBlock? {
    guard let first = TimelineBlock.fold(items).first, case .work(let work) = first else { return nil }
    return work
}

private func summary(_ items: [TimelineItem]) -> String? {
    work(items)?.summary(in: gleam)
}

@Test func toolStepsBetweenAPromptAndAReplyFoldIntoOneBlock() {
    let blocks = TimelineBlock.fold([prompt("p"), read("cart"), bash("2", "bun test"), reply("r")])
    #expect(blocks.map(\.id) == ["p", "tool-cart", "r"])
    guard case .work(let work) = blocks[1] else { Issue.record("expected the work between them"); return }
    #expect(work.steps.map(\.id) == ["tool-cart", "tool-2"])
}

@Test func anAllowedPermissionJoinsTheStepItAllowed() {
    let block = work([bash("1", "bun test"), permission("q", command: "git push origin fix/coupon"),
                      bash("2", "git push origin fix/coupon")])
    #expect(block?.steps.map(\.id) == ["tool-1", "request-q"])
    #expect(block?.steps.last?.tool?.toolUseId == "2")
    #expect(block?.steps.last?.permission?.answer?.behavior == "allow")
    #expect(block?.declined == 0)
}

@Test func aDeclinedPermissionStaysAStepOfItsOwn() {
    let block = work([bash("1", "bun test"), permission("q", command: "git push", behavior: "deny")])
    #expect(block?.steps.count == 2)
    #expect(block?.steps.last?.tool == nil)
    #expect(block?.declined == 1)
}

@Test func anOpenRequestStandsApartFromTheWorkBeforeIt() {
    let blocks = TimelineBlock.fold([bash("1", "bun test"), permission("q", command: "git push", open: true)])
    #expect(blocks.map(\.id) == ["tool-1", "request-q"])
    guard case .request(let card) = blocks[1] else { Issue.record("expected the open request"); return }
    #expect(card.isOpen)
}

@Test func answeredQuestionsReadAsDecisionsBetweenTheWork() {
    let blocks = TimelineBlock.fold([read("a"), question("q", open: false), read("b")])
    #expect(blocks.map(\.id) == ["tool-a", "request-q", "tool-b"])
    guard case .decision(let card) = blocks[1] else { Issue.record("expected a decision"); return }
    #expect(card.answer?.answers == ["Warm"])
}

@Test func oneStepReadsAsWhatItDid() {
    #expect(summary([read("cart")]) == "Read src/cart.ts")
    #expect(summary([bash("1", "bun test")]) == "Ran bun test")
    #expect(summary([tool("1", "Grep", "applyCoupon")]) == "Searched for applyCoupon")
    #expect(summary([edit("1", "cart")]) == "Edited src/cart.ts")
    #expect(summary([tool("1", "Write", gleam + "/src/new.ts")]) == "Wrote src/new.ts")
    #expect(summary([tool("1", "WebFetch", "https://docs.anthropic.com/en/docs/hooks")]) == "Fetched docs.anthropic.com")
    #expect(summary([tool("1", "mcp__linear__get_issue", "ENG-12")]) == "Used linear/get_issue")
}

@Test func severalStepsCountByKindInTheOrderTheyRan() {
    #expect(summary([read("a"), read("b"), bash("1", "bun test"), bash("2", "bun lint")]) == "Read 2 files and ran 2 commands")
    #expect(summary([read("a"), bash("1", "bun test")]) == "Read src/a.ts and ran bun test")
    #expect(summary([read("a"), read("b"), bash("1", "bun test")]) == "Read 2 files and ran bun test")
    #expect(summary([tool("g", "Grep", "applyCoupon"), read("a"), read("b"), bash("1", "bun test")])
            == "Searched the code, read 2 files and ran a command")
}

@Test func editsCountTheFilesTheyTouched() {
    #expect(summary([edit("1", "cart"), edit("2", "cart")]) == "Edited src/cart.ts")
    #expect(summary([edit("1", "cart"), edit("2", "cart"), edit("3", "total")]) == "Edited 2 files")
}

@Test func aBlockOfOnlyADeclinedRequestSaysWhatWasAsked() {
    #expect(summary([permission("q", command: "git push origin fix/coupon", behavior: "deny")])
            == "Asked to run git push origin fix/coupon")
}

@Test func eachStepReadsAsAnActionAndItsSubject() {
    let steps = work([read("a"), bash("1", "bun test"), permission("q", command: "git push", behavior: "deny"),
                      permission("e", command: "rm -rf build", behavior: nil)])?.steps ?? []
    #expect(steps.map { $0.line(in: gleam).action } == ["Read", "Ran", "Declined", "Asked in the terminal"])
    #expect(steps.map { $0.line(in: gleam).subject } == ["src/a.ts", "bun test", "git push", "rm -rf build"])
}

@Test func theLiveLineNamesTheStepInProgress() {
    let running = work([read("a"), tool("2", "Bash", "bun test", running: true)])
    #expect(running?.isRunning == true)
    #expect(running?.liveLine(in: gleam) == "Running bun test…")
    #expect(work([tool("1", "Read", gleam + "/src/cart.ts", running: true)])?.liveLine(in: gleam) == "Reading src/cart.ts…")
    #expect(work([read("a")])?.liveLine(in: gleam) == nil)
    #expect(work([read("a")])?.isRunning == false)
}

@Test func aBlockCountsOnlyTheTimeItsStepsRan() {
    let block = work([tool("1", "Read", "a", from: 10, to: 10.4), tool("2", "Bash", "bun test", from: 10.6, to: 13.4)])
    #expect(abs((block?.duration ?? 0) - 3.2) < 0.001)
    #expect(work([tool("1", "Bash", "bun test", running: true)])?.duration == nil)
}

@Test func waitingForYourAnswerIsNotWork() {
    // Claude ran the tests, waited a minute for you to allow the push, then pushed.
    let block = work([tool("1", "Bash", "bun test", from: 10, to: 11.2), permission("q", command: "git push origin fix/coupon"),
                      tool("2", "Bash", "git push origin fix/coupon", from: 72, to: 72.8)])
    #expect(abs((block?.duration ?? 0) - 2.0) < 0.001)
}

@Test func stepsThatRanTogetherCountOnce() {
    let block = work([tool("1", "Read", "a", from: 10, to: 12), tool("2", "Read", "b", from: 11, to: 13)])
    #expect(abs((block?.duration ?? 0) - 3.0) < 0.001)
}

@Test func failedStepsAreCounted() {
    #expect(work([bash("1", "bun test"), tool("2", "Bash", "bun lint", ok: false)])?.failed == 1)
}

@Test func longCommandsAreCutShort() {
    let line = summary([bash("1", "git log --oneline --graph --decorate --all --since=2.weeks --author=charles")]) ?? ""
    #expect(line.hasPrefix("Ran git log --oneline"))
    #expect(line.hasSuffix("…"))
    #expect(line.count <= 48)
}

@Test func durationsReadShort() {
    #expect(Durations.short(0.42) == "0.4 s")
    #expect(Durations.short(3.4) == "3.4 s")
    #expect(Durations.short(12.6) == "13 s")
    #expect(Durations.short(65) == "1m 5s")
}

@Test func pathsReadFromTheSessionsFolder() {
    #expect(PathText.display(gleam + "/src/cart.ts", in: gleam) == "src/cart.ts")
    #expect(PathText.display("/Users/charles/Developer/relay/Host/db.py", in: gleam) == "~/Developer/relay/Host/db.py")
    #expect(PathText.shorten("cat /Users/charles/Developer/gleam/src/a.ts", in: gleam) == "cat src/a.ts")
    #expect(PathText.shorten("ls /Users/charles/Desktop", in: gleam) == "ls ~/Desktop")
}

@Test func aPermissionsSubjectIsWhatItWillTouch() {
    func subject(_ input: [String: JSONValue]) -> String {
        Request(id: "r", session: "s", kind: .permission, tool: "Bash", input: .object(input), status: .open, opened: 0).subject
    }
    #expect(subject(["command": .string("git push"), "description": .string("Push it")]) == "git push")
    #expect(subject(["file_path": .string("/tmp/a.ts")]) == "/tmp/a.ts")
    #expect(subject(["url": .string("https://example.com")]) == "https://example.com")
}

// MARK: As real Claude Code reports it: the tool starts before Claude asks

@Test func aStepWaitingForPermissionShowsOnlyAsItsRequest() {
    let command = "printf 'there\\n' >> notes.txt && od -c notes.txt"
    let blocks = TimelineBlock.fold([read("a"), tool("2", "Bash", command, running: true),
                                     permission("q", command: command, open: true)])
    #expect(blocks.map(\.id) == ["tool-a", "request-q"])
    guard case .work(let work) = blocks[0] else { Issue.record("expected the work before the request"); return }
    #expect(work.steps.map(\.id) == ["tool-a"])
    #expect(TimelineBlock.fold([tool("2", "Bash", command, running: true),
                                permission("q", command: command, open: true)]).map(\.id) == ["request-q"])
}

@Test func aPermissionAnsweredAfterItsToolStartedJoinsThatStep() {
    let block = work([bash("1", "bun test"), bash("2", "git push origin fix/coupon"),
                      permission("q", command: "git push origin fix/coupon")])
    #expect(block?.steps.map(\.id) == ["tool-1", "tool-2"])
    #expect(block?.steps.last?.permission?.answer?.behavior == "allow")
}

@Test func theHostsShortSummaryStillMatchesTheFullCommand() {
    // The host summarises a command as its first line, cut at 120 characters.
    let command = "git commit -m \"Fix the coupon\" \\\n  --author=\"Claude\""
    let block = work([bash("1", "git commit -m \"Fix the coupon\" \\"), permission("q", command: command)])
    #expect(block?.steps.count == 1)
}

@Test func aDeclinedStepIsNeverRunning() {
    let block = work([tool("1", "Bash", "git push", running: true), permission("q", command: "git push", behavior: "deny")])
    #expect(block?.steps.count == 1)
    #expect(block?.isRunning == false)
    #expect(block?.declined == 1)
    #expect(block?.steps.first?.line(in: gleam).action == "Declined")
}

@Test func aLongCommandsLiveLineEndsInOneEllipsis() {
    let line = work([tool("1", "Bash", "printf 'there\\n' >> notes.txt && od -c notes.txt", running: true)])?
        .liveLine(in: gleam) ?? ""
    #expect(line.hasPrefix("Running printf"))
    #expect(line.hasSuffix("…"))
    #expect(!line.contains("……"))
}

@Test func aStepThatWaitedForYourAnswerCountsFromTheAnswer() {
    // Claude Code starts the tool, asks, and runs it once you answer: only the run counts.
    let block = work([tool("1", "Bash", "git push", from: 10, to: 41), permission("q", command: "git push", answeredAt: 40)])
    #expect(abs((block?.duration ?? 0) - 1.0) < 0.001)
}
