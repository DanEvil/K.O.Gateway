"""Идемпотентная выдача доступа после успешной оплаты ЮKassa.

Порядок:
1. платёж перепроверяется через API (уведомлению не доверяем);
2. `start_fulfillment` атомарно фиксирует target_expires — повторный вебхук
   или рестарт не добавят дни второй раз;
3. обновляются customers/панель WDTT;
4. платёж помечается `fulfilled`, начисляется реферальный бонус.
"""

from __future__ import annotations

import logging
import time
from typing import Any

log = logging.getLogger(__name__)


async def _plan(plan_id: str) -> dict:
    from app.db.database import get_plan
    from plans import ALL_PLANS_BY_ID

    return await get_plan(plan_id) or ALL_PLANS_BY_ID.get(plan_id) or {
        "id": plan_id or "month", "name": "Подписка", "days": 30, "price": 0, "max_devices": 3,
    }


async def _update_panel(customer: dict, expires_at: int, max_devices: int | None = None,
                        total_gb: int | None = None) -> None:
    """Best-effort обновление срока в панели WDTT (не блокирует выдачу).

    Панель пересобирает запись целиком из запроса, поэтому лимит трафика и
    VK-хеши обязательно переносим из текущей записи — иначе update обнулит их.
    `max_devices=None` — лимит устройств не меняем (берём текущий из панели).
    Если ключ потерян в панели (панель сброшена) — создаём новый и сохраняем в БД.
    """
    try:
        from app.db.database import update_customer_fields
        from bot import get_client

        telegram_id = int(customer.get("telegram_id") or 0)
        server_id = customer.get("server_id")
        password = (customer.get("wdtt_password") or "").strip()
        if not server_id or not password:
            return
        client = await get_client(int(server_id))
        try:
            info = await client.get_user_info(password)
            # Новый ключ без явного лимита выпускаем на дефолт панели (3).
            limit = int(max_devices) if max_devices is not None else 3
            if info is None:
                # Ключ потерян в панели: выпускаем новый, чтобы клиент не
                # остался без доступа после оплаты.
                new_password = await client.add_user(
                    comment=f"tg{telegram_id}",
                    expires_at=int(expires_at),
                    total_gb=int(total_gb or 0),
                    max_devices=limit,
                )
                if new_password:
                    await update_customer_fields(telegram_id, wdtt_password=new_password)
                    try:
                        from bot import _ensure_vk_hash

                        await _ensure_vk_hash(client, new_password, server_id=int(server_id))
                    except Exception:
                        log.warning("fulfillment: VK-хеши не созданы для tg %s", telegram_id)
                return
            if max_devices is None:
                limit = int(info.get("max_devices") or 3)
            await client.update_user(
                old_password=password,
                expires_at=int(expires_at),
                total_gb=int(info.get("total_gb") or 0),
                max_devices=int(limit),
                vk_hash=str(info.get("vk_hash") or ""),
            )
        finally:
            close = getattr(client, "close", None)
            if close:
                await close()
    except Exception as exc:
        log.warning("fulfillment: панель не обновлена для tg %s: %s", customer.get("telegram_id"), exc)


async def _reward_referrer(telegram_id: int) -> None:
    from app.core import config
    from app.db.database import (
        claim_referral_reward,
        get_customer,
        mark_referral_rewarded,
        update_customer_fields,
    )

    referrer_id = await claim_referral_reward(telegram_id)
    if not referrer_id:
        return
    referrer = await get_customer(int(referrer_id))
    if not referrer:
        return
    bonus_seconds = int(config.REFERRAL_REWARD_DAYS) * 86400
    if bonus_seconds <= 0:
        await mark_referral_rewarded(telegram_id)
        return
    new_expires = max(int(referrer.get("expires_at") or 0), int(time.time())) + bonus_seconds
    await update_customer_fields(int(referrer_id), expires_at=new_expires)
    await mark_referral_rewarded(telegram_id)
    # Панель: продлеваем ключ пригласившего (иначе бонус виден только в БД).
    # Лимит устройств не трогаем — панель отдаёт текущий из своей записи.
    await _update_panel(referrer, new_expires)


async def fulfill_payment(payment_id: str) -> dict[str, Any]:
    """Выдать доступ по платежу. Идемпотентно по payment_id."""
    from app.db.database import (
        finish_fulfillment,
        get_customer,
        get_fulfillment,
        get_payment,
        set_payment_status,
        start_fulfillment,
        update_customer_fields,
    )
    from app.services import yookassa_service

    payment = await get_payment(payment_id)
    if payment and (payment.get("status") or "") == "fulfilled":
        return {"payment_id": payment_id, "status": "already_fulfilled"}

    remote = await yookassa_service.fetch_payment(payment_id)
    if not remote:
        raise RuntimeError(f"ЮKassa: платёж {payment_id} не найден")
    if remote.get("status") != "succeeded":
        await set_payment_status(payment_id, str(remote.get("status") or "pending"))
        return {"payment_id": payment_id, "status": remote.get("status")}

    metadata = remote.get("metadata") or {}
    telegram_id = int(metadata.get("telegram_id") or (payment or {}).get("telegram_id") or 0)
    if not telegram_id:
        raise RuntimeError(f"ЮKassa: в платеже {payment_id} нет telegram_id")
    plan_id = str(metadata.get("plan_id") or (payment or {}).get("plan_id") or "month")
    plan = await _plan(plan_id)
    bonus_days = int(metadata.get("bonus_days") or 0)

    now = int(time.time())
    customer = await get_customer(telegram_id)
    if not customer:
        # Первая покупка: клиента в БД ещё нет. Заводим строку с нулевым
        # сроком (target ниже = now + дни тарифа); ensure_customer_profiles
        # далее создаст аккаунт в панели (lazy provisioning) с этим сроком.
        from app.db.database import upsert_customer
        from server_select import pick_least_loaded_server_id

        server_id = await pick_least_loaded_server_id()
        await upsert_customer(
            telegram_id, "", 0, plan_id, int(server_id) if server_id else None
        )
        customer = await get_customer(telegram_id)
    if not customer:
        raise RuntimeError(f"Клиент tg {telegram_id} не найден")

    base = max(int(customer.get("expires_at") or 0), now)
    target = base + (int(plan.get("days") or 30) + bonus_days) * 86400

    record = await start_fulfillment(payment_id, telegram_id, plan_id, target)
    if record is None:
        raise RuntimeError(f"Не удалось зарезервировать выдачу {payment_id}")
    if record.get("status") == "applied":
        await set_payment_status(payment_id, "fulfilled")
        return {"payment_id": payment_id, "status": "already_applied"}
    target = int(record.get("target_expires") or target)

    await update_customer_fields(
        telegram_id,
        expires_at=target,
        plan_id=plan_id,
        is_paused=False,
        paused_at=0,
    )
    # Ленивый провижининг панели: если у клиента ещё нет аккаунта WDTT
    # (первая покупка), ensure_customer_profiles создаст его с target-сроком.
    from app.services.subscription import ensure_customer_profiles

    customer = await ensure_customer_profiles(await get_customer(telegram_id) or customer)
    await _update_panel(customer, target, int(plan.get("max_devices") or 3))
    await finish_fulfillment(payment_id, True)
    await set_payment_status(
        payment_id, "fulfilled", paid_at=int(remote.get("paid_at") or now)
    )
    await _reward_referrer(telegram_id)
    log.info("fulfillment: tg %s, план %s, до %s", telegram_id, plan_id, target)
    return {"payment_id": payment_id, "status": "fulfilled", "expires_at": target}
