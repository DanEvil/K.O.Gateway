"""Regression tests: paid access delivery, admin user/subscription operations and WDTT sync."""

import asyncio
import time

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import bot
import config
from app.db import database as db
from app.services import payment_fulfillment, yookassa_service

ADMIN_TG = next(iter(config.ADMIN_IDS)) if config.ADMIN_IDS else 1035529538


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    monkeypatch.setattr(db, "DATABASE_URL", "")
    return path


class _FakePanel:
    def __init__(self, *, fail_updates: int = 0):
        self.users: dict[str, dict] = {}
        self.added: list[dict] = []
        self.updated: list[dict] = []
        self.fail_updates = fail_updates
        self._seq = 0
        self.closed = False

    async def get_user_info(self, password: str):
        info = self.users.get(password)
        return dict(info) if info else None

    async def add_user(self, **kwargs):
        self._seq += 1
        pwd = f"pw-new-{self._seq}"
        self.added.append(dict(kwargs))
        self.users[pwd] = {
            "total_gb": kwargs.get("total_gb", 0),
            "max_devices": kwargs.get("max_devices", 3),
            "vk_hash": kwargs.get("vk_hash", ""),
        }
        return pwd

    async def update_user(self, **kwargs):
        if self.fail_updates > 0:
            self.fail_updates -= 1
            raise RuntimeError("WDTT offline")
        self.updated.append(dict(kwargs))
        self.users[kwargs["old_password"]] = {
            "total_gb": kwargs.get("total_gb", 0),
            "max_devices": kwargs.get("max_devices", 3),
            "vk_hash": kwargs.get("vk_hash", ""),
        }

    async def close(self):
        self.closed = True


def _fake_fetch(telegram_id, plan_id="month"):
    async def fetch(payment_id):
        return {
            "id": payment_id,
            "status": "succeeded",
            "paid_at": int(time.time()),
            "amount": "100.00",
            "metadata": {"telegram_id": str(telegram_id), "plan_id": plan_id},
        }
    return fetch


@pytest.fixture
def panel(monkeypatch):
    fake = _FakePanel()

    async def get_client(_server_id):
        return fake

    monkeypatch.setattr(bot, "get_client", get_client)

    async def pick():
        return 1

    import server_select
    monkeypatch.setattr(server_select, "pick_least_loaded_server_id", pick)
    return fake


async def test_fulfillment_panel_failure_is_not_marked_fulfilled_and_retries(tmp_db, panel, monkeypatch):
    await db.init_db()
    uid = 810001
    base = int(time.time()) + 5 * 86400
    await db.upsert_customer(uid, "pw-existing", base, "month", 1)
    await db.add_payment(uid, "buyer", "pay-fail-1", "month", "100.00")
    panel.users["pw-existing"] = {"total_gb": 0, "max_devices": 1, "vk_hash": "h1"}
    panel.fail_updates = 1
    monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(uid))

    with pytest.raises(RuntimeError):
        await payment_fulfillment.fulfill_payment("pay-fail-1")

    payment = await db.get_payment("pay-fail-1")
    record = await db.get_fulfillment("pay-fail-1")
    assert payment["status"] != "fulfilled"
    assert record["status"] != "applied"

    result = await payment_fulfillment.fulfill_payment("pay-fail-1")
    assert result["status"] == "fulfilled"
    payment = await db.get_payment("pay-fail-1")
    assert payment["status"] == "fulfilled"
    record = await db.get_fulfillment("pay-fail-1")
    assert record["status"] == "applied"
    customer = await db.get_customer(uid)
    assert int(customer["expires_at"]) == base + 30 * 86400

    again = await payment_fulfillment.fulfill_payment("pay-fail-1")
    assert again["status"] == "already_fulfilled"


async def test_first_purchase_provisions_wdtt_with_plan_limits(tmp_db, panel, monkeypatch):
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    uid = 810002
    await db.add_payment(uid, "buyer", "pay-first-1", "month", "249.00")
    monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(uid, "month"))

    result = await payment_fulfillment.fulfill_payment("pay-first-1")
    assert result["status"] == "fulfilled"
    customer = await db.get_customer(uid)
    assert customer["wdtt_password"] and customer["server_id"] == 1
    assert panel.added, "first purchase must create a WDTT account"
    created = panel.added[0]
    assert created["total_gb"] == 200
    assert created["max_devices"] == 4
    assert int(created["expires_at"]) == int(customer["expires_at"]) > int(time.time())
    assert panel.updated, "plan limits must be synced to the panel"
    assert panel.updated[-1]["total_gb"] == 200
    assert panel.updated[-1]["max_devices"] == 4


async def test_panel_update_replaces_stale_total_gb_when_limit_supplied(tmp_db, panel):
    await db.init_db()
    panel.users["pw-stale"] = {"total_gb": 50, "max_devices": 1, "vk_hash": "h1"}
    customer = {"telegram_id": 810003, "server_id": 1, "wdtt_password": "pw-stale"}
    await payment_fulfillment._update_panel(customer, 1_800_000_000, 4, 300)
    upd = panel.updated[-1]
    assert upd["total_gb"] == 300
    assert upd["max_devices"] == 4
    assert upd["expires_at"] == 1_800_000_000
    assert upd["vk_hash"] == "h1"


