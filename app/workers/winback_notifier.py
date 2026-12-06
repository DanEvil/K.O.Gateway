"""Win-back: предложение продления через 3 дня после окончания подписки."""

from __future__ import annotations

import logging
import time

from app.core import config

log = logging.getLogger(__name__)

WINBACK_SENT_TTL = 30 * 24 * 60 * 60


async def run_winback(notifier, redis, *, now: int | None = None) -> int:
    from app.db.database import conn

    now = int(now if now is not None else time.time())
    cutoff = now - int(config.WINBACK_DAYS) * 24 * 60 * 60
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT telegram_id FROM customers "
            "WHERE expires_at > 0 AND expires_at <= ? AND expires_at > ? "
            "ORDER BY expires_at DESC LIMIT 500",
            (cutoff, cutoff - 7 * 24 * 60 * 60),
        )).fetchall()

    sent = 0
    for row in rows:
        telegram_id = int(row["telegram_id"])
        dedupe = f"winback_sent:{telegram_id}"
        try:
            if redis is not None and await redis.get(dedupe):
                continue
        except Exception:
            pass
        delivered = await notifier.send_payment_reminder(
            telegram_id, discount_percent=config.WINBACK_DISCOUNT
        )
        if delivered:
            sent += 1
            if redis is not None:
                try:
                    await redis.setex(dedupe, WINBACK_SENT_TTL, "1")
                except Exception:
                    pass
    log.info("winback: отправлено предложений: %s", sent)
    return sent


async def winback_job(notifier, redis) -> int:
    return await run_winback(notifier, redis)
