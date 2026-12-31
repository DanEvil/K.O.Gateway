"""Subscription helpers, cache, and facade over the fulfillment implementation."""

import logging
from collections.abc import Awaitable, Callable

from redis.exceptions import RedisError

from app.core import config
from app.services.payment_fulfillment import fulfill_payment  # noqa: F401

SUBSCRIPTION_CACHE_TTL_SECONDS = 600
log = logging.getLogger(__name__)


def _build_vless_link(telegram_id: int) -> str:
    """Собрать vless:// ссылку из настроек (общий UUID, без xray API)."""
    from urllib.parse import quote, urlencode

    from app.core import config

    params = {
        "type": config.VLESS_PROTOCOL or "tcp",
        "security": config.VLESS_SECURITY or "none",
        "fp": config.VLESS_FINGERPRINT,
        "sni": config.VLESS_SNI,
        "flow": config.VLESS_FLOW,
    }
    if config.VLESS_SECURITY == "reality":
        params["pbk"] = config.VLESS_PUBLIC_KEY
        params["sid"] = config.VLESS_SHORT_ID
    if config.VLESS_PATH:
        params["path"] = config.VLESS_PATH
    if config.VLESS_HOST:
        params["host"] = config.VLESS_HOST
    query = urlencode({key: value for key, value in params.items() if value})
    label = quote(f"tg{telegram_id}")
    return (
        f"vless://{config.VLESS_UUID}@{config.VLESS_SERVER}:{config.VLESS_PORT}"
        f"?{query}#{label}"
    )


async def get_cached_subscription_text(
    redis_client,
    token: str,
    loader: Callable[[], Awaitable[str]],
    platform: str | None = None,
) -> str:
    """Return a cached subscription body or generate and cache it for ten minutes."""
    cache_key = f"sub:{token}:{platform}" if platform else f"sub:{token}"
    if redis_client is not None:
        try:
            cached = await redis_client.get(cache_key)
            if cached:
                return cached.decode("utf-8") if isinstance(cached, bytes) else cached
        except RedisError:
            log.warning("Subscription cache read failed for token")

    text = await loader()
    if redis_client is not None:
        try:
            await redis_client.set(cache_key, text, ex=SUBSCRIPTION_CACHE_TTL_SECONDS)
        except RedisError:
            log.warning("Subscription cache write failed for token")
    return text


async def grant_access(*args, **kwargs):
    raise RuntimeError(
        "Legacy bot grant_access removed: выдача доступа выполняется через веб-пайплайн"
    )


async def ensure_customer_profiles(customer: dict, *, raise_on_error: bool = False,
                                   plan: dict | None = None) -> dict:
    """Ленивый провижининг профилей клиента при первом запросе подписки / открытии Mini App.

    Старые клиенты имеют только аккаунт WDTT. Если профиля на VLESS
    ещё нет — создаём его сейчас, на наименее загруженном сервере, и ни в коем
    случае не меняем expires_at (срок подписки) и платёжные данные.
    При `raise_on_error=True` ошибка создания аккаунта WDTT пробрасывается
    (нужно выдаче после оплаты, чтобы платёж не закрылся без доступа).
    """
    from app.core import config
    from app.db.database import (
        get_customer,
        set_customer_profiles,
        upsert_customer,
    )

    telegram_id = int(customer.get("telegram_id") or 0)
    if not telegram_id:
        return customer

    vless_profile = (customer.get("vless_profile") or "").strip()

    if not vless_profile and config.VLESS_ENABLED and config.VLESS_SERVER and config.VLESS_UUID:
        try:
            vless_profile = _build_vless_link(telegram_id)
        except Exception:
            log.warning("lazy VLESS link build failed for tg %s", telegram_id, exc_info=True)

    if vless_profile != (customer.get("vless_profile") or "").strip():
        await set_customer_profiles(
            telegram_id,
            vless_profile=vless_profile or None,
        )

    # Если у старого клиента нет аккаунта на панели вообще — заводим на
    # наименее загруженном сервере с ТЕМ ЖЕ expires_at из БД.
    if not (customer.get("wdtt_password") or "").strip():
        try:
            from server_select import pick_least_loaded_server_id
            from bot import get_client
            from app.db.database import conn

            server_id = customer.get("server_id")
            if not server_id and customer.get("is_vip"):
                async with conn() as db:
                    row = await (await db.execute(
                        "SELECT id FROM servers WHERE is_vip_only = 1 "
                        "ORDER BY bandwidth_percent ASC, id ASC LIMIT 1"
                    )).fetchone()
                server_id = row["id"] if row else None
            if not server_id:
                server_id = await pick_least_loaded_server_id()
            if server_id:
                client = await get_client(server_id)
                if plan is None:
                    try:
                        from app.db.database import get_plan
                        from plans import ALL_PLANS_BY_ID

                        plan_id = str(customer.get("plan_id") or "")
                        plan = (
                            await get_plan(plan_id)
                            or ALL_PLANS_BY_ID.get(plan_id)
                            or {}
                        )
                    except Exception:
                        plan = {}
                from app.services.panel_devices import device_limit_for

                pwd = await client.add_user(
                    comment=f"tg{telegram_id}",
                    expires_at=int(customer.get("expires_at") or 0),
                    total_gb=int((plan or {}).get("traffic_gb") or 0),
                    max_devices=device_limit_for(customer, (plan or {}).get("max_devices") or 3),
                )
                if not pwd:
                    raise RuntimeError("WDTT: панель не вернула пароль пользователя")
                await upsert_customer(
                    telegram_id, pwd, int(customer.get("expires_at") or 0),
                    customer.get("plan_id"), int(server_id),
                )
        except Exception:
            log.warning("lazy WDTT account provisioning failed for tg %s", telegram_id, exc_info=True)
            if raise_on_error:
                raise

    updated = await get_customer(telegram_id) or customer
    if config.BS_ENTRY_ENABLED or config.RU_EXIT_ENABLED:
        try:
            from app.services.ru_node_sync import ensure_personal_uuid, schedule_sync

            personal_uuid = await ensure_personal_uuid(telegram_id)
            if personal_uuid:
                updated["vless_uuid"] = personal_uuid
            schedule_sync()
        except Exception:
            log.debug("ru-sync: личный UUID не выдан", exc_info=True)
    try:
        from app.services.aivpn import schedule_aivpn_provisioning

        schedule_aivpn_provisioning(updated)
    except Exception:
        log.debug("aivpn: планировщик выпуска не запустился", exc_info=True)
    return updated


