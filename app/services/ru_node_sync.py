"""Per-user UUID sync for the RU entry and RU exit Xray nodes.

The bot keeps one personal VLESS UUID per customer in ``customers.vless_uuid``.
This worker mirrors the active set to every RU node over SSH and applies it
through the Xray API, so adding or removing one customer does not restart the
daemon and does not drop live sessions:

    xray api adu --server=<api> <payload.json>
    xray api rmu --server=<api> -tag=<tag> <email>

The node also keeps ``clients.json`` so a reboot restores the current list.
The shared PoC UUID from ``BS_ENTRY_UUID`` / ``RU_EXIT_UUID`` stays as the
fallback until SSH access is configured; once the worker runs it removes the
legacy client (``bs-entry`` / ``ru-exit``) after all personal UUIDs are in.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import shlex
import time
from dataclasses import dataclass
from typing import Any

from app.core import config
from server_setup import ssh_run

log = logging.getLogger(__name__)

EMAIL_PREFIX = "tg"
LEGACY_EMAILS = ("bs-entry", "ru-exit", "bs", "ru")
SYNC_TIMEOUT = 60


@dataclass(frozen=True)
class SyncTarget:
    """One Xray inbound whose client list follows the active customers."""

    name: str
    ssh_host: str
    ssh_port: int
    ssh_user: str
    ssh_password: str
    xray_bin: str
    api_server: str
    inbound_tag: str
    inbound_port: int
    clients_file: str
    flow: str = "xtls-rprx-vision"


def configured_targets() -> list[SyncTarget]:
    """Targets that have SSH access configured. Empty means keep shared UUID."""
    if not getattr(config, "RU_NODE_SYNC_ENABLED", False):
        return []
    targets: list[SyncTarget] = []
    seen: set[tuple[str, str]] = set()
    if (
        getattr(config, "BS_ENTRY_ENABLED", False)
        and getattr(config, "BS_ENTRY_SSH_HOST", "")
        and getattr(config, "BS_ENTRY_SSH_PASSWORD", "")
    ):
        key = (str(config.BS_ENTRY_SSH_HOST), str(config.BS_ENTRY_INBOUND_TAG))
        if key not in seen:
            seen.add(key)
            targets.append(
                SyncTarget(
                    name="bs-entry",
                    ssh_host=str(config.BS_ENTRY_SSH_HOST),
                    ssh_port=int(config.BS_ENTRY_SSH_PORT),
                    ssh_user=str(config.BS_ENTRY_SSH_USER),
                    ssh_password=str(config.BS_ENTRY_SSH_PASSWORD),
                    xray_bin=str(config.BS_ENTRY_XRAY_BIN),
                    api_server=str(config.BS_ENTRY_API_SERVER),
                    inbound_tag=str(config.BS_ENTRY_INBOUND_TAG),
                    inbound_port=int(config.BS_ENTRY_INBOUND_PORT),
                    clients_file=str(config.BS_ENTRY_CLIENTS_FILE),
                    flow=str(config.BS_ENTRY_FLOW or "xtls-rprx-vision"),
                )
            )
    if (
        getattr(config, "RU_EXIT_ENABLED", False)
        and getattr(config, "RU_EXIT_SSH_HOST", "")
        and getattr(config, "RU_EXIT_SSH_PASSWORD", "")
    ):
        key = (str(config.RU_EXIT_SSH_HOST), str(config.RU_EXIT_INBOUND_TAG))
        if key not in seen:
            seen.add(key)
            targets.append(
                SyncTarget(
                    name="ru-exit",
                    ssh_host=str(config.RU_EXIT_SSH_HOST),
                    ssh_port=int(config.RU_EXIT_SSH_PORT),
                    ssh_user=str(config.RU_EXIT_SSH_USER),
                    ssh_password=str(config.RU_EXIT_SSH_PASSWORD),
                    xray_bin=str(config.RU_EXIT_XRAY_BIN),
                    api_server=str(config.RU_EXIT_API_SERVER),
                    inbound_tag=str(config.RU_EXIT_INBOUND_TAG),
                    inbound_port=int(config.RU_EXIT_INBOUND_PORT),
                    clients_file=str(config.RU_EXIT_CLIENTS_FILE),
                    flow=str(config.RU_EXIT_FLOW or "xtls-rprx-vision"),
                )
            )
    return targets


def enabled() -> bool:
    return bool(configured_targets())


def _email(telegram_id: int | str) -> str:
    return f"{EMAIL_PREFIX}{int(telegram_id)}"


def desired_clients(rows: list[dict], flow: str = "xtls-rprx-vision") -> list[dict]:
    """Active DB rows -> Xray client objects keyed by tg email."""
    clients: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        uuid_value = str(row.get("vless_uuid") or "").strip()
        telegram_id = int(row.get("telegram_id") or 0)
        if not uuid_value or not telegram_id:
            continue
        email = _email(telegram_id)
        if email in seen:
            continue
        seen.add(email)
        client: dict[str, Any] = {"id": uuid_value, "email": email}
        if flow:
            client["flow"] = flow
        clients.append(client)
    return clients


def plan_sync(
    current: list[dict], desired: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Return (add, remove) for one inbound. A changed UUID is remove + add."""
    current_by_email = {
        str(item.get("email") or ""): item
        for item in current
        if str(item.get("email") or "").strip()
    }
    desired_by_email = {
        str(item.get("email") or ""): item
        for item in desired
        if str(item.get("email") or "").strip()
    }
    to_add: list[dict] = []
    for email, item in desired_by_email.items():
        old = current_by_email.get(email)
        if old is None or str(old.get("id") or "") != str(item.get("id") or ""):
            to_add.append(item)
    to_remove: list[dict] = []
    for email, item in current_by_email.items():
        new = desired_by_email.get(email)
        if new is None or str(new.get("id") or "") != str(item.get("id") or ""):
            to_remove.append(item)
    return to_add, to_remove