async def test_negative_site_id_fulfillment(tmp_db, panel, monkeypatch):
    await db.init_db()
    uid = -42
    await db.add_payment(uid, "site", "pay-site-1", "month", "249.00")
    monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(uid))

    result = await payment_fulfillment.fulfill_payment("pay-site-1")
    assert result["status"] == "fulfilled"
    customer = await db.get_customer(uid)
    assert customer and customer["wdtt_password"]
    assert (await db.get_payment("pay-site-1"))["status"] == "fulfilled"


async def test_webhook_releases_seen_after_failure():
    from app.web.routes.webhooks import make_webhook_app

    calls: list[str] = []
    attempts = {"n": 0}
    second = asyncio.Event()

    async def on_succeeded(payment_id: str) -> None:
        calls.append(payment_id)
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("temporary failure")
        second.set()

    app = make_webhook_app("/webhook", on_succeeded, check_ip=False)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        payload = {
            "type": "notification",
            "event": "payment.succeeded",
            "object": {"id": "12345678-1234-1234-1234-123456789012"},
        }
        first = await client.post("/webhook", json=payload)
        assert first.status == 200
        await asyncio.sleep(0.1)
        retry = await client.post("/webhook", json=payload)
        assert retry.status == 200
        await asyncio.wait_for(second.wait(), timeout=2)
    finally:
        await client.close()
    assert calls == ["12345678-1234-1234-1234-123456789012"] * 2


async def test_status_paused_is_inactive_and_check_payment_fulfills(tmp_db, panel, monkeypatch):
    from app.web.routes import api_v1

    await db.init_db()
    now = int(time.time())
    paused_uid = 810010
    await db.upsert_customer(paused_uid, "pw-paused", now + 86400, "month", 1)
    await db.update_customer_fields(paused_uid, is_paused=True)
    panel.users["pw-paused"] = {"total_gb": 0, "max_devices": 3, "vk_hash": ""}
    paused_payload = await api_v1.status_payload(paused_uid)
    assert paused_payload["active"] is False
    assert paused_payload["is_paused"] is True

    uid = 810011
    await db.upsert_customer(uid, "pw-paid", now - 100, "month", 1)
    await db.add_payment(uid, "buyer", "pay-check-1", "month", "100.00")
    panel.users["pw-paid"] = {"total_gb": 0, "max_devices": 3, "vk_hash": ""}
    monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(uid))

    app = web.Application()
    api_v1.register_v1_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        token = api_v1.make_session(uid, config.TELEGRAM_TOKEN or "test-token")
        r = await client.get(
            "/api/v1/check-payment?payment_id=pay-check-1",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status == 200
        data = await r.json()
    finally:
        await client.close()
    assert data["granted"] is True or data["fulfilled"] is True
    assert (await db.get_payment("pay-check-1"))["status"] == "fulfilled"
    customer = await db.get_customer(uid)
    assert int(customer["expires_at"]) > now
    me = await api_v1.status_payload(uid)
    assert me["active"] is True


async def test_stats_count_fulfilled_and_exclude_paused(tmp_db):
    await db.init_db()
    now = int(time.time())
    await db.upsert_customer(801, "pw-a", now + 86400, "month")
    await db.upsert_customer(802, "pw-b", now + 86400, "month")
    await db.update_customer_fields(802, is_paused=True)
    await db.upsert_customer(803, "pw-c", now - 86400, "month")
    await db.add_payment(801, "a", "pay-s-1", "month", "100.00")
    await db.set_payment_status("pay-s-1", "fulfilled", paid_at=now)
    await db.add_payment(803, "c", "pay-s-2", "month", "50.00")
    await db.set_payment_status("pay-s-2", "paid", paid_at=now)

    s = await db.stats()
    assert s["active"] == 1
    assert s["paid"] == 2
    assert s["revenue"] == pytest.approx(150.0)

    from app.web.routes import api_admin
    from fastapi import FastAPI

    fa = FastAPI()
    fa.include_router(api_admin.router)
    token = api_v1_make_session(ADMIN_TG)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fa), base_url="http://t") as c:
        r = await c.get("/api/v1/admin/stats", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    data = r.json()
    assert data["subscribers"]["active"] == 1
    assert data["payments"]["paid"] == 2
    assert data["revenue"] == pytest.approx(150.0)


def api_v1_make_session(uid: int) -> str:
    from app.web.routes.api_v1 import make_session
    return make_session(uid, config.TELEGRAM_TOKEN or "test-token")


async def test_admin_api_db_admin_lists_and_manages_users(tmp_db, panel, monkeypatch):
    from fastapi import FastAPI
    from app.web.routes import api_admin

    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    extra_admin = 900000010
    await db.add_admin(extra_admin, added_by=None, source="manual")
    try:
        now = int(time.time())
        await db.upsert_customer(820001, "pw-u1", now, "month", 1)
        panel.users["pw-u1"] = {"total_gb": 200, "max_devices": 4, "vk_hash": ""}
        fa = FastAPI()
        fa.include_router(api_admin.router)
        headers = {"Authorization": f"Bearer {api_v1_make_session(extra_admin)}"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fa), base_url="http://t") as c:
            r = await c.get("/api/v1/admin/users", headers=headers)
            assert r.status_code == 200
            users = r.json()["users"]
            assert any(int(u["telegram_id"]) == 820001 for u in users)

            r = await c.post("/api/v1/admin/users/820001/extend", headers=headers,
                             json={"days": 10, "reset_devices": False})
            assert r.status_code == 200
            extended = (await db.get_customer(820001))["expires_at"]
            assert int(extended) == now + 10 * 86400
            assert panel.updated and panel.updated[-1]["expires_at"] == extended

            r = await c.post("/api/v1/admin/users/820002/issue", headers=headers,
                             json={"plan_id": "month", "days": 30})
            assert r.status_code == 200, r.text
            issued = await db.get_customer(820002)
            assert issued and issued["wdtt_password"]
            assert int(issued["expires_at"]) > int(time.time()) + 29 * 86400

            r = await c.post("/api/v1/admin/users/820003/sell", headers=headers,
                             json={"plan_id": "month"})
            assert r.status_code == 200, r.text
            sold = await db.get_customer(820003)
            assert sold and sold["wdtt_password"]
            payments = await db.list_payments(820003)
            assert payments and payments[0]["status"] == "fulfilled"
            assert float(payments[0]["amount"]) == pytest.approx(249.0)
    finally:
        await db.remove_admin(extra_admin)