# ---------------------------------------------------------------------------
# Anti-trial farming, пауза и обещанный платёж (Этап 2)
# ---------------------------------------------------------------------------

TRIAL_LOCK_SECONDS = config.TRIAL_LOCK_DAYS * 24 * 60 * 60
PAUSE_MAX_SECONDS = config.PAUSE_MAX_DAYS * 24 * 60 * 60
PAUSE_COOLDOWN_SECONDS = config.PAUSE_COOLDOWN_DAYS * 24 * 60 * 60
PROMISE_SECONDS = config.PROMISE_PAYMENT_HOURS * 60 * 60


def _trial_hash(headers, client_ip: str | None) -> str:
    """Хэш устройства для анти-триал-фарминга: IP-подсеть + User-Agent."""
    import hashlib

    from app.services.device_limiter import _ip_subnet

    lower = {str(key).lower(): value for key, value in (headers or {}).items()}
    user_agent = (lower.get("user-agent") or "").strip()
    raw = f"{_ip_subnet(client_ip)}|{user_agent}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


async def is_trial_locked(redis, headers, client_ip: str | None) -> bool:
    if redis is None:
        return False
    try:
        return bool(await redis.exists(f"trial_lock:{_trial_hash(headers, client_ip)}"))
    except RedisError:
        return False


async def lock_trial(redis, headers, client_ip: str | None) -> None:
    if redis is None:
        return
    try:
        await redis.setex(
            f"trial_lock:{_trial_hash(headers, client_ip)}", TRIAL_LOCK_SECONDS, "1"
        )
    except RedisError:
        log.warning("trial lock write failed")


async def claim_trial(
    redis,
    telegram_id: int,
    headers,
    client_ip: str | None,
    trial_plan: dict,
    *,
    now: int | None = None,
) -> dict:
    """Выдать триал: только новому пользователю и один раз на устройство."""
    import time as _time

    from app.db.database import count_paid_payments, get_customer, update_customer_fields

    now = int(now if now is not None else _time.time())
    if await count_paid_payments(telegram_id) > 0:
        raise ValueError("Триал доступен только новым пользователям")
    if await is_trial_locked(redis, headers, client_ip):
        raise ValueError("Триал уже использован на этом устройстве")
    customer = await get_customer(telegram_id) or {}
    current = int(customer.get("expires_at") or 0)
    days = int(trial_plan.get("days") or 3)
    new_expires = max(current, now) + days * 24 * 60 * 60
    await update_customer_fields(
        telegram_id,
        expires_at=new_expires,
        plan_id=trial_plan.get("id"),
        is_paused=False,
        paused_at=0,
    )
    await lock_trial(redis, headers, client_ip)
    return {
        "expires_at": new_expires,
        "days": days,
        "max_devices": int(trial_plan.get("max_devices") or 3),
    }


