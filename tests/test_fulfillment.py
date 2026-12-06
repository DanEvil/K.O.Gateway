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
