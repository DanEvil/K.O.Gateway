"""Тесты DeviceLimiter на in-memory Redis-совместимой заглушке."""

import asyncio

import pytest

from app.services.device_limiter import DeviceLimiter


class FakePipeline:
    def __init__(self, redis_obj):
        self.redis = redis_obj
        self.ops = []

    def zadd(self, key, mapping):
        self.ops.append(("zadd", key, mapping))
        return self

    def zremrangebyscore(self, key, low, high):
        self.ops.append(("zremrangebyscore", key, low, high))
        return self

    def zcard(self, key):
        self.ops.append(("zcard", key))
        return self

    def expire(self, key, ttl):
        self.ops.append(("expire", key, ttl))
        return self

    async def execute(self):
        results = []
        for op in self.ops:
            name, key, *rest = op
            if name == "zadd":
                mapping = rest[0]
                self.redis.zsets.setdefault(key, {}).update(mapping)
                results.append(len(mapping))
            elif name == "zremrangebyscore":
                low, high = rest
                data = self.redis.zsets.get(key, {})
                for member, score in list(data.items()):
                    if low <= score <= high:
                        del data[member]
                results.append(0)
            elif name == "zcard":
                results.append(len(self.redis.zsets.get(key, {})))
            elif name == "expire":
                results.append(True)
        return results


class FakeRedis:
    def __init__(self):
        self.zsets = {}
        self.values = {}

    def pipeline(self):
        return FakePipeline(self)

    async def zadd(self, key, mapping):
        self.zsets.setdefault(key, {}).update(mapping)

    async def zcard(self, key):
        return len(self.zsets.get(key, {}))

    async def zremrangebyscore(self, key, low, high):
        data = self.zsets.get(key, {})
        for member, score in list(data.items()):
            if low <= score <= high:
                del data[member]

    async def get(self, key):
        return self.values.get(key)

    async def setex(self, key, ttl, value):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
            self.zsets.pop(key, None)


class FakeNotifier:
    def __init__(self):
        self.calls = []

    async def send_device_limit_warning(self, user_id, max_devices):
        self.calls.append((user_id, max_devices))
        return True


@pytest.fixture
def redis_mock():
    return FakeRedis()


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.mark.asyncio
async def test_initialization(redis_mock):
    limiter = DeviceLimiter(redis_mock)
    assert limiter.redis is redis_mock


@pytest.mark.asyncio
async def test_get_device_id_prefers_hwid(redis_mock):
    limiter = DeviceLimiter(redis_mock)
    device_id = await limiter.get_device_id(
        123, {"user-agent": "Mozilla/5.0", "x-hwid": "hwid123"}, "192.168.1.1"
    )
    assert device_id == "hwid123"


@pytest.mark.asyncio
async def test_get_device_id_falls_back_to_hash(redis_mock):
    limiter = DeviceLimiter(redis_mock)
    first = await limiter.get_device_id(123, {"user-agent": "Rawline"}, "192.168.1.10")
    same_subnet = await limiter.get_device_id(123, {"user-agent": "Rawline"}, "192.168.1.99")
    other_subnet = await limiter.get_device_id(123, {"user-agent": "Rawline"}, "192.168.2.10")
    assert first == same_subnet
    assert first != other_subnet
    assert len(first) == 32


@pytest.mark.asyncio
async def test_incr_device_and_count(redis_mock):
    limiter = DeviceLimiter(redis_mock)
    await limiter.incr_device(123, "device1")
    await limiter.incr_device(123, "device2")
    assert await limiter.get_device_count(123) == 2


@pytest.mark.asyncio
async def test_duplicate_device_counted_once(redis_mock):
    limiter = DeviceLimiter(redis_mock)
    await limiter.incr_device(123, "device1")
    await limiter.incr_device(123, "device1")
    assert await limiter.get_device_count(123) == 1


@pytest.mark.asyncio
async def test_is_limit_exceeded(redis_mock):
    limiter = DeviceLimiter(redis_mock)
    for index in range(3):
        await limiter.incr_device(123, f"device{index}")
    assert await limiter.is_limit_exceeded(123, 2) is True
    assert await limiter.is_limit_exceeded(123, 3) is False


@pytest.mark.asyncio
async def test_maybe_warn_rate_limited(redis_mock, notifier):
    limiter = DeviceLimiter(redis_mock, notifier)
    await limiter.maybe_warn(123, 2)
    await limiter.maybe_warn(123, 2)
    assert notifier.calls == [(123, 2)]


@pytest.mark.asyncio
async def test_check_blocks_extra_device_only_in_strict_mode(redis_mock, notifier):
    limiter = DeviceLimiter(redis_mock, notifier, strict=True)
    first = await limiter.check(123, 1, {"x-hwid": "a"}, "10.0.0.1")
    second = await limiter.check(123, 1, {"x-hwid": "b"}, "10.0.0.2")
    assert first["allowed"] is True
    assert second["allowed"] is False
    assert notifier.calls and notifier.calls[0][0] == 123

    soft = DeviceLimiter(redis_mock, notifier, strict=False)
    third = await soft.check(123, 1, {"x-hwid": "c"}, "10.0.0.3")
    assert third["allowed"] is True


@pytest.mark.asyncio
async def test_reset_devices_clears_state(redis_mock, notifier):
    limiter = DeviceLimiter(redis_mock, notifier)
    await limiter.incr_device(123, "device1")
    await limiter.maybe_warn(123, 0)
    await limiter.reset_devices(123)
    assert await limiter.get_device_count(123) == 0
    assert await redis_mock.get("device_warn:123") is None
