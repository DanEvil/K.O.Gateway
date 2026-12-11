import Foundation

/// Режим маршрутизации, который выбирает пользователь на главном экране.
enum RoutingMode: String, CaseIterable, Identifiable {
    case russia = "ru"
    case world = "world"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .russia: return "РФ напрямую"
        case .world: return "Весь мир через VPN"
        }
    }

    var shortTitle: String {
        switch self {
        case .russia: return "РФ"
        case .world: return "Мир"
        }
    }

    var subtitle: String {
        switch self {
        case .russia: return "Банки, Госуслуги и маркетплейсы идут мимо туннеля"
        case .world: return "Весь трафик, кроме рекламы, идёт через ноду"
        }
    }
}

/// Общая точка обмена между приложением и Network Extension.
/// Обе цели читают один и тот же App Group.
enum AppConfig {
    static let appGroup: String = {
        Bundle.main.object(forInfoDictionaryKey: "AppGroupIdentifier") as? String
            ?? "group.ru.yourdomain.rawline"
    }()

    static let tunnelBundleIdentifier: String = {
        Bundle.main.object(forInfoDictionaryKey: "TunnelBundleIdentifier") as? String
            ?? "ru.yourdomain.rawline.PacketTunnel"
    }()

    static let userAgent = "RawlineIOS/1.0 (iPhone; iOS)"

    /// SOCKS5, который iOS-профиль (`outbound 1-wdtt`) ждёт от движка WDTT.
    static let wdttSocksAddr = "127.0.0.1:19001"

    /// SOCKS5, который iOS-профиль (`outbound 0-s3-bypass`) ждёт от
    /// Xray-движка с fedarisha-аутбаундом.
    static let s3SocksAddr = "127.0.0.1:19002"

    private enum Key {
        static let subscriptionURL = "subscriptionURL"
        static let cachedConfig = "cachedConfigJSON"
        static let expire = "expireTimestamp"
        static let profileTitle = "profileTitle"
        static let routingMode = "routingMode"
        static let lastRefresh = "lastRefreshAt"
        static let trafficUsed = "trafficUsedBytes"
        static let trafficTotal = "trafficTotalBytes"
        static let wdttLink = "wdttLink"
        static let wdttEnabled = "wdttEnabled"
        static let s3Config = "s3Config"
    }

    static var defaults: UserDefaults {
        UserDefaults(suiteName: appGroup) ?? .standard
    }

    static var subscriptionURL: String? {
        get { defaults.string(forKey: Key.subscriptionURL) }
        set { defaults.set(newValue, forKey: Key.subscriptionURL) }
    }

    /// Сырой ответ /s/{token}: его не трогаем, чтобы переключение режима
    /// маршрутизации не накапливало изменения.
    static var cachedConfigJSON: String? {
        get { defaults.string(forKey: Key.cachedConfig) }
        set { defaults.set(newValue, forKey: Key.cachedConfig) }
    }

    static var expireTimestamp: Int {
        get { defaults.integer(forKey: Key.expire) }
        set { defaults.set(newValue, forKey: Key.expire) }
    }

    static var profileTitle: String? {
        get { defaults.string(forKey: Key.profileTitle) }
        set { defaults.set(newValue, forKey: Key.profileTitle) }
    }

    static var routingMode: RoutingMode {
        get { RoutingMode(rawValue: defaults.string(forKey: Key.routingMode) ?? "") ?? .russia }
        set { defaults.set(newValue.rawValue, forKey: Key.routingMode) }
    }

    static var lastRefreshAt: Date? {
        get { defaults.object(forKey: Key.lastRefresh) as? Date }
        set { defaults.set(newValue, forKey: Key.lastRefresh) }
    }

    static var trafficUsedBytes: Int64 {
        get { Int64(defaults.double(forKey: Key.trafficUsed)) }
        set { defaults.set(Double(newValue), forKey: Key.trafficUsed) }
    }

    static var trafficTotalBytes: Int64 {
        get { Int64(defaults.double(forKey: Key.trafficTotal)) }
        set { defaults.set(Double(newValue), forKey: Key.trafficTotal) }
    }

    /// Панельная ссылка `wdtt://` из заголовка X-WDTT-Link.
    static var wdttLink: String? {
        get { defaults.string(forKey: Key.wdttLink) }
        set { defaults.set(newValue, forKey: Key.wdttLink) }
    }

    /// WDTT включён по умолчанию: если ссылка есть, канал поднимается первым.
    static var wdttEnabled: Bool {
        get {
            if defaults.object(forKey: Key.wdttEnabled) == nil { return true }
            return defaults.bool(forKey: Key.wdttEnabled)
        }
        set { defaults.set(newValue, forKey: Key.wdttEnabled) }
    }

    /// Каталог для конфигов Go-движка внутри App Group.
    static var wdttConfigRoot: String {
        if let url = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: appGroup) {
            let dir = url.appendingPathComponent("wdtt", isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            return dir.path
        }
        let fallback = FileManager.default.temporaryDirectory.appendingPathComponent("wdtt", isDirectory: true)
        try? FileManager.default.createDirectory(at: fallback, withIntermediateDirectories: true)
        return fallback.path
    }

    /// Полный Xray-конфиг для S3-движка из заголовка X-S3-Config.
    /// Сервер кодирует его base64url без padding.
    static var s3Config: String? {
        get { defaults.string(forKey: Key.s3Config) }
        set { defaults.set(newValue, forKey: Key.s3Config) }
    }

