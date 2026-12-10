"""Мониторинг релея и всех протоколов на нодах (каждые 60 секунд).

Проверка: реальный HTTPS-запрос до https://gstatic.com с замером пинга.
Статусы online/degraded/down пишутся в Redis (proto_health:{node}:{protocol}).
3 сбоя подряд -> протокол down, исключается из выдачи, алерт админам.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import socket
import time
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import httpx
import redis.asyncio as redis

from app.core import config
from app.services.tg_notifier import TelegramNotifier

log = logging.getLogger(__name__)

PROTOCOLS = [
    "vless_reality",
    "vless_xhttp",
    "vless_ws",
    "openflux",
    "hysteria2",
    "trusttunnel",
    "s3_bypass",
    "amneziawg",
    "anytls",
    "dnstt",
    "aivpn",
    "mrtt",
]
HEALTH_CHECK_URL = "https://gstatic.com"
CHECK_INTERVAL = 60
MAX_FAILURES = 3
TIMEOUT = 10
BANDWIDTH_LIMIT_PERCENT = 75
# Yandex Serverless усыпляет контейнер без входящего трафика; лёгкий GET
# раз в 4 минуты держит его горячим и убирает холодный старт на подключении.
YC_WARMUP_INTERVAL = 240
# Российский CDN: живой WS-шлюз отвечает 101 (рукопожатие принято) или
# 400 (Go-сервер отверг ключ/заголовки, но балансировщик жив). Статус
# живёт 5 минут, чтобы подписки успели увидеть падение.
CDN_HEALTH_KEY = "health:cdn:status"
CDN_FAILS_KEY = "health:cdn:fails"
CDN_ALERT_KEY = "health:cdn:alerted"
CDN_HEALTH_TTL = 300
CDN_ALERT_TTL = 1800
CDN_TIMEOUT = 5.0


class HealthChecker:
    def __init__(self, redis_client: redis.Redis, tg_notifier: TelegramNotifier):
        self.redis = redis_client
        self.tg_notifier = tg_notifier
        self.session: aiohttp.ClientSession | None = None
        self._last_yc_warmup = 0.0

    async def start(self) -> None:
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT)
        )
        # Подхватываем домен, выбранный предыдущим запуском (health-checker в Redis).
        try:
            saved = await self.redis.get("active_sub_domain")
            if saved:
                domain = saved.decode() if isinstance(saved, bytes) else str(saved)
                if domain:
                    config.set_active_sub_domain(domain)
        except Exception as exc:
            log.debug("health: active_sub_domain из Redis не прочитан: %s", exc)

    async def stop(self) -> None:
        if self.session:
            await self.session.close()
            self.session = None

    # ---------- домены подписок ----------

    async def check_sub_domains(self) -> str | None:
        """Выбрать первый живой домен из SUB_DOMAINS и сохранить в Redis."""
        if not config.SUB_DOMAINS:
            log.warning("health: SUB_DOMAINS не заданы")
            return None
        if self.session is None:
            await self.start()
        session = self.session
        assert session is not None
        for domain in config.SUB_DOMAINS:
            url = domain if domain.startswith("http") else f"https://{domain}"
            try:
                async with session.get(
                    url, timeout=aiohttp.ClientTimeout(total=5), allow_redirects=True
                ) as response:
                    await response.read()
                    if response.status < 500:
                        config.set_active_sub_domain(domain)
                        await self.redis.set("active_sub_domain", domain, ex=86400)
                        log.info("health: active_sub_domain=%s", domain)
                        return domain
            except Exception as exc:
                log.warning("health: домен %s недоступен: %s", domain, exc)
        log.error("health: ни один SUB_DOMAIN не отвечает")
        return None

    # ---------- Yandex Serverless ----------

    async def warm_yc_container(self, force: bool = False) -> None:
        """Держать контейнер Yandex Serverless горячим.

        Усыпление контейнера даёт холодный старт в момент подключения клиента,
        поэтому воркер раз в 4 минуты делает лёгкий GET на корень домена.
        """
        if not getattr(config, "YC_WARMUP_ENABLED", False):
            return
        host = str(getattr(config, "YC_SERVERLESS_HOST", "") or "").strip()
        if not host:
            return
        now = time.time()
        if not force and now - self._last_yc_warmup < YC_WARMUP_INTERVAL:
            return
        self._last_yc_warmup = now
        if host.startswith(("http://", "https://")):
            host = urlsplit(host).hostname or ""
        host = host.rstrip("/")
        if not host:
            return
        if self.session is None:
            await self.start()
        session = self.session
        assert session is not None
        try:
            async with session.get(
                f"https://{host}/", timeout=aiohttp.ClientTimeout(total=10)
            ) as response:
                await response.read()
            log.debug("health: YC warmup %s -> %s", host, response.status)
        except Exception as exc:
            log.warning("health: YC warmup %s не удался: %s", host, exc)

    # ---------- релей ----------

    async def check_relay(self, host: str | None = None, port: int | None = None) -> dict:
        host = host or getattr(config, "RELAY_HOST", "168.80.1.143")
        port = int(port or getattr(config, "RELAY_PORT", 8000))
        started = time.time()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=TIMEOUT
            )
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            latency = int((time.time() - started) * 1000)
            status = "online" if latency < 500 else "degraded"
            error = ""
        except Exception as exc:
            latency = 0
            status = "down"
            error = str(exc)
        result = {
            "status": status,
            "latency": latency,
            "error": error,
            "checked_at": int(time.time()),
        }
        await self.redis.set("proto_health:relay:relay", json.dumps(result), ex=300)
        return result

    # ---------- протоколы ----------

    async def get_active_nodes(self) -> list[str]:
        try:
            from app.db.database import conn

            async with conn() as db:
                rows = await (await db.execute("SELECT id FROM servers ORDER BY id")).fetchall()
            nodes = [str(row["id"]) for row in rows]
            if nodes:
                return nodes
        except Exception as exc:
            log.debug("health: не удалось прочитать servers: %s", exc)
        return ["node1"]

    async def is_protocol_enabled(self, node_id: str, protocol: str) -> bool:
        try:
            disabled = await self.redis.smembers("protocols:manual_off")
        except Exception:
            return True
        names = {item.decode() if isinstance(item, bytes) else str(item) for item in disabled}
        return protocol not in names

    async def node_bandwidth(self, node_id: str) -> int:
        try:
            raw = await self.redis.get(f"node:bandwidth:{node_id}")
            return int(raw or 0)
        except Exception:
            return 0

    async def node_host(self, node_id: str) -> str:
        """Хост ноды: из servers.base_url, иначе VLESS_SERVER/RELAY_HOST."""
        try:
            from app.db.database import conn

            async with conn() as db:
                row = await (await db.execute(
                    "SELECT base_url FROM servers WHERE id = ?", (node_id,)
                )).fetchone()
            if row and row["base_url"]:
                raw = str(row["base_url"]).strip()
                parsed = urlsplit(raw if "://" in raw else f"//{raw}")
                if parsed.hostname:
                    return parsed.hostname
        except Exception as exc:
            log.debug("health: host ноды %s не определён: %s", node_id, exc)
        return getattr(config, "VLESS_SERVER", "") or getattr(config, "RELAY_HOST", "168.80.1.143")

    def _protocol_target(self, protocol: str) -> tuple[str, int, str]:
        """(host_override, port, probe_kind) для протокола из конфига."""
        if protocol == "vless_reality":
            return "", int(getattr(config, "VLESS_PORT", 443) or 443), "tcp"
        if protocol == "vless_xhttp":
            host = getattr(config, "VLESS_XHTTP_HOST", "") or ""
            return host, int(getattr(config, "VLESS_XHTTP_PORT", 443) or 443), "tcp"
        if protocol == "vless_ws":
            return "", int(getattr(config, "VLESS_PORT", 443) or 443), "tcp"
        if protocol == "anytls":
            return "", int(getattr(config, "ANYTLS_PORT", 443) or 443), "tcp"
        if protocol == "trusttunnel":
            return "", int(getattr(config, "TRUSTTUNNEL_PORT", 443) or 443), "tcp"
        if protocol == "s3_bypass":
            # У маршрута нет TCP-порта на ноде: клиент и приёмник говорят
            # только через API бакета, поэтому проверяем сам S3-endpoint.
            endpoint = str(getattr(config, "S3_ENDPOINT", "") or "").strip()
            if endpoint and "://" not in endpoint:
                endpoint = f"https://{endpoint}"
            parsed = urlsplit(endpoint) if endpoint else None
            host = (parsed.hostname or "") if parsed else ""
            port = 443
            if parsed is not None and parsed.port:
                port = parsed.port
            elif parsed is not None and parsed.scheme == "http":
                port = 80
            return host, port, "tcp"
        if protocol == "hysteria2":
            return "", int(getattr(config, "HYSTERIA2_PORT", 443) or 443), "udp"
        if protocol == "amneziawg":
            return "", int(getattr(config, "AMNEZIAWG_PORT", 51820) or 51820), "udp"
        if protocol == "dnstt":
            return "", int(getattr(config, "DNSTT_PORT", 53) or 53), "udp"
        if protocol == "aivpn":
            return "", int(getattr(config, "AIVPN_PORT", 8443) or 8443), "udp"
        if protocol == "mrtt":
            host, _, port = str(getattr(config, "MRTT_LISTEN", "0.0.0.0:56000")).rpartition(":")
            return host, int(port or 56000), "udp"
        return "", 443, "tcp"

    async def _tcp_probe(self, host: str, port: int) -> int:
        started = time.time()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=5
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return int((time.time() - started) * 1000)

    async def _udp_probe(self, host: str, port: int) -> int:
        """UDP-порт не подтверждает сессию, но проверяет DNS и отправку."""
        started = time.time()
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
        if not infos:
            raise OSError(f"DNS не разрешил {host}")
        family, socktype, proto, _canon, sockaddr = infos[0]
        sock = socket.socket(family, socktype, proto)
        try:
            sock.setblocking(False)
            sock.connect(sockaddr)
            await loop.sock_sendall(sock, b"\x00\x00\x00\x00")
        finally:
            sock.close()
        return int((time.time() - started) * 1000)

    def _protocol_configured(self, protocol: str) -> bool:
        """Не проверяем и не отключаем протоколы, которых нет в конфиге."""
        if protocol == "vless_reality":
            return bool(getattr(config, "VLESS_SERVER", "") and getattr(config, "VLESS_UUID", ""))
        if protocol == "vless_xhttp":
            return bool(getattr(config, "VLESS_XHTTP_ENABLED", False)
                        and getattr(config, "VLESS_XHTTP_HOST", ""))
        if protocol == "hysteria2":
            if getattr(config, "HYSTERIA2_ENABLED", False) and getattr(config, "HYSTERIA2_PASSWORD", ""):
                return True
            raw = str(getattr(config, "EXTRA_SINGBOX_OUTBOUNDS", "") or "").lower()
            return "hysteria2" in raw or "hy2" in raw
        if protocol == "vless_ws":
            return bool(getattr(config, "CDN_HOST", "") or getattr(config, "VLESS_HOST", ""))
        if protocol == "openflux":
            return bool(getattr(config, "OPENFLUX_URL", "") or getattr(config, "OPENFLUX_BASE_LINK", ""))
        if protocol == "aivpn":
            return bool(getattr(config, "AIVPN_ENABLED", False))
        if protocol == "mrtt":
            return bool(getattr(config, "MRTT_ENABLED", False))
        if protocol == "s3_bypass":
            return bool(
                getattr(config, "S3_BYPASS_ENABLED", False)
                and getattr(config, "S3_ENDPOINT", "")
                and getattr(config, "S3_BUCKET", "")
            )
        raw = str(getattr(config, "EXTRA_SINGBOX_OUTBOUNDS", "") or "").lower()
        aliases = {
            "hysteria2": ("hysteria2", "hy2"),
            "dnstt": ("dnstt",),
            "amneziawg": ("amneziawg", "awg"),
            "anytls": ("anytls",),
            "trusttunnel": ("trusttunnel",),
        }
        return any(alias in raw for alias in aliases.get(protocol, (protocol,)))

    async def check_protocol(self, node_id: str, protocol: str) -> dict:
        """Порт протокола на ноде + реальный HTTPS-запрос до gstatic.com.

        Статус: online — порт открыт и egress до gstatic быстрый;
        degraded — порт открыт, но egress медленный/недоступен;
        down — порт протокола закрыт либо протокол не сконфигурирован.
        """
        started = time.time()
        host_override, port, kind = self._protocol_target(protocol)
        host = host_override or await self.node_host(node_id)
        status = "down"
        latency = 0
        egress_ms = 0
        error = ""
        port_ok = False
        configured = True

        try:
            if protocol == "openflux":
                url = getattr(config, "OPENFLUX_URL", "")
                if not url:
                    configured = False
                    error = "OPENFLUX_URL не задан"
                else:
                    if self.session is None:
                        await self.start()
                    session = self.session
                    assert session is not None
                    probe_started = time.time()
                    async with session.get(url) as response:
                        await response.read()
                        port_ok = response.status < 500
                        latency = int((time.time() - probe_started) * 1000)
            elif protocol == "mrtt":
                # MRTT — DTLS/UDP процесс, управляемый супервайзером.
                # Простая проверка UDP-порта не говорит о работоспособности,
                # поэтому читаем статус супервайзера из Redis.
                if self.redis is not None:
                    try:
                        raw = await self.redis.get("health:mrtt:supervisor")
                        if raw:
                            state = json.loads(raw)
                            running = bool(state.get("running"))
                            port_ok = running
                            error = state.get("last_error", "") if not running else ""
                            latency = 0
                            if state.get("pid"):
                                latency = 1  # процесс жив, не замеряем UDP RTT
                        else:
                            configured = False
                            error = "супервайзер MRTT не предоставил статус"
                    except (TypeError, ValueError) as exc:
                        error = f"некорректный статус супервайзера: {exc}"
                else:
                    configured = False
                    error = "Redis недоступен"
            elif kind == "tcp":
                latency = await self._tcp_probe(host, port)
                port_ok = True
            else:
                latency = await self._udp_probe(host, port)
                port_ok = True
        except Exception as exc:
            error = f"{host}:{port}: {exc}"

        egress_ok = False
        if configured:
            try:
                if self.session is None:
                    await self.start()
                session = self.session
                assert session is not None
                egress_started = time.time()
                async with session.get(HEALTH_CHECK_URL) as response:
                    await response.read()
                    egress_ms = int((time.time() - egress_started) * 1000)
                    egress_ok = response.status < 500
                    if not egress_ok:
                        error = error or f"gstatic HTTP {response.status}"
            except Exception as exc:
                error = error or f"gstatic: {exc}"

        if not configured:
            status = "down"
        elif port_ok and egress_ok:
            status = "online" if max(latency, egress_ms) < 500 else "degraded"
        elif port_ok:
            status = "degraded"
        else:
            status = "down"

        result = {
            "status": status,
            "latency": latency,
            "egress_ms": egress_ms,
            "host": host,
            "port": port,
            "probe": kind,
            "error": error,
            "checked_at": int(time.time()),
        }
        await self.redis.set(
            f"proto_health:{node_id}:{protocol}", json.dumps(result), ex=300
        )
        if not configured:
            return result

        failure_key = f"proto_failures:{node_id}:{protocol}"
        if status == "down":
            try:
                failures = int(await self.redis.incr(failure_key))
                await self.redis.expire(failure_key, 900)
            except Exception:
                failures = MAX_FAILURES
            if failures >= MAX_FAILURES:
                await self.redis.sadd("protocols:disabled", protocol)
                await self.alert_protocol_down(node_id, protocol, error)
        else:
            try:
                await self.redis.delete(failure_key)
                await self.redis.srem("protocols:disabled", protocol)
            except Exception:
                pass
        return result


    async def check_all_protocols(self) -> dict[str, Any]:
        nodes = await self.get_active_nodes()
        relay = await self.check_relay()
        tasks = []
        for node in nodes:
            bandwidth = await self.node_bandwidth(node)
            if bandwidth > BANDWIDTH_LIMIT_PERCENT:
                await self.redis.set(
                    f"proto_health:{node}:bandwidth",
                    json.dumps(
                        {
                            "status": "down",
                            "latency": 0,
                            "error": f"bandwidth {bandwidth}% > {BANDWIDTH_LIMIT_PERCENT}%",
                            "checked_at": int(time.time()),
                        }
                    ),
                    ex=300,
                )
                continue
            for protocol in PROTOCOLS:
                if not self._protocol_configured(protocol):
                    continue
                if await self.is_protocol_enabled(node, protocol):
                    tasks.append(self.check_protocol(node, protocol))
        results = await asyncio.gather(*tasks, return_exceptions=True) if tasks else []
        summary = await self.update_system_status(nodes, results, relay)
        return summary

    async def alert_protocol_down(self, node_id: str, protocol: str, error: str) -> None:
        alert_key = f"proto_alerted:{node_id}:{protocol}"
        try:
            if await self.redis.get(alert_key):
                return
            await self.redis.setex(alert_key, 1800, "1")
        except Exception:
            pass
        await self.tg_notifier.send_alert(
            f"🚨 Protocol DOWN: {protocol} on node {node_id}\nError: {error or 'timeout'}"
        )

    async def update_system_status(
        self, nodes: list[str], results: list, relay: dict | None = None
    ) -> dict:
        statuses: list[dict] = []
        for node in nodes:
            for protocol in PROTOCOLS:
                raw = await self.redis.get(f"proto_health:{node}:{protocol}")
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                statuses.append({"node": node, "protocol": protocol, **payload})
        down = [item for item in statuses if item.get("status") == "down"]
        degraded = [item for item in statuses if item.get("status") == "degraded"]
        if not statuses:
            overall = "unknown"
        elif down and len(down) == len(statuses):
            overall = "down"
        else:
            overall = "degraded" if down or degraded else "online"
        summary = {
            "overall": overall,
            "nodes": nodes,
            "total": len(statuses),
            "down": len(down),
            "degraded": len(degraded),
            "relay": relay or {},
            "down_items": [f"{item['node']}:{item['protocol']}" for item in down],
            "checked_at": int(time.time()),
        }
        await self.redis.set("system:status", json.dumps(summary), ex=600)
        return summary

    async def run_periodic(self) -> None:
        while True:
            await self.warm_yc_container()
            try:
                await self.check_cdn_gateway()
            except Exception as exc:
                log.error("health: проверка CDN не удалась: %s", exc)
            await asyncio.sleep(CHECK_INTERVAL)
            try:
                await self.check_sub_domains()
            except Exception as exc:
                log.error("health: проверка SUB_DOMAINS не удалась: %s", exc)
            try:
                await self.check_all_protocols()
            except Exception as exc:
                log.error("health: periodic check failed: %s", exc)

    async def check_cdn_gateway(self) -> dict:
        """Проверить WS-шлюз российского CDN (раз в 60 секунд)."""
        return await check_cdn_gateway(self.redis, self.tg_notifier)


async def check_cdn_gateway(
    redis_client: redis.Redis, tg_notifier: TelegramNotifier | None = None
) -> dict:
    """Проверить российский CDN запросом с заголовками WebSocket-рукопожатия.

    Живым считается ответ 101 (рукопожатие принято) или 400 (балансировщик
    жив, но WS-инбаунд отверг запрос). После трёх сбоев подряд статус
    ``health:cdn:status`` становится ``"0"`` — sub_generator убирает маршрут
    из выдачи до восстановления. Уведомление админам отправляется один раз.
    """
    host = str(getattr(config, "CDN_HOST", "") or "").strip()
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    host = host.rstrip("/")
    if not host:
        return {"status": "skipped", "host": "", "code": 0, "fails": 0, "checked_at": int(time.time())}
    path = str(getattr(config, "CDN_WS_PATH", "/cdn-stream-v1") or "/cdn-stream-v1").strip()
    if not path:
        path = "/cdn-stream-v1"
    if not path.startswith("/"):
        path = "/" + path
    url = f"https://{host}{path}"
    headers = {
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode("ascii"),
        "Sec-WebSocket-Version": "13",
    }

    status_code = 0
    error = ""
    alive = False
    try:
        async with httpx.AsyncClient(timeout=CDN_TIMEOUT, follow_redirects=False) as client:
            response = await client.get(url, headers=headers)
            status_code = int(response.status_code)
            alive = status_code in (101, 400)
    except Exception as exc:
        error = str(exc)

    now = int(time.time())
    if alive:
        try:
            await redis_client.set(CDN_HEALTH_KEY, "1", ex=CDN_HEALTH_TTL)
            await redis_client.delete(CDN_FAILS_KEY)
        except Exception as exc:
            log.debug("health: CDN-статус не записан: %s", exc)
        return {
            "status": "online",
            "host": host,
            "code": status_code,
            "fails": 0,
            "checked_at": now,
        }

    fails = 0
    try:
        fails = int(await redis_client.incr(CDN_FAILS_KEY))
        await redis_client.expire(CDN_FAILS_KEY, 900)
    except Exception as exc:
        fails = MAX_FAILURES
        log.debug("health: счётчик CDN-сбоев не обновлён: %s", exc)

    if fails >= MAX_FAILURES:
        try:
            await redis_client.set(CDN_HEALTH_KEY, "0", ex=CDN_HEALTH_TTL)
        except Exception as exc:
            log.debug("health: CDN down-статус не записан: %s", exc)
        await _alert_cdn_down(redis_client, tg_notifier, host, error or f"HTTP {status_code}")

    return {
        "status": "down" if fails >= MAX_FAILURES else "degraded",
        "host": host,
        "code": status_code,
        "fails": fails,
        "error": error,
        "checked_at": now,
    }


async def _alert_cdn_down(
    redis_client: redis.Redis,
    tg_notifier: TelegramNotifier | None,
    host: str,
    error: str,
) -> None:
    """Одноразовое уведомление админам о падении CDN (повтор через 30 минут)."""
    try:
        if await redis_client.get(CDN_ALERT_KEY):
            return
        await redis_client.set(CDN_ALERT_KEY, "1", ex=CDN_ALERT_TTL)
    except Exception:
        pass
    if tg_notifier is None:
        return
    try:
        await tg_notifier.send_alert(
            f"🚨 CDN gateway DOWN: {host}\nError: {error or 'timeout'}"
        )
    except Exception as exc:
        log.warning("health: алерт CDN не отправлен: %s", exc)


health_checker_instance: HealthChecker | None = None


async def start_health_checker(redis_client: redis.Redis, tg_notifier: TelegramNotifier) -> HealthChecker:
    global health_checker_instance
    health_checker_instance = HealthChecker(redis_client, tg_notifier)
    await health_checker_instance.start()
    asyncio.create_task(health_checker_instance.run_periodic())
    return health_checker_instance


async def stop_health_checker() -> None:
    if health_checker_instance:
        await health_checker_instance.stop()
