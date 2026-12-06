"""PowerShell-клиент: скрипт, команда в /api/v1/me, отдача с доменом."""

import httpx
import pytest

from app.core import config
from app.main import app
from app.web.routes import api_v1


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.fixture(autouse=True)
def sub_domain(monkeypatch):
    monkeypatch.setattr(config, "ACTIVE_SUB_DOMAIN", "https://sub.example.test")
    monkeypatch.setattr(config, "SUB_DOMAIN", "https://sub.example.test")
    monkeypatch.setattr(config, "SITE_URL", "https://site.example.test")


def test_windows_ps_command_shape():
    cmd = api_v1.windows_ps_command("https://sub.example.test/s/tok-1")
    assert cmd == (
        '& ([scriptblock]::Create((irm '
        '"https://sub.example.test/static/downloads/connect.ps1")))'
        ' -SubUrl "https://sub.example.test/s/tok-1"'
    )


def test_windows_ps_command_empty_without_sub():
    assert api_v1.windows_ps_command("") == ""


async def test_connect_ps1_served_with_active_domain():
    async with _client() as c:
        resp = await c.get("/static/downloads/connect.ps1")
    assert resp.status_code == 200
    body = resp.text
    assert "__PS_BASE__" not in body
    assert "$CoreDownloadUrl = \"https://sub.example.test/static/downloads/sing-box-windows.zip\"" in body
    assert "param(" in body and "$SubUrl" in body
    assert "sing-box.exe" in body


async def test_status_payload_has_windows_ps_command(monkeypatch):
    import db as dbmod

    async def fake_customer(uid):
        return {
            "wdtt_password": "pwd",
            "expires_at": 9999999999,
            "plan_id": "month",
            "sub_token": "tok-1",
            "server_id": 1,
        }

    async def fake_plan(plan_id):
        return {"id": "month", "name": "Месяц", "max_devices": 3}

    async def fake_trial(uid):
        return False

    monkeypatch.setattr(dbmod, "get_customer", fake_customer)
    monkeypatch.setattr(dbmod, "get_plan", fake_plan)
    monkeypatch.setattr(dbmod, "has_used_trial", fake_trial)

    payload = await api_v1.status_payload(970301)
    assert payload["sub_url"] == "https://sub.example.test/s/tok-1"
    assert payload["windows_ps_command"] == (
        '& ([scriptblock]::Create((irm '
        '"https://sub.example.test/static/downloads/connect.ps1")))'
        ' -SubUrl "https://sub.example.test/s/tok-1"'
    )