async def pause_subscription(redis, telegram_id: int, *, now: int | None = None) -> dict:
    """Заморозить подписку (не чаще 1 раза в 30 дней, максимум 14 дней)."""
    import time as _time

    from app.db.database import get_customer, update_customer_fields

    now = int(now if now is not None else _time.time())
    customer = await get_customer(telegram_id)
    if not customer:
        raise ValueError("Пользователь не найден")
    if customer.get("is_paused"):
        raise ValueError("Подписка уже на паузе")
    expires_at = int(customer.get("expires_at") or 0)
    if expires_at <= now:
        raise ValueError("Подписка неактивна — пауза недоступна")
    cooldown_key = f"pause_used:{telegram_id}"
    try:
        if redis is not None and await redis.get(cooldown_key):
            raise ValueError("Пауза доступна не чаще одного раза в 30 дней")
    except RedisError:
        pass

    remaining = min(expires_at - now, PAUSE_MAX_SECONDS)
    await update_customer_fields(
        telegram_id, is_paused=True, paused_at=now, expires_at=now
    )
    if redis is not None:
        try:
            await redis.setex(f"pause_remaining:{telegram_id}", 90 * 24 * 60 * 60, str(remaining))
            await redis.setex(cooldown_key, PAUSE_COOLDOWN_SECONDS, "1")
        except RedisError:
            log.warning("pause state write failed for tg %s", telegram_id)
    try:
        from app.services.ru_node_sync import schedule_sync

        schedule_sync(delay=1.0)
    except Exception:
        log.debug("ru-sync: пауза не поставлена в очередь", exc_info=True)
    return {
        "paused_at": now,
        "remaining_seconds": remaining,
        "max_pause_days": config.PAUSE_MAX_DAYS,
    }


async def resume_subscription(redis, telegram_id: int, *, now: int | None = None) -> dict:
    """Снять паузу и вернуть оставшиеся дни (не больше 14)."""
    import time as _time

    from app.db.database import get_customer, update_customer_fields

    now = int(now if now is not None else _time.time())
    customer = await get_customer(telegram_id)
    if not customer:
        raise ValueError("Пользователь не найден")
    if not customer.get("is_paused"):
        raise ValueError("Подписка не на паузе")
    remaining = 0
    if redis is not None:
        try:
            raw = await redis.get(f"pause_remaining:{telegram_id}")
            remaining = int(raw or 0)
        except (RedisError, TypeError, ValueError):
            remaining = 0
    remaining = max(0, min(remaining, PAUSE_MAX_SECONDS))
    new_expires = now + remaining
    await update_customer_fields(
        telegram_id, is_paused=False, paused_at=0, expires_at=new_expires
    )
    if redis is not None:
        try:
            await redis.delete(f"pause_remaining:{telegram_id}")
        except RedisError:
            pass
    try:
        from app.services.ru_node_sync import schedule_sync

        schedule_sync(delay=1.0)
    except Exception:
        log.debug("ru-sync: возврат из паузы не поставлен в очередь", exc_info=True)
    return {"expires_at": new_expires, "remaining_seconds": remaining}


async def grant_promise_payment(redis, telegram_id: int, *, now: int | None = None) -> dict:
    """Обещанный платёж: +2 часа доступа для ранее плативших при истёкшей подписке."""
    import time as _time

    from app.db.database import count_paid_payments, get_customer, update_customer_fields

    now = int(now if now is not None else _time.time())
    customer = await get_customer(telegram_id)
    if not customer:
        raise ValueError("Пользователь не найден")
    if int(customer.get("expires_at") or 0) > now:
        raise ValueError("Подписка ещё активна — обещанный платёж не нужен")
    if await count_paid_payments(telegram_id) <= 0:
        raise ValueError("Обещанный платёж доступен только платившим пользователям")
    key = f"promise:{telegram_id}"
    if redis is not None:
        try:
            if await redis.get(key):
                raise ValueError("Обещанный платёж уже использован за последние 24 часа")
        except RedisError:
            pass
    new_expires = now + PROMISE_SECONDS
    await update_customer_fields(
        telegram_id, last_promise_at=now, expires_at=new_expires, is_paused=False
    )
    if redis is not None:
        try:
            await redis.setex(key, 24 * 60 * 60, "1")
        except RedisError:
            pass
    return {"expires_at": new_expires, "hours": config.PROMISE_PAYMENT_HOURS}
