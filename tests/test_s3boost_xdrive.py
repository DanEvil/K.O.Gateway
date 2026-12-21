"""XDRIVE / s3-boost: слот 0-xdrive в Android-подписке и /happ/{token} для iOS.

s3-boost отдаёт полный клиентский Xray-конфиг (VLESS + XDRIVE + S3).
Backend кладёт его в .env (S3BOOST_XRAY_JSON), Android получает из него
нативный outbound `xrayvless`, а Happ — JSON-массив на отдельном `/happ/{token}`.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json

import httpx

import app.main as main
from app.main import app
from app.services import sub_generator as sg
from app.web.routes import pages

NL_UUID = "00000000-0000-4000-8000-000000000001"

S3BOOST_OUTBOUND = {
    "tag": "proxy",
    "protocol": "vless",
    "settings": {
        "vnext": [
            {
                "address": "daneville.hb.ru-msk.vkcloud-storage.ru",
                "port": 443,
                "users": [{"id": NL_UUID, "encryption": "none", "flow": ""}],
            }
        ]
    },
    "streamSettings": {
        "network": "xdrive",
        "security": "none",
        "xdriveSettings": {
            "service": "s3",
            "remoteFolder": "250683",
            "secrets": ["access-key-for-tests", "secret-key-for-tests"],
            "s3": {
                "endpoint": "https://hb.ru-msk.vkcloud-storage.ru",
                "region": "ru-msk",
                "bucket": "daneville",
                "pathStyle": True,
            },
        },
    },
    "mux": {"enabled": True, "concurrency": 128},
}

S3BOOST_CONFIG = {
    "log": {"loglevel": "warning"},
    "dns": {"servers": ["1.1.1.1"]},
    "inbounds": [
        {
            "tag": "socks-in",
            "protocol": "socks",
            "listen": "127.0.0.1",
            "port": 10808,
            "settings": {"udp": True},
        },
        {
            "tag": "http-in",
            "protocol": "http",
            "listen": "127.0.0.1",
            "port": 10809,
        },
    ],
    "outbounds": [
        S3BOOST_OUTBOUND,
        {"tag": "direct", "protocol": "freedom"},
        {"tag": "block", "protocol": "blackhole"},
    ],
    "routing": {
        "domainStrategy": "AsIs",
        "rules": [{"type": "field", "network": "tcp,udp", "outboundTag": "proxy"}],
    },
}


class _Cfg:
    def __init__(self, **values):
        self.values = {
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": NL_UUID,
            "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
            "VLESS_SHORT_ID": "deadbeef",
            "VLESS_SNI": "ya.ru",
            "VLESS_XHTTP_ENABLED": False,
            "CDN_HOST": "cdn.example.test",
            "CDN_WS_PATH": "/cdn-stream-v1",
            "YC_SERVERLESS_HOST": "sub.example.test",
            "YC_SERVERLESS_PATH": "/api/v1/stream",
            "YC_SERVERLESS_UUID": NL_UUID,
            "S3_BYPASS_ENABLED": False,
            "S3_ENDPOINT": "https://s3.twcstorage.ru",
            "S3_BUCKET": "ko-gateway-sync-2026",
            "S3_ACCESS_KEY": "ACCESSKEY1234567890",
            "S3_SECRET_KEY": "secret-key-for-tests",
            "S3_REGION": "ru-1",
            "S3_PREFIX": "wdtt/",
            "S3_USER_ID": "main",
            "S3_SESSIONS_DIR": "sessions",
            "S3_POLL_INTERVAL_MS": 150,
            "S3_IOS_SOCKS_PORT": 19002,
            "S3BOOST_XRAY_JSON": json.dumps(S3BOOST_CONFIG, ensure_ascii=False),
        }
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _profile(platform: str, **values) -> dict:
    return json.loads(
        sg.build_smart_subscription(platform, "K.O. Gateway", cfg=_Cfg(**values))
    )


def _outbound(profile: dict, tag: str) -> dict | None:
    return next((item for item in profile["outbounds"] if item.get("tag") == tag), None)


def _auto(profile: dict) -> dict:
    return next(item for item in profile["outbounds"] if item["tag"] == "auto-select")


def test_android_gets_xrayvless_xdrive_outbound():
    profile = _profile("android")
    outbound = _outbound(profile, "0-xdrive")
    assert outbound is not None
    assert outbound["type"] == "xrayvless"
    assert outbound["name"] == "XDRIVE"
    assert outbound["protocol"] == "vless"
    assert outbound["settings"]["vnext"][0]["address"] == (
        "daneville.hb.ru-msk.vkcloud-storage.ru"
    )
    assert outbound["settings"]["vnext"][0]["port"] == 443
    assert outbound["streamSettings"]["network"] == "xdrive"
    xdrive = outbound["streamSettings"]["xdriveSettings"]
    assert xdrive["service"] == "s3"
    assert xdrive["remoteFolder"] == "250683"
    assert xdrive["s3"]["bucket"] == "daneville"
    assert xdrive["s3"]["pathStyle"] is True
    assert outbound["mux"] == {"enabled": True, "concurrency": 128}
    assert "0-xdrive" in _auto(profile)["outbounds"]


def test_android_keeps_s3_bypass_next_to_xdrive():
    profile = _profile(
        "android",
        S3_BYPASS_ENABLED=True,
    )
    assert _outbound(profile, "0-xdrive") is not None
    s3_bypass = _outbound(profile, "0-s3-bypass")
    assert s3_bypass is not None and s3_bypass["type"] == "s3bypass"
    auto = _auto(profile)["outbounds"]
    assert "0-xdrive" in auto
    assert "0-s3-bypass" in auto


def test_xdrive_is_android_only():
    for platform in ("ios", "windows"):
        profile = _profile(platform)
        assert _outbound(profile, "0-xdrive") is None
        assert "0-xdrive" not in _auto(profile)["outbounds"]


def test_xdrive_excluded_and_source_config_not_mutated():
    excluded = json.loads(
        sg.build_smart_subscription(
            "android", "K.O. Gateway", cfg=_Cfg(), excluded={"xdrive"}
        )
    )
    assert _outbound(excluded, "0-xdrive") is None
    assert "0-xdrive" not in _auto(excluded)["outbounds"]

    source = copy.deepcopy(S3BOOST_OUTBOUND)
    outbound = sg._s3boost_android_outbound(_Cfg())
    assert outbound is not None
    outbound["settings"]["vnext"][0]["port"] = 1234
    assert source["settings"]["vnext"][0]["port"] == 443


def test_xdrive_accepts_base64_and_rejects_broken_input():
    raw = json.dumps(S3BOOST_CONFIG, ensure_ascii=False).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    assert _outbound(_profile("android", S3BOOST_XRAY_JSON=encoded), "0-xdrive")

    for bad in ("", "not-json", "e30=", "[]"):
        profile = _profile("android", S3BOOST_XRAY_JSON=bad)
        assert _outbound(profile, "0-xdrive") is None
        assert "0-xdrive" not in _auto(profile)["outbounds"]

    no_xdrive = copy.deepcopy(S3BOOST_CONFIG)
    no_xdrive["outbounds"][0]["streamSettings"]["network"] = "ws"
    profile = _profile(
        "android",
        S3BOOST_XRAY_JSON=json.dumps(no_xdrive, ensure_ascii=False),
    )
    assert _outbound(profile, "0-xdrive") is None


def test_stock_check_drops_xdrive_outbound_but_keeps_rest():
    profile = _profile("android")
    cleaned = json.loads(sg._stock_outbound_text(json.dumps(profile)))
    tags = [item.get("tag") for item in cleaned["outbounds"]]
    assert "0-xdrive" not in tags
    assert "1-vless-reality" in tags
    assert "0-xdrive" not in _auto(cleaned)["outbounds"]
    assert "1-vless-reality" in _auto(cleaned)["outbounds"]


def test_happ_config_is_full_xray_with_remark():
    payload = sg.build_happ_xdrive_config(_Cfg())
    assert isinstance(payload, dict)
    assert payload["remarks"] == "K.O. Gateway · Happ"
    assert payload["inbounds"] == S3BOOST_CONFIG["inbounds"]
    outbound = next(
        item for item in payload["outbounds"] if item.get("protocol") == "vless"
    )
    assert outbound["streamSettings"]["network"] == "xdrive"
    assert sg.build_happ_xdrive_config(_Cfg(S3BOOST_XRAY_JSON="")) is None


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


def _setup_app(monkeypatch, customer, **overrides) -> None:
    redis = FakeRedis()

    async def customer_for(_token):
        return customer

    async def passthrough(value):
        return value

    async def device_counts(_request, _customer):
        return 1, 3

    monkeypatch.setattr(main, "get_customer_by_subscription_token", customer_for)
    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)
    monkeypatch.setattr(main, "_subscription_device_counts", device_counts)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    values = {
        "S3BOOST_XRAY_JSON": json.dumps(S3BOOST_CONFIG, ensure_ascii=False),
        "BRAND_NAME": "K.O. Gateway",
        "SITE_URL": "https://app.ko-gateway.ru",
    }
    values.update(overrides)
    for key, value in values.items():
        monkeypatch.setattr(main.config, key, value)
    monkeypatch.setattr(sg, "validate_config", lambda text: True)


async def test_happ_endpoint_returns_xdrive_json_array(monkeypatch):
    _setup_app(
        monkeypatch,
        {"telegram_id": 11, "expires_at": 4102444800, "sub_token": "tok"},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get("/happ/tok")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    payload = response.json()
    assert isinstance(payload, list) and len(payload) == 1
    assert payload[0]["remarks"] == "K.O. Gateway · Happ"
    outbound = next(
        item for item in payload[0]["outbounds"] if item.get("protocol") == "vless"
    )
    assert outbound["streamSettings"]["network"] == "xdrive"
    assert outbound["streamSettings"]["xdriveSettings"]["s3"]["bucket"] == "daneville"
    assert response.headers["profile-title"] == "K.O. Gateway"
    assert response.headers["subscription-userinfo"].endswith("expire=4102444800")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers.get("x-s3-config") is None
    assert response.headers.get("x-wdtt-link") is None


async def test_happ_endpoint_unknown_token_is_404(monkeypatch):
    _setup_app(monkeypatch, None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get("/happ/missing")
    assert response.status_code == 404


async def test_happ_endpoint_requires_xdrive_config(monkeypatch):
    _setup_app(
        monkeypatch,
        {"telegram_id": 11, "expires_at": 4102444800, "sub_token": "tok"},
        S3BOOST_XRAY_JSON="",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get("/happ/tok")
    assert response.status_code == 503


async def test_generate_cache_key_tracks_xdrive_config(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(
        sg.config,
        "S3BOOST_XRAY_JSON",
        json.dumps(S3BOOST_CONFIG, ensure_ascii=False),
        raising=False,
    )
    monkeypatch.setattr(sg, "validate_config", lambda text: True)
    generator = sg.SubGenerator(redis)
    user = {"custom_direct_domains": []}
    body_one = await generator.generate(
        "tok", "Android Rawline", user, platform_override="android"
    )
    keys_one = [k for k in redis.values if k.startswith("sub:tok:android:")]
    assert len(keys_one) == 1

    other = copy.deepcopy(S3BOOST_CONFIG)
    other["outbounds"][0]["settings"]["vnext"][0]["port"] = 8443
    monkeypatch.setattr(
        sg.config,
        "S3BOOST_XRAY_JSON",
        json.dumps(other, ensure_ascii=False),
        raising=False,
    )
    body_two = await generator.generate(
        "tok", "Android Rawline", user, platform_override="android"
    )
    keys_two = [k for k in redis.values if k.startswith("sub:tok:android:")]
    assert body_two != body_one
    assert len(keys_two) == 2
    assert sg.s3boost_cache_component(_Cfg()) != sg.s3boost_cache_component(
        _Cfg(S3BOOST_XRAY_JSON=json.dumps(other, ensure_ascii=False))
    )


class _Req:
    def __init__(self, cookies: dict | None = None) -> None:
        self.cookies = cookies or {}


def _download_html(token: str) -> str:
    response = asyncio.run(pages.download_page(_Req(), token=token))
    return response.body.decode("utf-8")


def test_download_ios_block_has_happ_button_qr_and_copy():
    html = _download_html("abc123def456")
    assert "Happ (XDRIVE)" in html
    assert "/happ/abc123def456" in html
    assert "data-copy=" in html
    assert "data:image/png;base64," in html
    assert "happ://" not in html
    # Старые iOS-кнопки WDTT остаются на месте.
    assert 'href="/connect/abc123def456"' in html


def test_download_ios_block_opens_happ_crypt_link_when_available(monkeypatch):
    from app.web.routes import subscriptions as subscr

    seen = {}

    async def fake_crypt(url, timeout=3.5):
        seen["url"] = url
        return "happ://crypt5/abc"

    monkeypatch.setattr(subscr, "_happ_crypt_link", fake_crypt)
    monkeypatch.setattr(pages, "_ps_base", lambda: "https://app.ko-gateway.ru")
    html = _download_html("abc123def456")
    assert 'href="happ://crypt5/abc"' in html
    assert "Открыть подписку в Happ" in html
    assert "/happ/abc123def456" in html
    assert "data-copy=" in html
    assert "data:image/png;base64," in html
    assert seen["url"] == "https://app.ko-gateway.ru/happ/abc123def456"


def test_download_without_token_has_no_happ_link():
    html = _download_html("")
    assert "/happ/" not in html
    assert "data:image/png;base64," not in html
