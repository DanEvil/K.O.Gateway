"""Автопродление за 24 часа до конца подписки и досписание в grace-период.

Попытки:
- pre  — за 24 часа до expires_at (штатное окно);
- 6h   — через 6 часов после окончания подписки;
- 18h  — через 18 часов после окончания подписки;
- после 24 часов grace-периода попыток больше нет.

Каждая попытка фиксируется в customers.renew_charge_exp/at/payment_id,
поэтому повторный тик воркера не создаёт второй платёж. Если платёж уже
создан и ЮKassa вернула succeeded, доступ выдаётся напрямую (идемпотентно),
не дожидаясь вебхука.
"""

from __future__ import annotations

import logging
import time

from app.core import config

log = logging.getLogger(__name__)

GRACE_SECONDS = 24 * 60 * 60
RETRY_6H = 6 * 60 * 60
RETRY_18H = 18 * 60 * 60


def grace_slot(expires_at: int, now: int, charged_at: int = 0) -> str | None:
    """Вернуть слот попытки ('pre' | '6h' | '18h') или None, если рано/поздно."""
    if expires_at > now:
        return "pre"
    since_expiry = now - expires_at
    if since_expiry < RETRY_6H:
        return None
    if since_expiry < RETRY_18H:
        return "6h" if charged_at < expires_at + RETRY_6H else None
    if since_expiry <= GRACE_SECONDS:
        return "18h" if charged_at < expires_at + RETRY_18H else None
    return None


async def run_autorenew(notifier, redis, *, now: int | None = None) -> int:
    from app.db import database as dbmod
    from app.services import yookassa_service
    from app.services.payment_fulfillment import fulfill_payment

    now = int(now if now is not None else time.time())
    window = now + 24 * 60 * 60
    async with dbmod.conn() as db:
        rows = await (await db.execute(
            "SELECT * FROM customers WHERE auto_renew = 1 "
            "AND expires_at > ? AND expires_at <= ? "
            "AND (payment_method_id IS NOT NULL OR yookassa_payment_method_id IS NOT NULL) "
            "ORDER BY expires_at ASC LIMIT 200",
            (now - GRACE_SECONDS, window),
        )).fetchall()

    charged = 0
    for row in rows:
        customer = dict(row)
        telegram_id = int(customer.get("telegram_id") or 0)
        expires_at = int(customer.get("expires_at") or 0)
        charged_exp = int(customer.get("renew_charge_exp") or 0)
        charged_at = int(customer.get("renew_charge_at") or 0)
        existing_payment_id = customer.get("renew_charge_payment_id")

        slot = grace_slot(expires_at, now, charged_at)
        if slot is None:
            continue

        # Штатное окно: платёж за этот срок уже создан — ждём вебхук/6h-восстановление.
        if slot == "pre" and charged_exp == expires_at and existing_payment_id:
            continue

        # Grace: сначала проверяем уже созданный платёж, чтобы не списать дважды.
        if slot != "pre" and charged_exp == expires_at and existing_payment_id:
            try:
                remote = await yookassa_service.fetch_payment(str(existing_payment_id))
            except Exception as exc:
                log.warning("autorenew tg %s: не удалось проверить платёж %s: %s",
                            telegram_id, existing_payment_id, exc)
                remote = None
            status = (remote or {}).get("status")
            if status == "succeeded":
                try:
                    await fulfill_payment(str(existing_payment_id))
                except Exception as exc:
                    log.warning("autorenew tg %s: выдача по платежу %s не удалась: %s",
                                telegram_id, existing_payment_id, exc)
                    continue
                await dbmod.clear_renew_charge(telegram_id)
                charged += 1
                log.info("autorenew: tg %s продлён по платежу %s (grace)", telegram_id, existing_payment_id)
                continue
            if status in ("pending", "waiting_for_capture"):
                continue

        plan = await dbmod.get_plan(str(customer.get("plan_id") or ""))
        if not plan:
            log.warning("autorenew tg %s: тариф %s не найден", telegram_id, customer.get("plan_id"))
            continue
        try:
            result = await yookassa_service.maybe_auto_renew(customer, plan, now=now)
        except Exception as exc:
            log.warning("autorenew tg %s (%s): %s", telegram_id, slot, exc)
            if notifier is not None:
                await notifier.send_alert(
                    f"⚠️ Автопродление tg {telegram_id} не удалось ({slot}): {exc}"
                )
            continue
        if not result:
            continue

        payment = result.get("payment") or {}
        payment_id = payment.get("id")
        if payment_id:
            await dbmod.mark_renew_charge(telegram_id, expires_at, str(payment_id))

        if slot != "pre" and payment_id and payment.get("status") == "succeeded":
            try:
                await fulfill_payment(str(payment_id))
                await dbmod.clear_renew_charge(telegram_id)
            except Exception as exc:
                log.warning("autorenew tg %s: выдача по платежу %s не удалась: %s",
                            telegram_id, payment_id, exc)

        charged += 1
        if redis is not None:
            try:
                await redis.setex(
                    f"autorenew:{telegram_id}:{expires_at}", 7 * 86400, "1"
                )
            except Exception:
                pass
        log.info("autorenew: списание для tg %s создано (%s)", telegram_id, slot)
    return charged


async def autorenew_job(notifier, redis) -> int:
    return await run_autorenew(notifier, redis)
