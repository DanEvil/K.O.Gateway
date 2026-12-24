"""Regression tests for cabinet subscription identity and SPA purchase flow."""

import time

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from fastapi import FastAPI

import bot
import config
from app.core.security import create_website_session, hash_password
from app.db import database as db
from app.services import payment_fulfillment, yookassa_service
from app.web.routes import api_client, api_site, subscriptions as web_app

PAY_ID = "11111111-1111-1111-1111-111111111111"
PAY_URL = "https://pay.example/checkout"


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    path = tmp_path / "identity.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    monkeypatch.setattr(db, "DATABASE_URL", "")
    import asyncio

    from alembic import command
    from alembic.config import Config

    asyncio.run(db.init_db())
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = f"sqlite+aiosqlite:///{path.as_posix()}"
    command.upgrade(cfg, "head")
    return path


class _FakePanel:
    def __init__(self):
        self.users: dict[str, dict] = {}
        self._seq = 0

    async def add_user(self, **kwargs):
        self._seq += 1
        pwd = f"pw-{self._seq}"
        self.users[pwd] = {
            "total_gb": kwargs.get("total_gb", 0),
            "max_devices": kwargs.get("max_devices", 3),
            "vk_hash": kwargs.get("vk_hash", ""),
        }
        return pwd

    async def get_user_info(self, password: str):
        info = self.users.get(password)
        return dict(info) if info else None

    async def update_user(self, **kwargs):
        self.users[kwargs["old_password"]] = {
            "total_gb": kwargs.get("total_gb", 0),
            "max_devices": kwargs.get("max_devices", 3),
            "vk_hash": kwargs.get("vk_hash", ""),
        }

    async def close(self):
        pass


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


def _legacy_app() -> web.Application:
    app = web.Application()
    app.router.add_post("/register", web_app.handle_register_post)
    app.router.add_post("/login", web_app.handle_login_post)
    app.router.add_get("/buy/{plan_id}", web_app.handle_buy)
    app.router.add_get("/pay/success", web_app.handle_pay_success)
    app.router.add_get("/profile", web_app.handle_profile)
    return app


def _spa_app() -> FastAPI:
    fa = FastAPI()
    fa.include_router(api_site.router)
    fa.include_router(api_client.router)
    return fa


def _fake_create_payment(calls: list):
    async def create(plan, sub_id, **kwargs):
        calls.append({"plan": plan, "sub_id": int(sub_id), **kwargs})
        return {"id": PAY_ID, "url": PAY_URL}

    return create


def _fake_fetch(uid: int, plan_id: str = "month"):
    async def fetch(payment_id):
        return {
            "id": payment_id,
            "status": "succeeded",
            "paid_at": int(time.time()),
            "amount": "249.00",
            "metadata": {"telegram_id": str(uid), "plan_id": plan_id},
        }

    return fetch


async def test_legacy_registered_paid_user_sees_active_subscription_in_spa(tmp_db, panel, monkeypatch):
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    email = "legacy-paid@example.com"
    password = "legacypass123"
    calls: list = []
    monkeypatch.setattr(web_app, "create_payment", _fake_create_payment(calls))

    client = TestClient(TestServer(_legacy_app()))
    await client.start_server()
    try:
        r = await client.post(
            "/register", data={"email": email, "password": password}, allow_redirects=False
        )
        assert r.status == 302
        sid = r.cookies["session_id"].value
        site_user = await db.get_site_user_by_email(email)
        assert site_user is not None and site_user["telegram_id"] is None
        site_user_id = int(site_user["id"])

        r = await client.get(
            "/buy/month", cookies={"session_id": sid}, allow_redirects=False
        )
        assert r.status == 302
        assert r.headers["Location"] == PAY_URL
        assert calls and calls[0]["sub_id"] == -site_user_id
        payment = await db.get_payment(PAY_ID)
        assert payment and int(payment["telegram_id"]) == -site_user_id

        monkeypatch.setattr(
            yookassa_service, "fetch_payment", _fake_fetch(-site_user_id)
        )
        result = await payment_fulfillment.fulfill_payment(PAY_ID)
        assert result["status"] == "fulfilled"
        paid = await db.get_customer(-site_user_id)
        assert paid and int(paid["expires_at"]) > int(time.time())

        profile = await client.get("/profile", cookies={"session_id": sid})
        assert profile.status == 200
        profile_text = await profile.text()
        assert "Ваша подписка" in profile_text
        assert "Активна" in profile_text
    finally:
        await client.close()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_spa_app()), base_url="http://t"
    ) as spa:
        login = await spa.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        assert login.status_code == 200, login.text
        token = spa.cookies.get("ksid") or login.cookies.get("ksid")
        assert token
        status = await spa.get("/api/v1/status", cookies={"ksid": token})
        assert status.status_code == 200, status.text
        data = status.json()
        assert data["id"] == -site_user_id
        assert data["active"] is True
        me = await spa.get("/api/v1/auth/me", cookies={"ksid": token})
        assert me.status_code == 200
        assert me.json()["user_id"] == -site_user_id

    async with db.conn() as conn:
        rows = (
            await (
                await conn.execute("SELECT telegram_id FROM customers WHERE email = ?", (email,))
            ).fetchall()
        )
    assert [int(r["telegram_id"]) for r in rows] == [-site_user_id]


