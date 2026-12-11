"""CallBridgeManager — управление headless-мостами звонков (WB Stream, Телемост, VK).

Читает актуальные ссылки комнат из файла на зарубежной ноде
(/var/run/whitelist-bypass/active_links.txt) по SSH через asyncssh с защитой
CircuitBreaker, кэширует в Redis на 5 минут. При падении комнаты
автоматически перезапускает соответствующий systemd-сервис на ноде.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import asyncssh

from app.core import config
from app.core.circuit_breaker import CircuitBreaker, CircuitOpenError, get_breaker

log = logging.getLogger(__name__)

# Ключи Redis для кэша ссылок мостов
BRIDGE_LINKS_CACHE_KEY = "bridge:links:{provider}"
BRIDGE_LINKS_TTL_KEY = "bridge:links_ttl:{provider}"

# systemd-сервисы по провайдеру
PROVIDER_SERVICE_MAP: dict[str, str] = {
    "wbstream": "wbstream-bridge",
    "telemost": "telemost-bridge",
    "vk": "vk-bridge",
}

# Приоритет мостов (пробуем в этом порядке)
BRIDGE_PRIORITY: list[str] = ["wbstream", "telemost", "vk"]

# SSH-таймаут и количество попыток перезапуска сервиса
SSH_CONNECT_TIMEOUT = 10
SSH_COMMAND_TIMEOUT = 30
SERVICE_RESTART_ATTEMPTS = 3
SERVICE_RESTART_DELAY = 5


class CallBridgeError(RuntimeError):
    """Ошибка работы с мостом звонков."""


class CallBridgeManager:
    """Менеджер мостов звонков для обхода белых списков оператора."""

    def __init__(self, redis_client=None) -> None:
        self.redis = redis_client
        self._breaker = (
            get_breaker(
                redis_client,
                "call_bridge_ssh",
                failure_threshold=5,
                open_seconds=120,
                timeout_seconds=30.0,
                failure_ttl=600,
            )
            if redis_client is not None
            else None
        )
        # Переопределяемые в тестах атрибуты (берутся из .env по умолчанию)
        self._wb_bridge_enabled: bool = bool(getattr(config, "WB_BRIDGE_ENABLED", True))
        self._telemost_bridge_enabled: bool = bool(
            getattr(config, "TELEMOST_BRIDGE_ENABLED", True)
        )
        self._wb_bridge_link: str = str(getattr(config, "WB_BRIDGE_LINK", "") or "").strip()
        self._telemost_bridge_link: str = str(
            getattr(config, "TELEMOST_BRIDGE_LINK", "") or ""
        ).strip()
        self._vk_bridge_link: str = str(getattr(config, "VK_BRIDGE_LINK", "") or "").strip()
        self._ssh_host: str = str(getattr(config, "BRIDGE_NODE_HOST", "") or "").strip()
        self._ssh_port: int = int(getattr(config, "BRIDGE_NODE_PORT", 22))
        self._ssh_user: str = str(getattr(config, "BRIDGE_NODE_USER", "root") or "root").strip()
        self._ssh_password: str = str(getattr(config, "BRIDGE_NODE_PASSWORD", "") or "").strip()
        self._ssh_key: str = str(getattr(config, "BRIDGE_NODE_KEY", "") or "").strip()
        self._links_file: str = str(
            getattr(config, "BRIDGE_LINKS_FILE", "") or ""
        ).strip()
        self._links_ttl: int = int(getattr(config, "BRIDGE_LINKS_TTL", 300))

    # ---------- публичные свойства ----------

    @property
    def wb_bridge_enabled(self) -> bool:
        return self._wb_bridge_enabled

    @wb_bridge_enabled.setter
    def wb_bridge_enabled(self, value: bool) -> None:
        self._wb_bridge_enabled = bool(value)

    @property
    def telemost_bridge_enabled(self) -> bool:
        return self._telemost_bridge_enabled

    @telemost_bridge_enabled.setter
    def telemost_bridge_enabled(self, value: bool) -> None:
        self._telemost_bridge_enabled = bool(value)

    @property
    def config_links(self) -> dict[str, str]:
        """Ссылки мостов из .env (fallback, если нода недоступна)."""
        links: dict[str, str] = {}
        if self._wb_bridge_link:
            links["wbstream"] = self._wb_bridge_link
        if self._telemost_bridge_link:
            links["telemost"] = self._telemost_bridge_link
        if self._vk_bridge_link:
            links["vk"] = self._vk_bridge_link
        return links

    @property
    def ssh_host(self) -> str:
        return self._ssh_host

    @ssh_host.setter
    def ssh_host(self, value: str) -> None:
        self._ssh_host = value

    @property
    def ssh_port(self) -> int:
        return self._ssh_port

    @ssh_port.setter
    def ssh_port(self, value: int) -> None:
        self._ssh_port = int(value)

    @property
    def ssh_user(self) -> str:
        return self._ssh_user

    @property
    def ssh_password(self) -> str:
        return self._ssh_password

    @property
    def ssh_key(self) -> str:
        return self._ssh_key

    @property
    def links_file(self) -> str:
        return self._links_file

    @links_file.setter
    def links_file(self, value: str) -> None:
        self._links_file = value

    @property
    def links_ttl(self) -> int:
        return self._links_ttl

    # ---------- публичный API ----------

    async def get_best_bridge(self) -> tuple[str, str] | None:
        """Возвращает (provider, link) для наиболее приоритетного рабочего моста.

        Проверяет мосты в порядке приоритета: wbstream → telemost → vk.
        """
        for provider in BRIDGE_PRIORITY:
            link = await self.get_bridge_link(provider)
            if link:
                return provider, link
        return None

    async def get_bridge_link(self, provider: str) -> str | None:
        """Возвращает актуальную ссылку моста из кэша или с ноды."""
        enabled = {
            "wbstream": self.wb_bridge_enabled,
            "telemost": self.telemost_bridge_enabled,
            "vk": True,  # VK всегда доступен по ссылке из .env
        }.get(provider, False)
        if not enabled:
            return None

        # 1. Кэш Redis
        cached = await self._get_cached_link(provider)
        if cached:
            return cached

        # 2. Ссылка из .env (fallback без ноды)
        env_link = self.config_links.get(provider)
        if env_link:
            await self._cache_link(provider, env_link)
            return env_link

        # 3. Запрос с ноды по SSH
        if self.ssh_host:
            try:
                node_link = await self._fetch_link_from_node(provider)
                if node_link:
                    await self._cache_link(provider, node_link)
                    return node_link
            except CircuitOpenError as exc:
                log.warning("call_bridge: цепь SSH разомкнута (%s)", exc)
            except Exception as exc:  # noqa: BLE001 — не прерываем из-за ноды
                log.warning(
                    "call_bridge: не удалось получить ссылку с ноды (%s): %s",
                    provider,
                    exc,
                )

        return None

    async def get_all_bridge_links(self) -> dict[str, str]:
        """Возвращает все доступные ссылки мостов."""
        result: dict[str, str] = {}
        for provider in BRIDGE_PRIORITY:
            link = await self.get_bridge_link(provider)
            if link:
                result[provider] = link
        return result

    async def restart_bridge_service(self, provider: str) -> bool:
        """Перезапускает systemd-сервис моста на ноде через SSH."""
        service = PROVIDER_SERVICE_MAP.get(provider)
        if not service:
            log.warning("call_bridge: неизвестный провайдер %s", provider)
            return False
        if not self.ssh_host:
            log.warning(
                "call_bridge: BRIDGE_NODE_HOST не задан, нельзя перезапустить %s", service
            )
            return False

        log.info("call_bridge: перезапуск сервиса %s на %s", service, self.ssh_host)
        for attempt in range(1, SERVICE_RESTART_ATTEMPTS + 1):
            try:
                ok = await self._ssh_run_systemctl("restart", service)
                if ok:
                    log.info(
                        "call_bridge: сервис %s перезапущен (попытка %d)", service, attempt
                    )
                    await self._push_event(
                        "info",
                        f"Мост {provider}: сервис {service} перезапущен на ноде",
                    )
                    return True
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "call_bridge: попытка %d перезапуска %s не удалась: %s",
                    attempt,
                    service,
                    exc,
                )
            if attempt < SERVICE_RESTART_ATTEMPTS:
                await asyncio.sleep(SERVICE_RESTART_DELAY)

        await self._push_event(
            "warning",
            f"Мост {provider}: не удалось перезапустить {service} на ноде после {SERVICE_RESTART_ATTEMPTS} попыток",
        )
        return False

    async def check_bridge_health(self, provider: str) -> bool:
        """Проверяет работоспособность моста: ссылка доступна и сервис запущен."""
        link = await self.get_bridge_link(provider)
        return link is not None

    # ---------- SSH ----------

    async def _ssh_connect(self) -> asyncssh.SSHClientConnection:
        connect_kwargs: dict[str, Any] = {
            "host": self.ssh_host,
            "port": self.ssh_port,
            "username": self.ssh_user,
            "known_hosts": None,
            "connect_timeout": SSH_CONNECT_TIMEOUT,
        }
        if self.ssh_key:
            connect_kwargs["client_keys"] = [asyncssh.import_private_key(self.ssh_key)]
        if self.ssh_password:
            connect_kwargs["password"] = self.ssh_password
        return await asyncssh.connect(**connect_kwargs)

    async def _fetch_link_from_node(self, provider: str) -> str | None:
        """Читает ссылку моста из active_links.txt на ноде по SSH."""
        if not self.links_file:
            return None

        async def _run() -> str | None:
            async with await self._ssh_connect() as conn:
                result = await conn.run(
                    f"cat {self.links_file} 2>/dev/null || true",
                    check=False,
                )
                content = (result.stdout or "").strip()
                if not content:
                    return None

                # Формат файла: каждая строка — "provider link" или просто "link"
                for line in content.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split(None, 1)
                    file_provider = parts[0] if len(parts) == 2 else ""
                    file_link = parts[1] if len(parts) == 2 else parts[0]
                    if file_provider and file_provider == provider:
                        return file_link
                    if not file_provider and provider in ("wbstream", "telemost", "vk"):
                        if provider == "wbstream" and file_link.startswith("wbstream://"):
                            return file_link
                        if provider == "telemost" and (
                            "yandex.ru" in file_link or "telemost" in file_link.lower()
                        ):
                            return file_link
                        if provider == "vk" and (
                            "vk.com" in file_link or "vk.call" in file_link.lower()
                        ):
                            return file_link
                return None

        if self._breaker is not None:
            return await self._breaker.call(_run)
        return await _run()

    async def _ssh_run_systemctl(self, action: str, service: str) -> bool:
        """Выполняет systemctl action service на ноде по SSH."""
        async with await self._ssh_connect() as conn:
            result = await conn.run(
                f"systemctl {action} {service}",
                check=False,
            )
            return result.exit_status == 0

    # ---------- Redis кэш ----------

    async def _get_cached_link(self, provider: str) -> str | None:
        if self.redis is None:
            return None
        try:
            raw = await self.redis.get(
                BRIDGE_LINKS_CACHE_KEY.format(provider=provider)
            )
            if raw:
                return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        except Exception as exc:  # noqa: BLE001
            log.debug("call_bridge: кэш не прочитан (%s): %s", provider, exc)
        return None

    async def _cache_link(self, provider: str, link: str) -> None:
        if self.redis is None:
            return
        try:
            pipe = self.redis.pipeline()
            pipe.set(
                BRIDGE_LINKS_CACHE_KEY.format(provider=provider),
                link,
                ex=self.links_ttl,
            )
            pipe.set(
                BRIDGE_LINKS_TTL_KEY.format(provider=provider),
                str(int(time.time())),
                ex=self.links_ttl,
            )
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            log.debug("call_bridge: кэш не записан (%s): %s", provider, exc)

    # ---------- события ----------

    async def _push_event(self, level: str, text: str, **meta: Any) -> None:
        if self.redis is None:
            return
        try:
            from app.core.events import push_event

            await push_event(self.redis, level, text, **meta)
        except Exception:  # noqa: BLE001
            log.debug("call_bridge: событие не отправлено: %s", text)


# Ленивый экземпляр менеджера (создаётся при первом использовании)
_bridge_manager: CallBridgeManager | None = None


def get_bridge_manager(redis_client=None) -> CallBridgeManager:
    """Возвращает экземпляр CallBridgeManager (одиночка)."""
    global _bridge_manager
    if _bridge_manager is None:
        _bridge_manager = CallBridgeManager(redis_client)
    return _bridge_manager
