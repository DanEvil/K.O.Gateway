"""Regression test: admin auth must NOT trust the bare X-Telegram-User-Id header.

Vulnerability (prod ko-gateway, 2026-12-19): require_admin accepted the unsigned
X-Telegram-User-Id header as authentication, so anyone who knew an admin's TG ID
could access all /api/v1/admin/* endpoints. This test pins the fix:
  - negative control: header alone -> 401 (before fix: 200)
  - positive control: valid initData (admin) -> 200 (gate is not over-blocking)
"""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import config
from app.web.routes import api_admin

ADMIN_ID = next(iter(config.ADMIN_IDS))  # matches conftest ADMIN_IDS=103552538

app = FastAPI()


@app.get("/probe")
async def probe(admin_id: int = Depends(api_admin.require_admin)):
    return {"ok": admin_id}


@pytest.fixture()
def client():
    return TestClient(app)


def test_header_alone_is_rejected(client):
    """Negative control: X-Telegram-User-Id without a signature must not authenticate."""
    r = client.get("/probe", headers={"X-Telegram-User-Id": str(ADMIN_ID)})
    assert r.status_code == 401, f"header-only auth must be 401, got {r.status_code}"


def test_header_non_admin_is_rejected(client):
    """A header with an arbitrary ID must not authenticate either."""
    r = client.get("/probe", headers={"X-Telegram-User-Id": "999999"})
    assert r.status_code == 401


def test_no_auth_is_rejected(client):
    r = client.get("/probe")
    assert r.status_code == 401


def test_valid_initdata_admin_accepted(client, monkeypatch):
    """Positive control: the initData path still works (gate is not over-blocking)."""
    monkeypatch.setattr(api_admin, "validate_init_data", lambda _d: {"id": ADMIN_ID})
    r = client.get("/probe", headers={"X-Telegram-Init-Data": "anything"})
    assert r.status_code == 200, f"valid initData admin must be 200, got {r.status_code}"


def test_valid_initdata_non_admin_is_403(client, monkeypatch):
    monkeypatch.setattr(api_admin, "validate_init_data", lambda _d: {"id": 999999})
    r = client.get("/probe", headers={"X-Telegram-Init-Data": "anything"})
    assert r.status_code == 403