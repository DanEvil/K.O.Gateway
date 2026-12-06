"""Push-напоминания об окончании подписки: за 24 часа и за 2 часа."""

from __future__ import annotations

import logging
import time

from app.core import config

log = logging.getLogger(__name__)

WINDOWS = [
    ("24h", 24 * 60 * 60, "24 часа"),
    ("2h", 2 * 60 * 60, "2 часа"),
]


async def notify_expiring(notifier, redis, *, now: int | None = None) -> int:
    """Отправить напоминания с ссылкой на оплату, по одному разу на окно."""
    from app.db.database import conn

    now = int(now if now is not None else time.time())
    sent = 0
    for key, seconds, label in WINDOWS:
        async with conn() as db:
            rows = await (await db.execute(
                "SELECT telegram_id, expires_at FROM customers "
                "WHERE expires_at > ? AND expires_at <= ? AND wdtt_password IS NOT NULL "
                "AND wdtt_password != ''",
                (now, now + seconds),
            )).fetchall()
        for row in rows:
            telegram_id = int(row["telegram_id"])
            dedupe = f"notify:{key}:{telegram_id}"
            try:
                if redis is not None and await redis.get(dedupe):
                    continue
            except Exception:
                pass
            site = (config.SITE_URL or "").rstrip("/")
            pay_link = f"{site}/plans?method=sbp" if site else "Mini App → Тарифы → СБП"
            text = (
                f"⏳ Подписка закончится через {label}.\n"
                f"Продлить: {pay_link}"
            )
            delivered = await notifier.send_message(text, chat_id=telegram_id)
            if delivered:
                sent += 1
                if redis is not None:
                    try:
                        await redis.setex(dedupe, max(60, int(row["expires_at"]) - now + 3600), "1")
                    except Exception:
                        pass
    log.info("expiry: отправлено напоминаний: %s", sent)
    return sent


async def notify_expiring_job(notifier, redis) -> int:
    return await notify_expiring(notifier, redis)