async def test_spa_registered_user_can_buy_with_ksid_cookie(tmp_db, panel, monkeypatch):
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    email = "spa-buyer@example.com"
    password = "spapass123"
    calls: list = []
    monkeypatch.setattr(web_app, "create_payment", _fake_create_payment(calls))

    fa = _spa_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fa), base_url="http://t"
    ) as spa:
        reg = await spa.post(
            "/api/v1/auth/register", json={"email": email, "password": password}
        )
        assert reg.status_code == 200, reg.text
        uid = int(reg.json()["user_id"])
        token = spa.cookies.get("ksid") or reg.cookies.get("ksid")
        assert token

        client = TestClient(TestServer(_legacy_app()))
        await client.start_server()
        try:
            r = await client.get(
                "/buy/month", cookies={"ksid": token}, allow_redirects=False
            )
            assert r.status == 302
            assert r.headers["Location"] == PAY_URL
            assert calls and calls[0]["sub_id"] == uid
            payment = await db.get_payment(PAY_ID)
            assert payment and int(payment["telegram_id"]) == uid

            monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(uid))
            success = await client.get("/pay/success", cookies={"ksid": token})
            assert success.status == 200
            text = await success.text()
            assert "Подписка активирована" in text
        finally:
            await client.close()

        status = await spa.get("/api/v1/status", cookies={"ksid": token})
        assert status.status_code == 200, status.text
        data = status.json()
        assert data["id"] == uid
        assert data["active"] is True


async def test_existing_split_customer_heals_on_spa_login(tmp_db, panel):
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    email = "split@example.com"
    password = "splitpass123"
    now = int(time.time())
    legacy_hash = web_app._hash_password(password)
    async with db.conn() as conn:
        site_user_id = int(
            (
                await (
                    await conn.execute(
                        "INSERT INTO site_users (email, username, password_hash, "
                        "referral_code, created_at) VALUES (?, ?, ?, ?, ?) RETURNING id",
                        (email, "split", legacy_hash, "refsplit", now),
                    )
                ).fetchone()
            )["id"]
        )
        canonical_id = -site_user_id
        await conn.execute(
            "INSERT INTO customers (telegram_id, username, wdtt_password, expires_at, "
            "plan_id, server_id, created_at, sub_token) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                canonical_id,
                "split",
                "pw-paid",
                now + 30 * 86400,
                "month",
                1,
                now,
                "sub-token-split",
            ),
        )
        # Simulate the old SPA adoption bug: a separate positive row with email.
        orphan_id = 700001
        await conn.execute(
            "INSERT INTO customers (telegram_id, email, password_hash, "
            "is_email_verified, expires_at, plan_id, created_at, sub_token) "
            "VALUES (?, ?, ?, 1, 0, NULL, ?, ?)",
            (orphan_id, email, hash_password(password), now, "sub-token-orphan"),
        )

    assert orphan_id != canonical_id
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_spa_app()), base_url="http://t"
    ) as spa:
        login = await spa.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        assert login.status_code == 200, login.text
        assert int(login.json()["user_id"]) == canonical_id
        token = spa.cookies.get("ksid") or login.cookies.get("ksid")
        status = await spa.get("/api/v1/status", cookies={"ksid": token})
        assert status.status_code == 200, status.text
        data = status.json()
        assert data["id"] == canonical_id
        assert data["active"] is True

    async with db.conn() as conn:
        rows = (
            await (
                await conn.execute(
                    "SELECT telegram_id, email, password_hash FROM customers WHERE email = ?",
                    (email,),
                )
            ).fetchall()
        )
        orphan = await (
            await conn.execute(
                "SELECT email, password_hash FROM customers WHERE telegram_id = ?",
                (orphan_id,),
            )
        ).fetchone()
    assert [int(r["telegram_id"]) for r in rows] == [canonical_id]
    assert rows[0]["password_hash"]
    assert orphan is not None and orphan["email"] is None


async def test_spa_session_token_for_paid_legacy_account_is_recognized(tmp_db, panel):
    """Old ksid token issued to the orphan positive row still resolves to paid row."""
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    email = "oldtoken@example.com"
    password = "oldtokenpass123"
    now = int(time.time())
    async with db.conn() as conn:
        site_user_id = int(
            (
                await (
                    await conn.execute(
                        "INSERT INTO site_users (email, username, password_hash, "
                        "referral_code, created_at) VALUES (?, ?, ?, ?, ?) RETURNING id",
                        (email, "oldtoken", web_app._hash_password(password), "refold", now),
                    )
                ).fetchone()
            )["id"]
        )
        canonical_id = -site_user_id
        await conn.execute(
            "INSERT INTO customers (telegram_id, username, wdtt_password, expires_at, "
            "plan_id, server_id, created_at, sub_token) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (canonical_id, "oldtoken", "pw-paid", now + 30 * 86400, "month", 1, now, "tok-old"),
        )
        orphan_id = 700002
        await conn.execute(
            "INSERT INTO customers (telegram_id, email, password_hash, "
            "is_email_verified, expires_at, plan_id, created_at, sub_token) "
            "VALUES (?, ?, ?, 1, 0, NULL, ?, ?)",
            (orphan_id, email, hash_password(password), now, "tok-orphan"),
        )

    token = create_website_session(orphan_id, config.TELEGRAM_TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_spa_app()), base_url="http://t"
    ) as spa:
        status = await spa.get("/api/v1/status", cookies={"ksid": token})
        assert status.status_code == 200, status.text
        data = status.json()
        assert data["id"] == canonical_id
        assert data["active"] is True
        me = await spa.get("/api/v1/auth/me", cookies={"ksid": token})
        assert me.status_code == 200
        assert me.json()["user_id"] == canonical_id


