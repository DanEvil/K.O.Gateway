"""Вход в /admin по паролю оператора (MAIN_PASSWORD), без Telegram-сессии."""

import time

import pytest
from aiohttp import web

from app.web.routes import subscriptions as web_app

ADMIN_TG = 1035529538


class _Req:
    def __init__(self, data: dict | None = None, *, headers: dict | None = None, session: dict | None = None):
        self._data = data or {}
        self.headers = headers or {}
        self.cookies = {}
        self.query = {}
        self.remote = "203.0.113.7"
        self._session = session

    async def post(self) -> dict:
        return self._data


@pytest.fixture(autouse=True)
def _admin_env(monkeypatch):
    monkeypatch.setenv("MAIN_PASSWORD", "bench-secret")
    monkeypatch.setattr(web_app, "ADMIN_IDS", {ADMIN_TG})
    web_app._ADMIN_LOGIN_ATTEMPTS.clear()
    yield
    web_app._ADMIN_LOGIN_ATTEMPTS.clear()


async def test_admin_page_asks_for_password_without_session(monkeypatch):
    async def no_session(request):
        return None

    monkeypatch.setattr(web_app, "_get_session", no_session)
    resp = await web_app.handle_admin(_Req())
    assert resp.status == 200
    assert '/admin/login' in resp.text


async def test_admin_login_sets_admin_session(monkeypatch):
    captured: dict = {}

    async def capture(response, site_user):
        captured.update(site_user)

    monkeypatch.setattr(web_app, "set_site_session", capture)
    with pytest.raises(web.HTTPFound) as found:
        await web_app.handle_admin_login(_Req({"password": "bench-secret"}))
    assert found.value.location == "/admin"
    assert captured["telegram_id"] == ADMIN_TG


async def test_admin_login_rejects_wrong_password():
    resp = await web_app.handle_admin_login(_Req({"password": "nope"}))
    assert resp.status == 403
    assert "Неверный пароль" in resp.text


async def test_admin_login_is_rate_limited():
    for _ in range(web_app._ADMIN_LOGIN_MAX):
        resp = await web_app.handle_admin_login(_Req({"password": "nope"}))
        assert resp.status == 403
    blocked = await web_app.handle_admin_login(_Req({"password": "bench-secret"}))
    assert blocked.status == 429


async def test_admin_login_refuses_when_password_not_configured(monkeypatch):
    monkeypatch.delenv("MAIN_PASSWORD", raising=False)
    resp = await web_app.handle_admin_login(_Req({"password": "bench-secret"}))
    assert resp.status == 503