    /// Декодированный JSON конфига Xray (nil — заголовка не было).
    static func s3EngineJSON() -> String? {
        guard let raw = s3Config else { return nil }
        return decodeS3Config(raw)
    }

    /// base64url (без padding) → JSON-строка Xray-конфига.
    static func decodeS3Config(_ raw: String) -> String? {
        guard !raw.isEmpty else { return nil }
        var text = raw
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let padding = (4 - text.count % 4) % 4
        if padding > 0 {
            text += String(repeating: "=", count: padding)
        }
        guard let data = Data(base64Encoded: text),
              let json = String(data: data, encoding: .utf8),
              json.contains("\"outbounds\"") else {
            return nil
        }
        return json
    }

    static func daysLeft(now: Date = Date()) -> Int {
        guard expireTimestamp > 0 else { return 0 }
        let seconds = TimeInterval(expireTimestamp) - now.timeIntervalSince1970
        return max(0, Int(ceil(seconds / 86_400)))
    }

    /// Для режима «Весь мир» убираем правила direct, оставляя блокировки
    /// (реклама, телеметрия, bittorrent) и финальный выход в auto-select.
    static func applyRoutingMode(_ configJSON: String, mode: RoutingMode = routingMode) -> String {
        guard mode == .world,
              let data = configJSON.data(using: .utf8),
              var root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              var route = root["route"] as? [String: Any],
              let rules = route["rules"] as? [[String: Any]] else {
            return configJSON
        }

        let filtered = rules.filter { rule in
            (rule["outbound"] as? String) != "direct"
        }
        route["rules"] = filtered
        route["final"] = "auto-select"
        root["route"] = route

        guard let output = try? JSONSerialization.data(withJSONObject: root, options: []),
              let text = String(data: output, encoding: .utf8) else {
            return configJSON
        }
        return text
    }

    static func effectiveConfigJSON() -> String? {
        guard let raw = cachedConfigJSON else { return nil }
        let withS3 = applyS3State(raw)
        let withWdtt = applyWDTTState(withS3)
        return applyRoutingMode(withWdtt)
    }

    /// Убирает loopback-слот `1-wdtt`, если WDTT выключен или ссылки нет.
    /// Иначе Libbox держал бы мёртвый outbound и urltest терял время.
    static func applyWDTTState(_ configJSON: String,
                               enabled: Bool = wdttEnabled && (wdttLink?.isEmpty == false)) -> String {
        guard !enabled,
              let data = configJSON.data(using: .utf8),
              var root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let outbounds = root["outbounds"] as? [[String: Any]] else {
            return configJSON
        }
        var cleaned: [[String: Any]] = []
        for var outbound in outbounds {
            let tag = outbound["tag"] as? String
            if (outbound["type"] as? String) == "socks", tag == "1-wdtt" {
                continue
            }
            if var children = outbound["outbounds"] as? [String] {
                children.removeAll { $0 == "1-wdtt" }
                outbound["outbounds"] = children
            }
            cleaned.append(outbound)
        }
        root["outbounds"] = cleaned
        if var route = root["route"] as? [String: Any], (route["final"] as? String) == "1-wdtt" {
            route["final"] = "auto-select"
            root["route"] = route
        }
        guard let output = try? JSONSerialization.data(withJSONObject: root, options: []),
              let text = String(data: output, encoding: .utf8) else {
            return configJSON
        }
        return text
    }

    /// Убирает loopback-слот `0-s3-bypass`, если сервер не прислал
    /// X-S3-Config. Без конфига Xray-движок не поднимется, и urltest
    /// потерял бы время на мёртвом SOCKS.
    static func applyS3State(_ configJSON: String,
                             enabled: Bool? = nil) -> String {
        let active = enabled ?? (s3EngineJSON() != nil)
        guard !active,
              let data = configJSON.data(using: .utf8),
              var root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let outbounds = root["outbounds"] as? [[String: Any]] else {
            return configJSON
        }
        var cleaned: [[String: Any]] = []
        for var outbound in outbounds {
            let tag = outbound["tag"] as? String
            if tag == "0-s3-bypass" {
                continue
            }
            if var children = outbound["outbounds"] as? [String] {
                children.removeAll { $0 == "0-s3-bypass" }
                outbound["outbounds"] = children
            }
            cleaned.append(outbound)
        }
        root["outbounds"] = cleaned
        if var route = root["route"] as? [String: Any], (route["final"] as? String) == "0-s3-bypass" {
            route["final"] = "auto-select"
            root["route"] = route
        }
        guard let output = try? JSONSerialization.data(withJSONObject: root, options: []),
              let text = String(data: output, encoding: .utf8) else {
            return configJSON
        }
        return text
    }

    /// Принимает ссылку из буфера, диплинка или поля ввода.
    static func normalizeSubscriptionURL(_ raw: String) -> URL? {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        if !text.lowercased().hasPrefix("http://"), !text.lowercased().hasPrefix("https://") {
            text = "https://" + text
        }
        guard var components = URLComponents(string: text),
              let host = components.host, host.contains(".") || host == "localhost" else {
            return nil
        }
        if components.scheme == "http" {
            components.scheme = "https"
        }
        if !components.path.contains("/s/"), !components.path.contains("/sub/") {
            return nil
        }
        var items = components.queryItems ?? []
        if !items.contains(where: { $0.name == "platform" }) {
            items.append(URLQueryItem(name: "platform", value: "ios"))
        }
        components.queryItems = items
        return components.url
    }
}
