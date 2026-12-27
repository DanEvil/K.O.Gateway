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


def test_connect_page_has_android_fallback():
    """Если rawline:// не открылся, Android получает копию ссылки и APK."""
    from aiohttp.test_utils import make_mocked_request

    req = make_mocked_request(
        "GET",
        "/connect/tok-AND2",
        match_info={"token": "tok-AND2"},
        headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8)"},
    )
    resp = asyncio.run(subscr.handle_connect(req))
    assert resp.status == 200
    assert "showAndroidHint" in resp.text
    assert "Скопировать ссылку подписки" in resp.text
    assert "Открыть приложение снова" in resp.text
    assert "if (!isAndroid || document.hidden) return;" in resp.text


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
    assert "deep.happ" not in block
    assert "deep.windows" in block
    ios_block = block.split("} else if (plat === 'ios') {", 1)[1].split(
        "} else if (plat === 'windows')", 1
    )[0]
    assert "Happ" not in ios_block
    assert "happ" not in ios_block.lower()
    assert "deep.ios" in ios_block
    assert "deep.sub_url" not in ios_block
    assert "connectUrl" in ios_block


def test_deeplinks_endpoint_registered():
    from app.web.routes import api_client

    paths = {getattr(r, "path", "") for r in api_client.router.routes}
    assert "/api/v1/deeplinks" in paths


def test_deeplinks_includes_happ_for_ios(monkeypatch):
    from app.web.routes import api_client, subscriptions as subscr

    class _IosReq:
        headers = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"}

    async def customer(_uid):
        return {"sub_token": "tok"}

    captured = {}

    async def fake_payload(token, base, include_happ=True):
        captured["include_happ"] = include_happ
        return {
            "addsub": "rawline://addsub/x",
            "wdtt_ios_deep": "vkturnproxy://import?data=x",
            "addsub_happ": "happ://crypt5/x",
            "wdtt_windows_deep": "",
            "sub_url": f"{base}/s/{token}",
            "apk": "/x.apk",
        }

    monkeypatch.setattr(api_client, "_customer_or_404", customer)
    monkeypatch.setattr(api_client, "_base_url", lambda _r: "https://sub.example.test")
    monkeypatch.setattr(api_client, "_app_links", lambda _r: {"android": "", "windows": ""})
    monkeypatch.setattr(subscr, "build_connect_payload", fake_payload)
    out = asyncio.run(api_client.deeplinks(_IosReq(), 42))
    assert captured["include_happ"] is True
    assert out["happ"] == "happ://crypt5/x"
    assert out["ios"] == "vkturnproxy://import?data=x"


