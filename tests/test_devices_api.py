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
    import bot as botmod

    async def fake_customer(uid: int) -> dict:
        return {
            "telegram_id": uid,
            "expires_at": 4_000_000_000,
            "sub_token": "tok",
            "wdtt_password": "pwd",
            "server_id": 1,
        }

    async def fake_plan(customer: dict) -> dict:
        return {"id": "m1", "name": "1 месяц", "days": 30, "max_devices": 3, "traffic_gb": 0}

    class PanelClient:
        async def get_user_info(self, password: str) -> dict:
            # Реальные привязки: 4 устройства. Redis-лимитер ниже врёт на 9.
            return {"devices_bound": 4, "device_ids": ["a", "b", "c", "d"], "devices_online": 1}

        async def close(self) -> None:
            pass

    class Limiter:
        async def get_device_count(self, uid: int) -> int:
            return 9

    async def fake_get_client(server_id: int):
        return PanelClient()

    def fake_redis(request):
        return None

    monkeypatch.setattr(api_client, "_customer_or_404", fake_customer)
    monkeypatch.setattr(api_client, "_plan_for", fake_plan)
    monkeypatch.setattr(api_client, "_redis", fake_redis)
    monkeypatch.setattr(botmod, "get_client", fake_get_client)
    app.state.device_limiter = Limiter()
    app.dependency_overrides[api_client.current_user] = lambda: 42
    try:
        async with _client() as c:
            data = (await c.get("/api/v1/status", headers={"Authorization": "Bearer x"})).json()
    finally:
        del app.state.device_limiter

    assert data["devices_online"] == 4
    assert data["max_devices"] == 3


async def test_devices_reset_clears_panel_bindings(monkeypatch):
    import bot as botmod
    from app.web.routes import api_client as ac

    updates: list[dict] = []

    class PanelClient:
        async def get_user_info(self, password: str) -> dict:
            return {
                "expires_at": 4_000_000_000,
                "total_gb": 0,
                "max_devices": 3,
                "vk_hash": "hash",
                "device_ids": ["a", "b"],
                "devices_bound": 2,
            }

        async def update_user(self, **kwargs) -> None:
            updates.append(dict(kwargs))

        async def close(self) -> None:
            pass

    async def fake_customer(uid: int) -> dict:
        return {
            "telegram_id": uid,
            "expires_at": 4_000_000_000,
            "sub_token": "old-token",
            "wdtt_password": "pwd",
            "server_id": 1,
        }

    async def fake_get_client(server_id: int):
        return PanelClient()

    async def fake_update(uid: int, **kwargs) -> None:
        return None

    monkeypatch.setattr(api_client, "_customer_or_404", fake_customer)
    monkeypatch.setattr(api_client, "_redis", lambda request: None)
    monkeypatch.setattr(api_client.db, "update_customer_fields", fake_update)
    monkeypatch.setattr(botmod, "get_client", fake_get_client)
    app.dependency_overrides[api_client.current_user] = lambda: 42
    async with _client() as c:
        data = (await c.post("/api/v1/devices/reset", headers={"Authorization": "Bearer x"})).json()

    assert data["ok"] is True
    assert data["sub_token"] != "old-token"
    assert len(updates) == 1
    assert updates[0]["old_password"] == "pwd"
    assert updates[0]["device_ids"] == ""
    assert updates[0]["vk_hash"] == "hash"


def test_bound_device_count_prefers_panel_bound_field():
    from app.services.panel_devices import bound_device_count

    assert bound_device_count({"devices_bound": 2, "device_ids": ["a"]}) == 2
    assert bound_device_count({"devices_bound": 0, "device_ids": ["a", "b"]}) == 0
    assert bound_device_count({"device_ids": ["a", "", "b"]}) == 2
    assert bound_device_count({"device_ids": '["a", "b", "c"]'}) == 3
    assert bound_device_count({}) == 0
    assert bound_device_count(None) == 0


def test_cabinet_has_devices_card_and_reset_action():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "devices-card" in js
    assert "devices-reset" in js
    assert "/api/v1/devices/reset" in js
    assert "Отключить лишние" in js
    assert ".devices-card" in css
    assert ".devices-card.full" in css
