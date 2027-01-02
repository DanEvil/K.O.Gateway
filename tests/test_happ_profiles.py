"""Happ multi-profile subscription: XDRIVE plus every Xray-compatible VLESS profile."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import httpx

import app.main as main
from app.main import app
from app.services import happ_subscription as hs
from app.services import sub_generator as sg

NL_UUID = "00000000-0000-4000-8000-000000000001"
PERSONAL_UUID = "11111111-1111-4111-8111-111111111111"
PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"
S3_SECRET = "secret-key-for-tests"
S3_ACCESS = "ACCESSKEY1234567890"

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
            "secrets": [S3_ACCESS, S3_SECRET],
            "s3": {
                "endpoint": "https://hb.ru-msk.vkcloud-storage.ru",
                "region": "ru-msk",
                "bucket": "daneville",
                "pathStyle": True,
            },
        },
    },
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
            "S3BOOST_XRAY_JSON": json.dumps(S3BOOST_CONFIG, ensure_ascii=False),
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": NL_UUID,
            "VLESS_SECURITY": "reality",
            "VLESS_PROTOCOL": "tcp",
            "VLESS_FLOW": "xtls-rprx-vision",
            "VLESS_SNI": "ya.ru",
            "VLESS_FINGERPRINT": "chrome",
            "VLESS_PUBLIC_KEY": PUBLIC_KEY,
            "VLESS_SHORT_ID": "deadbeef",
            "VLESS_REMARK": "K.O. Gateway",
            "VLESS_REALITY_XHTTP_PORT": 20443,
            "VLESS_REALITY_XHTTP_HOST": "vpn.example.test",
            "VLESS_REALITY_XHTTP_PATH": "/xhttp",
            "VLESS_XHTTP_ENABLED": True,
            "VLESS_XHTTP_HOST": "sub.example.test",
            "VLESS_XHTTP_PORT": 443,
            "VLESS_XHTTP_PATH": "/xhttp",
            "VLESS_XHTTP_MODE": "auto",
            "VLESS_XHTTP_UPLINK_PLACEMENT": "body",
            "VLESS_XHTTP_CHUNK": 262144,
            "VLESS_XHTTP_SC_MAX": 4194304,
            "VLESS_XHTTP_SC_MIN_MS": 0,
            "VLESS_XHTTP_REMARK": "K.O. Gateway",
            "VLESS_XHTTP_SUB_PATHS": "/xhttp:K.O. Gateway,/xhttp-of:K.O. Gateway (резерв)",
            "VLESS_XHTTP_OF_UUID": "",
            "VLESS_WS_FRONT_ENABLED": True,
            "VLESS_WS_PATH": "/ws",
            "WS_PATH": "/ws",
            "VLESS_HOST": "",
            "CDN_HOST": "cdn.example.test",
            "CDN_WS_PATH": "/cdn-stream-v1",
            "CDN_XHTTP_ENABLED": True,
            "CDN_XHTTP_HOST": "cdn-xhttp.example.test",
            "CDN_XHTTP_PATH": "/cdn-bjitd7uqe9.json",
            "CDN_XHTTP_SESSION_KEY": "sk",
            "CDN_XHTTP_SEQ_KEY": "sq",
            "CDN_XHTTP_PAD_KEY": "pk",
            "CDN_XHTTP_PAD_HEADER": "X-Client-Pad",
            "CDN_XHTTP_COOKIE": "session_id=deadbeef",
            "CDN_XHTTP_MAX_CONCURRENCY": "8-16",
            "YC_SERVERLESS_HOST": "abc.containers.yandexcloud.net",
            "YC_SERVERLESS_PATH": "/api/v1/stream",
            "YC_SERVERLESS_UUID": "22222222-2222-4222-8222-222222222222",
            "BS_ENTRY_ENABLED": True,
            "BS_ENTRY_HOST": "ru-entry.example.test",
            "BS_ENTRY_PORT": 443,
            "BS_ENTRY_UUID": "33333333-3333-4333-8333-333333333333",
            "BS_ENTRY_PUBLIC_KEY": PUBLIC_KEY,
            "BS_ENTRY_SHORT_ID": "beefdead",
            "BS_ENTRY_SNI": "ya.ru",
            "BS_ENTRY_FLOW": "xtls-rprx-vision",
            "BS_ENTRY_REMARK": "Мобильный (БС)",
            "RU_EXIT_ENABLED": True,
            "RU_EXIT_HOST": "ru-exit.example.test",
            "RU_EXIT_PORT": 443,
            "RU_EXIT_UUID": "44444444-4444-4444-8444-444444444444",
            "RU_EXIT_PUBLIC_KEY": PUBLIC_KEY,
            "RU_EXIT_SHORT_ID": "cafebabe",
            "RU_EXIT_SNI": "ya.ru",
            "RU_EXIT_FLOW": "xtls-rprx-vision",
            "RU_EXIT_REMARK": "Россия",
            "CLOUD_GATEWAY_HOST": "",
            "HYSTERIA2_ENABLED": True,
            "HYSTERIA2_SERVER": "78.17.16.23",
            "HYSTERIA2_PORT": 444,
            "HYSTERIA2_PASSWORD": "hy-auth-secret",
            "HYSTERIA2_SNI": "hy.example.test",
            "HYSTERIA2_OBFS": "salamander",
            "HYSTERIA2_OBFS_PASSWORD": "hy-obfs-secret",
            "HYSTERIA2_INSECURE": True,
            "HYSTERIA2_UP_MBPS": 100,
            "HYSTERIA2_DOWN_MBPS": 100,
        }
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _vless(config: dict) -> dict:
    return next(item for item in config["outbounds"] if item.get("protocol") == "vless")


def _by_remark(payload: list[dict]) -> dict[str, dict]:
    return {item["remarks"]: item for item in payload}


def test_happ_subscription_keeps_xdrive_first_and_adds_all_vless_profiles():
    payload = hs.build_happ_subscription(_Cfg(), personal_uuid=PERSONAL_UUID)
    assert isinstance(payload, list) and len(payload) > 1
    assert payload[0]["remarks"] == sg.S3BOOST_HAPP_REMARK
    assert _vless(payload[0])["streamSettings"]["network"] == "xdrive"

    remarks = [item["remarks"] for item in payload]
    assert len(remarks) == len(set(remarks)), remarks
    expected = {
        "K.O. Gateway · CDN WS",
        "K.O. Gateway · YC Serverless",
        "Мобильный (БС)",
        "Россия",
        "K.O. Gateway · CDN XHTTP",
        "K.O. Gateway · Hysteria2",
    }
    assert expected <= set(remarks), (expected - set(remarks), remarks)
    for removed in (
        "K.O. Gateway",
        "K.O. Gateway (резерв)",
        "K.O. Gateway · Reality XHTTP",
        "K.O. Gateway · Reality",
        "K.O. Gateway · WS Front",
    ):
        assert removed not in remarks

    by_remark = _by_remark(payload)
    for remark, config in by_remark.items():
        if remark in (sg.S3BOOST_HAPP_REMARK, "K.O. Gateway · Hysteria2"):
            continue
        outbound = _vless(config)
        settings = outbound["settings"]
        assert "vnext" not in settings, f"{remark} must use flat Xray settings"
        assert settings["address"] and settings["port"] and settings["id"]
        assert settings["encryption"] == "none"
        assert outbound["streamSettings"]["network"] != "xdrive"

    # CDN WS
    cdn_ws = _vless(by_remark["K.O. Gateway · CDN WS"])
    assert cdn_ws["settings"]["address"] == "cdn.example.test"
    assert cdn_ws["streamSettings"]["network"] == "ws"
    assert cdn_ws["streamSettings"]["security"] == "tls"
    assert cdn_ws["streamSettings"]["wsSettings"]["path"] == "/cdn-stream-v1"
    assert cdn_ws["settings"]["id"] == PERSONAL_UUID

    # YC Serverless keeps its own container UUID.
    yc = _vless(by_remark["K.O. Gateway · YC Serverless"])
    assert yc["settings"]["address"] == "abc.containers.yandexcloud.net"
    assert yc["settings"]["id"] == "22222222-2222-4222-8222-222222222222"
    assert yc["streamSettings"]["network"] == "xhttp"
    assert yc["streamSettings"]["xhttpSettings"]["mode"] == "packet-up"
    assert "flow" not in yc["settings"]

    # BS entry: Reality TCP with the personal UUID.
    bs = _vless(by_remark["Мобильный (БС)"])
    assert bs["settings"]["address"] == "ru-entry.example.test"
    assert bs["settings"]["id"] == PERSONAL_UUID
    assert bs["settings"]["flow"] == "xtls-rprx-vision"
    assert bs["streamSettings"]["security"] == "reality"
    assert bs["streamSettings"]["realitySettings"]["publicKey"] == PUBLIC_KEY
    assert bs["streamSettings"]["realitySettings"]["shortId"] == "beefdead"

    # RU exit.
    ru_exit = _vless(by_remark["Россия"])
    assert ru_exit["settings"]["address"] == "ru-exit.example.test"
    assert ru_exit["settings"]["id"] == PERSONAL_UUID
    assert ru_exit["streamSettings"]["realitySettings"]["shortId"] == "cafebabe"

    # CDN XHTTP keeps extra from the Android xrayoutbound wrapper and uses flat settings.
    cdn_xhttp = _vless(by_remark["K.O. Gateway · CDN XHTTP"])
    assert cdn_xhttp["settings"]["address"] == "cdn-xhttp.example.test"
    assert cdn_xhttp["settings"]["id"] == PERSONAL_UUID
    xhttp_settings = cdn_xhttp["streamSettings"]["xhttpSettings"]
    assert xhttp_settings["path"] == "/cdn-bjitd7uqe9.json"
    assert xhttp_settings["mode"] == "packet-up"
    extra = xhttp_settings["extra"]
    assert extra["mode"] == "packet-up"
    assert extra["xmux"]["maxConcurrency"] == "8-16"
    assert extra["sessionKey"] == "sk"
    assert extra["seqKey"] == "sq"
    assert extra["xPaddingKey"] == "pk"
    assert extra["xPaddingHeader"] == "X-Client-Pad"
    assert extra["headers"]["Cookie"] == "session_id=deadbeef"
    assert cdn_xhttp["mux"] == {"enabled": True, "concurrency": 8}


def test_happ_subscription_does_not_leak_s3_secrets_into_extra_profiles():
    payload = hs.build_happ_subscription(_Cfg(), personal_uuid=PERSONAL_UUID)
    rest = json.dumps(payload[1:], ensure_ascii=False)
    assert S3_SECRET not in rest
    assert S3_ACCESS not in rest
    assert "xdriveSettings" not in rest
    assert "daneville" not in rest


def test_happ_subscription_without_xdrive_returns_none():
    assert hs.build_happ_subscription(_Cfg(S3BOOST_XRAY_JSON="")) is None
    assert hs.build_happ_subscription(
        _Cfg(S3BOOST_XRAY_JSON="not-json")
    ) is None


def test_happ_subscription_respects_disabled_profiles():
    payload = hs.build_happ_subscription(
        _Cfg(
            VLESS_XHTTP_ENABLED=False,
            VLESS_WS_FRONT_ENABLED=False,
            CDN_HOST="",
            CDN_XHTTP_ENABLED=False,
            YC_SERVERLESS_HOST="",
            BS_ENTRY_ENABLED=False,
            RU_EXIT_ENABLED=False,
            HYSTERIA2_ENABLED=False,
            VLESS_SERVER="",
        ),
        personal_uuid=PERSONAL_UUID,
    )
    assert [item["remarks"] for item in payload] == [sg.S3BOOST_HAPP_REMARK]


def test_happ_subscription_includes_cloud_gateway_as_xhttp():
    payload = hs.build_happ_subscription(
        _Cfg(
            VLESS_XHTTP_ENABLED=False,
            VLESS_WS_FRONT_ENABLED=False,
            CDN_HOST="",
            CDN_XHTTP_ENABLED=False,
            YC_SERVERLESS_HOST="",
            BS_ENTRY_ENABLED=False,
            RU_EXIT_ENABLED=False,
            VLESS_SERVER="",
            CLOUD_GATEWAY_HOST="gw.example.test",
        ),
        personal_uuid=PERSONAL_UUID,
    )
    gateway = _vless(_by_remark(payload)["K.O. Gateway · Cloud Gateway"])
    assert gateway["settings"]["address"] == "gw.example.test"
    assert gateway["settings"]["id"] == PERSONAL_UUID
    assert "flow" not in gateway["settings"]
    assert gateway["streamSettings"]["network"] == "xhttp"
    assert gateway["streamSettings"]["security"] == "tls"
    assert gateway["streamSettings"]["xhttpSettings"]["path"] == "/xhttp"
    assert gateway["streamSettings"]["xhttpSettings"]["host"] == "gw.example.test"


def test_happ_subscription_uses_shared_uuid_when_no_personal_uuid():
    payload = hs.build_happ_subscription(_Cfg(), personal_uuid="")
    cdn_xhttp = _vless(_by_remark(payload)["K.O. Gateway · CDN XHTTP"])
    assert cdn_xhttp["settings"]["id"] == NL_UUID
    cdn_ws = _vless(_by_remark(payload)["K.O. Gateway · CDN WS"])
    assert cdn_ws["settings"]["id"] == NL_UUID


def _routing_rules(config: dict) -> list[dict]:
    routing = config.get("routing")
    assert isinstance(routing, dict), config.get("remarks")
    rules = routing.get("rules")
    assert isinstance(rules, list) and rules, config.get("remarks")
    return rules


def _direct_rule_matching(rules: list[dict], key: str, value: str) -> bool:
    for rule in rules:
        if rule.get("outboundTag") != "direct":
            continue
        if rule.get("type") not in ("field", None):
            continue
        values = rule.get(key)
        if isinstance(values, str):
            values = [values]
        if isinstance(values, list) and value in values:
            return True
    return False


def test_happ_profiles_bypass_vpn_for_ru_domains_and_private_ips():
    payload = hs.build_happ_subscription(_Cfg(), personal_uuid=PERSONAL_UUID)
    by_remark = _by_remark(payload)

    # XDRIVE stays byte-for-byte the configured template.
    assert payload[0]["routing"] == S3BOOST_CONFIG["routing"]

    profiles = [
        remark
        for remark in by_remark
        if remark != sg.S3BOOST_HAPP_REMARK
    ]
    assert profiles
    for remark in profiles:
        config = by_remark[remark]
        rules = _routing_rules(config)
        direct_rules = [rule for rule in rules if rule.get("outboundTag") == "direct"]
        assert direct_rules, f"{remark} must keep RU/private traffic direct"

        all_domains: list[str] = []
        all_ips: list[str] = []
        for rule in direct_rules:
            domains = rule.get("domain")
            if isinstance(domains, str):
                domains = [domains]
            if isinstance(domains, list):
                all_domains.extend(str(item) for item in domains)
            ips = rule.get("ip")
            if isinstance(ips, str):
                ips = [ips]
            if isinstance(ips, list):
                all_ips.extend(str(item) for item in ips)

        for suffix in ("domain:ru", "domain:рф", "domain:su", "domain:ozon.ru", "domain:wildberries.ru"):
            assert suffix in all_domains, (remark, suffix, all_domains)
        for private in ("geoip:private", "10.0.0.0/8", "192.168.0.0/16"):
            assert private in all_ips, (remark, private, all_ips)
        assert "geoip:ru" in all_ips, (remark, all_ips)
        assert "geosite:category-ru" in all_domains, (remark, all_domains)

        # The catch-all proxy rule must stay last so RU bypass rules win.
        last = rules[-1]
        assert last.get("network") == "tcp,udp"
        assert last.get("outboundTag") == "proxy"
        assert _direct_rule_matching(rules, "domain", "domain:ru")
        # geoip:ru only matches domain destinations with IP resolution on.
        assert config["routing"].get("domainStrategy") == "IPIfNonMatch"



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


def _setup_app(monkeypatch, customer):
    redis = FakeRedis()

    async def customer_for(_token):
        return customer

    async def passthrough(value, **kwargs):
        value = dict(value)
        value.setdefault("vless_uuid", PERSONAL_UUID)
        return value

    async def device_counts(_request, _customer):
        return 1, 3

    ensure_uuid = AsyncMock(return_value=PERSONAL_UUID)
    monkeypatch.setattr(main, "get_customer_by_subscription_token", customer_for)
    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)
    monkeypatch.setattr(main, "_subscription_device_counts", device_counts)
    monkeypatch.setattr(main.vless_links, "ensure_user_uuid", ensure_uuid)
    monkeypatch.setattr(main.bot, "redis_client", redis)
    values = {
        "S3BOOST_XRAY_JSON": json.dumps(S3BOOST_CONFIG, ensure_ascii=False),
        "BRAND_NAME": "K.O. Gateway",
        "SITE_URL": "https://app.ko-gateway.ru",
        "VLESS_ENABLED": True,
        "VLESS_SERVER": "vpn.example.test",
        "VLESS_PORT": 443,
        "VLESS_UUID": NL_UUID,
        "VLESS_SECURITY": "reality",
        "VLESS_PROTOCOL": "tcp",
        "VLESS_FLOW": "xtls-rprx-vision",
        "VLESS_SNI": "ya.ru",
        "VLESS_FINGERPRINT": "chrome",
        "VLESS_PUBLIC_KEY": PUBLIC_KEY,
        "VLESS_SHORT_ID": "deadbeef",
        "VLESS_REMARK": "K.O. Gateway",
        "VLESS_REALITY_XHTTP_PORT": 20443,
        "VLESS_REALITY_XHTTP_HOST": "vpn.example.test",
        "VLESS_REALITY_XHTTP_PATH": "/xhttp",
        "VLESS_XHTTP_ENABLED": True,
        "VLESS_XHTTP_HOST": "sub.example.test",
        "VLESS_XHTTP_PORT": 443,
        "VLESS_XHTTP_PATH": "/xhttp",
        "VLESS_XHTTP_MODE": "auto",
        "VLESS_XHTTP_UPLINK_PLACEMENT": "body",
        "VLESS_XHTTP_CHUNK": 262144,
        "VLESS_XHTTP_SC_MAX": 4194304,
        "VLESS_XHTTP_SC_MIN_MS": 0,
        "VLESS_XHTTP_REMARK": "K.O. Gateway",
        "VLESS_XHTTP_SUB_PATHS": "/xhttp:K.O. Gateway,/xhttp-of:K.O. Gateway (резерв)",
        "VLESS_XHTTP_OF_UUID": "",
        "VLESS_WS_FRONT_ENABLED": True,
        "VLESS_WS_PATH": "/ws",
        "WS_PATH": "/ws",
        "VLESS_HOST": "",
        "CDN_HOST": "cdn.example.test",
        "CDN_WS_PATH": "/cdn-stream-v1",
        "CDN_XHTTP_ENABLED": True,
        "CDN_XHTTP_HOST": "cdn-xhttp.example.test",
        "CDN_XHTTP_PATH": "/cdn-bjitd7uqe9.json",
        "CDN_XHTTP_SESSION_KEY": "sk",
        "CDN_XHTTP_SEQ_KEY": "sq",
        "CDN_XHTTP_PAD_KEY": "pk",
        "CDN_XHTTP_PAD_HEADER": "X-Client-Pad",
        "CDN_XHTTP_COOKIE": "session_id=deadbeef",
        "CDN_XHTTP_MAX_CONCURRENCY": "8-16",
        "YC_SERVERLESS_HOST": "",
        "YC_SERVERLESS_PATH": "/api/v1/stream",
        "YC_SERVERLESS_UUID": "",
        "BS_ENTRY_ENABLED": False,
        "RU_EXIT_ENABLED": False,
        "CLOUD_GATEWAY_HOST": "",
        "HYSTERIA2_ENABLED": True,
        "HYSTERIA2_SERVER": "78.17.16.23",
        "HYSTERIA2_PORT": 444,
        "HYSTERIA2_PASSWORD": "hy-auth-secret",
        "HYSTERIA2_SNI": "hy.example.test",
        "HYSTERIA2_OBFS": "salamander",
        "HYSTERIA2_OBFS_PASSWORD": "hy-obfs-secret",
        "HYSTERIA2_INSECURE": True,
        "HYSTERIA2_UP_MBPS": 100,
        "HYSTERIA2_DOWN_MBPS": 100,
    }
    for key, value in values.items():
        monkeypatch.setattr(main.config, key, value, raising=False)
    monkeypatch.setattr(sg, "validate_config", lambda text: True)
    return ensure_uuid


async def test_happ_endpoint_returns_multiple_profiles(monkeypatch):
    ensure_uuid = _setup_app(
        monkeypatch,
        {"telegram_id": 11, "expires_at": 4102444800, "sub_token": "tok"},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get("/happ/tok")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert isinstance(payload, list)
    assert payload[0]["remarks"] == sg.S3BOOST_HAPP_REMARK
    remarks = {item["remarks"] for item in payload}
    assert {
        "K.O. Gateway · CDN WS",
        "K.O. Gateway · CDN XHTTP",
        "K.O. Gateway · Hysteria2",
    } <= remarks
    for removed in (
        "K.O. Gateway",
        "K.O. Gateway (резерв)",
        "K.O. Gateway · Reality XHTTP",
        "K.O. Gateway · Reality",
        "K.O. Gateway · WS Front",
    ):
        assert removed not in remarks
    assert response.headers["profile-title"] == "K.O. Gateway"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers.get("x-wdtt-link") is None
    assert response.headers["per-app-proxy-mode"] == "bypass"
    assert response.headers["per-app-proxy-list"] == ",".join(
        sg.android_vpn_bypass_packages(main.config)
    )
    # The personal UUID already came from ensure_customer_profiles.
    ensure_uuid.assert_not_called()


async def test_happ_endpoint_falls_back_to_ensure_user_uuid(monkeypatch):
    ensure_uuid = _setup_app(
        monkeypatch,
        {"telegram_id": 11, "expires_at": 4102444800, "sub_token": "tok"},
    )

    async def passthrough(value, **kwargs):
        value = dict(value)
        value.pop("vless_uuid", None)
        return value

    monkeypatch.setattr(main, "ensure_customer_profiles", passthrough)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        response = await client.get("/happ/tok")

    assert response.status_code == 200, response.text
    ensure_uuid.assert_awaited_once_with(11)
    payload = response.json()
    cdn_xhttp = _vless(_by_remark(payload)["K.O. Gateway · CDN XHTTP"])
    assert cdn_xhttp["settings"]["id"] == PERSONAL_UUID
