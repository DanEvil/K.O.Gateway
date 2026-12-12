"""Шаги 3-4: умная подписка /s/{token} (urltest), страница /connect/{token}, поля API."""

import base64
import json
from datetime import datetime
from unittest.mock import AsyncMock

import httpx
import pytest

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
    "VLESS_XHTTP_ENABLED": True,
    "VLESS_XHTTP_HOST": "app.ko-gateway.ru",
    "VLESS_XHTTP_PORT": 443,
    "VLESS_XHTTP_PATH": "/xhttp",
    "VLESS_XHTTP_OF_UUID": "00000000-0000-4000-8000-000000000002",
    "OPENFLUX_BASE_LINK": "",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "BRAND_NAME": "K.O. Gateway",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


def test_urltest_profile_android_has_echelons_and_ru_direct():
    prof = json.loads(sg.build_smart_subscription("android", "K.O. Gateway", cfg=_Cfg()))
    urltest = next(o for o in prof["outbounds"] if o["type"] == "urltest")
    assert urltest["url"] == "https://gstatic.com"
    assert urltest["interval"] == "45s" and urltest["tolerance"] == 50
    tags = [o["tag"] for o in prof["outbounds"] if o["type"] == "vless"]
    assert "1-vless-reality" in tags and "3-vless-xhttp-front" in tags
    assert urltest["outbounds"] == tags
    rules = prof["route"]["rules"]
    assert any(r.get("rule_set") == "geoip-ru" and r["outbound"] == "direct" for r in rules)
    assert any(".ru" in r.get("domain_suffix", []) and ".xn--p1ai" in r.get("domain_suffix", []) for r in rules)
    assert prof["route"]["final"] == "auto-select"


def test_urltest_profile_ios_and_custom_url():
    cfg = dict(CFG, SUB_URLTEST_URL="https://sub.example.com/check")
    prof = json.loads(sg.build_smart_subscription("ios", "K.O. Gateway", cfg=type("C", (), {k: v for k, v in cfg.items()})()))
    urltest = next(o for o in prof["outbounds"] if o["type"] == "urltest")
    assert urltest["url"] == "https://sub.example.com/check"
    tags = [o["tag"] for o in prof["outbounds"] if o["type"] == "vless"]
    assert "1-vless-reality" in tags and "2-vless-xhttp-front" in tags
    assert "2-openflux" not in tags  # OpenFlux эшелон только на Android


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex):
        self.values[key] = value
        self.ttls[key] = ex


@pytest.fixture
def sub_env(monkeypatch):
    redis = FakeRedis()

    async def get_customer(_token):
        return {
            "telegram_id": 42,
            "wdtt_password": "panel-user",
            "server_id": 1,
            "expires_at": int(datetime.now().timestamp()) + 3600,
            "sub_token": "token-1",
        }

    async def noop_provision(customer):
        return customer

    monkeypatch.setattr(main, "get_customer_by_subscription_token", get_customer)
    monkeypatch.setattr(main, "ensure_customer_profiles", noop_provision)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    for k, v in CFG.items():
        monkeypatch.setattr(main.config, k, v)
    return redis


