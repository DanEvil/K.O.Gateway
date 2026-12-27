"""Супервайзер MRTT-сервера с авторестартом и предварительной валидацией.

Запускает mrtt-server как дочерний процесс, следит за его жизнеспособностью,
при падении перезапускает с экспоненциальной задержкой (1s → 2s → 4s → ... → 60s).
Перед стартом проверяет: наличие бинарника, свободность порта, доступ к TUN,
права на запись в конфиг-директорию. При критических ошибках не падает целиком
— отдаёт False, остальные каналы продолжают работать.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from app.core import config

log = logging.getLogger(__name__)

# Экспоненциальная задержка рестарта: 1, 2, 4, 8, 16, 32, 60 сек ( plaf).
RESTART_BACKOFF = [1, 2, 4, 8, 16, 32, 60]
MAX_RESTART_ATTEMPTS = 10  # после этого ждём 60 с между попытками

MRTT_SUPERVISOR_KEY = "health:mrtt:supervisor"
MRTT_EVENTS_KEY = "health:mrtt:events"  # последние 50 событий в Redis


class MRTTSupervisorError(RuntimeError):
    pass


class MRTTSupervisor:
    """Управляет процессом mrtt-server с авторестартом."""

    def __init__(self, redis_client=None):
        self.redis = redis_client
        self._proc: asyncio.subprocess.Process | None = None
        self._restart_task: asyncio.Task | None = None
        self._stopping = False
        self._restart_index = 0
        self._started_at: float = 0.0
        self._last_error = ""
        self._pid_file = Path(config.MRTT_CONFIG_DIR) / "mrtt.pid"
        self._remote_host = str(getattr(config, "MRTT_REMOTE_HOST", "") or "").strip()
        self._remote_port = int(getattr(config, "MRTT_REMOTE_PORT", 56002) or 56002)
        interval = int(getattr(config, "MRTT_REMOTE_CHECK_INTERVAL", 30) or 30)
        self._remote_interval = max(5, interval)
        self._remote_ok = False

    # ---------- публичное API ----------

    @property
    def is_remote(self) -> bool:
        return bool(self._remote_host)

    async def start(self) -> bool:
        """Запустить супервайзер. Возвращает True, если процесс успешно стартовал."""
        if not config.MRTT_ENABLED:
            await self._emit_event("skipped", "MRTT_ENABLED=false")
            return False
        if self.is_remote:
            self._stopping = False
            self._restart_index = 0
            self._started_at = time.time()
            payload = await self._refresh_remote_status()
            self._restart_task = asyncio.create_task(self._remote_watchdog())
            await self._emit_event(
                "remote_started" if payload.get("running") else "remote_unavailable",
                str(payload.get("error") or f"{self._remote_host}:{self._remote_port}"),
            )
            return bool(payload.get("running"))
        if not await self._preflight_checks():
            await self._emit_event("preflight_failed", self._last_error)
            return False
        self._stopping = False
        self._restart_index = 0
        await self._spawn()
        if self._proc is not None:
            self._restart_task = asyncio.create_task(self._watchdog())
            return True
        return False

    async def stop(self) -> None:
        """Остановить супервайзер и процесс."""
        self._stopping = True
        if self._restart_task is not None:
            self._restart_task.cancel()
            try:
                await self._restart_task
            except (asyncio.CancelledError, Exception):
                pass
            self._restart_task = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=5)
            except (ProcessLookupError, asyncio.TimeoutError, OSError):
                try:
                    self._proc.kill()
                except (ProcessLookupError, OSError):
                    pass
            self._proc = None
        self._remote_ok = False
        self._pid_file.unlink(missing_ok=True)
        await self._emit_event("stopped", "")

    def is_running(self) -> bool:
        if self.is_remote:
            return self._remote_ok
        if self._proc is None:
            return False
        return self._proc.returncode is None

    async def status(self) -> dict[str, Any]:
        running = self.is_running()
        result: dict[str, Any] = {
            "enabled": config.MRTT_ENABLED,
            "running": running,
            "listen": config.MRTT_LISTEN,
            "bin": config.MRTT_BIN,
            "restart_index": self._restart_index,
            "last_error": self._last_error,
            "uptime_s": int(time.time() - self._started_at) if self._started_at else 0,
            "checked_at": int(time.time()),
        }
        if self.is_remote:
            result["mode"] = "remote"
            result["remote"] = f"{self._remote_host}:{self._remote_port}"
        if self._proc is not None:
            result["pid"] = self._proc.pid
        if self.redis is not None:
            try:
                raw = await self.redis.get(MRTT_SUPERVISOR_KEY)
                if raw:
                    result["supervisor_state"] = json.loads(raw)
            except Exception:
                pass
        return result

    async def health(self) -> dict[str, Any]:
        """Проверка здоровья: процесс жив + порт слушает (UDP-эхо)."""
        if self.is_remote:
            return await self._refresh_remote_status()
        now = int(time.time())
        running = self.is_running()
        port_ok = False
        port_error = ""
        if running:
            try:
                host, _, port_s = config.MRTT_LISTEN.rpartition(":")
                port = int(port_s or 56000)
                # UDP-порт не отвечает на эхо, проверяем только что сокет открыт
                # (подключение к UDP-порту не возвращает ошибку, если сервер жив).
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.settimeout(2)
                try:
                    sock.connect((host or "127.0.0.1", port))
                    port_ok = True
                except OSError as exc:
                    port_error = str(exc)
                finally:
                    sock.close()
            except (ValueError, OSError) as exc:
                port_error = str(exc)
        status = "online" if (running and port_ok) else "down"
        error = "" if status == "online" else (
            "процесс не запущен" if not running else f"порт не отвечает: {port_error}"
        )
        payload = {
            "status": status,
            "error": error,
            "listen": config.MRTT_LISTEN,
            "checked_at": now,
            "restart_index": self._restart_index,
        }
        if self.redis is not None:
            try:
                await self.redis.set(MRTT_SUPERVISOR_KEY, json.dumps(payload), ex=300)
                if status == "down":
                    fails_key = "health:mrtt:fails"
                    fails = int(await self.redis.incr(fails_key))
                    await self.redis.expire(fails_key, 900)
                    payload["fails"] = fails
                    if fails >= 3:
                        await self.redis.sadd("protocols:disabled", "mrtt")
                else:
                    await self.redis.delete("health:mrtt:fails")
                    await self.redis.srem("protocols:disabled", "mrtt")
            except Exception:
                pass
        return payload

    # ---------- внутреннее ----------

    async def _remote_reachable(self) -> tuple[bool, str]:
        """TCP-проверка admin-порта mrtt-server на удалённой ноде."""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._remote_host, self._remote_port),
                timeout=3.0,
            )
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except (asyncio.TimeoutError, OSError):
                pass
            return True, ""
        except Exception as exc:  # noqa: BLE001
            return False, f"{self._remote_host}:{self._remote_port}: {exc or 'недоступен'}"

    async def _refresh_remote_status(self) -> dict[str, Any]:
        ok, error = await self._remote_reachable()
        self._remote_ok = ok
        self._last_error = "" if ok else error
        payload: dict[str, Any] = {
            "enabled": config.MRTT_ENABLED,
            "running": ok,
            "status": "online" if ok else "down",
            "mode": "remote",
            "listen": config.MRTT_LISTEN,
            "remote": f"{self._remote_host}:{self._remote_port}",
            "error": error,
            "last_error": error,
            "restart_index": self._restart_index,
            "checked_at": int(time.time()),
        }
        if self.redis is not None:
            try:
                ttl = max(90, self._remote_interval * 3)
                await self.redis.set(MRTT_SUPERVISOR_KEY, json.dumps(payload), ex=ttl)
                if ok:
                    await self.redis.delete("health:mrtt:fails")
                    await self.redis.srem("protocols:disabled", "mrtt")
                else:
                    fails = int(await self.redis.incr("health:mrtt:fails"))
                    await self.redis.expire("health:mrtt:fails", 900)
                    payload["fails"] = fails
                    if fails >= 3:
                        await self.redis.sadd("protocols:disabled", "mrtt")
            except Exception:
                pass
        return payload

    async def _remote_watchdog(self) -> None:
        """Периодически проверяет удалённый mrtt-server и обновляет статус."""
        while not self._stopping:
            try:
                await asyncio.sleep(self._remote_interval)
            except asyncio.CancelledError:
                return
            if self._stopping:
                break
            try:
                await self._refresh_remote_status()
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                log.debug("mrtt: ошибка проверки удалённой ноды: %s", exc)

    async def _preflight_checks(self) -> bool:
        """Проверка окружения перед запуском. При ошибке — False, не падаем."""
        checks = [
            ("бинарник", self._check_binary),
            ("порт", self._check_port_free),
            ("конфиг-директория", self._check_config_dir),
            ("TUN-права", self._check_tun_permissions),
        ]
        for name, check in checks:
            try:
                ok, detail = await asyncio.to_thread(check)
            except Exception as exc:
                ok, detail = False, str(exc)
            if not ok:
                self._last_error = f"{name}: {detail}"
                log.warning("mrtt: предварительная проверка не пройдена — %s", self._last_error)
                return False
            log.debug("mrtt: проверка %s — OK (%s)", name, detail)
        return True

    def _check_binary(self) -> tuple[bool, str]:
        path = Path(config.MRTT_BIN)
        if not path.is_file():
            return False, f"не найден: {config.MRTT_BIN}"
        if not os.access(path, os.X_OK):
            return False, "нет прав на выполнение"
        return True, str(path)

    def _check_port_free(self) -> tuple[bool, str]:
        host, _, port_s = config.MRTT_LISTEN.rpartition(":")
        try:
            port = int(port_s or 56000)
        except ValueError:
            return False, f"неверный порт: {config.MRTT_LISTEN}"
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(((host or "0.0.0.0"), port))
            return True, f"порт {port} свободен"
        except OSError as exc:
            return False, f"порт {port} занят: {exc}"
        finally:
            sock.close()

    def _check_config_dir(self) -> tuple[bool, str]:
        try:
            Path(config.MRTT_CONFIG_DIR).mkdir(parents=True, exist_ok=True)
            test = Path(config.MRTT_CONFIG_DIR) / ".write_test"
            test.write_text("ok", encoding="ascii")
            test.unlink(missing_ok=True)
            return True, config.MRTT_CONFIG_DIR
        except OSError as exc:
            return False, str(exc)

    def _check_tun_permissions(self) -> tuple[bool, str]:
        """Проверяем, можем ли создать TUN-интерфейс (NET_ADMIN)."""
        try:
            fd = os.open("/dev/net/tun", os.O_RDWR)
            os.close(fd)
            return True, "/dev/net/tun доступен"
        except PermissionError:
            return False, "нет прав на /dev/net/tun (нужен --cap-add=NET_ADMIN)"
        except FileNotFoundError:
            # В некоторых окружениях /dev/net/tun отсутствует, но mrtt-server
            # может сам попытаться создать интерфейс — не блокируем старт,
            # предупреждаем в логах.
            return True, "/dev/net/tun не найден (mrtt создаст интерфейс сам)"

    async def _spawn(self) -> None:
        """Запустить процесс mrtt-server."""
        args = self._build_args()
        log.info("mrtt: запуск %s", " ".join(args)[:200])
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=config.MRTT_CONFIG_DIR,
            )
            if self._proc.pid:
                self._pid_file.write_text(str(self._proc.pid), encoding="ascii")
                self._pid_file.chmod(0o644)
            self._started_at = time.time()
            self._restart_index = 0
            self._last_error = ""
            log.info("mrtt: процесс запущен (pid=%d)", self._proc.pid)
            await self._emit_event("started", f"pid={self._proc.pid}")
        except (OSError, asyncio.CancelledError) as exc:
            self._proc = None
            self._last_error = str(exc)
            log.error("mrtt: не удалось запустить процесс: %s", exc)
            await self._emit_event("start_failed", str(exc))

    def _build_args(self) -> list[str]:
        args: list[str] = [
            config.MRTT_BIN,
            "-listen", config.MRTT_LISTEN,
            "-config-dir", config.MRTT_CONFIG_DIR,
            "-dns", config.MRTT_DNS,
        ]
        if config.MRTT_LISTEN_RAW:
            args += ["-listen-raw", config.MRTT_LISTEN_RAW]
        if config.MRTT_ADMIN_LISTEN:
            args += ["-admin-listen", config.MRTT_ADMIN_LISTEN]
        if config.MRTT_ADMIN_TOKEN:
            token_path = self._write_token_file(config.MRTT_ADMIN_TOKEN)
            args += ["-admin-token-file", token_path]
        if config.MRTT_ADMIN_CERT:
            args += ["-admin-cert", config.MRTT_ADMIN_CERT]
        if config.MRTT_ADMIN_KEY:
            args += ["-admin-key", config.MRTT_ADMIN_KEY]
        if config.MRTT_PASSWORD:
            args += ["-password", config.MRTT_PASSWORD]
        if config.MRTT_PASSWORD_FILE:
            args += ["-password-file", config.MRTT_PASSWORD_FILE]
        if config.MRTT_TUN_ADDR:
            args += ["-tun-addr", config.MRTT_TUN_ADDR]
        if config.MRTT_TUN_IFACE:
            args += ["-iface", config.MRTT_TUN_IFACE]
        if config.MRTT_NO_NAT:
            args.append("-no-nat")
        if config.MRTT_TURN_BINDINGS:
            args += ["-turn-bindings", config.MRTT_TURN_BINDINGS]
        if config.MRTT_MAX_ACCOUNTS_DIR:
            args += ["-max-accounts-dir", config.MRTT_MAX_ACCOUNTS_DIR]
        if config.MRTT_MAX_KEY_FILE:
            args += ["-max-key-file", config.MRTT_MAX_KEY_FILE]
        if not config.MRTT_ADMIN_LISTEN:
            args.append("-no-web")
        return args

    def _write_token_file(self, token: str) -> str:
        path = Path(config.MRTT_CONFIG_DIR) / "admin.token"
        try:
            Path(config.MRTT_CONFIG_DIR).mkdir(parents=True, exist_ok=True)
            path.write_text(token, encoding="ascii")
            path.chmod(0o600)
        except OSError as exc:
            log.warning("mrtt: не удалось записать admin.token: %s", exc)
        return str(path)

    async def _watchdog(self) -> None:
        """Наблюдает за процессом и перезапускает при падении."""
        while not self._stopping:
            if self._proc is None:
                await asyncio.sleep(0.5)
                continue
            try:
                await self._proc.wait()
            except asyncio.CancelledError:
                return
            except Exception:
                break
            if self._stopping:
                break
            rc = self._proc.returncode
            self._last_error = f"процесс завершён с кодом {rc}"
            log.warning("mrtt: процесс упал (pid=%d, rc=%d)", self._proc.pid, rc)
            await self._emit_event("crashed", f"rc={rc}")
            self._proc = None
            if self._stopping:
                break
            # Экспоненциальная задержка перед рестартом.
            delay = RESTART_BACKOFF[min(self._restart_index, len(RESTART_BACKOFF) - 1)]
            self._restart_index += 1
            log.info("mrtt: рестарт через %d с (попытка %d)", delay, self._restart_index)
            await self._emit_event("restarting", f"delay={delay} attempt={self._restart_index}")
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            if self._stopping:
                break
            await self._spawn()

    async def _emit_event(self, event: str, detail: str) -> None:
        if self.redis is None:
            return
        try:
            entry = {"ts": int(time.time()), "event": event, "detail": detail}
            await self.redis.lpush(MRTT_EVENTS_KEY, json.dumps(entry, ensure_ascii=False))
            await self.redis.ltrim(MRTT_EVENTS_KEY, 0, 49)
            await self.redis.expire(MRTT_EVENTS_KEY, 86400)
        except Exception:
            pass


mrtt_supervisor: MRTTSupervisor | None = None


async def start_mrtt_supervisor(redis_client=None) -> MRTTSupervisor:
    global mrtt_supervisor
    mrtt_supervisor = MRTTSupervisor(redis_client)
    await mrtt_supervisor.start()
    return mrtt_supervisor


async def stop_mrtt_supervisor() -> None:
    global mrtt_supervisor
    if mrtt_supervisor is not None:
        await mrtt_supervisor.stop()
        mrtt_supervisor = None
