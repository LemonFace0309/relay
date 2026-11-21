import Foundation
import Testing
@testable import RelayCore

private let effortSession = "local_3d497ee5-f852-404d-8ee1-9ab57cf4050d"
private let effortURL = "https://claude.ai/epitaxy/local_3d497ee5-f852-404d-8ee1-9ab57cf4050d"

private func effortChoice(_ label: String, value: String? = "0", enabled: Bool = true,
                          frameURL: String? = effortURL, inEffortMenu: Bool = true,
                          role: String = "AXMenuItem") -> EffortReading.Choice {
    .init(role: role, label: label, value: value, enabled: enabled,
          frameURL: frameURL, inEffortMenu: inEffortMenu)
}

@Test func effortInheritedMediumRequiresARealSelectionChangeBeforeSavingMedium() throws {
    let selection = try #require(EffortReading.selection(choices: [effortChoice("Low"),
        effortChoice("Medium Recommended", value: "1"), effortChoice("High")],
        selectedSessionIDs: [effortSession], expectedSessionID: effortSession))
    #expect(EffortReading.restorationSteps(requested: "medium", selection: selection) == [.low, .medium])
    #expect(EffortReading.restorationSteps(requested: "high", selection: selection) == [.high])
}

@Test func effortPulseUsesTheNearestSupportedLevelAndNeverAnUnavailableOne() {
    let high = EffortReading.Selection(current: .high, available: [.low, .medium, .high, .max])
    #expect(EffortReading.restorationSteps(requested: "high", selection: high) == [.medium, .high])
    let capped = EffortReading.Selection(current: .medium, available: [.medium, .high])
    #expect(EffortReading.restorationSteps(requested: "medium", selection: capped) == [.high, .medium])
    #expect(EffortReading.restorationSteps(requested: "max", selection: capped) == nil)
    #expect(EffortReading.restorationSteps(requested: "ultracode", selection: high) == nil)
    let fixed = EffortReading.Selection(current: .low, available: [.low])
    #expect(EffortReading.restorationSteps(requested: "low", selection: fixed) == nil)
}

@Test func effortExtraIsALevelAndUltracodeIsExcludedFromTheEffortSelection() throws {
    let selection = try #require(EffortReading.selection(choices: [effortChoice("Low"),
        effortChoice("Medium Recommended"), effortChoice("High"), effortChoice("Extra", value: "1"),
        effortChoice("Max", enabled: false), effortChoice("Ultracode", value: "1")],
        selectedSessionIDs: [effortSession], expectedSessionID: effortSession))
    #expect(selection.current == .xhigh)
    #expect(selection.available == [.low, .medium, .high, .xhigh])
    #expect(EffortReading.restorationSteps(requested: "xhigh", selection: selection) == [.high, .xhigh])
}

@Test func effortSelectionRejectsAmbiguousMissingAndUnrecognizedRadioValues() {
    for choices in [[effortChoice("Medium", value: nil)], [effortChoice("Medium", value: "mixed")],
                    [effortChoice("Low", value: "1"), effortChoice("Medium", value: "1")],
                    [effortChoice("Medium", value: "1"), effortChoice("Medium Recommended")],
                    [effortChoice("Medium", value: "1", enabled: false)], []] {
        #expect(EffortReading.selection(choices: choices, selectedSessionIDs: [effortSession],
            expectedSessionID: effortSession) == nil)
    }
}