async def active_customers(now: int | None = None) -> list[dict]:
    from app.db import database

    return await database.list_active_customer_uuids(now)


async def ensure_personal_uuid(telegram_id: int) -> str | None:
    from app.db import database

    return await database.ensure_customer_uuid(int(telegram_id or 0))


# ---------------------------------------------------------------------------
# SSH plumbing
# ---------------------------------------------------------------------------


async def _ssh(target: SyncTarget, command: str, timeout: int = SYNC_TIMEOUT) -> tuple[int, str, str]:
    return await ssh_run(
        target.ssh_host,
        target.ssh_port,
        target.ssh_user,
        target.ssh_password,
        command,
        timeout=timeout,
    )


async def _ssh_retry(target: SyncTarget, command: str) -> tuple[int, str, str]:
    last: tuple[int, str, str] = (1, "", "not executed")
    for attempt in range(2):
        try:
            last = await _ssh(target, command)
        except Exception as exc:  # noqa: BLE001 - network/SSH layer
            last = (1, "", str(exc))
        if last[0] == 0 and "failed to dial" not in (last[1] + last[2]):
            return last
        if attempt == 0:
            await asyncio.sleep(1.5)
    return last


async def _read_clients_file(target: SyncTarget) -> list[dict]:
    path = shlex.quote(target.clients_file)
    try:
        rc, out, _ = await _ssh(target, f"cat {path} 2>/dev/null || echo '[]'")
    except Exception as exc:  # noqa: BLE001
        log.warning("ru-sync %s: cannot read clients file: %s", target.name, exc)
        return []
    if rc != 0:
        return []
    try:
        data = json.loads((out or "").strip() or "[]")
    except ValueError:
        log.warning("ru-sync %s: corrupted clients file", target.name)
        return []
    if isinstance(data, dict):
        data = data.get("clients", [])
    if not isinstance(data, list):
        return []
    return [
        item
        for item in data
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    ]


async def _api_emails(target: SyncTarget) -> list[str]:
    command = (
        f"{shlex.quote(target.xray_bin)} api inbounduser "
        f"--server={shlex.quote(target.api_server)} "
        f"-tag={shlex.quote(target.inbound_tag)} 2>&1"
    )
    try:
        rc, out, _ = await _ssh(target, command)
    except Exception as exc:  # noqa: BLE001
        log.debug("ru-sync %s: API list failed: %s", target.name, exc)
        return []
    if rc != 0:
        return []
    try:
        data = json.loads((out or "").strip())
    except ValueError:
        return []
    users = data.get("users") if isinstance(data, dict) else None
    if not isinstance(users, list):
        return []
    return [str(item.get("email") or "") for item in users if item.get("email")]


