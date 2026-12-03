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
