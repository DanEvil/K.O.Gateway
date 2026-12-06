"""Тесты паузы, обещанного платежа и anti-trial farming."""

import time

import pytest

from app.db import database as db
from app.services import subscription as sub


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    async def get(self, key):
        return self.values.get(key)

    async def setex(self, key, ttl, value):
        self.values[key] = value
        self.ttls[key] = ttl
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    async def exists(self, key):
        return 1 if key in self.values else 0


@pytest.fixture
def customer(monkeypatch):
    state = {
        "telegram_id": 42,
        "expires_at": int(time.time()) + 10 * 86400,
        "is_paused": 0,
        "paused_at": 0,
        "auto_renew": 0,
    }

    async def get_customer(_tg):
        return dict(state)

    async def update_customer_fields(_tg, **fields):
        state.update(fields)

    async def count_paid_payments(_tg):
        return state.get("paid", 0)

    monkeypatch.setattr(db, "get_customer", get_customer)
    monkeypatch.setattr(db, "update_customer_fields", update_customer_fields)
    monkeypatch.setattr(db, "count_paid_payments", count_paid_payments)
    return state


@pytest.mark.asyncio
async def test_pause_and_resume_keeps_remaining_days(customer):
    redis = FakeRedis()
    now = int(time.time())
    result = await sub.pause_subscription(redis, 42, now=now)
    assert result["remaining_seconds"] == 10 * 86400
    assert customer["is_paused"] == 1
    assert customer["expires_at"] == now

    resumed = await sub.resume_subscription(redis, 42, now=now + 3600)
    assert resumed["remaining_seconds"] == 10 * 86400
    assert customer["is_paused"] == 0
    assert customer["expires_at"] == now + 3600 + 10 * 86400


@pytest.mark.asyncio
async def test_pause_capped_at_14_days(customer):
    customer["expires_at"] = int(time.time()) + 60 * 86400
    redis = FakeRedis()
    result = await sub.pause_subscription(redis, 42)
    assert result["remaining_seconds"] == 14 * 86400


@pytest.mark.asyncio
async def test_pause_cooldown(customer):
    redis = FakeRedis()
    await sub.pause_subscription(redis, 42)
    await sub.resume_subscription(redis, 42)
    with pytest.raises(ValueError):
        await sub.pause_subscription(redis, 42)


@pytest.mark.asyncio
async def test_promise_payment_requires_paid_history(customer):
    customer["expires_at"] = int(time.time()) - 100
    redis = FakeRedis()
    with pytest.raises(ValueError):
        await sub.grant_promise_payment(redis, 42)
    customer["paid"] = 1
    result = await sub.grant_promise_payment(redis, 42)
    assert result["hours"] == 2
    with pytest.raises(ValueError):
        await sub.grant_promise_payment(redis, 42)


@pytest.mark.asyncio
async def test_trial_once_per_device(customer):
    customer["expires_at"] = 0
    redis = FakeRedis()
    headers = {"User-Agent": "Rawline Android"}
    first = await sub.claim_trial(redis, 99, headers, "192.168.1.5", {"id": "trial", "days": 3, "max_devices": 1})
    assert first["days"] == 3 and first["max_devices"] == 1
    assert any(key.startswith("trial_lock:") for key in redis.values)
    with pytest.raises(ValueError):
        await sub.claim_trial(redis, 100, headers, "192.168.1.77", {"id": "trial", "days": 3})


@pytest.mark.asyncio
async def test_trial_not_for_paying_user(customer):
    customer["paid"] = 2
    redis = FakeRedis()
    with pytest.raises(ValueError):
        await sub.claim_trial(redis, 99, {"User-Agent": "x"}, "10.0.0.1", {"id": "trial", "days": 3})
