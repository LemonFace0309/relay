import Foundation
import Observation

/// One plan's sign-in from Relay for Mac's sheet, however many tries it takes: a new plan the mini makes and signs in,
/// or a plan signed in again (`again`). Whatever goes wrong, every try after the first signs in the plan the first one
/// made, or the plan it signs in again, with a new link: it never makes another.
@MainActor
@Observable
public final class PlanSignInFlow {
    /// The plan it signs in: the one the mini made for it, or the one it signs in again. Nil until there's one.
    public private(set) var plan: Plan?
    /// The sign-in under way: its plan, and the page that signs it in. Nil until a try has started one.
    public private(set) var started: PlanSignIn?
    /// The plans the mini had before the first try asked it to make one, so the plan that try made is known among
    /// them should its answer never come.
    @ObservationIgnored private var before: Set<String>?
    @ObservationIgnored private let store: HostStore

    public init(store: HostStore, again planID: String? = nil) {
        self.store = store
        plan = store.plan(planID)
    }

    /// Starts the sign-in, or starts it again with a new link, for the plan this flow signs in; `label` names a new
    /// one. Only the first try of a new plan asks the mini to make one. The mini makes it before it starts its
    /// sign-in, and says so, so one made by a try whose answer never came is among the store's plans by now: that's the
    /// one to sign in.
    public func start(label: String) async throws {
        if plan == nil, let before {
            plan = store.plans.first { !before.contains($0.id) && $0.label == label }
        }
        if let plan {
            started = try await store.signInAgain(plan)
        } else {
            before = Set(store.plans.map(\.id))
            started = try await store.addPlan(label: label)
        }
        plan = started?.plan
    }
}