async def _add_clients(target: SyncTarget, clients: list[dict]) -> bool:
    if not clients:
        return True
    payload = base64.b64encode(
        json.dumps(
            {
                "inbounds": [
                    {
                        "tag": target.inbound_tag,
                        "listen": "0.0.0.0",
                        "port": int(target.inbound_port),
                        "protocol": "vless",
                        "settings": {"clients": clients, "decryption": "none"},
                    }
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")
    ).decode("ascii")
    command = (
        f"echo {payload} | base64 -d > /tmp/ru-sync.json && "
        f"{shlex.quote(target.xray_bin)} api adu "
        f"--server={shlex.quote(target.api_server)} /tmp/ru-sync.json 2>&1; "
        f"rm -f /tmp/ru-sync.json"
    )
    try:
        _, out, err = await _ssh_retry(target, command)
    except Exception as exc:  # noqa: BLE001
        log.warning("ru-sync %s: add users failed: %s", target.name, exc)
        return False
    lowered = (out or "").lower()
    if "added" in lowered or "already exist" in lowered:
        log.info("ru-sync %s: added %d user(s)", target.name, len(clients))
        return True
    log.warning("ru-sync %s: adu: %s", target.name, (out or err)[:300])
    return False


async def _remove_clients(target: SyncTarget, emails: set[str]) -> bool:
    cleaned = sorted({email for email in emails if email})
    if not cleaned:
        return True
    command = "; ".join(
        f"{shlex.quote(target.xray_bin)} api rmu "
        f"--server={shlex.quote(target.api_server)} "
        f"-tag={shlex.quote(target.inbound_tag)} {shlex.quote(email)} 2>&1"
        for email in cleaned
    )
    try:
        _, out, err = await _ssh_retry(target, command)
    except Exception as exc:  # noqa: BLE001
        log.warning("ru-sync %s: remove users failed: %s", target.name, exc)
        return False
    lowered = (out or "").lower()
    if "removed" in lowered or "not found" in lowered:
        log.info("ru-sync %s: removed %d user(s)", target.name, len(cleaned))
        return True
    log.warning("ru-sync %s: rmu: %s", target.name, (out or err)[:300])
    return False


async def _write_clients_file(target: SyncTarget, clients: list[dict]) -> bool:
    payload = base64.b64encode(
        json.dumps(clients, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    path = target.clients_file
    command = (
        f"echo {payload} | base64 -d > {path}.tmp && "
        f"mv {path}.tmp {path} && chmod 600 {path} && echo OK"
    )
    try:
        rc, out, err = await _ssh(target, command)
    except Exception as exc:  # noqa: BLE001
        log.warning("ru-sync %s: cannot save clients file: %s", target.name, exc)
        return False
    if rc != 0 or "OK" not in (out or ""):
        log.warning("ru-sync %s: save clients file: %s", target.name, (err or out)[:300])
        return False
    return True


# ---------------------------------------------------------------------------
# One target / all targets
# ---------------------------------------------------------------------------


async def sync_target(target: SyncTarget, now: int | None = None) -> dict:
    """Mirror the active customer set to one node without restarting Xray.

    Presence is taken from the Xray API, not from the mirror file: after a node
    reboot the daemon starts with the bootstrap clients only, while the file
    already lists everyone. The file is used to notice a UUID change and to
    keep a restart-time copy.
    """
    rows = await active_customers(now)
    desired = desired_clients(rows, flow=target.flow)
    current_file = await _read_clients_file(target)
    api_emails = await _api_emails(target)
    plan_add, plan_remove = plan_sync(current_file, desired)
    desired_emails = {str(item.get("email") or "") for item in desired}
    present = {str(email) for email in api_emails if email}
    extra_emails = {email for email in present if email not in desired_emails}
    remove_emails = {
        str(item.get("email") or "") for item in plan_remove if item.get("email")
    } | extra_emails
    changed_emails = {
        str(item.get("email") or "")
        for item in plan_add
        if str(item.get("email") or "") in remove_emails
    }
    # Add everyone the daemon does not have (a reboot drops personal users),
    # plus emails whose UUID changed, which were queued for removal above.
    to_add = [
        item
        for item in desired
        if str(item.get("email") or "") not in present
        or str(item.get("email") or "") in changed_emails
    ]
    ok = True
    if remove_emails:
        ok = await _remove_clients(target, remove_emails) and ok
    if to_add:
        ok = await _add_clients(target, to_add) and ok
    if ok:
        await _write_clients_file(target, desired)
    return {
        "target": target.name,
        "active": len(desired),
        "added": len(to_add),
        "removed": len(remove_emails),
        "ok": ok,
    }


_sync_state: dict[str, Any] = {"loop": None, "lock": None, "task": None, "last": 0.0}


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if _sync_state["loop"] is not loop or _sync_state["lock"] is None:
        _sync_state["loop"] = loop
        _sync_state["lock"] = asyncio.Lock()
    return _sync_state["lock"]


async def sync_all(now: int | None = None) -> list[dict]:
    """Sync every configured target sequentially. Returns per-target results."""
    targets = configured_targets()
    if not targets:
        return []
    results: list[dict] = []
    async with _lock():
        for target in targets:
            try:
                results.append(await sync_target(target, now))
            except Exception as exc:  # noqa: BLE001 - one node must not stop the other
                log.warning("ru-sync %s failed: %s", target.name, exc, exc_info=True)
                results.append({"target": target.name, "ok": False, "error": str(exc)})
        _sync_state["last"] = time.time()
    return results


def schedule_sync(delay: float = 5.0) -> None:
    """Coalesced background sync after subscription/DB changes."""
    if not enabled():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = _sync_state.get("task")
    if task is not None and not task.done():
        return

    async def _run() -> None:
        if delay:
            await asyncio.sleep(delay)
        try:
            await sync_all()
        except Exception:  # noqa: BLE001
            log.warning("ru-sync: background pass failed", exc_info=True)

    try:
        _sync_state["task"] = loop.create_task(_run())
    except RuntimeError:
        _sync_state["task"] = None
