"""Идемпотентность выдачи доступа по платежу ЮKassa."""

import time

from app.db import database as db
from app.services import payment_fulfillment, yookassa_service


async def test_fulfillment_applied_once(monkeypatch):
    telegram_id = 880001
    base_expires = int(time.time()) + 5 * 86400
    await db.upsert_customer(telegram_id, "pwd-fulfill", base_expires, "month")
    await db.add_payment(telegram_id, "buyer", "pay-idem-1", "month", "100.00")

    async def fake_fetch(payment_id):
        return {
            "id": payment_id,
            "status": "succeeded",
            "paid_at": int(time.time()),
            "amount": "100.00",
            "metadata": {"telegram_id": str(telegram_id), "plan_id": "month"},
        }

    async def no_panel(*args, **kwargs):
        return None

    monkeypatch.setattr(yookassa_service, "fetch_payment", fake_fetch)
    monkeypatch.setattr(payment_fulfillment, "_update_panel", no_panel)

    first = await payment_fulfillment.fulfill_payment("pay-idem-1")
    second = await payment_fulfillment.fulfill_payment("pay-idem-1")

    assert first["status"] == "fulfilled"
    assert second["status"] in ("already_applied", "already_fulfilled")

    customer = await db.get_customer(telegram_id)
    assert int(customer["expires_at"]) == base_expires + 30 * 86400
    payment = await db.get_payment("pay-idem-1")
    assert payment["status"] == "fulfilled"


class _FakePanel:
    """Панель, которая пересобирает запись из update — как настоящая."""

    def __init__(self, info: dict | None):
        self.info = info
        self.updated: dict | None = None

    async def get_user_info(self, password: str):
        return self.info

    async def update_user(self, **kwargs):
        self.updated = kwargs


async def test_panel_update_without_max_devices_keeps_panel_limit(monkeypatch):
    """Реферальный бонус продлевает срок и не поднимает лимит устройств."""
    import bot

    panel = _FakePanel({"total_gb": 50, "max_devices": 1, "vk_hash": "hash-1"})

    async def fake_client(server_id):
        return panel

    monkeypatch.setattr(bot, "get_client", fake_client)
    customer = {"telegram_id": 4242, "server_id": 7, "wdtt_password": "pw-4242"}

    await payment_fulfillment._update_panel(customer, 1_800_000_000)

    assert panel.updated is not None
    assert panel.updated["max_devices"] == 1
    assert panel.updated["total_gb"] == 50
    assert panel.updated["vk_hash"] == "hash-1"
    assert panel.updated["expires_at"] == 1_800_000_000


async def test_panel_update_with_plan_limit_overrides_panel_limit(monkeypatch):
    """Оплата тарифа выставляет лимит устройств из плана."""
    import bot

    panel = _FakePanel({"total_gb": 50, "max_devices": 1, "vk_hash": "hash-1"})

    async def fake_client(server_id):
        return panel

    monkeypatch.setattr(bot, "get_client", fake_client)
    customer = {"telegram_id": 4243, "server_id": 7, "wdtt_password": "pw-4243"}

    await payment_fulfillment._update_panel(customer, 1_800_000_000, 3)

    assert panel.updated is not None
    assert panel.updated["max_devices"] == 3
