"""Platform routing: Android -> own app + AIVPN, iOS -> Happ/OpenFlux/WDTT.

Backend side only. The iOS WDTT engine lives in ios_client/wdtt and is covered
by its own Go tests; here we pin the contract the clients consume.
"""

from __future__ import annotations

import asyncio
import base64
import json

import httpx

import app.main as main
from app.main import app
from app.services import sub_generator as sg


CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_PROTOCOL": "tcp",
    "VLESS_TLS": True,
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "chrome",
    "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_PER_USER": False,
    "VLESS_XHTTP_ENABLED": False,
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "BRAND_NAME": "K.O. Gateway",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=0):
        self.values[key] = value

    async def smembers(self, key):
        return set()

    async def keys(self, pattern):
        return []

    async def delete(self, *keys):
        return 0


def _decode_header(value: str) -> str:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8")


def test_wdtt_link_header_roundtrips_cyrillic_fragment():
    link = "wdtt://10.0.0.5:56000:56001:9000:pw:h1#Москва"
    encoded = main._wdtt_link_header(link)
    assert encoded.isascii() and "=" not in encoded
    assert _decode_header(encoded) == link


async def test_resolve_wdtt_link_picks_platform_entry(monkeypatch):
    import bot as bot_mod

    async def fake_get_client(_server_id):
        return object()

    calls = []

    async def fake_links_json(_client, password):
        calls.append(password)
        return {
            "ios": "wdtt://ios.example:56000:56001:9000:pw:h1",
            "android": "wdtt://android.example:56000:56001:9000:pw:h1,h2",
            "windows": "wdtt://win.example:56000:56001:0:pw:h1,h2",
        }

    monkeypatch.setattr(bot_mod, "get_client", fake_get_client)
    monkeypatch.setattr(bot_mod, "links_json", fake_links_json)

    generator = sg.SubGenerator(FakeRedis())
    user = {"telegram_id": 7, "wdtt_password": "pw", "server_id": 2}
    ios = await generator.resolve_wdtt_link(user, "ios")
    android = await generator.resolve_wdtt_link(user, "android")
    windows = await generator.resolve_wdtt_link(user, "windows")
    # iOS: colon-форма из шести полей — её парсит vk-turn-proxy-ios.
    ios_parts = ios[len("wdtt://"):].split(":", 5)
    assert len(ios_parts) == 6
    assert ios_parts[0] == "ios.example"
    assert ios_parts[1] == "56000"
    assert ios_parts[4] == "pw"
    assert ios_parts[5] == "h1"
    # Android: qWDTT query-форма — только она несёт obfs/workers в APK.
    assert android.startswith("qwdtt://config?")
    assert "peer=android.example%3A56000" in android
    assert "hashes=h1%2Ch2" in android
    assert "obfs=video" in android
    # Windows/PWDTT: colon-форма; local_port=0 заменяется на 9000, иначе
    # PWDTT считает ссылку битой.
    assert windows == "wdtt://win.example:56000:56001:9000:pw:h1,h2"
    # Platform-specific cache keys: iOS must not overwrite the Android entry.
    assert "wdtt:link:ios:pw" in generator.redis.values
    assert "wdtt:link:android:pw" in generator.redis.values
    assert "wdtt:link:windows:pw" in generator.redis.values