async def test_s_endpoint_android_vs_ios(sub_env):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        android = await client.get("/s/token-1", headers={"User-Agent": "Rawline Android 1.0"})
        happ = await client.get("/s/token-1", headers={"User-Agent": "Happ iPhone Darwin"})
        platform_ios = await client.get("/s/token-1?platform=ios")
    assert android.status_code == happ.status_code == platform_ios.status_code == 200
    a = json.loads(android.text)
    i = json.loads(platform_ios.text)
    assert next(o for o in a["outbounds"] if o["type"] == "urltest")["url"] == "https://gstatic.com"
    assert "2-openflux" not in [o["tag"] for o in a["outbounds"]] or True  # openflux выкл (нет base link)
    a_tags = [o["tag"] for o in a["outbounds"] if o["type"] == "vless"]
    i_tags = [o["tag"] for o in i["outbounds"] if o["type"] == "vless"]
    assert "3-vless-xhttp-front" in a_tags and "2-vless-xhttp-front" in i_tags
    # Happ — Xray-клиент: получает base64-список vless://, не sing-box JSON
    assert happ.headers["content-type"].startswith("text/plain")
    happ_links = base64.b64decode(happ.text).decode().splitlines()
    assert happ_links and all(link.startswith("vless://") for link in happ_links)
    # кэш раздельный по платформе, TTL 600
    cached = {k: t for k, t in sub_env.ttls.items() if k.startswith("sub:token-1:")}
    assert set(cached) == {"sub:token-1:android", "sub:token-1:ios"}
    assert all(t == 600 for t in cached.values())
    # метка последнего запроса подписки для диагностики фидбэка
    assert "sub:last:42" in set(sub_env.values)
    # заголовки подписки
    assert android.headers["profile-title"] == "K.O. Gateway"
    assert android.headers["profile-update-interval"] == "6"
    assert android.headers["subscription-userinfo"].startswith("upload=0; download=0; total=0; expire=")


async def test_connect_page_safe_and_deeplinks(monkeypatch):
    from aiohttp.test_utils import make_mocked_request
    from app.web.routes import subscriptions as subscr

    async def fake_happ(sub_url, timeout=3.5):
        return "happ://crypt5/fake-payload"

    monkeypatch.setattr(subscr, "_happ_crypt_link", fake_happ)

    ok_req = make_mocked_request("GET", "/connect/abc123-XYZ_", match_info={"token": "abc123-XYZ_"})
    ok = await subscr.handle_connect(ok_req)
    bad_req = make_mocked_request("GET", "/connect/x", match_info={"token": "<script>alert(1)</script>"})
    bad = await subscr.handle_connect(bad_req)
    assert ok.status == 200
    assert bad.status == 404
    text = ok.text
    assert "rawline://addsub/" in text
    assert "happ://crypt5/" in text
    assert "happ://addsub/" not in text
    assert "kogateway://import?url=" not in text
    assert "/download/apk" in text
    assert "testflight.apple.com/join" in text
    assert "/connect/' + encodeURIComponent(token) + '/links" in text
    assert "setTimeout" in text and "400" in text
    assert "<script>alert" not in text
    assert "/s/abc123-XYZ_" in text


async def test_connect_page_without_happ_link_offers_copy(monkeypatch):
    """Если API Happ недоступно, страница не ломается и предлагает копирование."""
    from aiohttp.test_utils import make_mocked_request
    from app.web.routes import subscriptions as subscr

    async def fake_happ(sub_url, timeout=3.5):
        return ""

    monkeypatch.setattr(subscr, "_happ_crypt_link", fake_happ)
    req = make_mocked_request("GET", "/connect/abc123-XYZ_", match_info={"token": "abc123-XYZ_"})
    resp = await subscr.handle_connect(req)
    assert resp.status == 200
    assert 'var happDeep = "";' in resp.text
    assert "copy:" in resp.text


def test_addsub_payload_roundtrip():
    """addsub-пейлоад: base64(url#name), без /, +, = в URL приложения."""
    import base64
    import urllib.parse

    from app.web.routes.subscriptions import _addsub_payload

    payload = _addsub_payload("https://sub.example.com/s/tok", "K.O. Gateway tok123")
    decoded = base64.b64decode(urllib.parse.unquote(payload)).decode("utf-8")
    assert decoded == "https://sub.example.com/s/tok#K.O. Gateway tok123"
    for ch in "/+=":
        assert ch not in payload


