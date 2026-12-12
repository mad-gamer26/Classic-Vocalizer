import SwiftUI

@main struct MyApp: App {
    init() {
        // Repair older packs off the UI thread before announcing the installed catalog.
        Task.detached(priority: .utility) {
            VoiceStore.addMissingDictionaries()
            await EnhancedVoiceManager.refreshSystemVoices()
        }
        // The self-tests run from the app's start rather than from a view, so they do not
        // depend on a window having appeared.
        if SelfTest.requested || EnhancedSelfTest.requested {
            Task { @MainActor in
                if SelfTest.requested { await SelfTest.run() }
                if EnhancedSelfTest.requested { await EnhancedSelfTest.run() }
            }
        }
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
        }
    }
}
