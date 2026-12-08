"""Еженедельная сводка администраторам: сбор метрик и отправка отчёта."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from app.db import database as db
from app.workers import expiry_notifier

# Окно в будущем, чтобы не пересекаться с данными других тестов в общей pytest-БД.
NOW = int(datetime(2099, 1, 10, 12, 0, tzinfo=timezone.utc).timestamp())
SINCE = NOW - 7 * 24 * 60 * 60


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_message(self, text, chat_id=None, **kwargs):
        self.messages.append({"text": text, "chat_id": chat_id})
        return True


class FakeRedis:
    def __init__(self, payload: dict | None = None) -> None:
        self.payload = payload

    async def get(self, key: str):
        if key != "system:status":
            return None
        return json.dumps(self.payload) if self.payload is not None else None


async def _seed_week() -> None:
    async with db.conn() as conn:
        for telegram_id, created_at in (
            (990001, SINCE + 3600),
            (990002, SINCE + 7200),
            (990003, SINCE - 3600),
        ):
            await conn.execute(
                "INSERT OR REPLACE INTO customers (telegram_id, email, expires_at, created_at) "
                "VALUES (?, ?, ?, ?)",
                (telegram_id, f"{telegram_id}@example.com", NOW + 86400, created_at),
            )
        await conn.execute(
            "INSERT OR REPLACE INTO site_users "
            "(email, username, password_hash, referral_code, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("weekly@example.com", "weekly", "hash", "weekly99", SINCE + 1800),
        )
        await conn.execute(
            "INSERT OR REPLACE INTO trials (telegram_id, used_at) VALUES (?, ?)",
            (990001, SINCE + 1000),
        )
        await conn.execute(
            "INSERT OR REPLACE INTO trials (telegram_id, used_at) VALUES (?, ?)",
            (990002, SINCE + 2000),
        )
        await conn.execute(
            "INSERT OR REPLACE INTO trials (telegram_id, used_at) VALUES (?, ?)",
            (990004, SINCE - 2000),
        )
        payments = (
            ("weekly-p1", 990001, "1000.00", "paid", SINCE + 4000, NOW - 2 * 86400),
            ("weekly-p2", 990002, "500.00", "fulfilled", SINCE + 5000, SINCE + 500),
            ("weekly-p3", 990002, "999.00", "pending", SINCE + 6000, None),
            ("weekly-p4", 990003, "700.00", "paid", SINCE - 5000, SINCE - 5000),
        )
        for payment_id, telegram_id, amount, status, created_at, paid_at in payments:
            await conn.execute(
                "INSERT OR REPLACE INTO payments "
                "(telegram_id, username, payment_id, plan_id, amount, status, created_at, paid_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (telegram_id, "weekly", payment_id, "month", amount, status, created_at, paid_at),
            )


async def test_collect_weekly_stats(monkeypatch):
    await _seed_week()

    async def fake_rent() -> float:
        return 210.0

    monkeypatch.setattr(expiry_notifier, "_weekly_rent_rub", fake_rent)
    status = {
        "overall": "online",
        "nodes": ["1", "2"],
        "down": 0,
        "degraded": 1,
        "down_items": [],
    }
    stats = await expiry_notifier.collect_weekly_stats(now=NOW, redis=FakeRedis(status))

    assert stats["revenue_rub"] == 1500.0
    assert stats["rent_rub"] == 210.0
    assert stats["profit_rub"] == 1290.0
    assert stats["new_customers"] == 2
    assert stats["new_site_users"] >= 1
    assert stats["trials"] == 2
    assert stats["trial_converted"] == 1
    assert stats["trial_conversion"] == 50.0
    assert stats["servers"]["overall"] == "online"


async def test_weekly_report_is_sent_to_admins(monkeypatch):
    await _seed_week()

    async def fake_rent() -> float:
        return 210.0

    monkeypatch.setattr(expiry_notifier, "_weekly_rent_rub", fake_rent)
    notifier = FakeNotifier()
    status = {"overall": "degraded", "nodes": ["1"], "down": 0, "degraded": 1, "down_items": []}
    sent = await expiry_notifier.send_weekly_report(
        notifier, FakeRedis(status), now=NOW
    )

    assert sent >= 1
    assert len(notifier.messages) == sent
    report = notifier.messages[0]["text"]
    assert "Сводка K.O. Gateway за 7 дней" in report
    assert "1 500 ₽" in report
    assert "1 290 ₽" in report
    assert "50%" in report
    assert "degraded" in report


async def test_weekly_report_without_health_data(monkeypatch):
    async def fake_rent() -> float:
        return 0.0

    monkeypatch.setattr(expiry_notifier, "_weekly_rent_rub", fake_rent)
    stats = await expiry_notifier.collect_weekly_stats(now=NOW, redis=None)
    report = expiry_notifier._format_weekly_report(stats)
    assert "нет данных health-checker" in report
