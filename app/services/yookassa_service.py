"""Платежи ЮKassa через REST API (https://yookassa.ru/developers/api).

Вместо синхронного SDK используем httpx: нативная асинхронность (не блокирует
event loop бота) и меньше зависимостей. Аутентификация — Basic
(shopId:secretKey), каждый изменяющий запрос требует заголовок
Idempotence-Key.
"""
import json
import logging
from datetime import datetime
from uuid import uuid4

import httpx

from app.core import config
from config import RETURN_URL, YOOKASSA_SECRET_KEY, YOOKASSA_SHOP_ID

log = logging.getLogger(__name__)

# Состояние магазина по рекуррентным платежам. None = неизвестно, True/False — известно.
# ЮKassa отвечает 403 "This store can't make recurring payments", если магазин
# не включил рекурренты — тогда карта не сохраняется и автопродление невозможно.
_recurring_supported: bool | None = None


def recurring_supported() -> bool | None:
    """Поддерживает ли магазин рекуррентные платежи (None — ещё не проверяли)."""
    return _recurring_supported


def _set_recurring_supported(value: bool) -> None:
    global _recurring_supported
    if _recurring_supported != value:
        _recurring_supported = value
        log.info("ЮKassa: рекуррентные платежи %s",
                 "поддерживаются" if value else "не поддерживаются магазином")


async def probe_recurring_support() -> bool | None:
    """Проверяет поддержку рекуррентных платежей магазином ЮKassa.

    Если магазин их не поддерживает — API отвечает 403 и платёж НЕ создаётся
    (никакого мусора в ЛК). Если поддерживает — создаём тестовый платёж на 1 ₽
    и сразу отменяем его.
    """
    global _recurring_supported
    if _recurring_supported is not None:
        return _recurring_supported
    payload = {
        "amount": {"value": "1.00", "currency": "RUB"},
        "confirmation": {"type": "redirect", "return_url": RETURN_URL},
        "capture": True,
        "description": "K.O. Gateway — проверка автопродления",
        "metadata": {"telegram_id": "0", "plan_id": "recurring_probe"},
        "save_payment_method": True,
    }
    http = await get_http_client()
    try:
        r = await _guarded(http.post, 
            f"{API_URL}/payments",
            json=payload,
            headers={"Idempotence-Key": str(uuid4())},
        )
    except Exception as e:
        log.warning("ЮKassa: не удалось проверить рекуррентные платежи: %s", e)
        return None
    if r.status_code == 403 and "recurring" in (r.text or "").lower():
        _set_recurring_supported(False)
        return False
    if r.status_code < 400:
        _set_recurring_supported(True)
        # гасим тестовый платёж, чтобы не оставлять мусор в ЛК
        try:
            pid = (r.json() or {}).get("id")
            if pid:
                await http.post(f"{API_URL}/payments/{pid}/cancel", json={})
        except Exception:
            log.warning("ЮKassa: не удалось отменить тестовый платёж проверки", exc_info=True)
        return True
    log.warning("ЮKassa: проверка рекуррентов вернула HTTP %s", r.status_code)
    return None

API_URL = "https://api.yookassa.ru/v3"

# Предохранитель (Redis) — настраивается из lifespan через configure_circuit_breaker().
_breaker = None


def configure_circuit_breaker(redis_client) -> None:
    global _breaker
    from app.core.circuit_breaker import get_breaker

    _breaker = get_breaker(
        redis_client,
        "yookassa",
        failure_threshold=5,
        open_seconds=120,
        timeout_seconds=30.0,
    )


async def _guarded(func, *args, **kwargs):
    if _breaker is not None:
        return await _breaker.call(func, *args, **kwargs)
    return await func(*args, **kwargs)

# Общий HTTP-клиент (пул соединений) — создаётся один раз, переиспользуется
_http_client: httpx.AsyncClient | None = None


async def get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            auth=(YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY),
            timeout=httpx.Timeout(30.0),
        )
    return _http_client


async def close_http_client() -> None:
    global _http_client
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None


