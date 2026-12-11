import Foundation
import S3Core
import os

/// Xray-движок с fedarisha-аутбаундом для S3 Bypass.
///
/// sing-box (Libbox) не умеет тип `s3bypass`, поэтому сервер кладёт в
/// профиль обычный `socks`-outbound `0-s3-bypass` на 127.0.0.1:19002,
/// а этот движок поднимает на этом порту Xray с outbound `fedarisha`.
/// Конфиг приходит заголовком `X-S3-Config` и лежит в App Group.
final class S3Engine {
    private let logger = Logger(subsystem: "ru.yourdomain.rawline", category: "S3Engine")
    private let queue = DispatchQueue(label: "ru.yourdomain.rawline.s3", qos: .userInitiated)
    private var activeConfig: String?
    private var running = false

    var isRunning: Bool {
        queue.sync { running }
    }

    /// Запускает движок по JSON-конфигу Xray. Пустой конфиг выключает его.
    func apply(_ configJSON: String?) {
        let config = (configJSON ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        queue.async { [weak self] in
            guard let self else { return }
            guard !config.isEmpty else {
                self.stopLocked(reason: "no config")
                return
            }
            if self.running, self.activeConfig == config {
                return
            }
            self.stopLocked(reason: "reload")
            if S3Start(config) {
                self.activeConfig = config
                self.running = true
                self.logger.info("s3 engine up on \(AppConfig.s3SocksAddr, privacy: .public)")
            } else {
                let reason = S3LastError()
                self.activeConfig = nil
                self.running = false
                self.logger.error("s3 engine failed: \(reason, privacy: .public)")
            }
        }
    }

    /// Останавливает движок. Безопасен при повторном вызове.
    func stop() {
        queue.async { [weak self] in
            self?.stopLocked(reason: "stop")
        }
    }

    private func stopLocked(reason: String) {
        guard running || S3Running() else {
            activeConfig = nil
            return
        }
        S3Stop()
        activeConfig = nil
        running = false
        logger.info("s3 engine stopped: \(reason, privacy: .public)")
    }
}
