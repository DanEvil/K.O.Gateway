"""Сайт: без ключей, реферальная ссылка на сайт, подписи клиентов."""

from __future__ import annotations

import asyncio
import secrets
import time
from pathlib import Path

from app.db import database as db
from app.web.routes import api_client, subscriptions as subscr


STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
SRC = Path(__file__).resolve().parents[1] / "app" / "web"


class _Req:
    base_url = "https://site.example/"
    cookies: dict = {}
    headers: dict = {}


def test_connect_page_names_android_button():
    from aiohttp.test_utils import make_mocked_request

    req = make_mocked_request(
        "GET",
        "/connect/tok-AND1",
        match_info={"token": "tok-AND1"},
        headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8)"},
    )
    resp = asyncio.run(subscr.handle_connect(req))
    assert resp.status == 200
    assert "Подключить на Android (K.O. Gateway)" in resp.text
    assert "Установить VK Turn Proxy" not in resp.text
    assert "Скопировать ключ WDTT" not in resp.text


def test_referrals_return_site_link(monkeypatch):
    """Ссылка «поделиться сайтом» — это /r/<referral_code> из site_users."""
    monkeypatch.setattr(api_client.config, "SITE_URL", "https://site.example")
    uid = 970501
    code = "ref" + secrets.token_hex(3)

    async def scenario():
        await db.init_db()
        await db.upsert_customer(uid, "ref-user", int(time.time()) + 86400, "month")
        async with db.conn() as conn:
            await conn.execute(
                "INSERT OR REPLACE INTO site_users "
                "(email, username, password_hash, telegram_id, referral_code, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (f"ref_{uid}@wdtt.local", "ref", "", uid, code, int(time.time())),
            )
        return await api_client.referrals(_Req(), uid)

    payload = asyncio.run(scenario())
    assert payload["site_link"] == f"https://site.example/r/{code}"
    assert payload["link"] == payload["site_link"]
    if api_client.config.TELEGRAM_BOT_USERNAME:
        assert payload["bot_link"].startswith("https://t.me/")


def test_cabinet_js_has_site_share_and_expected_labels():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "data-share" in js
    assert "me.ref_link" in js
    assert "K.O. Gateway (.exe)" in js
    assert "WDTT</span>" in js
    assert "Ключи подключения" not in js


def test_miniapp_shows_visible_site_link_for_desktop():
    """В Telegram Desktop tg.openLink молчит — ссылка должна быть на экране."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "cabinetLinkHtml" in js
    assert "tdesktop" in js
    assert "Открыть сайт в браузере" in js
    assert 'id="cabinet-open"' in js


def test_cabinet_connect_button_follows_device():
    """Кабинет на ПК не должен предлагать Android — платформа определяется сама."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "function detectPlatform()" in js
    assert "Подключить на iPhone (WDTT)" in js
    assert "Подключить на Windows (K.O. Gateway)" in js
    assert "Открыть страницу подключения" in js
    block = js.split("const connectUrl = me.links", 1)[1].split("const connectHtml", 1)[0]
    assert "plat === 'android'" in block
    assert "plat === 'ios'" in block
    assert "plat === 'windows'" in block
    assert "const plat = detectPlatform();" in block
    assert "${connectBtn}" in js.split("const connectHtml", 1)[1].split("`;", 1)[0]


def test_cabinet_connect_is_one_tap_without_extra_tab():
    """Вкладки подключения нет: кнопка сразу отдаёт deep-link приложения."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "/api/v1/deeplinks" in js
    assert "me.deeplinks" in js
    block = js.split("const connectUrl = me.links", 1)[1].split("const connectHtml", 1)[0]
    assert 'target="_blank"' not in block
    assert "deep.android" in block
    assert "deep.ios" in block
    assert "deep.windows" in block


def test_deeplinks_endpoint_registered():
    from app.web.routes import api_client

    paths = {getattr(r, "path", "") for r in api_client.router.routes}
    assert "/api/v1/deeplinks" in paths


def test_connect_page_defines_extra_buttons():
    """extra объявляется до push, иначе iOS-кнопка падала в ReferenceError."""
    page = (SRC / "routes" / "subscriptions.py").read_text(encoding="utf-8")
    chunk = page.split("fetch('/connect/'", 1)[1].split(".catch(function", 1)[0]
    assert "var extra = [];" in chunk
    assert chunk.index("var extra = [];") < chunk.index("extra.push")


def test_prolong_buttons_are_red():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    block = css.split(".plan-row .btn.sm {", 1)[1].split("}", 1)[0]
    assert "background" not in block
    assert "color" not in block
