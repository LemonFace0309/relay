import Foundation
import Testing
@testable import RelayCore

private func recoveryJournal(_ phase: String, id: String = "move", source: String = "a",
                             target: String = "b") throws -> DesktopHandoff {
    let data = try JSONSerialization.data(withJSONObject: ["id": id, "phase": phase,
        "source": source, "target": target, "sessionId": "conversation", "nativeSessionId": "local_conversation"])
    return try JSONDecoder().decode(DesktopHandoff.self, from: data)
}

@Test func failedCommitReplyCannotRollBackAnAuthoritativeCompletedMove() throws {
    #expect(HandoffRecovery.owner(transactionID: "move", source: "a", target: "b",
        observed: try recoveryJournal("complete")) == .destination)
    #expect(HandoffRecovery.owner(transactionID: "move", source: "a", target: "b",
        observed: try recoveryJournal("cancelled")) == .source)
}

@Test func unresolvedOrUnrelatedJournalsNeverAuthorizeSourceRestoration() throws {
    for journal in [nil, try recoveryJournal("preparing"), try recoveryJournal("complete", id: "other"),
                    try recoveryJournal("cancelled", source: "other"), try recoveryJournal("cancelled", target: "other")] {
        #expect(HandoffRecovery.owner(transactionID: "move", source: "a", target: "b", observed: journal) == .unresolved)
    }
}