def _iso_to_ts(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(value).timestamp())
    except ValueError:
        return None


async def create_payment(plan: dict, telegram_id: int, save_payment_method: bool = True,
                        return_url: str | None = None,
                        promo_code: str | None = None,
                        receipt_email: str | None = None) -> dict:
    """Создаёт платёж с автоподтверждением (capture=True).

    save_payment_method=True — просим ЮKassa сохранить способ оплаты (для автопродления).
    return_url — куда вернуть пользователя после оплаты (по умолчанию RETURN_URL).
    promo_code — промокод: скидка уменьшает сумму, bonus_days уходит в metadata.
    receipt_email — email для чека 54-ФЗ (если YOOKASSA_SEND_RECEIPT=true).
    Возвращает dict: {"id": ..., "status": ..., "url": ссылка на оплату}.
    """
    base_price = float(plan["price"])
    discount_percent = 0
    bonus_days = 0
    applied_promo = ""
    if promo_code:
        from app.db.database import redeem_promocode

        promo = await redeem_promocode(promo_code)
        discount_percent = int(promo.get("discount_percent") or 0)
        bonus_days = int(promo.get("bonus_days") or 0)
        applied_promo = str(promo.get("code") or promo_code).upper()
    price = base_price * (100 - discount_percent) / 100.0
    amount = f"{price:.2f}"
    metadata = {
        "telegram_id": str(telegram_id),
        "plan_id": str(plan["id"]),
    }
    if applied_promo:
        metadata["promo_code"] = applied_promo
        metadata["discount_percent"] = str(discount_percent)
        if bonus_days:
            metadata["bonus_days"] = str(bonus_days)
    payload = {
        "amount": {"value": amount, "currency": "RUB"},
        "confirmation": {"type": "redirect", "return_url": return_url or RETURN_URL},
        "capture": True,
        "description": f"WDTT — {plan['name']} ({plan['days']} дн.)",
        "metadata": metadata,
    }
    if config.YOOKASSA_SEND_RECEIPT:
        email = (receipt_email or "").strip()
        if email:
            payload["receipt"] = {
                "customer": {"email": email},
                "items": [
                    {
                        "description": f"Подписка {plan['name']} ({plan['days']} дн.)",
                        "quantity": "1.00",
                        "amount": {"value": amount, "currency": "RUB"},
                        "vat_code": config.YOOKASSA_VAT_CODE,
                        "payment_subject": "service",
                        "payment_mode": "full_payment",
                    }
                ],
            }
        else:
            log.warning("ЮKassa: YOOKASSA_SEND_RECEIPT=true, но email покупателя не задан")
    if save_payment_method:
        # ЮKassa больше не принимает save_payment_method="allowed".
        # Сохранение карты требует разрешения рекуррентных платежей у магазина;
        # если их нет — API отвечает 403, и платёж повторяется без сохранения карты.
        payload["save_payment_method"] = True
    # Для соблюдения 54-ФЗ (выдача чека) раскомментируйте и заполните receipt:
    # "receipt": {"customer": {"email": "user@example.com"}, "items": [{...}]}
    # Подробнее: https://yookassa.ru/developers/using-api/receipts
    http = await get_http_client()
    r = await _guarded(http.post, 
        f"{API_URL}/payments",
        json=payload,
        headers={"Idempotence-Key": str(uuid4())},
    )
    if r.status_code == 403 and save_payment_method and "recurring" in (r.text or "").lower():
        # магазин не поддерживает рекуррентные платежи — платим без сохранения карты
        _set_recurring_supported(False)
        log.warning(
            "ЮKassa: магазин не поддерживает рекуррентные платежи (403), "
            "платёж создаётся без сохранения карты — автопродление недоступно"
        )
        payload.pop("save_payment_method", None)
        r = await _guarded(http.post, 
            f"{API_URL}/payments",
            json=payload,
            headers={"Idempotence-Key": str(uuid4())},
        )
    elif r.status_code < 400 and save_payment_method:
        # магазин принял save_payment_method — рекурренты работают
        _set_recurring_supported(True)
    if r.status_code >= 400:
        # ЮKassa возвращает описание ошибки в JSON: description + parameterViolations
        try:
            body = r.json()
            err = body.get("description") or r.text[:300]
            if body.get("parameter"):
                err += f" (parameter={body['parameter']})"
            viol = body.get("parameterViolations")
            if viol:
                err += " " + json.dumps(viol, ensure_ascii=False)[:300]
        except ValueError:
            err = r.text[:300]
        raise RuntimeError(f"ЮKassa: не удалось создать платёж (HTTP {r.status_code}): {err}")
    p = r.json()
    url = ((p.get("confirmation") or {}).get("confirmation_url"))
    log.info("Создан платёж %s (тариф %s, %s ₽, tg %s)", p.get("id"), plan["id"], amount, telegram_id)
    return {"id": p.get("id"), "status": p.get("status"), "url": url}


