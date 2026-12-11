import Foundation
import Libbox
import NetworkExtension
import WdttCore
import os

/// Точка входа Network Extension: поднимает sing-box через Libbox
/// и отдаёт ему пакетный туннель.
final class PacketTunnelProvider: NEPacketTunnelProvider {
    private let logger = Logger(subsystem: "ru.yourdomain.rawline", category: "PacketTunnel")
    private let lock = NSLock()
    private let wdttQueue = DispatchQueue(label: "ru.yourdomain.rawline.wdtt", qos: .userInitiated)
    private var service: LibboxBoxService?
    private var platformInterface: TunnelPlatformInterface?
    private var didSetup = false
    private var wdttActiveLink: String?
    private let s3Engine = S3Engine()

    override func startTunnel(options: [String: NSObject]?) async throws {
        LibboxClearServiceError()
        let config = try resolveConfig(options)
        startWdtt(from: options)
        startS3(from: options)
        try setupLibbox()
        LibboxSetMemoryLimit(true)
        do {
            try startService(config: config)
        } catch {
            wdttQueue.async { [weak self] in
                WdttStop()
                self?.wdttActiveLink = nil
            }
            throw error
        }
        writeMessage("tunnel started")
    }

    override func stopTunnel(with reason: NEProviderStopReason) async {
        writeMessage("tunnel stopping, reason: \(reason.rawValue)")
        s3Engine.stop()
        wdttQueue.async { [weak self] in
            WdttStop()
            self?.wdttActiveLink = nil
        }
        lock.lock()
        closeServiceLocked()
        lock.unlock()
    }

    override func handleAppMessage(_ messageData: Data) async -> Data? {
        guard let object = try? JSONSerialization.jsonObject(with: messageData) as? [String: Any] else {
            return nil
        }
        if object["reload"] as? Bool == true {
            let enabled = (object["wdttEnabled"] as? Bool) ?? AppConfig.wdttEnabled
            let link = (object["wdttLink"] as? String) ?? AppConfig.wdttLink ?? ""
            let root = (object["wdttConfigRoot"] as? String) ?? AppConfig.wdttConfigRoot
            applyWdtt(enabled: enabled, link: link, configRoot: root)
            let s3Raw = (object["s3Config"] as? String) ?? AppConfig.s3Config ?? ""
            applyS3(rawConfig: s3Raw)
        }
        guard (object["reload"] as? Bool) == true,
              let config = object["configContent"] as? String,
              !config.isEmpty else {
            return nil
        }
        do {
            try startService(config: config)
            writeMessage("tunnel reloaded")
            return nil
        } catch {
            let message = "Не удалось применить новый конфиг: \(error.localizedDescription)"
            writeMessage(message)
            return message.data(using: .utf8)
        }
    }

    override func sleep() async {
        lock.lock()
        let current = service
        lock.unlock()
        current?.pause()
    }

    override func wake() {
        lock.lock()
        let current = service
        lock.unlock()
        current?.wake()
    }

    func writeMessage(_ message: String) {
        logger.info("\(message, privacy: .public)")
        NSLog("[Rawline] %@", message)
    }

    // MARK: - WDTT engine

    private func startWdtt(from options: [String: NSObject]?) {
        let conf = (protocolConfiguration as? NETunnelProviderProtocol)?.providerConfiguration
        let enabled = (options?["wdttEnabled"] as? Bool)
            ?? (conf?["wdttEnabled"] as? Bool)
            ?? AppConfig.wdttEnabled
        let link = (options?["wdttLink"] as? String)
            ?? (conf?["wdttLink"] as? String)
            ?? AppConfig.wdttLink
            ?? ""
        let root = (options?["wdttConfigRoot"] as? String) ?? AppConfig.wdttConfigRoot
        applyWdtt(enabled: enabled, link: link, configRoot: root)
    }

    private func applyWdtt(enabled: Bool, link: String, configRoot: String) {
        wdttQueue.async { [weak self] in
            guard let self else { return }
            guard enabled, link.hasPrefix("wdtt://") else {
                WdttStop()
                self.wdttActiveLink = nil
                return
            }
            if self.wdttActiveLink == link {
                return
            }
            WdttStop()
            if WdttStart(link, AppConfig.wdttSocksAddr, configRoot) {
                self.wdttActiveLink = link
                self.writeMessage("wdtt engine up on \(AppConfig.wdttSocksAddr)")
            } else {
                self.wdttActiveLink = nil
                self.writeMessage("wdtt engine failed: \(WdttLastError())")
            }
        }
    }

    // MARK: - S3 engine

    private func startS3(from options: [String: NSObject]?) {
        let conf = (protocolConfiguration as? NETunnelProviderProtocol)?.providerConfiguration
        let raw = (options?["s3Config"] as? String)
            ?? (conf?["s3Config"] as? String)
            ?? AppConfig.s3Config
            ?? ""
        applyS3(rawConfig: raw)
    }

    /// `rawConfig` — base64url из заголовка X-S3-Config; пустая строка
    /// выключает маршрут.
    private func applyS3(rawConfig: String) {
        let json = AppConfig.decodeS3Config(rawConfig)
        s3Engine.apply(json)
        if json == nil {
            writeMessage("s3 engine disabled: no config")
        }
    }

    // MARK: - Service lifecycle

    private func startService(config: String) throws {
        lock.lock()
        defer { lock.unlock() }
        closeServiceLocked()

        let interface = TunnelPlatformInterface(provider: self)
        var error: NSError?
        guard let newService = LibboxNewService(config, interface, &error) else {
            throw error ?? TunnelError.message("LibboxNewService вернул nil")
        }
        do {
            try newService.start()
        } catch {
            try? newService.close()
            throw error
        }
        platformInterface = interface
        service = newService
    }

    private func closeServiceLocked() {
        if let service {
            do {
                try service.close()
            } catch {
                writeMessage("close service error: \(error.localizedDescription)")
            }
        }
        service = nil
        platformInterface?.reset()
        platformInterface = nil
    }

    private func setupLibbox() throws {
        guard !didSetup else { return }
        let container = FileManager.default.containerURL(
            forSecurityApplicationGroupIdentifier: AppConfig.appGroup
        ) ?? URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
        let working = container.appendingPathComponent("Working", isDirectory: true)
        let temp = container.appendingPathComponent("Temp", isDirectory: true)
        try FileManager.default.createDirectory(at: working, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: true)

        let options = LibboxSetupOptions()
        options.basePath = container.path
        options.workingPath = working.path
        options.tempPath = temp.path

        var error: NSError?
        LibboxSetup(options, &error)
        if let error {
            throw TunnelError.message("LibboxSetup: \(error.localizedDescription)")
        }
        didSetup = true
    }

    private func resolveConfig(_ options: [String: NSObject]?) throws -> String {
        if let content = options?["configContent"] as? String, !content.isEmpty {
            return content
        }
        if let content = (protocolConfiguration as? NETunnelProviderProtocol)?
            .providerConfiguration?["configContent"] as? String,
           !content.isEmpty {
            return content
        }
        if let content = AppConfig.effectiveConfigJSON(), !content.isEmpty {
            return content
        }
        throw TunnelError.message("Конфиг подписки не найден")
    }
}

enum TunnelError: Error, LocalizedError {
    case message(String)

    var errorDescription: String? {
        switch self {
        case .message(let text): return text
        }
    }
}