def test_deeplinks_happ_does_not_depend_on_ua(monkeypatch):
    """Happ-ссылка уходит в кабинет даже при Macintosh/Android UA.

    iPadOS в десктопном режиме и часть вебвью не содержат «iPhone» в UA;
    кабинет сам решит, показывать ли кнопку Happ.
    """
    from app.web.routes import api_client, subscriptions as subscr

    class _DesktopReq:
        headers = {"user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

    async def customer(_uid):
        return {"sub_token": "tok"}

    captured = {}

    async def fake_payload(token, base, include_happ=True):
        captured["include_happ"] = include_happ
        return {
            "addsub": "rawline://addsub/x",
            "wdtt_ios_deep": "",
            "addsub_happ": "happ://crypt5/x",
            "wdtt_windows_deep": "",
            "sub_url": f"{base}/s/{token}",
            "apk": "/x.apk",
        }

    monkeypatch.setattr(api_client, "_customer_or_404", customer)
    monkeypatch.setattr(api_client, "_base_url", lambda _r: "https://sub.example.test")
    monkeypatch.setattr(api_client, "_app_links", lambda _r: {"android": "", "windows": ""})
    monkeypatch.setattr(subscr, "build_connect_payload", fake_payload)
    out = asyncio.run(api_client.deeplinks(_DesktopReq(), 42))
    assert captured["include_happ"] is True
    assert out["happ"] == "happ://crypt5/x"


def test_cabinet_detects_ipados_and_cache_busts_app_js():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "navigator.maxTouchPoints" in js
    assert "ipadDesktop" in js

    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert '/static/app.js?v=20261227a' in index
    assert '/static/style.css?v=20261221b' in index

    sw = (STATIC / "sw.js").read_text(encoding="utf-8")
    assert "ko-gateway-v29" in sw
    assert "/static/app.js?v=20261227a" in sw


def test_connect_page_defines_extra_buttons():
    """extra объявляется до push, иначе iOS-кнопка падала в ReferenceError."""
    page = (SRC / "routes" / "subscriptions.py").read_text(encoding="utf-8")
    chunk = page.split("fetch('/connect/'", 1)[1].split(".catch(function", 1)[0]
    assert "var extra = [];" in chunk
    assert chunk.index("var extra = [];") < chunk.index("extra.push")


def test_tv_layer_is_wired_on_every_page():
    """Слой телевизора подключён и в кабинет, и в страницы сайта."""
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "/static/tv.css" in index
    assert "/static/tv.js" in index

    site = (SRC / "routes" / "subscriptions.py").read_text(encoding="utf-8")
    assert site.count("/static/tv.css") >= 2
    assert site.count("/static/tv.js") >= 2

    pages = (SRC / "routes" / "pages.py").read_text(encoding="utf-8")
    assert pages.count("/static/tv.css") >= 4
    assert pages.count("/static/tv.js") >= 4

    sos = (STATIC / "sos.html").read_text(encoding="utf-8")
    # аварийная страница остаётся одним файлом для медленного туннеля
    assert "/static/tv.css" not in sos and "/static/tv.js" not in sos
    assert "min-width:1100px" in sos


def test_tv_styles_and_remote_navigation():
    """Крупный кегль, видимый фокус и ход стрелками — то, чем живёт пульт."""
    css = (STATIC / "tv.css").read_text(encoding="utf-8")
    assert "html.tv body" in css
    assert "focus-visible" in css
    assert "outline: 3px solid var(--focus)" in css

    js = (STATIC / "tv.js").read_text(encoding="utf-8")
    assert "classList.add('tv')" in js
    assert "'ArrowLeft'" in js and "'ArrowDown'" in js
    assert "history.back" in js
    assert "MutationObserver" in js
    assert "pointer: none" in js
    assert "byBox" in js  # Android TV без слова TV в UA


def test_tv_login_works_without_telegram_on_the_box():
    """На телевизоре вход идёт по QR с телефона, а не через deep link."""
    site = (SRC / "routes" / "subscriptions.py").read_text(encoding="utf-8")
    assert 'href="/login/qr"' in site
    assert 'class="btn secondary tv-only"' in site
    assert "async def handle_login_qr(" in site
    assert "async def handle_login_qr_status(" in site
    css = (STATIC / "tv.css").read_text(encoding="utf-8")
    assert "html:not(.tv) .tv-only" in css
    assert "tg-auth" in css


def test_tv_download_page_offers_the_tv_apk():
    """На телевизоре приложение ставится с этой же страницы — без магазина."""
    pages = (SRC / "routes" / "pages.py").read_text(encoding="utf-8")
    assert 'class="card tv-only"' in pages
    assert "Установка на Android TV" in pages
    assert 'href="/download/apk" download' in pages



def test_download_clients_section_lists_android_tv_without_extension_in_the_name():
    """Android назван как Windows — без расширения в заголовке, файл в подписи.

    В разделе «Скачать клиенты» четыре карточки, и у каждой расширение стоит
    в подписи, а не в названии платформы.
    """
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    block = app_js.split("📱 Скачать клиенты", 1)[1].split("const connectUrl", 1)[0]

    assert block.count('class="app-card"') == 4
    assert "<span>Android</span><span class=\"app-sub\">K.O. Gateway (.apk)</span>" in block
    assert "<span>Android TV</span><span class=\"app-sub\">K.O. Gateway (.apk, 32-бит)</span>" in block
    assert "<span>Windows</span><span class=\"app-sub\">K.O. Gateway (.exe)</span>" in block
    assert 'href="/download/tv"' in block
    assert "Android (APK)" not in block


def test_guest_site_downloads_android_tv_and_windows_without_login():
    """Без входа на сайте доступны Android TV, Windows и обычный Android."""
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    guest = app_js.split("function loginHtml()", 1)[1].split("function showLoginForm()", 1)[0]

    assert guest.count('class="app-card"') == 4
    assert 'href="/download/tv"' in guest
    assert 'href="/download/windows/exe"' in guest
    assert 'href="/download/apk"' in guest
    assert "<span>Android TV</span><span class=\"app-sub\">K.O. Gateway (.apk, 32-бит)</span>" in guest
    assert "<span>Windows</span><span class=\"app-sub\">K.O. Gateway (.exe)</span>" in guest
    assert "без регистрации" in guest


def test_download_clients_grid_holds_four_cards():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    spread = css.split("@media (min-width: 600px)", 1)[1]

    assert ".app-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in spread



def test_prolong_buttons_are_red():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    block = css.split(".plan-row .btn.sm {", 1)[1].split("}", 1)[0]
    assert "background" not in block
    assert "color" not in block