async def fetch_payment(payment_id: str) -> dict | None:
    """Актуальное состояние платежа: {"id", "status", "paid_at", "amount", "metadata"}."""
    http = await get_http_client()
    r = await _guarded(http.get, f"{API_URL}/payments/{payment_id}")
    if r.status_code == 404:
        return None
    if r.status_code >= 400:
        raise RuntimeError(f"ЮKassa: HTTP {r.status_code} при получении платежа {payment_id}")
    p = r.json()
    amount = ((p.get("amount") or {}).get("value"))
    paid_at = p.get("captured_at") or p.get("paid_at")
    return {
        "id": p.get("id"),
        "status": p.get("status"),
        "paid_at": _iso_to_ts(p.get("captured_at") or p.get("paid_at")),
        "amount": amount,
        "metadata": dict(p.get("metadata") or {}),
        "payment_method_id": p.get("payment_method_id"),
        "confirmation_url": (p.get("confirmation") or {}).get("confirmation_url"),
    }


async def charge_saved_method(telegram_id: int, amount_rub: float, description: str,
                              plan_id: str = "month",
                              idempotency_key: str | None = None,
                              payment_method_id: str | None = None) -> dict:
    """Безакцептное списание с сохранённого способа оплаты (автопродление).

    Использует payment_method_id, сохранённый при первой оплате. Без страницы
    подтверждения — capture=True. Возвращает {"id", "status"}.

    idempotency_key — стабильный ключ идемпотентности: при повторе запроса
    ЮKassa вернёт тот же платёж, а не спишет деньги второй раз.
    payment_method_id — явный способ оплаты (иначе берётся из БД).
    """
    from db import get_customer
    pm_id = payment_method_id
    if not pm_id:
        customer = await get_customer(telegram_id)
        pm_id = (customer or {}).get("payment_method_id")
    if not pm_id:
        raise RuntimeError("нет сохранённого способа оплаты — оплатите картой хотя бы раз")
    payload = {
        "amount": {"value": f"{float(amount_rub):.2f}", "currency": "RUB"},
        "capture": True,
        "description": description,
        "payment_method_id": pm_id,
        "metadata": {"telegram_id": str(telegram_id), "plan_id": plan_id, "auto": "1"},
    }
    http = await get_http_client()
    r = await _guarded(http.post, 
        f"{API_URL}/payments",
        json=payload,
        headers={"Idempotence-Key": idempotency_key or str(uuid4())},
    )
    if r.status_code >= 400:
        try:
            err = r.json().get("description") or r.text[:300]
        except ValueError:
            err = r.text[:300]
        raise RuntimeError(f"ЮKassa: не удалось списать с сохранённой карты (HTTP {r.status_code}): {err}")
    p = r.json()
    log.info("Автосписание %s ₽ с сохранённой карты (tg %s): платёж %s, статус %s",
             amount_rub, telegram_id, p.get("id"), p.get("status"))
    return {"id": p.get("id"), "status": p.get("status")}


# ---------------------------------------------------------------------------
# Автопродление и резервный крипто-шлюз (Этап 2)
# ---------------------------------------------------------------------------

