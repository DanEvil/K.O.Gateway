"""Короткие реферальные ссылки /r/{code}: cookie и переход на регистрацию."""

import time

import httpx
import pytest

import db
from app.main import app


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        follow_redirects=False,
    )


@pytest.fixture
async def referral_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "ref.db"))
    await db.init_db()
    async with db.conn() as conn:
        await conn.execute(
            "INSERT INTO site_users "
            "(email, username, password_hash, referral_code, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("ref@example.com", "ref", "hash", "abc12345", int(time.time())),
        )
    yield


async def test_known_code_sets_cookie_and_redirects(referral_db):
    async with _client() as c:
        resp = await c.get("/r/abc12345")
    assert resp.status_code == 302
    assert resp.headers["location"] == "/register"
    cookie = resp.headers["set-cookie"]
    assert "ref_code=abc12345" in cookie
    assert "HttpOnly" in cookie
    assert "Max-Age=2592000" in cookie


async def test_miniapp_target_when_requested(referral_db, monkeypatch):
    from app.core import config

    monkeypatch.setattr(config, "MINIAPP_URL", "https://app.example.test")
    async with _client() as c:
        resp = await c.get("/r/abc12345?to=miniapp")
    assert resp.status_code == 302
    assert resp.headers["location"] == "https://app.example.test/?ref_code=abc12345"


async def test_unknown_code_returns_404(referral_db):
    async with _client() as c:
        resp = await c.get("/r/nosuchcode")
    assert resp.status_code == 404
    assert "Ссылка не найдена" in resp.text
    assert "set-cookie" not in resp.headers


async def test_invalid_code_shape_returns_404(referral_db):
    async with _client() as c:
        resp = await c.get("/r/ab")
    assert resp.status_code == 404
