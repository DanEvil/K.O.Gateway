"""Subscription helpers, cache, and facade over the fulfillment implementation."""

import logging
from collections.abc import Awaitable, Callable

from redis.exceptions import RedisError

SUBSCRIPTION_CACHE_TTL_SECONDS = 600
log = logging.getLogger(__name__)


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


async def fulfill_payment(payment_id: str) -> None:
    from app.bot.handlers.user import fulfill_payment as fulfill

    await fulfill(payment_id)


async def grant_access(*args, **kwargs):
    from app.bot.handlers.user import grant_access as grant

    return await grant(*args, **kwargs)


async def ensure_customer_profiles(customer: dict) -> dict:
    """Ленивый провижининг профилей клиента при первом запросе подписки / открытии Mini App.

    Старые клиенты имеют только аккаунт WDTT. Если профиля на VLESS или OpenFlux
    ещё нет — создаём его сейчас, на наименее загруженном сервере, и ни в коем
    случае не меняем expires_at (срок подписки) и платёжные данные.
    """
    import config
    from app.db.database import (
        get_customer,
        set_customer_profiles,
        upsert_customer,
    )

    telegram_id = int(customer.get("telegram_id") or 0)
    if not telegram_id:
        return customer

    vless_profile = (customer.get("vless_profile") or "").strip()
    openflux_profile = (customer.get("openflux_profile") or "").strip()

    if not vless_profile and config.VLESS_ENABLED and config.VLESS_PER_USER:
        try:
            from app.bot.handlers import user as bot_user
            uuid_value = await bot_user._ensure_vless_user(telegram_id)
            if uuid_value:
                url = bot_user._build_vless_url(vless_uuid=uuid_value)
                if url:
                    vless_profile = url
        except Exception:
            log.warning("lazy VLESS provisioning failed for tg %s", telegram_id, exc_info=True)

    if not openflux_profile and config.OPENFLUX_BASE_LINK:
        try:
            from link_converter import personalize_link
            openflux_profile = personalize_link(
                config.OPENFLUX_BASE_LINK, name=f"tg{telegram_id}"
            )
        except Exception:
            log.warning("lazy OpenFlux provisioning failed for tg %s", telegram_id, exc_info=True)

    if vless_profile != (customer.get("vless_profile") or "").strip() or \
       openflux_profile != (customer.get("openflux_profile") or "").strip():
        await set_customer_profiles(
            telegram_id,
            vless_profile=vless_profile or None,
            openflux_profile=openflux_profile or None,
        )

    # Если у старого клиента нет аккаунта на панели вообще — заводим на
    # наименее загруженном сервере с ТЕМ ЖЕ expires_at из БД.
    if not (customer.get("wdtt_password") or "").strip():
        try:
            from server_select import pick_least_loaded_server_id
            from app.bot.handlers.user import get_client
            server_id = customer.get("server_id") or await pick_least_loaded_server_id()
            if server_id:
                client = await get_client(server_id)
                pwd = await client.add_user(
                    comment=f"tg{telegram_id}",
                    expires_at=int(customer.get("expires_at") or 0),
                )
                await upsert_customer(
                    telegram_id, pwd, int(customer.get("expires_at") or 0),
                    customer.get("plan_id"), int(server_id),
                )
        except Exception:
            log.warning("lazy WDTT account provisioning failed for tg %s", telegram_id, exc_info=True)

    return await get_customer(telegram_id) or customer