async def test_site_admin_lists_and_manages_users_with_wdtt(tmp_db, panel, monkeypatch):
    from app.web.routes import subscriptions as web_app

    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 100, 3)
    now = int(time.time())
    await db.upsert_customer(830001, "pw-site", now, "month", 1)
    panel.users["pw-site"] = {"total_gb": 100, "max_devices": 3, "vk_hash": ""}
    admin_session = {"site_user_id": 0, "telegram_id": ADMIN_TG, "email": "a@local", "created": now}
    await db.save_site_session("sid-admin", admin_session, now + 3600, 10)

    app = web.Application()
    app.router.add_get("/admin", web_app.handle_admin)
    app.router.add_post("/admin/users/issue", web_app.handle_admin_issue_subscription)
    app.router.add_post("/admin/users/extend", web_app.handle_admin_extend_subscription)
    app.router.add_post("/admin/users/sell", web_app.handle_admin_sell_subscription)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        cookies = {"session_id": "sid-admin"}
        page = await client.get("/admin", cookies=cookies)
        assert page.status == 200
        html = await page.text()
        assert "830001" in html

        r = await client.post("/admin/users/extend", cookies=cookies,
                              data={"user_id": "830001", "days": "5"})
        assert r.status in (200, 302)
        extended = int((await db.get_customer(830001))["expires_at"])
        # Продление считается от текущего времени на сервере — допускаем
        # расхождение с замером `now` на пару секунд.
        assert now + 5 * 86400 <= extended <= now + 5 * 86400 + 10
        assert panel.updated[-1]["expires_at"] == extended

        r = await client.post("/admin/users/issue", cookies=cookies,
                              data={"user_id": "830002", "plan_id": "month", "days": "30"})
        assert r.status in (200, 302)
        assert (await db.get_customer(830002))["wdtt_password"]

        r = await client.post("/admin/users/sell", cookies=cookies,
                              data={"user_id": "830003", "plan_id": "month"})
        assert r.status in (200, 302)
        assert (await db.get_customer(830003))["wdtt_password"]
        assert (await db.list_payments(830003))[0]["status"] == "fulfilled"
    finally:
        await client.close()


async def test_startup_recovery_retries_paid_payments(tmp_db, panel, monkeypatch):
    from app.services import payment_fulfillment as pf

    await db.init_db()
    uid = 840001
    now = int(time.time())
    await db.upsert_customer(uid, "pw-rec", now, "month", 1)
    panel.users["pw-rec"] = {"total_gb": 0, "max_devices": 3, "vk_hash": ""}
    await db.add_payment(uid, "b", "pay-rec-1", "month", "100.00")
    await db.set_payment_status("pay-rec-1", "paid", paid_at=now)
    await db.start_fulfillment("pay-rec-1", uid, "month", now + 30 * 86400)
    monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(uid))

    summary = await pf.recover_payments()
    assert summary["reset"] >= 1
    assert "pay-rec-1" in summary["fulfilled"]
    assert (await db.get_payment("pay-rec-1"))["status"] == "fulfilled"
    rec = await db.get_fulfillment("pay-rec-1")
    assert rec["status"] == "applied"
