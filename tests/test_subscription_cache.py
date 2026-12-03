import pytest

from app.services.subscription import (
    SUBSCRIPTION_CACHE_TTL_SECONDS,
    get_cached_subscription_text,
)


@pytest.mark.asyncio
async def test_subscription_text_cache_uses_sub_key_and_ten_minute_ttl():
    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.ttls = {}

        async def get(self, key):
            return self.values.get(key)

        async def set(self, key, value, ex):
            self.values[key] = value
            self.ttls[key] = ex

    redis = FakeRedis()
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return "vless://subscription"

    assert await get_cached_subscription_text(redis, "token-123", loader) == "vless://subscription"
    assert await get_cached_subscription_text(redis, "token-123", loader) == "vless://subscription"
    assert calls == 1
    assert redis.values == {"sub:token-123": "vless://subscription"}
    assert redis.ttls == {"sub:token-123": SUBSCRIPTION_CACHE_TTL_SECONDS}
    assert SUBSCRIPTION_CACHE_TTL_SECONDS == 600
