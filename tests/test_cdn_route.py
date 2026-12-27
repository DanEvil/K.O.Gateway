"""Российский CDN (EdgeCenter/Gcore): XHTTP-вход первым приоритетом Android.

CDN-домен в белых списках операторов, поэтому маршрут идёт раньше прямых
NL-входов. TLS терминирует балансировщик CDN: fragment и multiplex здесь
запрещены, транспорт — XHTTP в режиме packet-up. iOS и Windows получают
обычный VLESS: XHTTP понимает только Xray, а не stock sing-box.
"""

import json

from app.core import config
from app.services import sub_generator as sg
from app.services import vless_links

CDN_HOST = "cdn.example.test"
CDN_PATH = "/xhttp"
CDN_UUID = "22222222-2222-4222-8222-222222222222"
NL_UUID = "00000000-0000-4000-8000-000000000001"
NL_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"


class _Cfg:
    def __init__(self, **values):
        self.values = {
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 443,
            "VLESS_UUID": CDN_UUID,
            "VLESS_PUBLIC_KEY": NL_PUBLIC_KEY,
            "VLESS_SHORT_ID": "deadbeef",
            "VLESS_SNI": "ya.ru",
            "VLESS_XHTTP_ENABLED": False,
            "CDN_XHTTP_ENABLED": True,
            "CDN_HOST": CDN_HOST,
            "CDN_XHTTP_PATH": CDN_PATH,
            "CDN_XHTTP_SESSION_KEY": "sess4k",
            "CDN_XHTTP_SEQ_KEY": "seq4k",
            "CDN_XHTTP_PAD_KEY": "pad4k",
            "CDN_XHTTP_PAD_HEADER": "X-Test-Pad",
            "CDN_XHTTP_COOKIE": "session_id=deadbeef",
            "CDN_XHTTP_MAX_CONCURRENCY": "8-16",
        }
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _profile(platform: str = "android", **values) -> dict:
    return json.loads(
        sg.build_smart_subscription(platform, "K.O. Gateway", cfg=_Cfg(**values))
    )


def _auto(profile: dict) -> list:
    return next(item for item in profile["outbounds"] if item["tag"] == "auto-select")[
        "outbounds"
    ]


def _cdn(profile: dict) -> dict:
    return next(
        item for item in profile["outbounds"] if item.get("tag") == "0-ru-cdn-fast"
    )


def _xray_outbound(profile: dict) -> dict:
    cdn = _cdn(profile)
    return json.loads(cdn["config"])


def test_android_gets_cdn_first_priority():
    profile = _profile("android")
    assert _auto(profile)[0] == "0-ru-cdn-fast"

    cdn = _cdn(profile)
    assert cdn["type"] == "custom"
    assert cdn["name"] == "0-ru-cdn-fast"
    assert cdn["subtype"] == "xrayoutbound"

    out = _xray_outbound(profile)
    assert out["protocol"] == "vless"
    vnext = out["settings"]["vnext"][0]
    assert vnext["address"] == CDN_HOST
    assert vnext["port"] == 443
    assert vnext["users"][0]["id"] == CDN_UUID
    assert vnext["users"][0]["encryption"] == "none"

    stream = out["streamSettings"]
    assert stream["network"] == "xhttp"
    assert stream["security"] == "tls"
    assert stream["tlsSettings"]["serverName"] == CDN_HOST
    assert stream["tlsSettings"]["fingerprint"] == "chrome"
    assert "fragment" not in stream["tlsSettings"]
    assert "reality" not in stream["tlsSettings"]
    assert "multiplex" not in out

    xhttp = stream["xhttpSettings"]
    assert xhttp["path"] == CDN_PATH
    assert xhttp["host"] == CDN_HOST
    assert xhttp["mode"] == "packet-up"

    extra = xhttp["extra"]
    assert extra["mode"] == "packet-up"
    assert extra["path"] == CDN_PATH
    assert extra["xmux"] == {"maxConcurrency": "8-16", "maxConnections": 0}
    assert extra["sessionKey"] == "sess4k"
    assert extra["sessionPlacement"] == "query"
    assert extra["seqKey"] == "seq4k"
    assert extra["seqPlacement"] == "query"
    assert extra["xPaddingKey"] == "pad4k"
    assert extra["xPaddingHeader"] == "X-Test-Pad"
    assert extra["xPaddingPlacement"] == "header"
    assert extra["xPaddingBytes"] == "50-150"
    assert extra["headers"]["Cookie"] == "session_id=deadbeef"
    assert extra["headers"]["Origin"] == f"https://{CDN_HOST}"


