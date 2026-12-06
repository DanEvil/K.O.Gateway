"""Ночная очистка просроченных ключей на нодах (>7 дней после конца)."""

from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

GC_GRACE_DAYS = 7


async def gc_expired_keys(*, now: int | None = None, grace_days: int = GC_GRACE_DAYS) -> int:
    """Удалить ключи, истёкшие более grace_days назад, с панелей WDTT."""
    from app.db.database import conn, update_customer_fields
    from bot import get_client

    now = int(now if now is not None else time.time())
    cutoff = now - int(grace_days) * 24 * 60 * 60
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT telegram_id, server_id, wdtt_password FROM customers "
            "WHERE expires_at > 0 AND expires_at < ? AND wdtt_password IS NOT NULL "
            "AND wdtt_password != ''",
            (cutoff,),
        )).fetchall()

    clients: dict[int, object] = {}
    removed = 0
    for row in rows:
        server_id = row["server_id"]
        password = row["wdtt_password"]
        if not server_id or not password:
            continue
        try:
            client = clients.get(int(server_id))
            if client is None:
                client = await get_client(int(server_id))
                clients[int(server_id)] = client
            await client.delete_user(password)
            removed += 1
        except Exception as exc:
            log.warning("gc: не удалось удалить ключ tg %s: %s", row["telegram_id"], exc)
            continue
        try:
            await update_customer_fields(
                int(row["telegram_id"]),
                wdtt_password=None,
                vless_profile=None,
                openflux_profile=None,
            )
        except Exception as exc:
            log.warning("gc: не удалось очистить профиль tg %s: %s", row["telegram_id"], exc)

    for client in clients.values():
        close = getattr(client, "close", None)
        if close:
            try:
                await close()
            except Exception:
                pass
    log.info("gc: удалено просроченных ключей: %s", removed)
    return removed


async def gc_worker_job() -> int:
    return await gc_expired_keys()
