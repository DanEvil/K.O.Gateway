"""Устройства: статус отдаёт занятость слотов, сброс защищён авторизацией, UI даёт кнопку."""

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.main import app
from app.web.routes import api_client

STATIC = Path(__file__).resolve().parent.parent / "app" / "web" / "static"


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.fixture(autouse=True)
def _clean_overrides():
    yield
    app.dependency_overrides.clear()


async def test_status_requires_auth():
    async with _client() as c:
        status = await c.get("/api/v1/status")
        reset = await c.post("/api/v1/devices/reset")
    assert status.status_code == 401
    assert reset.status_code == 401


async def test_status_reports_device_usage(monkeypatch):
    async def fake_customer(uid: int) -> dict:
        return {"telegram_id": uid, "expires_at": 4_000_000_000, "sub_token": "tok"}

    async def fake_plan(customer: dict) -> dict:
        return {"id": "m1", "name": "1 месяц", "days": 30, "max_devices": 3, "traffic_gb": 0}

    class Limiter:
        async def get_device_count(self, uid: int) -> int:
            return 4

    def fake_redis(request):
        return None

    monkeypatch.setattr(api_client, "_customer_or_404", fake_customer)
    monkeypatch.setattr(api_client, "_plan_for", fake_plan)
    monkeypatch.setattr(api_client, "_redis", fake_redis)
    app.state.device_limiter = Limiter()
    app.dependency_overrides[api_client.current_user] = lambda: 42
    try:
        async with _client() as c:
            data = (await c.get("/api/v1/status", headers={"Authorization": "Bearer x"})).json()
    finally:
        del app.state.device_limiter

    assert data["devices_online"] == 4
    assert data["max_devices"] == 3


def test_cabinet_has_devices_card_and_reset_action():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "devices-card" in js
    assert "devices-reset" in js
    assert "/api/v1/devices/reset" in js
    assert "Отключить лишние" in js
    assert ".devices-card" in css
    assert ".devices-card.full" in css