def test_cdn_is_android_only():
    """XHTTP понимает только Xray: iOS и Windows идут обычным VLESS."""
    for platform in ("ios", "windows"):
        profile = _profile(platform)
        assert "0-ru-cdn-fast" not in _auto(profile)
        assert not any(
            item.get("tag") == "0-ru-cdn-fast" for item in profile["outbounds"]
        )


def test_cdn_host_with_scheme_is_normalized():
    profile = _profile("android", CDN_HOST=f"https://{CDN_HOST}/")
    out = _xray_outbound(profile)
    assert out["settings"]["vnext"][0]["address"] == CDN_HOST
    assert out["streamSettings"]["tlsSettings"]["serverName"] == CDN_HOST
    assert out["streamSettings"]["xhttpSettings"]["host"] == CDN_HOST


def test_cdn_xhttp_host_overrides_legacy_cdn_host():
    profile = _profile(
        "android",
        CDN_HOST="legacy-ws.example.test",
        CDN_XHTTP_HOST=f"https://{CDN_HOST}/",
    )
    out = _xray_outbound(profile)
    assert out["settings"]["vnext"][0]["address"] == CDN_HOST
    assert out["streamSettings"]["tlsSettings"]["serverName"] == CDN_HOST
    assert out["streamSettings"]["xhttpSettings"]["host"] == CDN_HOST
    extra = out["streamSettings"]["xhttpSettings"]["extra"]
    assert extra["headers"]["Origin"] == f"https://{CDN_HOST}"
    assert extra["headers"]["Referer"] == f"https://{CDN_HOST}/"


def test_cdn_absent_keeps_previous_order():
    profile = _profile("android", CDN_XHTTP_ENABLED=False)
    auto = _auto(profile)
    assert "0-ru-cdn-fast" not in auto
    assert auto[0] == "1-vless-reality"
    assert not any(
        item.get("tag") == "0-ru-cdn-fast" for item in profile["outbounds"]
    )


def test_cdn_vless_link_contract(monkeypatch):
    monkeypatch.setattr(config, "CDN_HOST", f"https://{CDN_HOST}/")
    monkeypatch.setattr(config, "CDN_WS_PATH", "/cdn-stream-v1")
    monkeypatch.setattr(config, "VLESS_UUID", CDN_UUID)
    monkeypatch.setattr(config, "YC_SERVERLESS_HOST", "")

    link = vless_links.build_cdn_link()
    assert link is not None
    assert link.startswith(f"vless://{CDN_UUID}@{CDN_HOST}:443?")
    for part in (
        "encryption=none",
        "security=tls",
        f"sni={CDN_HOST}",
        "type=ws",
        f"host={CDN_HOST}",
        "path=%2Fcdn-stream-v1",
    ):
        assert part in link, part
    assert link.endswith("#RU_CDN_Fast")

    links = vless_links.subscription_links()
    assert links and links[0] == link


def test_cdn_vless_link_requires_host_and_uuid(monkeypatch):
    monkeypatch.setattr(config, "CDN_HOST", "")
    monkeypatch.setattr(config, "VLESS_UUID", CDN_UUID)
    assert vless_links.build_cdn_link() is None
    monkeypatch.setattr(config, "CDN_HOST", CDN_HOST)
    monkeypatch.setattr(config, "VLESS_UUID", "")
    assert vless_links.build_cdn_link() is None
