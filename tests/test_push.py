"""Web Push: подписка устройства и экстренная рассылка конфигов."""

import json
import time

import httpx
import pywebpush

from app.core import config
from app.db import database as db
from app.main import app
from app.web.routes import api_admin
from app.web.routes.api_v1 import make_session


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_push_subscribe_requires_auth_and_saves():
    await db.init_db()
    endpoint = f"https://push.example.test/{time.time_ns()}"
    payload = {
        "endpoint": endpoint,
        "p256dh": "BHcVhDffH3APWfMCZ_kP2_CUhV6t4M-Kul5C6NfUtFfb7uj-ar9NaDMdsc8ftvJgaGoF6XnfYvd1ea4W52IpYs8",
        "auth": "ytY3eg_O5Lt6vdFq7K7mEQ",
    }
    async with _client() as c:
        unauth = await c.post("/api/v1/push/subscribe", json=payload)
        token = make_session(970001, config.TELEGRAM_TOKEN or "test-token")
        saved = await c.post(
            "/api/v1/push/subscribe", json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
    assert unauth.status_code == 401
    assert saved.status_code == 200
    rows = await db.list_push_subscriptions()
    assert any(row["endpoint"] == endpoint and row["user_id"] == 970001 for row in rows)
    await db.delete_push_subscription(endpoint)


async def test_admin_emergency_push_broadcasts_config(monkeypatch):
    await db.init_db()
    sent = []

    def fake_webpush(**kwargs):
        sent.append(json.loads(kwargs["data"]))

    async def fake_subs():
        return [{
            "endpoint": "https://push.example.test/abc",
            "p256dh": "BHcVhDffH3APWfMCZ_kP2_CUhV6t4M-Kul5C6NfUtFfb7uj-ar9NaDMdsc8ftvJgaGoF6XnfYvd1ea4W52IpYs8",
            "auth": "ytY3eg_O5Lt6vdFq7K7mEQ",
            "sub_token": "subTOKEN123",
        }]

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    monkeypatch.setattr(api_admin.db_repo, "list_push_subscriptions", fake_subs)
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "public")
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "private")
    monkeypatch.setattr(config, "VAPID_SUBJECT", "mailto:test@example.com")
    app.dependency_overrides[api_admin.require_admin] = lambda: 1
    try:
        async with _client() as c:
            response = await c.post(
                "/api/v1/admin/push-emergency-config",
                json={"domain": "new.example.test", "key": "vless://fallback"},
            )
    finally:
        app.dependency_overrides.pop(api_admin.require_admin, None)

    assert response.status_code == 200, response.text
    assert response.json()["sent"] == 1
    assert sent and sent[0]["config_url"] == "https://new.example.test/s/subTOKEN123"
    assert sent[0]["apply_url"] == "https://new.example.test/connect/subTOKEN123"
    assert sent[0]["config"] == "vless://fallback"


def test_sw_handles_push_and_caches_emergency_config():
    source = open("app/web/static/sw.js", encoding="utf-8").read()
    assert "addEventListener('push'" in source
    assert "ko-emergency-v1" in source
    assert "showNotification" in source
    assert "/emergency-config" in source
    assert "Нажмите для применения" in source


async def test_sos_page_lightweight_and_self_contained():
    """GET /sos — <15 КБ, без внешних зависимостей, с экранированием токена."""
    async with _client() as c:
        resp = await c.get("/sos", params={"token": "abcDEF12345_-xyz"})
    assert resp.status_code == 200
    body = resp.text
    assert len(body.encode("utf-8")) < 15 * 1024
    assert "abcDEF12345_-xyz" in body
    assert "/static/downloads/KOGateway-arm64-v8a.apk" in body
    assert "/api/v1/public/pay-by-token" in body
    # Нет внешних ссылок и ресурсов
    assert "http://" not in body and "https://" not in body
    assert "<link" not in body and "<img" not in body and "<script src" not in body


async def test_sos_page_escapes_bad_token():
    async with _client() as c:
        resp = await c.get("/sos", params={"token": '\"><script>alert(1)</script>'})
    assert resp.status_code == 200
    assert "<script>alert(1)</script>" not in resp.text


async def test_push_service_removes_gone_subscriptions(monkeypatch):
    """PushService удаляет подписки, вернувшие 410 Gone."""
    from app.services import push_service as ps

    await db.init_db()
    endpoints = [f"https://push.example.test/{i}" for i in range(5)]
    for ep in endpoints:
        await db.save_push_subscription(
            99001,
            ep,
            "BHcVhDffH3APWfMCZ_kP2_CUhV6t4M-Kul5C6NfUtFfb7uj-ar9NaDMdsc8ftvJgaGoF6XnfYvd1ea4W52IpYs8",
            "ytY3eg_O5Lt6vdFq7K7mEQ",
        )

    def fake_webpush(**kwargs):
        if kwargs["subscription_info"]["endpoint"] == endpoints[2]:
            resp = type("Resp", (), {"status_code": 410})()
            raise pywebpush.WebPushException("gone", response=resp)
        return type("Resp", (), {"status_code": 201})()

    monkeypatch.setattr(ps.pywebpush, "webpush", fake_webpush)
    monkeypatch.setattr(ps.config, "VAPID_PUBLIC_KEY", "public")
    monkeypatch.setattr(ps.config, "VAPID_PRIVATE_KEY", "private")
    monkeypatch.setattr(ps.config, "VAPID_CLAIM_EMAIL", "mailto:test@example.com")

    service = ps.PushService()
    result = await service.broadcast_emergency_config(
        domain="test.example.com",
        key="vless://test",
        message="test",
    )

    assert result["sent"] == 4
    assert result["failed"] == 1
    assert result["removed"] == 1

    remaining = await db.list_push_subscriptions()
    remaining_eps = {r["endpoint"] for r in remaining}
    assert endpoints[2] not in remaining_eps
    assert len(remaining_eps) == 4

