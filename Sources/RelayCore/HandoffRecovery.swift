public enum HandoffRecovery {
    public enum Owner: Sendable { case source, destination, unresolved }

    public static func owner(transactionID: String, source: String, target: String,
                             observed: DesktopHandoff?) -> Owner {
        guard source != target, let observed, observed.id == transactionID,
              observed.source == source, observed.target == target else { return .unresolved }
        switch observed.phase {
        case "complete": return .destination
        case "cancelled": return .source
        default: return .unresolved
        }
    }
}
