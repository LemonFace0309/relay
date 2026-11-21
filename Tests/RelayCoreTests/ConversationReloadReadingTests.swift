import Testing
@testable import RelayCore

private func reload(_ sessions: Set<String> = ["expected"], models: [String] = ["Model: Sonnet 5.5 Medium"],
                    replaced: Bool, prompts: [Bool] = [false], busy: Bool = false,
                    background: Bool = false, modelEnabled: Bool = true) -> ConversationReloadReading.Decision {
    ConversationReloadReading.decision(selectedSessionIDs: sessions, expectedSessionID: "expected",
        modelLabels: models, expectedModel: "Sonnet 5.5", modelControlEnabled: modelEnabled,
        frameReplaced: replaced,
        promptStates: prompts, busy: busy, background: background)
}

@Test func queuedReloadCannotMistakeTheStillVisibleOldPageForCompletion() {
    #expect(reload(replaced: false) == .waiting)
    #expect(reload([], models: [], replaced: false, prompts: []) == .waiting)
    #expect(reload(models: [], replaced: true, prompts: []) == .waiting)
    #expect(reload(replaced: true, modelEnabled: false) == .waiting)
    #expect(reload(replaced: true) == .ready)
}

@Test func reloadedConversationMustRetainIdentityAndBeIdleBeforeAnyFurtherAction() {
    #expect(reload(["another"], replaced: true) == .reject)
    #expect(reload(["expected", "another"], replaced: true) == .reject)
    #expect(reload(models: ["Model: Opus 5.5 Medium"], replaced: true) == .reject)
    #expect(reload(models: ["Model: Sonnet 5.5 Medium", "Model: Sonnet 5.5 Medium"], replaced: true) == .reject)
    #expect(reload(replaced: true, prompts: [true]) == .reject)
    #expect(reload(replaced: true, busy: true) == .reject)
    #expect(reload(replaced: true, background: true) == .reject)
}