CRYPTOBOT_API = "https://pay.crypt.bot/api"
HELEKET_API = "https://api.heleket.com/v1/payment"


async def maybe_auto_renew(
    customer: dict,
    plan: dict,
    *,
    now: int | None = None,
    window_hours: int = 24,
    grace_hours: int = 24,
) -> dict | None:
    """Списать с сохранённой карты в окне автопродления.

    Штатное окно — 24 часа до конца подписки. После окончания остаётся
    grace-период (24 часа), в котором воркер делает две попытки: через 6 и
    через 18 часов. Для grace-попыток ключ идемпотентности включает слот,
    чтобы отменённый платёж можно было пересоздать, а успешный — нет.
    """
    import time as _time

    if not customer or not plan:
        return None
    if not int(customer.get("auto_renew") or 0):
        return None
    now = int(now if now is not None else _time.time())
    expires_at = int(customer.get("expires_at") or 0)
    if expires_at <= 0:
        return None
    if expires_at - now > window_hours * 60 * 60:
        return None
    if expires_at <= now:
        if now - expires_at > grace_hours * 60 * 60:
            return None
        slot = "6h" if now - expires_at < 12 * 60 * 60 else "18h"
    else:
        slot = "pre"
    pm_id = customer.get("payment_method_id") or customer.get("yookassa_payment_method_id")
    if not pm_id:
        log.warning("autorenew tg %s: нет сохранённого способа оплаты", customer.get("telegram_id"))
        return None
    telegram_id = int(customer["telegram_id"])
    base_key = f"renew:{telegram_id}:{expires_at}"
    idempotency_key = base_key if slot == "pre" else f"{base_key}:{slot}"
    result = await charge_saved_method(
        telegram_id,
        float(plan["price"]),
        f"Автопродление — {plan['name']} ({plan['days']} дн.)",
        plan_id=str(plan["id"]),
        idempotency_key=idempotency_key,
        payment_method_id=pm_id,
    )
    return {"payment": result, "idempotency_key": idempotency_key, "slot": slot}


async def create_crypto_invoice(
    amount_rub: float,
    description: str,
    *,
    telegram_id: int,
    plan_id: str,
    amount_crypto: str | None = None,
    currency: str = "RUB",
) -> dict | None:
    """Создать счёт в резервном крипто-шлюзе (CryptoBot / Heleket).

    Возвращает {"provider", "id", "url"} или None, если шлюз не настроен.
    """
    provider = config.CRYPTO_PROVIDER
    payload_base = f"{telegram_id}:{plan_id}"
    if provider == "cryptobot":
        if not config.CRYPTOBOT_TOKEN:
            return None
        body = {
            "asset": "USDT",
            "amount": str(amount_crypto or amount_rub),
            "description": description,
            "payload": payload_base,
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            response = await client.post(
                f"{CRYPTOBOT_API}/createInvoice",
                json=body,
                headers={"Crypto-Pay-API-Token": config.CRYPTOBOT_TOKEN},
            )
        if response.status_code >= 400:
            raise RuntimeError(f"CryptoBot: HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        result = data.get("result") or {}
        return {
            "provider": "cryptobot",
            "id": result.get("invoice_id"),
            "url": result.get("bot_invoice_url") or result.get("mini_app_invoice_url"),
        }

    if provider == "heleket":
        if not (config.HELEKET_MERCHANT_ID and config.HELEKET_API_KEY):
            return None
        body = {
            "amount": f"{float(amount_rub):.2f}",
            "currency": currency,
            "order_id": payload_base,
            "description": description,
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            response = await client.post(
                HELEKET_API,
                json=body,
                headers={
                    "merchant": config.HELEKET_MERCHANT_ID,
                    "payment": config.HELEKET_API_KEY,
                },
            )
        if response.status_code >= 400:
            raise RuntimeError(f"Heleket: HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        result = data.get("result") or {}
        return {
            "provider": "heleket",
            "id": result.get("uuid") or result.get("id"),
            "url": result.get("url") or result.get("pay_url"),
        }

    return None
