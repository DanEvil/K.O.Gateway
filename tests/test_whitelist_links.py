"""Whitelist-only link and Happ profile contract.

Direct FI/NL VLESS endpoints are dead under RU mobile whitelists and must not
be emitted. Only whitelisted channels (CDN XHTTP, optional legacy CDN/YC/RU
entry) plus enabled Hysteria2 are advertised.
"""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, unquote, urlsplit

import app.core.config as config
from app.core import config as config_module
from app.services import happ_subscription as hs
from app.services import sub_generator as sg
from app.services import vless_links

NL_UUID = "00000000-0000-4000-8000-000000000001"
PERSONAL_UUID = "11111111-1111-4111-8111-111111111111"
PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"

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
            "secrets": ["ACCESSKEY1234567890", "secret-key-for-tests"],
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
    "inbounds": [
        {
            "tag": "socks-in",
            "protocol": "socks",
            "listen": "127.0.0.1",
            "port": 10808,
            "settings": {"udp": True},
        }
    ],
    "outbounds": [
        S3BOOST_OUTBOUND,
        {"tag": "direct", "protocol": "freedom"},
        {"tag": "block", "protocol": "blackhole"},
    ],
}


class _Cfg:
    def __init__(self, **values):
        self.values = {
            "S3BOOST_XRAY_JSON": json.dumps(S3BOOST_CONFIG, ensure_ascii=False),
            "VLESS_ENABLED": True,
            "VLESS_SERVER": "vpn.example.test",
            "VLESS_PORT": 444,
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
            "CDN_HOST": "",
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
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _patch(monkeypatch, **values):
    cfg = _Cfg(**values)
    for key, value in cfg.values.items():
        monkeypatch.setattr(config_module, key, value, raising=False)


def test_subscription_links_exclude_direct_servers_and_include_whitelisted(monkeypatch):
    _patch(monkeypatch)
    links = vless_links.subscription_links(PERSONAL_UUID)
    assert len(links) == 1, links
    assert links[0].startswith(f"vless://{PERSONAL_UUID}@cdn-xhttp.example.test:443?")
    assert not any(link.startswith("hy2://") for link in links)
    assert not any("vpn.example.test" in link for link in links)
    assert not any("sub.example.test" in link for link in links)


def test_cdn_xhttp_link_carries_extra_contract(monkeypatch):
    _patch(monkeypatch)
    link = vless_links.build_cdn_xhttp_link()
    assert link is not None
    parsed = urlsplit(link)
    params = parse_qs(parsed.query)
    assert params["type"] == ["xhttp"]
    assert params["mode"] == ["packet-up"]
    assert params["security"] == ["tls"]
    assert params["path"] == ["/cdn-bjitd7uqe9.json"]
    assert params["host"] == ["cdn-xhttp.example.test"]
    assert params["sni"] == ["cdn-xhttp.example.test"]
    extra = json.loads(params["extra"][0])
    assert extra["mode"] == "packet-up"
    assert extra["xmux"]["maxConcurrency"] == "8-16"
    assert extra["scMinPostsIntervalMs"] == "0-2"
    assert extra["scMaxBufferedPosts"] == 200
    assert extra["sessionKey"] == "sk"
    assert extra["seqKey"] == "sq"
    assert extra["xPaddingKey"] == "pk"
    assert extra["xPaddingHeader"] == "X-Client-Pad"
    assert extra["headers"]["Cookie"] == "session_id=deadbeef"
    assert extra["headers"]["Origin"] == "https://cdn-xhttp.example.test"
    assert unquote(parsed.fragment) == "K.O. Gateway · CDN XHTTP"


def test_hysteria2_link_removed(monkeypatch):
    _patch(monkeypatch)
    assert getattr(vless_links, "build_hysteria2_link", None) is None


def test_build_subscription_base64_has_no_direct_links(monkeypatch):
    _patch(monkeypatch)
    body = vless_links.build_subscription(PERSONAL_UUID)
    decoded = base64.b64decode(body).decode()
    lines = decoded.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("vless://")
    assert not any(line.startswith("hy2://") for line in lines)


def test_happ_profiles_only_whitelisted_plus_hysteria2():
    payload = hs.build_happ_subscription(_Cfg(), personal_uuid=PERSONAL_UUID)
    assert payload is not None
    remarks = [item["remarks"] for item in payload]
    assert remarks[0] == sg.S3BOOST_HAPP_REMARK
    assert "K.O. Gateway · CDN XHTTP" in remarks
    assert "K.O. Gateway · Hysteria2" not in remarks
    for removed in (
        "K.O. Gateway",
        "K.O. Gateway (резерв)",
        "K.O. Gateway · Reality XHTTP",
        "K.O. Gateway · Reality",
        "K.O. Gateway · WS Front",
    ):
        assert removed not in remarks

    by_remark = {item["remarks"]: item for item in payload}
    cdn = next(
        out
        for out in by_remark["K.O. Gateway · CDN XHTTP"]["outbounds"]
        if out.get("protocol") == "vless"
    )
    assert cdn["settings"]["address"] == "cdn-xhttp.example.test"
    assert cdn["settings"]["id"] == PERSONAL_UUID
    assert cdn["streamSettings"]["xhttpSettings"]["mode"] == "packet-up"
