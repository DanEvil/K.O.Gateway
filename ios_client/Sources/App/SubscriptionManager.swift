import Foundation
import NetworkExtension
import os

@MainActor
final class SubscriptionManager: ObservableObject {
    enum Phase: Equatable {
        case disconnected
        case connecting
        case connected
        case disconnecting
        case reasserting

        var title: String {
            switch self {
            case .disconnected: return "Отключено"
            case .connecting: return "Подключение"
            case .connected: return "Защищено"
            case .disconnecting: return "Отключение"
            case .reasserting: return "Переподключение"
            }
        }
    }

    static let shared = SubscriptionManager()

    @Published private(set) var phase: Phase = .disconnected
    @Published private(set) var daysLeft: Int = AppConfig.daysLeft()
    @Published private(set) var trafficUsedBytes: Int64 = AppConfig.trafficUsedBytes
    @Published private(set) var trafficTotalBytes: Int64 = AppConfig.trafficTotalBytes
    @Published private(set) var isRefreshing = false
    @Published private(set) var errorMessage: String?
    @Published private(set) var subscriptionURL: String = AppConfig.subscriptionURL ?? ""
    @Published private(set) var profileTitle: String = AppConfig.profileTitle ?? "Rawline"
    @Published private(set) var lastRefresh: Date? = AppConfig.lastRefreshAt
    @Published var routingMode: RoutingMode = AppConfig.routingMode
    @Published private(set) var wdttLink: String = AppConfig.wdttLink ?? ""
    @Published var wdttEnabled: Bool = AppConfig.wdttEnabled
    @Published private(set) var s3Config: String = AppConfig.s3Config ?? ""

    private let logger = Logger(subsystem: "ru.yourdomain.rawline", category: "Subscription")
    private var tunnelManager: NETunnelProviderManager?
    private var statusObserver: NSObjectProtocol?

