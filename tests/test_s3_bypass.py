"""S3 Bypass через бакет Timeweb Cloud (протокол Xray-fedarisha).

Android-клиент (KOGateway/Rawline) получает нативный outbound `s3bypass`,
iOS — loopback SOCKS к Xray-движку в PacketTunnel, конфиг которого едет
заголовком `X-S3-Config`. Stock sing-box таких типов не знает, поэтому
перед `sing-box check` outbound вырезается.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest

import app.main as main
from app.main import app
from app.services import sub_generator as sg

S3_ENDPOINT = "https://s3.twcstorage.ru"
S3_BUCKET = "ko-gateway-sync-2026"
S3_ACCESS_KEY = "ACCESSKEY1234567890"
S3_SECRET_KEY = "secret-key-for-tests"
S3_PREFIX = "wdtt/"
S3_USER_ID = "main"
NL_UUID = "00000000-0000-4000-8000-000000000001"
NL_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"


class _Cfg:
    def __init__(self, **values):
        self.values = {
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": NL_UUID,
            "VLESS_PUBLIC_KEY": NL_PUBLIC_KEY,
            "VLESS_SHORT_ID": "deadbeef",
            "VLESS_SNI": "ya.ru",
            "VLESS_XHTTP_ENABLED": False,
            "CDN_HOST": "cdn.example.test",
            "CDN_WS_PATH": "/cdn-stream-v1",
            "YC_SERVERLESS_HOST": "sub.example.test",
            "YC_SERVERLESS_PATH": "/api/v1/stream",
            "YC_SERVERLESS_UUID": NL_UUID,
            "S3_BYPASS_ENABLED": True,
            "S3_ENDPOINT": S3_ENDPOINT,
            "S3_BUCKET": S3_BUCKET,
            "S3_ACCESS_KEY": S3_ACCESS_KEY,
            "S3_SECRET_KEY": S3_SECRET_KEY,
            "S3_REGION": "ru-1",
            "S3_PREFIX": S3_PREFIX,
            "S3_USER_ID": S3_USER_ID,
            "S3_SESSIONS_DIR": "sessions",
            "S3_POLL_INTERVAL_MS": 150,
            "S3_IOS_SOCKS_PORT": 19002,
        }
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _profile(platform: str, **values) -> dict:
    return json.loads(
        sg.build_smart_subscription(platform, "K.O. Gateway", cfg=_Cfg(**values))
    )


def _outbound(profile: dict, tag: str = "0-s3-bypass") -> dict | None:
    return next(
        (item for item in profile["outbounds"] if item.get("tag") == tag),
        None,
    )


def _auto(profile: dict) -> dict:
    return next(item for item in profile["outbounds"] if item["tag"] == "auto-select")


def test_android_gets_native_s3bypass_outbound():
    android = _profile("android")
    outbound = _outbound(android)
    assert outbound is not None
    assert outbound["type"] == "s3bypass"
    assert outbound["name"] == "S3 Bypass"
    assert outbound["tuning"] == {"pollIntervalMs": 150}
    storage = outbound["storage"]
    assert storage == {
        "type": "s3",
        "endpoint": S3_ENDPOINT,
        "region": "ru-1",
        "bucket": S3_BUCKET,
        "prefix": "wdtt/main/",
        "sessionsDir": "sessions",
        "accessKey": S3_ACCESS_KEY,
        "secretKey": S3_SECRET_KEY,
    }
    assert "0-s3-bypass" in _auto(android)["outbounds"]


def test_ios_has_no_native_s3bypass_outbound():
    """iOS не получает native s3bypass: движок конфигурируется отдельно."""
    ios = _profile("ios")
    assert _outbound(ios) is None
    assert all(item.get("type") != "s3bypass" for item in ios["outbounds"])
    assert "0-s3-bypass" not in _auto(ios)["outbounds"]

    windows = _profile("windows")
    assert _outbound(windows) is None
    assert "0-s3-bypass" not in _auto(windows)["outbounds"]


def test_ios_socks_port_is_configurable():
    engine = sg.build_s3_engine_config(_Cfg(S3_IOS_SOCKS_PORT=19012))
    assert engine["inbounds"][0]["port"] == 19012


def test_s3_profile_respects_switch_and_incomplete_config():
    assert _outbound(_profile("android", S3_BYPASS_ENABLED=False)) is None
    assert _outbound(_profile("ios", S3_BYPASS_ENABLED=False)) is None
    assert _outbound(_profile("android", S3_BUCKET="")) is None
    assert _outbound(_profile("android", S3_ACCESS_KEY="")) is None
    assert _outbound(_profile("android", S3_SECRET_KEY="")) is None
    assert _outbound(_profile("android", S3_ENDPOINT="")) is None
    assert _outbound(_profile("android", S3_ENDPOINT="not a url")) is None

    excluded = json.loads(
        sg.build_smart_subscription(
            "android", "K.O. Gateway", cfg=_Cfg(), excluded={"s3_bypass"}
        )
    )
    assert _outbound(excluded) is None
    assert sg.build_s3_engine_config(_Cfg(S3_BYPASS_ENABLED=False)) is None


def test_prefix_is_user_scoped_and_normalized():
    outbound = _outbound(_profile("android", S3_PREFIX="/wdtt-nl/", S3_USER_ID="/u42/"))
    assert outbound["storage"]["prefix"] == "wdtt-nl/u42/"

    outbound = _outbound(_profile("android", S3_PREFIX="", S3_USER_ID="main"))
    assert outbound["storage"]["prefix"] == "main/"


def test_ios_engine_config_is_a_complete_xray_profile():
    engine = sg.build_s3_engine_config(_Cfg())
    assert engine["log"] == {"loglevel": "warning"}
    [inbound] = engine["inbounds"]
    assert inbound["protocol"] == "socks"
    assert inbound["listen"] == "127.0.0.1"
    assert inbound["port"] == 19002
    assert inbound["settings"]["udp"] is True

    fedarisha = next(item for item in engine["outbounds"] if item["protocol"] == "fedarisha")
    assert fedarisha["tag"] == "s3-bypass"
    assert fedarisha["settings"]["storage"]["prefix"] == "wdtt/main/"
    assert fedarisha["settings"]["tuning"] == {"pollIntervalMs": 150}

    rule = engine["routing"]["rules"][0]
    assert rule["outboundTag"] == "s3-bypass"
    json.dumps(engine)  # only JSON-serializable values reach the header


def test_stock_check_drops_s3_outbound_but_keeps_rest():
    profile = _profile("android")
    cleaned = json.loads(sg._stock_outbound_text(json.dumps(profile)))
    tags = [item.get("tag") for item in cleaned["outbounds"]]
    assert "0-s3-bypass" not in tags
    assert "1-vless-reality" in tags
    assert "0-s3-bypass" not in _auto(cleaned)["outbounds"]
    assert "1-vless-reality" in _auto(cleaned)["outbounds"]


class _Result:
    returncode = 0
    stderr = ""
    stdout = ""


def test_validate_config_checks_cleaned_profile(monkeypatch):
    captured = {}

    def fake_run(args, **kwargs):
        path = args[-1]
        with open(path, encoding="utf-8") as handle:
            captured["profile"] = json.load(handle)
        return _Result()

    monkeypatch.setattr(sg.shutil, "which", lambda name: "sing-box")
    monkeypatch.setattr(sg.subprocess, "run", fake_run)

    assert sg.validate_config(sg.build_smart_subscription("android", "K.O. Gateway", cfg=_Cfg()))
    tags = [item.get("tag") for item in captured["profile"]["outbounds"]]
    assert "0-s3-bypass" not in tags
    assert "1-vless-reality" in tags


# ---------------------------------------------------------------------------
# /s/{token}: заголовок X-S3-Config отдаётся всем платформам
# ---------------------------------------------------------------------------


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


def _decode_header(value: str) -> dict:
    padded = value + "=" * (-len(value) % 4)
    return json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))


@pytest.fixture
def s3_route(monkeypatch):
    redis = FakeRedis()

    async def customer_for(_token):
        return {"telegram_id": 11, "expires_at": 4102444800, "sub_token": "tok"}

    async def passthrough(customer):
        return customer

    monkeypatch.setattr(main, "get_customer_by_subscription_token", customer_for)
    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    for key, value in _Cfg().values.items():
        monkeypatch.setattr(main.config, key, value)
    monkeypatch.setattr(main.config, "BRAND_NAME", "K.O. Gateway")
    monkeypatch.setattr(sg, "validate_config", lambda text: True)
    return redis


async def test_s3_config_header_roundtrips_for_ios(s3_route):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get(
            "/s/tok",
            headers={"User-Agent": "RawlineIOS/1.0 (iPhone; iOS)"},
        )

    assert response.status_code == 200
    header = response.headers.get("x-s3-config")
    assert header and header.isascii() and "=" not in header
    engine = _decode_header(header)
    assert engine["inbounds"][0]["protocol"] == "socks"
    fedarisha = next(item for item in engine["outbounds"] if item["protocol"] == "fedarisha")
    assert fedarisha["settings"]["storage"]["bucket"] == S3_BUCKET
    assert fedarisha["settings"]["storage"]["accessKey"] == S3_ACCESS_KEY


async def test_s3_config_header_is_sent_to_all_platforms(s3_route):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        android = await client.get(
            "/s/tok",
            headers={"User-Agent": "KOGateway/1.0 (Android)"},
        )
        ios = await client.get(
            "/s/tok",
            headers={"User-Agent": "RawlineIOS/1.0 (iPhone; iOS)"},
        )
        windows = await client.get("/s/tok?platform=windows")

    for response in (android, ios, windows):
        assert response.status_code == 200
        header = response.headers.get("x-s3-config")
        assert header, "X-S3-Config нужен на всех платформах"
        engine = _decode_header(header)
        assert engine["inbounds"][0]["protocol"] == "socks"
        fedarisha = next(
            item for item in engine["outbounds"] if item["protocol"] == "fedarisha"
        )
        assert fedarisha["settings"]["storage"]["bucket"] == S3_BUCKET