async def test_legacy_login_links_spa_customer_and_shows_active_profile(tmp_db, panel, monkeypatch):
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    email = "spa-paid-legacy@example.com"
    password = "spapass123"
    calls: list = []
    monkeypatch.setattr(web_app, "create_payment", _fake_create_payment(calls))
    monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(1))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_spa_app()), base_url="http://t"
    ) as spa:
        reg = await spa.post(
            "/api/v1/auth/register", json={"email": email, "password": password}
        )
        assert reg.status_code == 200, reg.text
        uid = int(reg.json()["user_id"])
        assert uid > 0
        token = spa.cookies.get("ksid") or reg.cookies.get("ksid")
        assert token

    calls.clear()
    client = TestClient(TestServer(_legacy_app()))
    await client.start_server()
    try:
        buy = await client.get(
            "/buy/month", cookies={"ksid": token}, allow_redirects=False
        )
        assert buy.status == 302
        assert buy.headers["Location"] == PAY_URL
        assert calls and calls[0]["sub_id"] == uid
        success = await client.get(
            "/pay/success", cookies={"ksid": token}, allow_redirects=False
        )
        assert success.status == 200
        assert "Подписка активирована" in await success.text()

        login = await client.post(
            "/login",
            data={"email": email, "password": password},
            allow_redirects=False,
        )
        assert login.status == 302
        sid = login.cookies["session_id"].value
        site_user = await db.get_site_user_by_email(email)
        assert site_user is not None
        assert int(site_user["telegram_id"] or 0) == uid

        profile = await client.get("/profile", cookies={"session_id": sid})
        assert profile.status == 200
        text = await profile.text()
        assert "Ваша подписка" in text
        assert "Активна" in text
    finally:
        await client.close()


async def test_legacy_pay_success_activates_payment_and_cabinet(tmp_db, panel, monkeypatch):
    await db.init_db()
    await db.upsert_plan("month", "Месяц", 30, 249.0, 200, 4)
    email = "legacy-success@example.com"
    password = "legacypass123"
    calls: list = []
    monkeypatch.setattr(web_app, "create_payment", _fake_create_payment(calls))

    client = TestClient(TestServer(_legacy_app()))
    await client.start_server()
    try:
        reg = await client.post(
            "/register", data={"email": email, "password": password}, allow_redirects=False
        )
        assert reg.status == 302
        sid = reg.cookies["session_id"].value
        site_user = await db.get_site_user_by_email(email)
        assert site_user is not None
        sub_id = -int(site_user["id"])

        buy = await client.get(
            "/buy/month", cookies={"session_id": sid}, allow_redirects=False
        )
        assert buy.status == 302
        assert calls and calls[0]["sub_id"] == sub_id

        monkeypatch.setattr(yookassa_service, "fetch_payment", _fake_fetch(sub_id))
        success = await client.get("/pay/success", cookies={"session_id": sid})
        assert success.status == 200
        assert "Подписка активирована" in await success.text()
        payment = await db.get_payment(PAY_ID)
        assert payment and payment["status"] == "fulfilled"
        paid = await db.get_customer(sub_id)
        assert paid and int(paid["expires_at"]) > int(time.time())

        profile = await client.get("/profile", cookies={"session_id": sid})
        assert profile.status == 200
        assert "Активна" in await profile.text()
    finally:
        await client.close()


async def test_spa_register_gets_positive_id_when_only_negative_customers_exist(tmp_db):
    await db.init_db()
    now = int(time.time())
    async with db.conn() as conn:
        await conn.execute(
            "INSERT INTO customers (telegram_id, expires_at, plan_id, created_at) "
            "VALUES (-1, 0, NULL, ?)",
            (now,),
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_spa_app()), base_url="http://t"
    ) as spa:
        reg = await spa.post(
            "/api/v1/auth/register",
            json={"email": "positive@example.com", "password": "positivepass"},
        )
        assert reg.status_code == 200, reg.text
        uid = int(reg.json()["user_id"])
        assert uid > 0
        token = spa.cookies.get("ksid") or reg.cookies.get("ksid")
        status = await spa.get("/api/v1/status", cookies={"ksid": token})
        assert status.status_code == 200, status.text
        assert status.json()["id"] == uid
        assert status.json()["active"] is False
