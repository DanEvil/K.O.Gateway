"""Лёгкая SOS-страница и публичная оплата/продление по токену."""

import time

import httpx

import config
from app.db import database as db
from app.main import app
from app.services import yookassa_service


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_sos_page_is_light_and_self_contained():
    async with _client() as c:
        response = await c.get("/sos", params={"token": "abcDEF12345_-xyz"})
    assert response.status_code == 200
    body = response.text
    assert len(body.encode("utf-8")) < 15 * 1024
    assert "abcDEF12345_-xyz" in body
    assert "/static/downloads/KOGateway-arm64-v8a.apk" in body
    assert "/api/v1/public/pay-by-token" in body
    assert "http://" not in body and "https://" not in body
    assert "<link" not in body and "<img" not in body


async def test_sos_page_escapes_bad_token():
    async with _client() as c:
        response = await c.get("/sos", params={"token": '"><script>alert(1)</script>'})
    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in response.text


async def test_public_extend_requires_confirmed_payment(monkeypatch):
    uid = 990001
    token = await db.upsert_customer(uid, "pwd-sos", int(time.time()) + 86400, "month")

    async def failed(_payment_id):
        return {"id": "p", "status": "pending", "metadata": {}}

    monkeypatch.setattr(yookassa_service, "fetch_payment", failed)
    async with _client() as c:
        missing = await c.post("/api/v1/public/extend-by-token",
                               json={"token": token, "days": 30})
        unconfirmed = await c.post("/api/v1/public/extend-by-token",
                                   json={"token": token, "days": 30, "payment_id": "p"})
    assert missing.status_code == 400
    assert unconfirmed.status_code == 402


async def test_public_pay_by_token_creates_payment(monkeypatch):
    uid = 990002
    token = await db.upsert_customer(uid, "pwd-sos2", int(time.time()) + 86400, "month")
    captured = {}

    async def fake_payment(plan, telegram_id, **kwargs):
        captured.update({"plan": plan, "uid": telegram_id, "kwargs": kwargs})
        return {"id": "sos-pay-1", "status": "pending", "url": "https://pay.example/sos"}

    monkeypatch.setattr(yookassa_service, "create_payment", fake_payment)
    async with _client() as c:
        response = await c.post("/api/v1/public/pay-by-token",
                                json={"token": token, "months": 3})
    assert response.status_code == 200
    data = response.json()
    assert data["url"] == "https://pay.example/sos"
    assert data["days"] == 90
    assert captured["uid"] == uid
    assert "/sos?token=" in captured["kwargs"]["return_url"]
