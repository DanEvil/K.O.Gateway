"""Per-user VLESS management on the xray node over SSH.

Clients are added and removed through the xray API on the node, so existing
sessions stay alive:

    xray api adu --server=<api> <file.json>
    xray api rmu --server=<api> -tag=<tag> <email>

The client list is also mirrored to ``VLESS_CLIENTS_FILE`` so it survives a
node restart; ``sync_from_file()`` can replay it after the daemon starts.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re

from app.core import config
from server_setup import ssh_run

log = logging.getLogger(__name__)

EMAIL_PREFIX = "tg"


def email_for(telegram_id: int) -> str:
    """xray user tag for a Telegram id; also the key used by ``rmu``."""
    return f"{EMAIL_PREFIX}{telegram_id}"


def enabled() -> bool:
    """True when per-user mode and SSH access are configured."""
    return bool(
        config.VLESS_PER_USER
        and config.VLESS_SSH_HOST
        and config.VLESS_SSH_PASSWORD
    )


async def _ssh(command: str, timeout: int = 30) -> tuple[int, str, str]:
    return await ssh_run(
        config.VLESS_SSH_HOST,
        config.VLESS_SSH_PORT,
        config.VLESS_SSH_USER,
        config.VLESS_SSH_PASSWORD,
        command,
        timeout=timeout,
    )


async def _ssh_retry(
    command: str, timeout: int = 30, attempts: int = 3
) -> tuple[int, str, str]:
    """Retry transient xray API dial failures with a growing pause."""
    last: tuple[int, str, str] = (1, "", "not executed")
    for attempt in range(attempts):
        try:
            last = await _ssh(command, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - network/SSH layer
            last = (1, "", str(exc))
        if last[0] == 0 and "failed to dial" not in (last[1] + last[2]):
            return last
        if attempt < attempts - 1:
            await asyncio.sleep(1.5 * (attempt + 1))
    return last


def _client(uuid: str, email: str, with_flow: bool = True) -> dict:
    client = {"id": uuid, "email": email}
    # flow only exists on REALITY/tcp inbounds; XHTTP rejects it.
    if with_flow and config.VLESS_FLOW:
        client["flow"] = config.VLESS_FLOW
    return client


def _inbound_json(clients: list[dict], tag: str | None = None, port: int | None = None) -> str:
    return json.dumps(
        {
            "inbounds": [
                {
                    "tag": tag or config.VLESS_INBOUND_TAG,
                    "listen": "0.0.0.0",
                    "port": port if port is not None else config.VLESS_INBOUND_PORT,
                    "protocol": "vless",
                    "settings": {
                        "clients": clients,
                        "decryption": "none",
                    },
                }
            ]
        },
        ensure_ascii=False,
    )


def _inbound_clients(clients: list[dict], with_flow: bool) -> list[dict]:
    if with_flow:
        return clients
    return [{k: v for k, v in c.items() if k != "flow"} for c in clients]


def _inbound_specs() -> list[tuple[str, int, bool]]:
    """Every inbound that must carry the same user list.

    Returns ``(tag, port, with_flow)``. Flow belongs to REALITY/tcp only;
    XHTTP inbounds reject it.
    """
    specs: list[tuple[str, int, bool]] = [
        (config.VLESS_INBOUND_TAG, config.VLESS_INBOUND_PORT, True),
    ]
    if config.VLESS_XHTTP_ENABLED:
        specs.append(
            (config.VLESS_XHTTP_INBOUND_TAG, config.VLESS_XHTTP_INBOUND_PORT, False)
        )
        specs.append(
            (
                config.VLESS_XHTTP_OF_INBOUND_TAG,
                config.VLESS_XHTTP_OF_INBOUND_PORT,
                False,
            )
        )
        specs.append(
            (
                config.VLESS_REALITY_XHTTP_INBOUND_TAG,
                config.VLESS_REALITY_XHTTP_PORT,
                False,
            )
        )
    return specs


def _all_inbounds_json(clients: list[dict]) -> str:
    """Inbound payload covering every transport the node exposes."""
    inbounds = [
        {
            "tag": tag,
            "listen": "0.0.0.0",
            "port": port,
            "protocol": "vless",
            "settings": {
                "clients": _inbound_clients(clients, with_flow),
                "decryption": "none",
            },
        }
        for tag, port, with_flow in _inbound_specs()
    ]
    return json.dumps({"inbounds": inbounds}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Client list file on the node (survives restarts)
# ---------------------------------------------------------------------------


async def read_clients() -> list[dict]:
    if not enabled():
        return []
    path = config.VLESS_CLIENTS_FILE
    try:
        rc, out, _ = await _ssh(f"cat {path} 2>/dev/null || echo '[]'")
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot read VLESS client list: %s", exc)
        return []
    if rc != 0:
        return []
    try:
        data = json.loads(out.strip() or "[]")
    except ValueError:
        log.warning("corrupted VLESS client list: %s", out[:200])
        return []
    if isinstance(data, dict):
        data = data.get("clients", [])
    return [c for c in data if isinstance(c, dict) and c.get("id")]


async def write_clients(clients: list[dict]) -> bool:
    if not enabled():
        return False
    payload = base64.b64encode(json.dumps(clients, ensure_ascii=False).encode()).decode()
    path = config.VLESS_CLIENTS_FILE
    command = (
        f"echo {payload} | base64 -d > {path}.tmp && "
        f"mv {path}.tmp {path} && chmod 600 {path} && echo OK"
    )
    try:
        rc, out, err = await _ssh(command)
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot save VLESS client list: %s", exc)
        return False
    if rc != 0 or "OK" not in out:
        log.warning("saving VLESS client list failed: %s", (err or out)[:200])
        return False
    return True


async def list_emails() -> list[str]:
    if not enabled():
        return []
    command = (
        f"{config.VLESS_XRAY_BIN} api inbounduser "
        f"--server={config.VLESS_API_SERVER} -tag={config.VLESS_INBOUND_TAG} 2>&1"
    )
    try:
        rc, out, err = await _ssh(command)
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot list VLESS users: %s", exc)
        return []
    if rc != 0:
        log.warning("xray api inbounduser rc=%s: %s", rc, (err or out)[:200])
        return []
    try:
        data = json.loads(out)
    except ValueError:
        log.warning("xray api inbounduser returned non-JSON: %s", out[:200])
        return []
    return [u.get("email", "") for u in data.get("users", []) if u.get("email")]


async def add_user(uuid: str, email: str) -> bool:
    if not enabled():
        return False
    payload = base64.b64encode(
        _all_inbounds_json([_client(uuid, email)]).encode()
    ).decode()
    command = (
        f"echo {payload} | base64 -d > /tmp/vless-user.json && "
        f"{config.VLESS_XRAY_BIN} api adu --server={config.VLESS_API_SERVER} "
        f"/tmp/vless-user.json 2>&1; rm -f /tmp/vless-user.json"
    )
    try:
        _, out, err = await _ssh_retry(command)
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot add VLESS user %s: %s", email, exc)
        return False
    if re.search(r"Added [1-9]\d* user\(s\)", out):
        log.info("VLESS user %s added", email)
    elif "already exist" in out.lower() or "Added 0 user(s)" in out:
        log.info("VLESS user %s already present", email)
    else:
        log.warning("xray api adu (%s): %s", email, (out or err)[:300])
        return False

    clients = await read_clients()
    if not any(c.get("email") == email for c in clients):
        clients.append(_client(uuid, email))
        await write_clients(clients)
    return True


async def remove_user(email: str) -> bool:
    if not enabled():
        return False
    removals = [
        f"{config.VLESS_XRAY_BIN} api rmu --server={config.VLESS_API_SERVER} "
        f"-tag={tag} '{email}' 2>&1"
        for tag, _, _ in _inbound_specs()
    ]
    command = "; ".join(removals)
    try:
        _, out, err = await _ssh_retry(command)
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot remove VLESS user %s: %s", email, exc)
        return False
    if "Removed" not in out and "not found" not in out.lower():
        log.warning("xray api rmu (%s): %s", email, (out or err)[:300])
        return False

    clients = await read_clients()
    rest = [c for c in clients if c.get("email") != email]
    if len(rest) != len(clients):
        await write_clients(rest)
    log.info("VLESS user %s removed", email)
    return True
