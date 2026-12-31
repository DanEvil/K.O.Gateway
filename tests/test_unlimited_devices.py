"""Профиль без учёта устройств: флаг, API, панель и интерфейс."""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import sqlite3

from app.main import app
from app.services import panel_devices, payment_fulfillment
from app.web.routes import api_client

STATIC = Path(__file__).resolve().parent.parent / "app" / "web" / "static"


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def test_cabinet_skips_devices_card_for_unlimited_profile():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    block = js.split("const devUsed", 1)[1].split("const connectUrl", 1)[0]
    assert "!me.unlimited_devices" in block


async def test_status_does_not_count_devices_for_unlimited_profile(monkeypatch):
    import bot as botmod

    async def fake_customer(uid: int) -> dict:
        return {
            "telegram_id": uid,
            "expires_at": 4_000_000_000,
            "sub_token": "tok",
            "wdtt_password": "pwd",
            "server_id": 1,
            "unlimited_devices": 1,
        }

    async def fake_plan(customer: dict) -> dict:
        return {"id": "m1", "name": "1 месяц", "days": 30, "max_devices": 3, "traffic_gb": 0}

    class PanelClient:
        async def get_user_info(self, password: str) -> dict:
            return {"devices_bound": 4, "device_ids": ["a", "b", "c", "d"]}

        async def close(self) -> None:
            pass

    async def fake_get_client(server_id: int):
        return PanelClient()

    monkeypatch.setattr(api_client, "_customer_or_404", fake_customer)
    monkeypatch.setattr(api_client, "_plan_for", fake_plan)
    monkeypatch.setattr(api_client, "_redis", lambda request: None)
    monkeypatch.setattr(botmod, "get_client", fake_get_client)
    app.dependency_overrides[api_client.current_user] = lambda: 42
    try:
        async with _client() as c:
            data = (await c.get("/api/v1/status", headers={"Authorization": "Bearer x"})).json()
    finally:
        app.dependency_overrides.clear()

    assert data["unlimited_devices"] is True
    assert data["max_devices"] == 0
    assert data["devices_online"] == 0


async def test_panel_sync_uses_unlimited_limit_for_flagged_profile(monkeypatch):
    import bot

    class Panel:
        def __init__(self):
            self.updated = None

        async def get_user_info(self, password: str):
            return {"total_gb": 0, "max_devices": 4, "vk_hash": "h"}

        async def update_user(self, **kwargs):
            self.updated = kwargs

    panel = Panel()

    async def fake_client(server_id):
        return panel

    monkeypatch.setattr(bot, "get_client", fake_client)
    customer = {
        "telegram_id": 1035529538,
        "server_id": 7,
        "wdtt_password": "pw",
        "unlimited_devices": 1,
    }
    await payment_fulfillment._update_panel(customer, 4_102_444_800, 3)

    assert panel.updated is not None
    assert panel.updated["max_devices"] == panel_devices.UNLIMITED_DEVICES
    assert panel.updated["max_devices"] > 4


async def test_panel_provisioning_uses_unlimited_limit_for_flagged_profile(monkeypatch):
    import bot
    import server_select
    from app.db import database as db
    from app.services import subscription

    captured = {}

    class Panel:
        async def add_user(self, **kwargs):
            captured.update(kwargs)
            return "new-password"

    async def fake_client(server_id):
        return Panel()

    async def fake_get_customer(uid):
        return {"telegram_id": uid, "wdtt_password": "new-password"}

    async def fake_upsert(*args, **kwargs):
        return None

    async def fake_pick():
        return 1

    monkeypatch.setattr(bot, "get_client", fake_client)
    monkeypatch.setattr(server_select, "pick_least_loaded_server_id", fake_pick)
    monkeypatch.setattr(db, "get_customer", fake_get_customer)
    monkeypatch.setattr(db, "upsert_customer", fake_upsert)
    monkeypatch.setattr(subscription.config, "VLESS_ENABLED", False)
    monkeypatch.setattr(subscription.config, "BS_ENTRY_ENABLED", False)
    monkeypatch.setattr(subscription.config, "RU_EXIT_ENABLED", False)

    customer = {
        "telegram_id": 1035529538,
        "expires_at": 4_102_444_800,
        "plan_id": "year",
        "server_id": 1,
        "unlimited_devices": 1,
    }
    await subscription.ensure_customer_profiles(
        customer,
        plan={"max_devices": 3, "traffic_gb": 0},
    )

    assert captured["max_devices"] == panel_devices.UNLIMITED_DEVICES


def test_alembic_adds_unlimited_devices_column(tmp_path):
    from alembic import command
    from alembic.config import Config

    db_path = tmp_path / "migration.db"
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE customers (
                telegram_id INTEGER PRIMARY KEY,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            INSERT INTO customers VALUES (1, 4000000000, 1);
            """
        )
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / "app" / "db" / "migrations"),
    )
    cfg.attributes["database_url"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    command.upgrade(cfg, "head")

    with sqlite3.connect(db_path) as connection:
        cols = {row[1] for row in connection.execute("PRAGMA table_info(customers)")}
        value = connection.execute(
            "SELECT unlimited_devices FROM customers WHERE telegram_id = 1"
        ).fetchone()[0]
    assert "unlimited_devices" in cols
    assert value == 0
