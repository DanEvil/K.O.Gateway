"""Тесты Redis circuit breaker."""

import asyncio

import pytest

from app.core.circuit_breaker import CircuitBreaker, CircuitOpenError


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def incr(self, key):
        self.ops.append(("incr", key))
        return self

    def expire(self, key, ttl):
        self.ops.append(("expire", key, ttl))
        return self

    async def execute(self):
        out = []
        for op in self.ops:
            if op[0] == "incr":
                self.redis.values[op[1]] = int(self.redis.values.get(op[1], 0)) + 1
                out.append(self.redis.values[op[1]])
            else:
                out.append(True)
        return out


class FakeRedis:
    def __init__(self):
        self.values = {}

    def pipeline(self):
        return FakePipeline(self)

    async def exists(self, key):
        return 1 if key in self.values else 0

    async def setex(self, key, ttl, value):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)


async def boom():
    raise asyncio.TimeoutError("timeout")


async def ok():
    return "ok"


@pytest.mark.asyncio
async def test_opens_after_five_timeouts():
    breaker = CircuitBreaker(FakeRedis(), "node-1", failure_threshold=5, open_seconds=120)
    for _ in range(4):
        with pytest.raises(asyncio.TimeoutError):
            await breaker.call(boom)
        assert not await breaker.is_open()
    with pytest.raises(asyncio.TimeoutError):
        await breaker.call(boom)
    assert await breaker.is_open() is True


@pytest.mark.asyncio
async def test_open_circuit_fails_fast():
    redis = FakeRedis()
    breaker = CircuitBreaker(redis, "node-1", failure_threshold=1, open_seconds=120)
    with pytest.raises(asyncio.TimeoutError):
        await breaker.call(boom)
    calls = {"n": 0}

    async def counted():
        calls["n"] += 1
        return "ok"

    with pytest.raises(CircuitOpenError):
        await breaker.call(counted)
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_success_resets_failures():
    redis = FakeRedis()
    breaker = CircuitBreaker(redis, "gw", failure_threshold=2, open_seconds=120)
    with pytest.raises(asyncio.TimeoutError):
        await breaker.call(boom)
    assert redis.values.get("cb:fail:gw") == 1
    assert await breaker.call(ok) == "ok"
    assert "cb:fail:gw" not in redis.values
    assert not await breaker.is_open()
