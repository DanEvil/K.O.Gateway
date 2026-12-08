"""Аренда VPS: колонки, напоминания админам, статистика и watchdog ноды."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import config
from app.db import database as db
from app.main import app
from app.web.routes.api_v1 import make_session
from app.workers import expiry_notifier


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_message(self, text, chat_id=None, **kwargs):
        self.messages.append({"text": text, "chat_id": chat_id})
        return True


def _headers(uid: int) -> dict:
    return {"Authorization": "Bearer " + make_session(uid, config.TELEGRAM_TOKEN)}


def _utc_naive(offset: timedelta) -> datetime:
    return (datetime.now(timezone.utc) + offset).replace(tzinfo=None)


@pytest.fixture
def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def _add_server(name: str) -> int:
    async with db.conn() as conn:
        cur = await conn.execute(
            "INSERT INTO servers (name, base_url, username, password, verify_ssl, created_at) "
            "VALUES (?, ?, 'admin', '', 0, ?) RETURNING id",
            (name, "https://rent.example", int(time.time())),
        )
        return int((await cur.fetchone())["id"])


async def test_rent_columns_roundtrip_and_flag_reset():
    server_id = await _add_server("rent-roundtrip")
    assert await db.set_server_rent(server_id, "2030-01-15 00:00:00", 1200)

    rows = {row["id"]: row for row in await db.list_server_rents()}
    assert rows[server_id]["monthly_cost_rub"] == 1200
    assert rows[server_id]["paid_until"] is not None

    await db.mark_server_rent_notified(server_id, "rent_notified_5d")
    rows = {row["id"]: row for row in await db.list_server_rents()}
    assert rows[server_id]["rent_notified_5d"] == 1

    # Новый оплаченный срок сбрасывает оба флага напоминаний.
    assert await db.set_server_rent(server_id, "2030-02-15 00:00:00", 1500)
    rows = {row["id"]: row for row in await db.list_server_rents()}
    assert rows[server_id]["rent_notified_5d"] == 0
    assert rows[server_id]["rent_notified_1d"] == 0

    assert await db.set_server_rent(999_999_999, None, 0) is False
    with pytest.raises(ValueError):
        await db.mark_server_rent_notified(server_id, "rent_notified_30d")


async def test_notify_rent_five_days_then_no_duplicate():
    server_id = await _add_server("rent-5d")
    now = int(time.time())
    await db.set_server_rent(server_id, _utc_naive(timedelta(days=4)).isoformat(sep=" "), 900)

    notifier = FakeNotifier()
    sent = await expiry_notifier.notify_rent(notifier, None, now=now)
    assert sent >= 1
    assert any("заканчивается" in item["text"] for item in notifier.messages)

    before = len(notifier.messages)
    assert await expiry_notifier.notify_rent(notifier, None, now=now) == 0
    assert len(notifier.messages) == before


async def test_notify_rent_overdue_alert():
    server_id = await _add_server("rent-overdue")
    now = int(time.time())
    await db.set_server_rent(server_id, _utc_naive(timedelta(days=-1)).isoformat(sep=" "), 0)

    notifier = FakeNotifier()
    await expiry_notifier.notify_rent(notifier, None, now=now)
    assert any("просрочена" in item["text"] for item in notifier.messages)


async def test_admin_stats_rent_endpoints(client):
    admin_id = next(iter(config.ADMIN_IDS))
    server_id = await _add_server("rent-admin")
    headers = _headers(admin_id)

    async with client as c:
        updated = await c.post(
            f"/api/v1/admin/nodes/{server_id}/rent",
            headers=headers,
            json={"paid_until": "2031-05-01", "monthly_cost_rub": 777},
        )
        assert updated.status_code == 200
        assert updated.json()["paid_until"].startswith("2031-05-01")
        assert updated.json()["monthly_cost_rub"] == 777

        listing = await c.get("/api/v1/admin/nodes/rent", headers=headers)
        assert listing.status_code == 200
        body = listing.json()
        item = next(server for server in body["servers"] if server["id"] == server_id)
        assert item["monthly_cost_rub"] == 777
        assert item["days_left"] > 0
        assert body["server_expenses_monthly"] >= 777

        stats = await c.get("/api/v1/admin/stats", headers=headers)
        assert stats.status_code == 200
        stats_body = stats.json()
        assert stats_body["server_expenses_monthly"] == body["server_expenses_monthly"]
        assert stats_body["net_profit_30d"] == round(
            stats_body["revenue_30d"] - stats_body["server_expenses_monthly"], 2
        )

        bad = await c.post(
            f"/api/v1/admin/nodes/{server_id}/rent",
            headers=headers,
            json={"paid_until": "not-a-date", "monthly_cost_rub": 100},
        )
        assert bad.status_code == 422

        missing = await c.post(
            "/api/v1/admin/nodes/999999999/rent",
            headers=headers,
            json={"paid_until": "2031-05-01", "monthly_cost_rub": 100},
        )
        assert missing.status_code == 404

        denied = await c.get("/api/v1/admin/nodes/rent")
        assert denied.status_code == 401


def test_node_setup_watchdog_installed():
    text = Path("deploy/node_setup.sh").read_text(encoding="utf-8")
    assert "/usr/local/bin/vpn-watchdog.sh" in text
    assert "vpn-watchdog.service" in text
    assert "vpn-watchdog.timer" in text
    assert "OnUnitActiveSec=30s" in text
    assert "127.0.0.1:8444" in text
    assert "status=exited" in text
    assert "RestartPolicy.Name" in text
    assert "systemctl enable --now vpn-watchdog.timer" in text
    assert "PROVISION_RESULT_JSON" in text


def test_migration_0008_guarded():
    text = Path("app/db/migrations/versions/0008_server_rent.py").read_text(encoding="utf-8")
    assert 'revision = "0008_server_rent"' in text
    assert 'down_revision = "0007_terms_expert_mode"' in text
    for column in ("paid_until", "monthly_cost_rub", "rent_notified_5d", "rent_notified_1d"):
        assert column in text
    assert "has_table" in text
    assert "drop_column" not in text
