"""Резервный движок AIVPN: ленивый выпуск ключа `aivpn://` на ноде.

Ключ `aivpn://` — это base64url(JSON) с полями `s` (host:port), `k`
(публичный ключ сервера), `p` (PSK клиента) и `i` (VPN-IP). Такой формат
понимает RawlineCore (`Aivpn.keyPayload`), поэтому ссылка из кабинета и
подписки одинаково поднимается нативным движком. Ключ выдаётся один раз и
хранится в customers.aivpn_uri; при ошибке доставки доступ по основным
транспортам не страдает.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import shlex
import time
from typing import Any
from urllib.parse import urlsplit

from app.core import config

log = logging.getLogger(__name__)

AIVPN_CONTAINER = "aivpn-server"
AIVPN_SSH_TIMEOUT = 25
AIVPN_PREFIX = "aivpn://"
AIVPN_KEY_RE = re.compile(r"aivpn://[A-Za-z0-9_\-+/]+={0,2}")
AIVPN_RETRY_SECONDS = 600
_aivpn_inflight: set[int] = set()
_aivpn_last_attempt: dict[int, float] = {}


def aivpn_link_payload(link: str) -> dict | None:
    """Разобрать `aivpn://` и вернуть JSON только при наличии `s` и `k`."""
    text = str(link or "").strip()
    if not text.lower().startswith(AIVPN_PREFIX):
        return None
    body = text[len(AIVPN_PREFIX):].split("#", 1)[0].strip()
    body = "".join(body.split())
    if not body:
        return None
    padded = body + "=" * (-len(body) % 4)
    raw = None
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError, binascii.Error):
        try:
            raw = base64.b64decode(padded.encode("ascii"))
        except (ValueError, UnicodeEncodeError, binascii.Error):
            return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if not str(payload.get("s") or "").strip():
        return None
    if not str(payload.get("k") or "").strip():
        return None
    return payload


def is_valid_aivpn_uri(link: str) -> bool:
    """Клиент поднимает только ключ с `s` и `k`; остальное — мёртвая ссылка."""
    return aivpn_link_payload(link) is not None


def build_aivpn_uri(
    host: str,
    port: int,
    server_key: str,
    *,
    psk: str = "",
    client_ip: str = "",
    network: dict | None = None,
) -> str:
    """Собрать ключ в формате aivpn-client: base64url(JSON {s,k,p,i,n})."""
    host = (host or "").strip()
    if not host:
        raise ValueError("aivpn: пустой host")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    key = (server_key or "").strip()
    if not key:
        raise ValueError("aivpn: пустой server key")
    payload: dict[str, Any] = {"s": f"{host}:{int(port)}", "k": key}
    if psk.strip():
        payload["p"] = psk.strip()
    if client_ip.strip():
        payload["i"] = client_ip.strip()
    if isinstance(network, dict) and network:
        payload["n"] = network
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return AIVPN_PREFIX + body


def _server_host(server: dict) -> str:
    raw = str(server.get("base_url") or "").strip()
    if not raw:
        return str(server.get("relay_host") or config.DEFAULT_RELAY_HOST)
    parsed = urlsplit(raw if "://" in raw else f"//{raw}")
    return parsed.hostname or str(server.get("relay_host") or config.DEFAULT_RELAY_HOST)


def _ssh_target(server: dict) -> dict | None:
    host = str(server.get("ssh_host") or "").strip() or _server_host(server)
    if not host:
        return None
    return {
        "host": host,
        "port": int(server.get("ssh_port") or 22),
        "username": str(server.get("ssh_user") or "root"),
        "password": server.get("ssh_password") or None,
    }


async def _run_ssh(target: dict, command: str) -> str:
    import asyncssh

    async with asyncssh.connect(
        target["host"],
        port=target["port"],
        username=target["username"],
        password=target["password"],
        known_hosts=None,
        login_timeout=AIVPN_SSH_TIMEOUT,
    ) as connection:
        result = await asyncio.wait_for(connection.run(command, check=False), AIVPN_SSH_TIMEOUT)
    if result.exit_status != 0:
        raise RuntimeError(f"aivpn: exit {result.exit_status}: {(result.stderr or '').strip()[:200]}")
    return (result.stdout or "").strip()


def _split_host_port(value: str, default_port: int) -> tuple[str, int]:
    text = str(value or "").strip()
    if text.startswith("["):
        end = text.find("]")
        if end > 0:
            rest = text[end + 1:].lstrip(":")
            return text[1:end], int(rest) if rest.isdigit() else default_port
    if text.count(":") == 1:
        host, _, port_text = text.partition(":")
        if port_text.isdigit():
            return host, int(port_text)
    return text, default_port


def _key_from_mapping(data: dict) -> str:
    """Достать ключ из JSON-ответа CLI или собрать его из полей."""
    for name in ("aivpn_uri", "connection_key", "connectionKey", "uri", "key"):
        value = data.get(name)
        if isinstance(value, str) and is_valid_aivpn_uri(value):
            return value.strip().split("#", 1)[0]
    for name in ("client", "data", "result"):
        nested = data.get(name)
        if isinstance(nested, dict):
            found = _key_from_mapping(nested)
            if found:
                return found
    server = str(
        data.get("s")
        or data.get("server")
        or data.get("server_ip")
        or data.get("peer")
        or ""
    ).strip()
    server_key = str(
        data.get("k")
        or data.get("server_key")
        or data.get("server_pubkey")
        or data.get("server_public_key")
        or data.get("public_key")
        or ""
    ).strip()
    if not server or not server_key:
        return ""
    try:
        default_port = int(data.get("port") or config.AIVPN_PORT)
    except (TypeError, ValueError):
        default_port = int(config.AIVPN_PORT)
    host, port = _split_host_port(server, default_port)
    psk = str(data.get("p") or data.get("psk") or data.get("client_psk") or "").strip()
    client_ip = str(data.get("i") or data.get("vpn_ip") or data.get("client_ip") or "").strip()
    network = data.get("n") or data.get("network") or data.get("network_config")
    try:
        return build_aivpn_uri(
            host,
            port,
            server_key,
            psk=psk,
            client_ip=client_ip,
            network=network if isinstance(network, dict) else None,
        )
    except ValueError:
        return ""


def extract_aivpn_uri(output: str) -> str:
    """Найти готовый `aivpn://` в stdout CLI (текст или JSON-строки)."""
    text = str(output or "")
    for match in AIVPN_KEY_RE.finditer(text):
        candidate = match.group(0).strip()
        if is_valid_aivpn_uri(candidate):
            return candidate.split("#", 1)[0]
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            key = _key_from_mapping(data)
            if key:
                return key
    try:
        data = json.loads(text)
    except ValueError:
        return ""
    return _key_from_mapping(data) if isinstance(data, dict) else ""


async def provision_aivpn_uri(
    telegram_id: int,
    server: dict,
    *,
    port: int | None = None,
) -> str | None:
    """Создать клиента на ноде (native aivpn-server, Docker — legacy) и вернуть ключ."""
    if not getattr(config, "AIVPN_ENABLED", False):
        return None
    if not int(server.get("aivpn_enabled") or 0):
        return None
    target = _ssh_target(server)
    if target is None or not target.get("password"):
        log.warning("aivpn: у ноды %s нет SSH-доступа — ключ не выдан", server.get("id"))
        return None
    listen_port = int(port or server.get("aivpn_port") or config.AIVPN_PORT)
    label = f"tg{telegram_id}"
    host = _server_host(server)
    endpoint = f"{host}:{listen_port}"
    key_file = shlex.quote("/etc/aivpn/server.key")
    clients_db = shlex.quote("/etc/aivpn/clients.json")
    common = (
        f"--key-file {key_file} --clients-db {clients_db} "
        f"--server-ip {shlex.quote(endpoint)}"
    )
    # Upstream aivpn-server prints the connection key for --add-client/--show-client.
    # Native install first (deploy/aivpn_setup.sh), Docker container as legacy fallback.
    commands = [
        f"aivpn-server --show-client {shlex.quote(label)} {common}",
        f"aivpn-server --add-client {shlex.quote(label)} {common}",
        f"docker exec {AIVPN_CONTAINER} aivpn-server --show-client {shlex.quote(label)} {common}",
        f"docker exec {AIVPN_CONTAINER} aivpn-server --add-client {shlex.quote(label)} {common}",
    ]
    for command in commands:
        try:
            raw = await _run_ssh(target, command)
        except Exception as exc:
            log.warning("aivpn: команда на ноде %s не прошла: %s", server.get("id"), exc)
            continue
        uri = extract_aivpn_uri(raw)
        if uri:
            return uri
    log.warning("aivpn: сервер не вернул ключ для tg %s", telegram_id)
    return None


async def ensure_aivpn_uri(customer: dict) -> dict:
    """Ленивый провижининг: выдать и сохранить aivpn_uri, если нода его умеет."""
    if not customer:
        return customer
    existing = str(customer.get("aivpn_uri") or "").strip()
    if existing and is_valid_aivpn_uri(existing):
        return customer
    telegram_id = int(customer.get("telegram_id") or 0)
    server_id = customer.get("server_id")
    if not telegram_id or not server_id:
        return customer
    from app.db.database import get_server, update_customer_fields

    try:
        server = await get_server(int(server_id))
    except Exception:
        log.debug("aivpn: сервер %s не прочитан", server_id, exc_info=True)
        return customer
    if not server:
        return customer
    uri = await provision_aivpn_uri(telegram_id, server)
    if not uri:
        return customer
    await update_customer_fields(telegram_id, aivpn_uri=uri)
    updated = dict(customer)
    updated["aivpn_uri"] = uri
    return updated


def schedule_aivpn_provisioning(customer: dict | None) -> None:
    """Фоновая выдача ключа: подписка и кабинет не ждут SSH к ноде."""
    if not customer or not getattr(config, "AIVPN_ENABLED", False):
        return
    if not customer.get("server_id"):
        return
    if is_valid_aivpn_uri(str(customer.get("aivpn_uri") or "")):
        return
    telegram_id = int(customer.get("telegram_id") or 0)
    if not telegram_id or telegram_id in _aivpn_inflight:
        return
    now = time.monotonic()
    if now - _aivpn_last_attempt.get(telegram_id, 0.0) < AIVPN_RETRY_SECONDS:
        return
    _aivpn_last_attempt[telegram_id] = now
    _aivpn_inflight.add(telegram_id)

    async def _run() -> None:
        try:
            await ensure_aivpn_uri(dict(customer))
        except Exception:
            log.debug("aivpn: фоновый выпуск для tg %s не удался", telegram_id, exc_info=True)
        finally:
            _aivpn_inflight.discard(telegram_id)

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        # Нет работающего loop (например, CLI-вызов) — просто не выдаём ключ.
        _aivpn_inflight.discard(telegram_id)
