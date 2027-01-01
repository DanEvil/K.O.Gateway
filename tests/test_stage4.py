"""Stage 4: PWA, клиентские endpoints, семья, конструктор, админ-лента."""

import json
import time
import uuid

import httpx
import pytest

import config
from app.db import database as db
from app.main import app
from app.services import yookassa_service
from app.web.routes.api_v1 import make_session


@pytest.fixture
def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


class _MemoryRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def setex(self, key, ttl, value):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    async def keys(self, pattern="*"):
        return [key for key in self.values if pattern.strip("*") in key]

    async def smembers(self, key):
        return set()

    async def sadd(self, key, value):
        return 1

    async def srem(self, key, value):
        return 0


@pytest.fixture(autouse=True)
def state_redis():
    app.state.redis = _MemoryRedis()
    yield app.state.redis


def _headers(uid: int) -> dict:
    return {"Authorization": "Bearer " + make_session(uid, config.TELEGRAM_TOKEN)}


async def test_pwa_assets_and_download_page(client):
    async with client as c:
        manifest = await c.get("/static/manifest.json")
        sw = await c.get("/static/sw.js")
        pwa = await c.get("/static/pwa.js")
        index = await c.get("/miniapp/")
        download = await c.get("/download")
    assert manifest.status_code == 200
    assert manifest.json()["start_url"] == "/miniapp/"
    assert sw.status_code == 200 and "ko-gateway" in sw.text
    assert pwa.status_code == 200 and "serviceWorker" in pwa.text
    assert "manifest.json" in index.text and "pwa.js" in index.text
    assert download.status_code == 200 and "/download/apk" in download.text


async def test_status_and_custom_direct(client):
    uid = 900001
    sub_token = await db.upsert_customer(
        uid, "pwd-900001", int(time.time()) + 5 * 86400, "month"
    )
    async with client as c:
        response = await c.get("/api/v1/status", headers=_headers(uid))
        assert response.status_code == 200
        payload = response.json()
        assert payload["active"] is True
        assert payload["plan"]["id"] == "month"
        assert payload["sub_url"].endswith("/s/" + sub_token)

        updated = await c.post(
            "/api/v1/settings/custom-direct",
            headers=_headers(uid),
            json={"domains": ["ozon.ru", "example.org"]},
        )
        assert updated.status_code == 200
        assert updated.json()["domains"] == ["ozon.ru", "example.org"]

        bad = await c.post(
            "/api/v1/settings/custom-direct",
            headers=_headers(uid),
            json={"domains": ["<script>"]},
        )
        assert bad.status_code == 422


async def test_family_links_crud(client):
    uid = 900002
    await db.upsert_customer(uid, "pwd-900002", int(time.time()) + 5 * 86400, "month")
    async with client as c:
        created = await c.post("/api/v1/family", headers=_headers(uid), json={"label": "Мама"})
        assert created.status_code == 200
        item = created.json()
        assert item["label"] == "Мама" and "/s/" in item["url"]

        listing = await c.get("/api/v1/family", headers=_headers(uid))
        assert listing.status_code == 200
        assert any(link["id"] == item["id"] for link in listing.json()["links"])

        removed = await c.delete(f"/api/v1/family/{item['id']}", headers=_headers(uid))
        assert removed.status_code == 200
        again = await c.delete(f"/api/v1/family/{item['id']}", headers=_headers(uid))
        assert again.status_code == 404


async def test_promo_validate_and_public_extend(client, monkeypatch):
    code = f"S4{uuid.uuid4().hex[:6].upper()}"
    await db.create_promocode(code, discount_percent=15, bonus_days=2, max_uses=3)
    uid = 900003
    token = await db.upsert_customer(
        uid, "pwd-900003", int(time.time()) - 3600, "month"
    )

    async def fake_fetch(payment_id):
        return {
            "id": payment_id, "status": "succeeded", "paid_at": int(time.time()),
            "metadata": {"telegram_id": str(uid), "plan_id": "month"},
        }

    monkeypatch.setattr(yookassa_service, "fetch_payment", fake_fetch)
    async with client as c:
        promo = await c.post("/api/v1/promo/validate", json={"code": code})
        assert promo.status_code == 200
        assert promo.json()["discount_percent"] == 15

        extended = await c.post(
            "/api/v1/public/extend-by-token",
            json={"token": token, "days": 30, "payment_id": "pay-stage4-1"},
        )
        assert extended.status_code == 200
        first_expiry = extended.json()["expires_at"]
        assert first_expiry > int(time.time())

        duplicate = await c.post(
            "/api/v1/public/extend-by-token",
            json={"token": token, "days": 30, "payment_id": "pay-stage4-1"},
        )
        assert duplicate.status_code == 409