async def test_smart_subscription_sends_wdtt_header_for_ios(monkeypatch):
    redis = FakeRedis()

    async def customer_for(_token):
        return {
            "telegram_id": 11,
            "wdtt_password": "pw",
            "server_id": 1,
            "expires_at": 4102444800,
            "sub_token": "tok",
        }

    async def passthrough(customer):
        return customer

    async def no_server(_sid):
        return None

    async def fake_link(self, user, platform, server=None):
        return "wdtt://9.9.9.9:56000:56001:9000:pw:h1#Тест"

    monkeypatch.setattr(main, "get_customer_by_subscription_token", customer_for)
    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    for key, value in CFG.items():
        monkeypatch.setattr(main.config, key, value)
    monkeypatch.setattr(sg, "validate_config", lambda text: True)
    monkeypatch.setattr("app.db.database.get_server", no_server)
    monkeypatch.setattr(sg.SubGenerator, "resolve_wdtt_link", fake_link)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get(
            "/s/tok",
            headers={"User-Agent": "RawlineIOS/1.0 (iPhone; iOS)"},
        )

    assert response.status_code == 200
    header = response.headers.get("x-wdtt-link")
    assert header
    decoded = _decode_header(header)
    # Ручной ключ iOS — colon-форма, но заголовок для нашего движка остаётся
    # base64-JSON: только в нём едут obfs/workers.
    assert decoded.startswith("wdtt://")
    payload = decoded[len("wdtt://"):].split("#")[0]
    engine = json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4)))
    assert engine["ip"] == "9.9.9.9"
    assert engine["dtls"] == "56000"
    assert engine["hash"] == "h1"
    assert engine["obfs"] == sg.wdtt_obfs_mode()
    assert engine["workers"] == sg.wdtt_workers()
    profile = json.loads(response.text)
    # WDTT на iOS едет заголовком, а не outbound'ом: движок поднимает туннель
    # сам (ios_client/wdtt), поэтому в профиле остаются только sing-box плечи.
    assert profile["outbounds"]
    assert all(o["type"] in sg.STOCK_OUTBOUND_TYPES for o in profile["outbounds"])


def test_ecosystem_android_points_at_own_apk(monkeypatch):
    from app.web.routes import api_v1

    monkeypatch.setattr(main.config, "APP_ANDROID_URL", "/static/downloads/KOGateway-arm64-v8a.apk")
    monkeypatch.setattr(main.config, "SITE_URL", "https://site.example")
    payload = api_v1.ecosystem_payload("https://win.example/pwdtt.exe")
    assert payload["apps"]["android"] == "https://site.example/static/downloads/KOGateway-arm64-v8a.apk"
    assert payload["apps"]["windows"] == "https://win.example/pwdtt.exe"
    assert "ios_kogateway" in payload["apps"]
    # Основной клиент iPhone — VK Turn Proxy из TestFlight, он есть всегда.
    assert payload["apps"]["ios_vkturn"].startswith("https://testflight.apple.com/")
    assert payload["apps"]["ios_testflight"].startswith("https://apps.apple.com/")


def test_app_android_url_keeps_absolute_override(monkeypatch):
    monkeypatch.setattr(main.config, "APP_ANDROID_URL", "https://cdn.example/KOGateway.apk")
    monkeypatch.setattr(main.config, "SITE_URL", "https://site.example")
    assert main.config.app_android_url() == "https://cdn.example/KOGateway.apk"


def test_ios_instructions_mention_kogateway(monkeypatch):
    import instructions as instr

    monkeypatch.setattr(instr.config, "APP_IOS_KOGATEWAY_URL", "https://testflight.example/kog")
    plats = instr.platforms_with_windows_app("https://win.example/pwdtt.exe")
    labels = [label for _url, label in plats["ios"]["links"]]
    assert any("K.O. Gateway" in label for label in labels)
    assert any("VK Turn Proxy" in label for label in labels)
    assert not any("Happ" in label for label in labels)
    android_intro = plats["android"]["intro"]
    assert "K.O. Gateway" in android_intro and "AIVPN" in android_intro


def test_download_page_lists_vk_turn_proxy_for_iphone():
    """Страница /download предлагает VK Turn Proxy из TestFlight."""
    import asyncio

    from app.web.routes import pages

    class _Req:
        cookies = {}

    resp = asyncio.run(pages.download_page(_Req(), token=""))
    body = resp.body.decode("utf-8")
    assert pages.config.APP_IOS_VKTURN_URL in body
    assert "Установить VK Turn Proxy (TestFlight)" in body
    assert pages.config.APP_IOS_TESTFLIGHT_URL in body
    assert "Подключить на iPhone (WDTT)" in body
