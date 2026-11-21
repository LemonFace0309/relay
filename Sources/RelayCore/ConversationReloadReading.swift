import Foundation

public enum ConversationReloadReading {
    public enum Decision: Sendable { case waiting, ready, reject }

    public static func decision(selectedSessionIDs: Set<String>, expectedSessionID: String,
                                modelLabels: [String], expectedModel: String,
                                modelControlEnabled: Bool,
                                frameReplaced: Bool, promptStates: [Bool],
                                busy: Bool, background: Bool) -> Decision {
        if !selectedSessionIDs.isEmpty && selectedSessionIDs != [expectedSessionID] { return .reject }
        if modelLabels.count > 1 || promptStates.count > 1 || promptStates.contains(true) || busy || background {
            return .reject
        }
        if let label = modelLabels.first, EffortReading.modelIdentity(label: label) != expectedModel {
            return .reject
        }
        guard frameReplaced, selectedSessionIDs == [expectedSessionID], modelLabels.count == 1,
              modelControlEnabled, promptStates == [false] else { return .waiting }
        return .ready
    }
}
