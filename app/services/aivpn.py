"""Резервный движок AIVPN: ленивый выпуск ключа `aivpn://` на ноде.

Ключ выдаётся один раз и хранится в customers.aivpn_uri. Если нода помечена
`aivpn_enabled=1`, клиент получает его через `docker exec` по SSH; при любой
ошибке доставки доступ по основным транспортам не страдает.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from urllib.parse import quote, urlsplit

from app.core import config

log = logging.getLogger(__name__)

AIVPN_CONTAINER = "aivpn-server"
AIVPN_SSH_TIMEOUT = 25


def build_aivpn_uri(host: str, port: int, client_id: str, label: str = "") -> str:
    """Собрать `aivpn://` ссылку для клиента."""
    host = (host or "").strip()
    if not host:
        raise ValueError("aivpn: пустой host")
    name = quote(label or "aivpn", safe="")
    return f"aivpn://{client_id}@{host}:{int(port)}?security=reality&sni={host}#{name}"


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


async def provision_aivpn_uri(
    telegram_id: int,
    server: dict,
    *,
    port: int | None = None,
) -> str | None:
    """Создать клиента в контейнере AIVPN и вернуть `aivpn://` ключ."""
    if not int(server.get("aivpn_enabled") or 0):
        return None
    target = _ssh_target(server)
    if target is None or not target.get("password"):
        log.warning("aivpn: у ноды %s нет SSH-доступа — ключ не выдан", server.get("id"))
        return None
    listen_port = int(port or server.get("aivpn_port") or config.AIVPN_PORT)
    label = f"tg{telegram_id}"
    client_id = secrets.token_hex(8)
    command = (
        f"docker exec {AIVPN_CONTAINER} aivpn-server --add-client "
        f"--id {client_id} --label {label} --json"
    )
    try:
        raw = await _run_ssh(target, command)
    except Exception as exc:
        log.warning("aivpn: не удалось добавить клиента на ноде %s: %s", server.get("id"), exc)
        return None
    client_id = _client_id_from_output(raw) or client_id
    host = _server_host(server)
    return build_aivpn_uri(host, listen_port, client_id, label)


def _client_id_from_output(raw: str) -> str:
    """Достать id клиента из JSON-ответа aivpn-server (если он его вернул)."""
    if not raw:
        return ""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    if isinstance(data, dict):
        for key in ("id", "client_id", "uuid"):
            value = data.get(key)
            if value:
                return str(value).strip()
    return ""


async def ensure_aivpn_uri(customer: dict) -> dict:
    """Ленивый провижининг: выдать и сохранить aivpn_uri, если нода его умеет."""
    if not customer:
        return customer
    existing = str(customer.get("aivpn_uri") or "").strip()
    if existing:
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