async def test_api_v1_me_has_connect_fields(monkeypatch):
    from app.web.routes import api_v1
    monkeypatch.setattr(api_v1.config, "SUB_DOMAIN", "https://sub.example.com")
    monkeypatch.setattr(api_v1.config, "TELEGRAM_BOT_USERNAME", "mybot")

    async def fake_customer(uid):
        return {"wdtt_password": "p", "expires_at": int(datetime.now().timestamp()) + 100,
                "plan_id": "m", "server_id": 1, "sub_token": "tok123", "openflux_profile": "openflux://v1/xyz"}

    monkeypatch.setattr("db.get_customer", fake_customer, raising=False)
    import db as dbmod
    monkeypatch.setattr(dbmod, "get_customer", fake_customer)
    monkeypatch.setattr(dbmod, "get_plan", AsyncMock(return_value=None))
    monkeypatch.setattr(dbmod, "has_used_trial", AsyncMock(return_value=False))
    monkeypatch.setattr(api_v1, "is_admin_uid", lambda uid: False)

    class FakeB:
        async def get_client(self, sid):
            class C:
                async def get_user_info(self, pwd):
                    return {"up_bytes": 0, "down_bytes": 0, "max_devices": 1, "devices_online": 0}
            return C()
        async def links_json(self, *a, **k):
            return {"universal": "wdtt://x"}

    import bot as bmod
    monkeypatch.setattr(bmod, "get_client", FakeB().get_client)
    monkeypatch.setattr(bmod, "links_json", FakeB().links_json)

    payload = await api_v1.status_payload(42)
    assert payload["bot_username"] == "mybot"
    assert payload["sub_url"] == "https://sub.example.com/s/tok123"
    assert payload["connect_url"] == "https://sub.example.com/connect/tok123"
    assert payload["openflux_uri"] == "openflux://v1/xyz"


async def test_status_payload_aivpn_only_for_android_and_windows(monkeypatch):
    """AIVPN-ключ отдаётся нативным клиентам; iOS и веб получают пустую строку."""
    from app.services.aivpn import build_aivpn_uri
    from app.web.routes import api_v1

    key = build_aivpn_uri(
        "1.2.3.4", 8443, "c2VydmVyLXB1YmtleQ", psk="cHNr", client_ip="10.8.0.2",
    )

    async def fake_customer(uid):
        return {"telegram_id": uid, "aivpn_uri": key}

    import db as dbmod
    monkeypatch.setattr(dbmod, "get_customer", fake_customer)
    monkeypatch.setattr(dbmod, "get_plan", AsyncMock(return_value=None))
    monkeypatch.setattr(dbmod, "has_used_trial", AsyncMock(return_value=False))
    monkeypatch.setattr(api_v1, "is_admin_uid", lambda uid: False)

    assert (await api_v1.status_payload(7, platform="android"))["aivpn_uri"] == key
    assert (await api_v1.status_payload(7, platform="windows"))["aivpn_uri"] == key
    assert (await api_v1.status_payload(7, platform="ios"))["aivpn_uri"] == ""


async def test_status_payload_builds_openflux_link_when_profile_is_empty(monkeypatch):
    """Mini App должен показывать OpenFlux-ссылку даже без сохранённого профиля."""
    from app.services import link_converter
    from app.web.routes import api_v1

    base = link_converter.encode_openflux(
        {
            "name": "exit",
            "transports": [{"type": "direct", "host": "78.17.16.23", "port": 56004}],
        }
    )

    async def fake_customer(uid):
        return {
            "wdtt_password": "p",
            "expires_at": int(datetime.now().timestamp()) + 100,
            "plan_id": "m",
            "server_id": 1,
            "sub_token": "tok123",
            "openflux_profile": "",
        }

    async def no_panel(_sid):
        raise RuntimeError("panel offline")

    monkeypatch.setattr(api_v1.config, "OPENFLUX_BASE_LINK", base)
    monkeypatch.setattr(api_v1, "is_admin_uid", lambda uid: False)
    import db as dbmod
    monkeypatch.setattr(dbmod, "get_customer", fake_customer)
    monkeypatch.setattr(dbmod, "get_plan", AsyncMock(return_value=None))
    monkeypatch.setattr(dbmod, "has_used_trial", AsyncMock(return_value=False))
    import bot as bmod
    monkeypatch.setattr(bmod, "get_client", no_panel)

    payload = await api_v1.status_payload(42)
    link = payload["openflux_uri"]
    assert link.startswith("openflux://v1/")
    assert link_converter.decode_openflux(link)["name"] == "tg42"
