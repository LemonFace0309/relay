import SwiftUI

@main
struct RelayForMacApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        Window("Relay for Mac", id: "main") {
            MainView(model: model)
                .frame(minWidth: 880, minHeight: 540)
                .onAppear { DevelopmentSnapshots.startIfRequested() }
        }
        .defaultSize(width: 1180, height: 760)
        .commands { RelayCommands(model: model) }

        Settings {
            SettingsView(model: model)
        }
    }
}

struct RelayCommands: Commands {
    let model: AppModel

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button("New Session…") { model.showsNewSession = true }
                .keyboardShortcut("n")
                .disabled(model.store == nil)
        }
        CommandMenu("Host") {
            Button("Add Plan…") { model.showsAddPlan = true }
                .disabled(model.store == nil)
            Button("Host Checks…") { model.showsChecks = true }
                .disabled(model.store == nil)
            Divider()
            Button("Pair Again…") { model.showsPairing = true }
        }
    }
}