    private init() {
        statusObserver = NotificationCenter.default.addObserver(
            forName: .NEVPNStatusDidChange,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.syncPhase()
            }
        }
        Task {
            await loadExistingTunnel()
        }
    }

    deinit {
        if let statusObserver {
            NotificationCenter.default.removeObserver(statusObserver)
        }
    }

    var hasSubscription: Bool {
        !subscriptionURL.isEmpty
    }

    var isConnected: Bool {
        phase == .connected
    }

    var isBusy: Bool {
        phase == .connecting || phase == .disconnecting || phase == .reasserting
    }

    var statusText: String {
        switch phase {
        case .connected:
            return "Туннель активен"
        case .connecting:
            return "Поднимаем туннель…"
        case .disconnecting:
            return "Останавливаем туннель…"
        case .reasserting:
            return "Сеть изменилась, переподключаемся…"
        case .disconnected:
            return hasSubscription ? "Нажмите, чтобы подключиться" : "Добавьте ссылку подписки"
        }
    }

    // MARK: - Public API

    func toggle() async {
        guard !isBusy else { return }
        if isConnected {
            stop()
        } else {
            await start()
        }
    }

    func start() async {
        guard !isBusy else { return }
        guard let config = AppConfig.effectiveConfigJSON() else {
            errorMessage = "Сначала добавьте ссылку подписки."
            return
        }
        phase = .connecting
        do {
            let manager = try await prepareManager(config: config)
            tunnelManager = manager
            try manager.connection.startVPNTunnel()
            AppConfig.lastRefreshAt = Date()
        } catch {
            phase = .disconnected
            errorMessage = "Не удалось запустить туннель: \(error.localizedDescription)"
            logger.error("start tunnel failed: \(error.localizedDescription, privacy: .public)")
        }
    }

    func stop() {
        phase = .disconnecting
        tunnelManager?.connection.stopVPNTunnel()
    }

    func setRoutingMode(_ mode: RoutingMode) {
        guard routingMode != mode else { return }
        routingMode = mode
        AppConfig.routingMode = mode
        guard let config = AppConfig.effectiveConfigJSON() else { return }
        sendReload(config: config)
    }

    func setWDTTEnabled(_ enabled: Bool) {
        guard wdttEnabled != enabled else { return }
        wdttEnabled = enabled
        AppConfig.wdttEnabled = enabled
        guard let config = AppConfig.effectiveConfigJSON() else { return }
        sendReload(config: config)
    }

    @discardableResult
    func saveSubscriptionURL(_ raw: String) async -> Bool {
        guard let url = AppConfig.normalizeSubscriptionURL(raw) else {
            errorMessage = "Это не похоже на ссылку подписки. Нужен адрес вида https://домен/s/токен."
            return false
        }
        AppConfig.subscriptionURL = url.absoluteString
        subscriptionURL = url.absoluteString
        return await refresh()
    }

    @discardableResult
    func refresh() async -> Bool {
        guard let url = URL(string: subscriptionURL), !subscriptionURL.isEmpty else {
            errorMessage = "Добавьте ссылку подписки."
            return false
        }
        isRefreshing = true
        defer { isRefreshing = false }

        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 25
        request.setValue(AppConfig.userAgent, forHTTPHeaderField: "User-Agent")
        request.setValue(KeychainStore.deviceHWID(), forHTTPHeaderField: "x-hwid")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")

        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                throw SubscriptionError.message("Сервер не ответил.")
            }
            switch http.statusCode {
            case 200:
                break
            case 404:
                throw SubscriptionError.message("Подписка не найдена. Перевыпустите ссылку в боте.")
            case 403:
                throw SubscriptionError.message("Слишком много устройств или ссылка заблокирована.")
            default:
                throw SubscriptionError.message("Сервер вернул код \(http.statusCode).")
            }
            guard let text = String(data: data, encoding: .utf8),
                  let object = try? JSONSerialization.jsonObject(with: data),
                  object is [String: Any] else {
                throw SubscriptionError.message("Сервер вернул некорректный конфиг.")
            }

            AppConfig.cachedConfigJSON = text
            parse(headers: http, body: data)
            AppConfig.lastRefreshAt = Date()
            lastRefresh = Date()
            daysLeft = AppConfig.daysLeft()
            profileTitle = AppConfig.profileTitle ?? "Rawline"
            errorMessage = nil
            logger.info("subscription refreshed, \(data.count) bytes")

            if isConnected, let config = AppConfig.effectiveConfigJSON() {
                sendReload(config: config)
            }
            return true
        } catch let error as SubscriptionError {
            errorMessage = error.description
            return false
        } catch {
            errorMessage = "Нет связи с сервером: \(error.localizedDescription)"
            return false
        }
    }

    func clearError() {
        errorMessage = nil
    }

    func autoRefreshIfNeeded() async {
        guard hasSubscription, !isRefreshing else { return }
        let stale = lastRefresh.map { Date().timeIntervalSince($0) > 6 * 3600 } ?? true
        guard stale else { return }
        await refresh()
    }

    func handleDeepLink(_ url: URL) {
        guard url.scheme?.lowercased() == "rawline" else { return }
        var candidate: String?
        if let components = URLComponents(url: url, resolvingAgainstBaseURL: false) {
            candidate = components.queryItems?.first(where: { $0.name == "url" })?.value
            if candidate == nil, let host = components.host, host == "add" || host == "import" {
                let path = components.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
                candidate = path.removingPercentEncoding
            }
            if candidate == nil,
               let host = components.host,
               host.contains(".") || host == "localhost" {
                var rebuilt = "https://" + host + components.path
                if let query = components.percentEncodedQuery {
                    rebuilt += "?" + query
                }
                candidate = rebuilt
            }
        }
        guard let value = candidate, !value.isEmpty else { return }
        Task {
            await saveSubscriptionURL(value)
        }
    }

    // MARK: - Private

    private static func decodeBase64URL(_ value: String) -> String? {
        var text = value
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let padding = (4 - text.count % 4) % 4
        if padding > 0 {
            text += String(repeating: "=", count: padding)
        }
        guard let data = Data(base64Encoded: text) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private func parse(headers: HTTPURLResponse, body _: Data) {
        if let rawTitle = headers.value(forHTTPHeaderField: "Profile-Title"),
           let data = Data(base64Encoded: rawTitle),
           let title = String(data: data, encoding: .utf8),
           !title.isEmpty {
            AppConfig.profileTitle = title
        }
        if let rawLink = headers.value(forHTTPHeaderField: "X-WDTT-Link"),
           let decoded = Self.decodeBase64URL(rawLink),
           decoded.hasPrefix("wdtt://") {
            AppConfig.wdttLink = decoded
            wdttLink = decoded
        } else if !wdttLink.isEmpty {
            // Ключ отозван или панель перестала отдавать WDTT: не держим
            // мёртвый loopback-outbound в профиле.
            AppConfig.wdttLink = nil
            wdttLink = ""
        }
        if let rawS3 = headers.value(forHTTPHeaderField: "X-S3-Config"), !rawS3.isEmpty {
            AppConfig.s3Config = rawS3
            s3Config = rawS3
        } else if !s3Config.isEmpty {
            // Сервер выключил S3-маршрут: профиль соберётся без него.
            AppConfig.s3Config = nil
            s3Config = ""
        }
        guard let userinfo = headers.value(forHTTPHeaderField: "Subscription-Userinfo") else {
            return
        }
        var fields: [String: Int64] = [:]
        for chunk in userinfo.split(separator: ";") {
            let pair = chunk.split(separator: "=", maxSplits: 1)
            guard pair.count == 2,
                  let value = Int64(pair[1].trimmingCharacters(in: .whitespaces)) else { continue }
            fields[String(pair[0].trimmingCharacters(in: .whitespaces))] = value
        }
        if let expire = fields["expire"], expire > 0 {
            AppConfig.expireTimestamp = Int(expire)
        }
        if let upload = fields["upload"], let download = fields["download"] {
            let used = upload + download
            AppConfig.trafficUsedBytes = used
            trafficUsedBytes = used
        }
        if let total = fields["total"] {
            AppConfig.trafficTotalBytes = total
            trafficTotalBytes = total
        }
    }

    private func loadExistingTunnel() async {
        do {
            let managers = try await Self.loadManagers()
            tunnelManager = managers.first { manager in
                (manager.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier
                    == AppConfig.tunnelBundleIdentifier
            }
            syncPhase()
        } catch {
            logger.error("load tunnel preferences failed: \(error.localizedDescription, privacy: .public)")
        }
    }

    private func syncPhase() {
        guard let connection = tunnelManager?.connection else {
            phase = .disconnected
            return
        }
        switch connection.status {
        case .connected: phase = .connected
        case .connecting: phase = .connecting
        case .disconnecting: phase = .disconnecting
        case .reasserting: phase = .reasserting
        case .invalid, .disconnected: phase = .disconnected
        @unknown default: phase = .disconnected
        }
        daysLeft = AppConfig.daysLeft()
    }

    private func prepareManager(config: String) async throws -> NETunnelProviderManager {
        let managers = try await Self.loadManagers()
        let manager = managers.first { item in
            (item.protocolConfiguration as? NETunnelProviderProtocol)?.providerBundleIdentifier
                == AppConfig.tunnelBundleIdentifier
        } ?? NETunnelProviderManager()

        manager.localizedDescription = "Rawline"
        manager.isEnabled = true
        manager.isOnDemandEnabled = false

        let proto = (manager.protocolConfiguration as? NETunnelProviderProtocol) ?? NETunnelProviderProtocol()
        proto.providerBundleIdentifier = AppConfig.tunnelBundleIdentifier
        proto.serverAddress = "Rawline"
        proto.providerConfiguration = [
            "configContent": config,
            "routingMode": routingMode.rawValue,
            "wdttEnabled": wdttEnabled,
            "wdttLink": wdttLink,
            "s3Config": s3Config,
        ]
        manager.protocolConfiguration = proto

        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            manager.saveToPreferences { error in
                if let error {
                    continuation.resume(throwing: error)
                } else {
                    continuation.resume()
                }
            }
        }
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            manager.loadFromPreferences { error in
                if let error {
                    continuation.resume(throwing: error)
                } else {
                    continuation.resume()
                }
            }
        }
        return manager
    }

    private func sendReload(config: String) {
        guard let session = tunnelManager?.connection as? NETunnelProviderSession else { return }
        let payload: [String: Any] = [
            "reload": true,
            "configContent": config,
            "wdttEnabled": wdttEnabled,
            "wdttLink": wdttLink,
            "wdttConfigRoot": AppConfig.wdttConfigRoot,
            "s3Config": s3Config,
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: payload) else { return }
        do {
            try session.sendProviderMessage(data) { [weak self] response in
                guard let response,
                      let text = String(data: response, encoding: .utf8),
                      !text.isEmpty else { return }
                Task { @MainActor in
                    self?.errorMessage = text
                }
            }
        } catch {
            logger.error("send reload failed: \(error.localizedDescription, privacy: .public)")
        }
    }

    private static func loadManagers() async throws -> [NETunnelProviderManager] {
        try await withCheckedThrowingContinuation { continuation in
            NETunnelProviderManager.loadAllFromPreferences { managers, error in
                if let error {
                    continuation.resume(throwing: error)
                } else {
                    continuation.resume(returning: managers ?? [])
                }
            }
        }
    }
}

private enum SubscriptionError: Error, CustomStringConvertible {
    case message(String)

    var description: String {
        switch self {
        case .message(let text): return text
        }
    }
}
