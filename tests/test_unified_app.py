"""Smoke tests for the unified FastAPI entry point."""

import asyncio
import base64
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import aiosqlite

import app.main as main
import db
from app.main import app


async def test_health_and_site_are_served_by_fastapi():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        health = await client.get("/health")
        site = await client.get("/")

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert site.status_code == 200
    assert "K.O. Gateway" in site.text


async def test_miniapp_and_frontend_assets_are_served_from_app_web_static():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        miniapp = await client.get("/miniapp/")
        asset = await client.get("/static/app.js")

    assert miniapp.status_code == 200
    assert asset.status_code == 200
    assert "window.__brand" in miniapp.text


async def test_public_subscription_endpoint_caches_the_generated_text(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.ttls = {}

        async def get(self, key):
            return self.values.get(key)

        async def set(self, key, value, ex):
            self.values[key] = value
            self.ttls[key] = ex

    redis = FakeRedis()
    customer_lookups = 0

    async def get_customer(_token):
        nonlocal customer_lookups
        customer_lookups += 1
        return {
            "wdtt_password": "panel-user",
            "server_id": 1,
            "expires_at": int(datetime.now().timestamp()) + 3600,
        }

    monkeypatch.setattr(main, "get_customer_by_subscription_token", get_customer)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    monkeypatch.setattr(main.config, "VLESS_ENABLED", True)
    monkeypatch.setattr(main.config, "VLESS_SECURITY", "tls")
    monkeypatch.setattr(main.config, "VLESS_PROTOCOL", "tcp")
    monkeypatch.setattr(main.config, "VLESS_TLS", True)
    monkeypatch.setattr(main.config, "VLESS_PER_USER", False)
    monkeypatch.setattr(main.config, "VLESS_UUID", "00000000-0000-4000-8000-000000000001")
    monkeypatch.setattr(main.config, "VLESS_SERVER", "vpn.example.test")
    monkeypatch.setattr(main.config, "VLESS_PORT", 443)
    monkeypatch.setattr(main.config, "BRAND_NAME", "K.O. Gateway")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        first = await client.get("/sub/token-1", headers={"User-Agent": "Rawline Android"})
        second = await client.get("/sub/token-1", headers={"User-Agent": "Rawline Android"})
        ios = await client.get("/sub/token-1", headers={"User-Agent": "Happ iPhone"})

    assert first.status_code == second.status_code == 200
    assert ios.status_code == 200
    android_profile = json.loads(first.text)
    ios_profile = json.loads(ios.text)
    assert android_profile["outbounds"][0]["server"] == "vpn.example.test"
    assert android_profile["outbounds"][0]["tag"].endswith("(android)")
    assert ios_profile["outbounds"][0]["tag"].endswith("(ios)")
    assert customer_lookups == 3
    assert set(redis.values) == {"sub:token-1:android", "sub:token-1:ios"}
    assert all(ttl == 600 for ttl in redis.ttls.values())
    assert first.headers["profile-title"] == base64.b64encode(b"K.O. Gateway").decode()
    assert first.headers["profile-update-interval"] == "6"
    assert first.headers["subscription-userinfo"].startswith("upload=0; download=0; total=0; expire=")


async def test_lifespan_starts_scheduler_and_telegram_polling(monkeypatch):
    polling_started = asyncio.Event()

    class Dispatcher:
        async def start_polling(self, _bot):
            polling_started.set()
            await asyncio.Future()

    async def initialize_bot(scheduler):
        return Dispatcher()

    def schedule_jobs(scheduler):
        scheduler.add_job(
            lambda: None,
            "date",
            run_date=datetime.now() + timedelta(days=1),
            id="test-job",
        )

    shutdown = AsyncMock()
    monkeypatch.setattr(main.bot, "initialize_bot", initialize_bot)
    monkeypatch.setattr(main.bot, "schedule_background_jobs", schedule_jobs)
    monkeypatch.setattr(main.bot, "shutdown_bot", shutdown)

    async with app.router.lifespan_context(app):
        await asyncio.wait_for(polling_started.wait(), timeout=1)
        assert main._scheduler is not None and main._scheduler.running
        assert [job.id for job in main._scheduler.get_jobs()] == ["test-job"]

    shutdown.assert_awaited_once()
    assert main._scheduler is None


async def test_existing_subscription_and_payment_survive_schema_migration(tmp_path, monkeypatch):
    database_path = tmp_path / "live-data.db"
    monkeypatch.setattr(db, "DB_PATH", str(database_path))

    async with aiosqlite.connect(database_path) as connection:
        await connection.executescript(
            """
            CREATE TABLE customers (
                telegram_id INTEGER PRIMARY KEY,
                username TEXT,
                wdtt_password TEXT,
                expires_at INTEGER NOT NULL DEFAULT 0,
                plan_id TEXT,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                username TEXT,
                payment_id TEXT NOT NULL UNIQUE,
                plan_id TEXT NOT NULL,
                amount TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                paid_at INTEGER
            );
            INSERT INTO customers VALUES (123, 'customer', 'vpn-key', 2000000000, 'month', 100);
            INSERT INTO payments VALUES (1, 123, 'customer', 'payment-1', 'month', '249.00', 'paid', 101, 102);
            """
        )

    await db.init_db()
    customer = await db.get_customer(123)
    payment = await db.get_payment("payment-1")

    assert customer["expires_at"] == 2_000_000_000
    assert payment["status"] == "paid"
    assert payment["amount"] == "249.00"