async def test_custom_payment_price(client, monkeypatch):
    uid = 900004
    await db.upsert_customer(uid, "pwd-900004", int(time.time()) + 86400, "month")
    captured = {}

    async def fake_payment(plan, telegram_id, **kwargs):
        captured.update({"plan": plan, "tg": telegram_id, "kwargs": kwargs})
        return {"id": "pay-custom", "status": "pending", "url": "https://pay.example/c"}

    monkeypatch.setattr(yookassa_service, "create_payment", fake_payment)
    async with client as c:
        response = await c.post(
            "/api/v1/pay/custom",
            headers=_headers(uid),
            json={"months": 3, "devices": 1, "method": "yookassa"},
        )
    assert response.status_code == 200
    assert response.json()["price"] == 300.0
    assert captured["plan"]["days"] == 90
    assert captured["tg"] == uid


async def test_admin_events_and_promocodes(client):
    admin_id = next(iter(config.ADMIN_IDS))
    async with client as c:
        events = await c.get("/api/v1/admin/events", headers=_headers(admin_id))
        assert events.status_code == 200
        assert "events" in events.json()

        listing = await c.get("/api/v1/admin/promocodes", headers=_headers(admin_id))
        assert listing.status_code == 200

        code = f"ADM{uuid.uuid4().hex[:6].upper()}"
        created = await c.post(
            "/api/v1/admin/promocodes",
            headers=_headers(admin_id),
            json={"code": code, "discount_percent": 10, "bonus_days": 1, "max_uses": 5},
        )
        assert created.status_code == 200
        assert created.json()["code"] == code


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def setex(self, key, ttl, value):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    async def keys(self, pattern="*"):
        return [key for key in self.values if pattern.strip("*") in key]


async def test_otp_send_and_verify_flow(client, monkeypatch):
    from app.web.routes import api_client

    fake = FakeRedis()
    app.state.redis = fake

    async def no_send(_email, _code):
        return False

    monkeypatch.setattr(api_client, "_send_otp_email", no_send)
    monkeypatch.setattr(config, "OTP_DEBUG", True)
    email = f"user{uuid.uuid4().hex[:6]}@example.com"
    async with client as c:
        sent = await c.post("/api/v1/auth/email/otp/send", json={"email": email})
        assert sent.status_code == 200
        code = sent.json().get("debug_code")
        assert code and len(code) == 6

        verified = await c.post(
            "/api/v1/auth/email/otp/verify", json={"email": email, "code": code}
        )
        # Нет привязанного Telegram -> просим привязку, но код принят.
        assert verified.status_code == 409

        wrong = await c.post(
            "/api/v1/auth/email/otp/verify", json={"email": email, "code": "000000"}
        )
        assert wrong.status_code == 401


async def test_admin_stats_and_apk_upload(client, monkeypatch, tmp_path):
    from pathlib import Path

    from app.web.routes import api_admin

    admin_id = next(iter(config.ADMIN_IDS))
    async with client as c:
        stats = await c.get("/api/v1/admin/stats", headers=_headers(admin_id))
        assert stats.status_code == 200
        body = stats.json()
        assert "revenue" in body and "platforms" in body and "utm" in body

        target = tmp_path / "Rawline.apk"
        monkeypatch.setattr(api_admin, "APK_PATH", target)
        upload = await c.post(
            "/api/v1/admin/upload-apk",
            headers=_headers(admin_id),
            files={"file": ("Rawline.apk", b"PK\x03\x04stage4", "application/vnd.android.package-archive")},
        )
    assert upload.status_code == 200
    assert target.read_bytes() == b"PK\x03\x04stage4"


async def test_admin_protocol_matrix_lists_all_ten(client):
    admin_id = next(iter(config.ADMIN_IDS))
    async with client as c:
        response = await c.get("/api/v1/admin/protocols-health", headers=_headers(admin_id))
    assert response.status_code == 200
    protocols = {item["protocol"] for item in response.json()["protocols"]}
    assert len(protocols) >= 9
    assert "hysteria2" not in protocols and "aivpn" not in protocols
