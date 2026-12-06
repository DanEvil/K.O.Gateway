"""Автопродление за 24 часа до конца по сохранённой карте ЮKassa.

Списание делает `yookassa_service.maybe_auto_renew` (capture=True,
идемпотентный ключ `renew:{tg}:{expires_at}`). Продление срока выполняет
вебхук `payment.succeeded` — повторно дни здесь не начисляются.
"""

from __future__ import annotations

import logging
import time

from app.core import config

log = logging.getLogger(__name__)


async def run_autorenew(notifier, redis, *, now: int | None = None) -> int:
    from app.db.database import conn, get_plan
    from app.services import yookassa_service

    now = int(now if now is not None else time.time())
    window = now + 24 * 60 * 60
    async with conn() as db:
        rows = await (await db.execute(
            "SELECT * FROM customers WHERE auto_renew = 1 "
            "AND expires_at > ? AND expires_at <= ? "
            "AND (payment_method_id IS NOT NULL OR yookassa_payment_method_id IS NOT NULL) "
            "ORDER BY expires_at ASC LIMIT 200",
            (now, window),
        )).fetchall()

    charged = 0
    for row in rows:
        customer = dict(row)
        plan = await get_plan(str(customer.get("plan_id") or ""))
        if not plan:
            log.warning("autorenew tg %s: тариф %s не найден", customer.get("telegram_id"), customer.get("plan_id"))
            continue
        try:
            result = await yookassa_service.maybe_auto_renew(customer, plan, now=now)
        except Exception as exc:
            log.warning("autorenew tg %s: %s", customer.get("telegram_id"), exc)
            if notifier is not None:
                await notifier.send_alert(
                    f"⚠️ Автопродление tg {customer.get('telegram_id')} не удалось: {exc}"
                )
            continue
        if not result:
            continue
        charged += 1
        if redis is not None:
            try:
                await redis.setex(f"autorenew:{customer['telegram_id']}:{customer['expires_at']}", 7 * 86400, "1")
            except Exception:
                pass
        log.info("autorenew: списание для tg %s создано", customer.get("telegram_id"))
    return charged


async def autorenew_job(notifier, redis) -> int:
    return await run_autorenew(notifier, redis)