@Test func effortSelectionRequiresTheVerifiedLocalSessionAndNativeEffortMenu() {
    for choice in [effortChoice("Medium", value: "1", frameURL: "https://example.test/epitaxy/" + effortSession),
                   effortChoice("Medium", value: "1", frameURL: "https://claude.ai/code/artifact/" + effortSession),
                   effortChoice("Medium", value: "1", inEffortMenu: false),
                   effortChoice("Medium", value: "1", role: "AXStaticText")] {
        #expect(EffortReading.selection(choices: [choice], selectedSessionIDs: [effortSession],
            expectedSessionID: effortSession) == nil)
    }
    #expect(EffortReading.selection(choices: [effortChoice("Medium", value: "1")],
        selectedSessionIDs: [], expectedSessionID: effortSession) == nil)
    #expect(EffortReading.selection(choices: [effortChoice("Medium", value: "1")],
        selectedSessionIDs: [effortSession, "local_4daf38af-c01b-4b5d-83fa-df69d6d50f8b"],
        expectedSessionID: effortSession) == nil)
}

@Test func effortModelIdentityIsStableWhileOnlyItsSuffixChanges() {
    #expect(EffortReading.modelIdentity(label: "Model: Sonnet 5.5 Medium") == "Sonnet 5.5")
    #expect(EffortReading.modelIdentity(label: "Model: Sonnet 5.5 Low") == "Sonnet 5.5")
    #expect(EffortReading.displayedEffort(modelLabel: "Model: Opus 5.5 Extra") == .xhigh)
    #expect(EffortReading.displayedEffort(modelLabel: "Model: Sonnet 5.5 Max") == .max)
    #expect(EffortReading.modelIdentity(label: "The model said Sonnet 5.5 Medium") == nil)
    #expect(EffortReading.displayedEffort(modelLabel: "Model: Sonnet 5.5 unknown") == nil)
}

@Test func effortNativeUsageAnnotationsPreserveTheActualModelAndEffort() {
    let low = "Model: Sonnet 5.5 Low Less usage"
    let maximum = "Model: Opus 5.5 Max 3.5× or more usage"
    #expect(EffortReading.displayedEffort(modelLabel: low) == .low)
    #expect(EffortReading.modelIdentity(label: low) == "Sonnet 5.5")
    #expect(EffortReading.displayedEffort(modelLabel: maximum) == .max)
    #expect(EffortReading.modelIdentity(label: maximum) == "Opus 5.5")
    #expect(EffortReading.displayedEffort(modelLabel: "Model: Opus 5.5 Max unexpected annotation") == nil)
}

@Test func effortReadinessRetryRequiresTheInitialExpectedSessionAndMissingModelOnly() {
    #expect(EffortReading.guardDecision(selectedSessionIDs: [effortSession], expectedSessionID: effortSession,
        modelLabels: [], expectedModel: nil, initialReadiness: true) == .retry)
    #expect(EffortReading.guardDecision(selectedSessionIDs: [effortSession], expectedSessionID: effortSession,
        modelLabels: [], expectedModel: nil, initialReadiness: false) == .reject)
    #expect(EffortReading.guardDecision(selectedSessionIDs: [], expectedSessionID: effortSession,
        modelLabels: [], expectedModel: nil, initialReadiness: true) == .reject)
    #expect(EffortReading.guardDecision(selectedSessionIDs: ["local_4daf38af-c01b-4b5d-83fa-df69d6d50f8b"],
        expectedSessionID: effortSession, modelLabels: [], expectedModel: nil, initialReadiness: true) == .reject)
    #expect(EffortReading.guardDecision(selectedSessionIDs: [effortSession], expectedSessionID: effortSession,
        modelLabels: ["Model: Sonnet 5.5 Medium", "Model: Sonnet 5.5 Low"], expectedModel: nil,
        initialReadiness: true) == .reject)
    #expect(EffortReading.guardDecision(selectedSessionIDs: [effortSession], expectedSessionID: effortSession,
        modelLabels: ["Model: Opus 5.5 Medium"], expectedModel: "Sonnet 5.5", initialReadiness: true) == .reject)
    #expect(EffortReading.guardDecision(selectedSessionIDs: [effortSession], expectedSessionID: effortSession,
        modelLabels: ["Model: Opus 5.5 Max 3.5× or more usage"], expectedModel: "Opus 5.5",
        initialReadiness: false) == .ready)
}
