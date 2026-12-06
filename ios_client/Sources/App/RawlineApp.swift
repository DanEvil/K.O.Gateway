import SwiftUI

@main
struct RawlineApp: App {
    @StateObject private var manager = SubscriptionManager.shared

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(manager)
                .onOpenURL { url in
                    manager.handleDeepLink(url)
                }
        }
    }
}
