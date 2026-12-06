"""Тесты промокодов, чеков 54-ФЗ и крипто-фолбэка."""

import uuid

import pytest
from cryptography.fernet import Fernet

from app.core import config
from app.core.security import DataEncryptor
from app.db import database as db
from app.services import yookassa_service as yk


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeHttpClient:
    def __init__(self):
        self.calls = []

    async def post(self, url, json=None, headers=None, **kwargs):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return FakeResponse(
            {
                "id": "pay-1",
                "status": "pending",
                "confirmation": {"confirmation_url": "https://pay.example/1"},
            }
        )


@pytest.mark.asyncio
async def test_promocode_discount_and_usage_limit(monkeypatch):
    code = f"TEST{uuid.uuid4().hex[:6].upper()}"
    await db.create_promocode(code, discount_percent=20, bonus_days=2, max_uses=1)
    promo = await db.redeem_promocode(code)
    assert promo["discount_percent"] == 20
    assert promo["bonus_days"] == 2
    with pytest.raises(ValueError):
        await db.redeem_promocode(code)


@pytest.mark.asyncio
async def test_expired_promocode_rejected():
    code = f"OLD{uuid.uuid4().hex[:6].upper()}"
    await db.create_promocode(code, discount_percent=10, expires_at=1)
    with pytest.raises(ValueError):
        await db.redeem_promocode(code)


@pytest.mark.asyncio
async def test_create_payment_applies_promo_and_receipt(monkeypatch):
    client = FakeHttpClient()

    async def fake_client():
        return client

    monkeypatch.setattr(yk, "get_http_client", fake_client)
    monkeypatch.setattr(config, "YOOKASSA_SEND_RECEIPT", True)
    monkeypatch.setattr(config, "YOOKASSA_VAT_CODE", 1)

    code = f"PAY{uuid.uuid4().hex[:6].upper()}"
    await db.create_promocode(code, discount_percent=20, bonus_days=3, max_uses=5)

    result = await yk.create_payment(
        {"id": "month", "name": "Month", "days": 30, "price": 100},
        42,
        promo_code=code,
        receipt_email="user@example.com",
    )

    assert result["id"] == "pay-1"
    payload = client.calls[0]["json"]
    assert payload["amount"]["value"] == "80.00"
    assert payload["metadata"]["promo_code"] == code
    assert payload["metadata"]["bonus_days"] == "3"
    assert payload["receipt"]["customer"]["email"] == "user@example.com"
    assert payload["receipt"]["items"][0]["amount"]["value"] == "80.00"
    assert payload["receipt"]["items"][0]["vat_code"] == 1


def test_encryptor_roundtrip_and_plaintext_fallback():
    key = Fernet.generate_key().decode()
    encryptor = DataEncryptor(key)
    token = encryptor.encrypt("secret-password")
    assert token != "secret-password"
    assert encryptor.decrypt(token) == "secret-password"
    # Старые открытые значения читаются без ошибки.
    assert encryptor.decrypt("legacy-plain") == "legacy-plain"


@pytest.mark.asyncio
async def test_crypto_invoice_disabled_by_default(monkeypatch):
    monkeypatch.setattr(config, "CRYPTO_PROVIDER", "")
    assert await yk.create_crypto_invoice(100, "test", telegram_id=1, plan_id="month") is None


@pytest.mark.asyncio
async def test_crypto_invoice_cryptobot(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None, **kwargs):
            captured.update({"url": url, "json": json, "headers": headers})
            return FakeResponse(
                {"result": {"invoice_id": 7, "bot_invoice_url": "https://t.me/pay/7"}}
            )

    monkeypatch.setattr(yk.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(config, "CRYPTO_PROVIDER", "cryptobot")
    monkeypatch.setattr(config, "CRYPTOBOT_TOKEN", "token")

    result = await yk.create_crypto_invoice(
        250, "Подписка", telegram_id=42, plan_id="month"
    )
    assert result == {
        "provider": "cryptobot",
        "id": 7,
        "url": "https://t.me/pay/7",
    }
    assert captured["headers"]["Crypto-Pay-API-Token"] == "token"
    assert captured["json"]["payload"] == "42:month"
