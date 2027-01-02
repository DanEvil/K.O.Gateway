"""Smoke tests for the unified FastAPI entry point."""

import asyncio
import base64
import json
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import aiosqlite
import pytest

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


@pytest.mark.skip(reason="Stage 3: /sub/{token} generator will implement profile output")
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
    assert first.headers["profile-title"] == "K.O. Gateway"
    assert first.headers["profile-update-interval"] == "6"
    assert first.headers["subscription-userinfo"].startswith("upload=0; download=0; total=0; expire=")


async def test_lifespan_starts_and_stops_scheduler():
    async with app.router.lifespan_context(app):
        scheduler = app.state.scheduler
        assert scheduler is not None and scheduler.running
        job_ids = {job.id for job in scheduler.get_jobs()}
        assert {
            "ruleset_updater",
            "protocol_health",
            "sub_domain_rotation",
            "encrypted_backup",
            "winback",
        } <= job_ids
        assert app.state.redis is not None
        assert app.state.tg_notifier is not None
        assert app.state.device_limiter is not None

    assert not scheduler.running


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


async def test_miniapp_api_me_survives_without_device_limiter(monkeypatch):
    """Регресс: /api/me не должен падать, если limiter недоступен в app.state."""
    import bot as botmod
    from app.web.routes import api_miniapp
    from app.web.routes.api_v1 import make_session

    async def fake_customer(uid):
        return {
            "telegram_id": uid,
            "wdtt_password": "panel-key",
            "expires_at": int(time.time()) + 86400,
            "plan_id": "month",
            "server_id": 1,
        }

    async def fake_plan(_plan_id):
        return {"id": "month", "max_devices": 3, "traffic_gb": 0}

    async def no_panel(_server_id):
        raise RuntimeError("panel offline")

    monkeypatch.setattr(api_miniapp, "get_customer", fake_customer)
    monkeypatch.setattr(api_miniapp, "has_used_trial", AsyncMock(return_value=False))
    monkeypatch.setattr(api_miniapp, "get_plan", fake_plan)
    monkeypatch.setattr(botmod, "get_client", no_panel)
    monkeypatch.setattr(app.state, "device_limiter", None, raising=False)

    token = make_session(555, main.config.TELEGRAM_TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            "/api/me", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["has_subscription"] is True
    assert payload["device_count"] == 0
    assert payload["device_limit"] == 3
    assert payload["links"] is None
    assert payload["traffic"] is None


def _configure_vless(monkeypatch):
    monkeypatch.setattr(main.config, "VLESS_ENABLED", True)
    monkeypatch.setattr(main.config, "VLESS_PER_USER", False)
    monkeypatch.setattr(main.config, "VLESS_UUID", "00000000-0000-4000-8000-000000000001")
    monkeypatch.setattr(main.config, "VLESS_SERVER", "vpn.example.test")
    monkeypatch.setattr(main.config, "VLESS_PORT", 444)
    monkeypatch.setattr(main.config, "VLESS_SECURITY", "reality")
    monkeypatch.setattr(main.config, "VLESS_PROTOCOL", "tcp")
    monkeypatch.setattr(main.config, "VLESS_FLOW", "xtls-rprx-vision")
    monkeypatch.setattr(main.config, "VLESS_SNI", "ya.ru")
    monkeypatch.setattr(main.config, "VLESS_PUBLIC_KEY", "pub-key")
    monkeypatch.setattr(main.config, "VLESS_SHORT_ID", "8a9eea9a38c41c52")
    monkeypatch.setattr(main.config, "VLESS_REMARK", "K.O. Gateway VLESS")
    monkeypatch.setattr(main.config, "VLESS_REALITY_XHTTP_PORT", 20443)
    monkeypatch.setattr(main.config, "VLESS_REALITY_XHTTP_HOST", "vpn.example.test")
    monkeypatch.setattr(main.config, "VLESS_REALITY_XHTTP_PATH", "/xhttp")
    monkeypatch.setattr(main.config, "VLESS_XHTTP_ENABLED", True)
    monkeypatch.setattr(main.config, "VLESS_XHTTP_HOST", "sub.example.test")
    monkeypatch.setattr(main.config, "VLESS_XHTTP_PORT", 443)
    monkeypatch.setattr(main.config, "VLESS_XHTTP_PATH", "/xhttp")
    monkeypatch.setattr(main.config, "VLESS_XHTTP_SUB_PATHS", "/xhttp:K.O. Gateway")
    monkeypatch.setattr(main.config, "VLESS_XHTTP_OF_UUID", "")
    monkeypatch.setattr(main.config, "CDN_HOST", "")
    monkeypatch.setattr(main.config, "CDN_XHTTP_ENABLED", True)
    monkeypatch.setattr(main.config, "CDN_XHTTP_HOST", "cdn-xhttp.example.test")
    monkeypatch.setattr(main.config, "CDN_XHTTP_PATH", "/cdn-bjitd7uqe9.json")
    monkeypatch.setattr(main.config, "CDN_XHTTP_SESSION_KEY", "sk")
    monkeypatch.setattr(main.config, "CDN_XHTTP_SEQ_KEY", "sq")
    monkeypatch.setattr(main.config, "CDN_XHTTP_PAD_KEY", "pk")
    monkeypatch.setattr(main.config, "CDN_XHTTP_PAD_HEADER", "X-Client-Pad")
    monkeypatch.setattr(main.config, "CDN_XHTTP_COOKIE", "")
    monkeypatch.setattr(main.config, "CDN_XHTTP_MAX_CONCURRENCY", "8-16")
    monkeypatch.setattr(main.config, "YC_SERVERLESS_HOST", "")
    monkeypatch.setattr(main.config, "BS_ENTRY_ENABLED", False)
    monkeypatch.setattr(main.config, "RU_EXIT_ENABLED", False)
    monkeypatch.setattr(main.config, "HYSTERIA2_ENABLED", True)
    monkeypatch.setattr(main.config, "HYSTERIA2_SERVER", "78.17.16.23")
    monkeypatch.setattr(main.config, "HYSTERIA2_PORT", 444)
    monkeypatch.setattr(main.config, "HYSTERIA2_PASSWORD", "hy-auth-secret")
    monkeypatch.setattr(main.config, "HYSTERIA2_SNI", "hy.example.test")
    monkeypatch.setattr(main.config, "HYSTERIA2_OBFS", "salamander")
    monkeypatch.setattr(main.config, "HYSTERIA2_OBFS_PASSWORD", "hy-obfs-secret")
    monkeypatch.setattr(main.config, "HYSTERIA2_INSECURE", True)
    monkeypatch.setattr(main.config, "BRAND_NAME", "K.O. Gateway")


async def test_happ_subscription_returns_base64_vless_list(monkeypatch):
    """/s/{token} должен отдавать Happ base64-список vless://, а не sing-box JSON."""
    _configure_vless(monkeypatch)

    async def get_customer(_token):
        return {
            "telegram_id": 777,
            "wdtt_password": "panel-user",
            "server_id": 1,
            "expires_at": int(time.time()) + 3600,
        }

    async def passthrough(customer):
        return customer

    monkeypatch.setattr(main, "get_customer_by_subscription_token", get_customer)
    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/s/token-1", headers={"User-Agent": "Happ/1.9 iPhone"})

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["profile-title"] == "K.O. Gateway"
    decoded = base64.b64decode(response.text).decode()
    lines = decoded.splitlines()
    assert len(lines) == 2
    vless = [line for line in lines if line.startswith("vless://")]
    hy2 = [line for line in lines if line.startswith("hy2://")]
    assert len(vless) == 1 and len(hy2) == 1
    assert "type=xhttp" in vless[0] and "security=tls" in vless[0]
    assert "mode=packet-up" in vless[0]
    assert "00000000-0000-4000-8000-000000000001" in vless[0]
    assert not any("vpn.example.test" in line for line in lines)
    assert response.headers["subscription-userinfo"].startswith("upload=0; download=0")


async def test_legacy_vless_sub_endpoint_returns_base64(monkeypatch):
    """Старые импорты /vless-sub?u=<uuid> должны продолжать работать."""
    _configure_vless(monkeypatch)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/vless-sub", params={"u": "11111111-2222-4333-8444-555555555555"}
        )

    assert response.status_code == 200, response.text
    decoded = base64.b64decode(response.text).decode()
    assert decoded.count("vless://") == 1
    assert decoded.count("hy2://") == 1
    assert "11111111-2222-4333-8444-555555555555" in decoded
    assert response.headers["content-disposition"].startswith("attachment")


async def test_vless_links_require_configuration(monkeypatch):
    monkeypatch.setattr(main.config, "VLESS_ENABLED", False)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/vless-sub")

    assert response.status_code == 404


def test_personal_uuid_is_used_on_every_transport(monkeypatch):
    """Per-user UUID должен подставляться во все VLESS-ссылки."""
    from app.services import vless_links

    _configure_vless(monkeypatch)
    monkeypatch.setattr(
        main.config,
        "VLESS_XHTTP_SUB_PATHS",
        "/xhttp:K.O. Gateway,/xhttp-of:K.O. Gateway (резерв)",
    )
    monkeypatch.setattr(
        main.config, "VLESS_XHTTP_OF_UUID", "00000000-0000-4000-8000-000000000099"
    )

    body = vless_links.build_subscription("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
    links = base64.b64decode(body).decode().splitlines()

    assert len(links) == 2
    vless = [link for link in links if link.startswith("vless://")]
    assert len(vless) == 1
    assert "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" in vless[0]
    assert any(link.startswith("hy2://") for link in links)


def test_vless_server_payload_covers_all_inbounds(monkeypatch):
    """adu должен добавлять клиента во все транспорты, flow — только в TCP."""
    import json as json_module

    from app.services import vless_server

    _configure_vless(monkeypatch)
    monkeypatch.setattr(vless_server.config, "VLESS_XHTTP_ENABLED", True)
    monkeypatch.setattr(
        vless_server.config, "VLESS_REALITY_XHTTP_INBOUND_TAG", "vless-xhttp-reality-in"
    )

    payload = json_module.loads(
        vless_server._all_inbounds_json(
            [{"id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "email": "tg1", "flow": "xtls-rprx-vision"}]
        )
    )
    by_tag = {inbound["tag"]: inbound for inbound in payload["inbounds"]}

    assert set(by_tag) == {
        "vless-in",
        "vless-xhttp-in",
        "vless-xhttp-of-in",
        "vless-xhttp-reality-in",
    }
    assert by_tag["vless-in"]["settings"]["clients"][0]["flow"] == "xtls-rprx-vision"
    assert "flow" not in by_tag["vless-xhttp-in"]["settings"]["clients"][0]
    assert "flow" not in by_tag["vless-xhttp-of-in"]["settings"]["clients"][0]
    assert "flow" not in by_tag["vless-xhttp-reality-in"]["settings"]["clients"][0]
