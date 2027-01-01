"""Removed profile families: AIVPN, Hysteria/Hysteria2, auto-select, Mieru."""

import json

from app.core import config
from app.services import happ_subscription as hs
from app.services import sub_generator as sg
from app.services import vless_links
from app.workers import health_checker

TEST_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"

BASE_CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "randomized",
    "VLESS_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_XHTTP_ENABLED": True,
    "VLESS_XHTTP_HOST": "app.example.test",
    "VLESS_XHTTP_PORT": 443,
    "VLESS_XHTTP_PATH": "/xhttp",
    "CDN_HOST": "",
    "VLESS_HOST": "ws.example.test",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "HYSTERIA2_ENABLED": True,
    "HYSTERIA2_SERVER": "168.80.1.143",
    "HYSTERIA2_PORT": 443,
    "HYSTERIA2_PASSWORD": "hy-secret",
    "HYSTERIA2_OBFS": "salamander",
    "HYSTERIA2_OBFS_PASSWORD": "hy-obfs",
    "MIERU_ENABLED": True,
    "MIERU_PUBLIC_HOST": "78.17.16.23",
    "MIERU_PORT": 29100,
    "MIERU_USERNAME": "kogateway",
    "MIERU_PASSWORD": "mieru-secret",
    "MIERU_TRANSPORT": "TCP",
    "CDN_XHTTP_ENABLED": True,
    "CDN_XHTTP_HOST": "cdn-xhttp.example.test",
    "CDN_XHTTP_PATH": "/cdn-bjitd7uqe9.json",
    "CDN_XHTTP_SESSION_KEY": "sk",
    "CDN_XHTTP_SEQ_KEY": "sq",
    "CDN_XHTTP_PAD_KEY": "pk",
    "CDN_XHTTP_PAD_HEADER": "X-Client-Pad",
    "CDN_XHTTP_MAX_CONCURRENCY": "8-16",
    "BS_ENTRY_ENABLED": True,
    "BS_ENTRY_HOST": "ru.example.test",
    "BS_ENTRY_UUID": "00000000-0000-4000-8000-000000000003",
    "BS_ENTRY_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "BS_ENTRY_SHORT_ID": "cafebabe",
    "BS_ENTRY_SNI": "ya.ru",
    "S3BOOST_XRAY_JSON": json.dumps(
        {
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
                {
                    "tag": "proxy",
                    "protocol": "vless",
                    "settings": {
                        "vnext": [
                            {
                                "address": "daneville.hb.ru-msk.vkcloud-storage.ru",
                                "port": 443,
                                "users": [
                                    {
                                        "id": "00000000-0000-4000-8000-000000000001",
                                        "encryption": "none",
                                        "flow": "",
                                    }
                                ],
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
                },
                {"tag": "direct", "protocol": "freedom"},
                {"tag": "block", "protocol": "blackhole"},
            ],
        }
    ),
}


class _Cfg:
    def __init__(self, **values):
        self.values = dict(BASE_CFG)
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _profile(platform="android", cfg=None, user=None, **kwargs):
    cfg = cfg or _Cfg()
    user = user or {"telegram_id": 7, "aivpn_uri": "aivpn://deadbeef"}
    return json.loads(
        sg.build_smart_subscription(platform, "K.O.", cfg=cfg, user=user, **kwargs)
    )


def test_removed_profile_families_are_absent():
    for platform in ("android", "ios", "windows"):
        profile = _profile(platform)
        outbounds = profile["outbounds"]
        types = {item.get("type") for item in outbounds}
        tags = {item.get("tag") for item in outbounds}
        assert not ({"aivpn", "mieru", "hysteria", "hysteria2", "urltest"} & types), types
        assert not {"auto-select", "0-mieru", "2-hysteria2", "r-aivpn", "r-aivpn-2"} & tags
        assert not any(str(tag).startswith("r-aivpn") for tag in tags)


def test_route_final_points_at_selected_outbound_and_dns_detour():
    profile = _profile("android")
    outbounds = profile["outbounds"]
    final = profile["route"]["final"]
    assert final != "auto-select"
    assert any(item.get("tag") == final for item in outbounds)
    dns_remote = next(
        server for server in profile["dns"]["servers"] if server.get("tag") == "dns-remote"
    )
    assert dns_remote["detour"] == final


def test_fallback_is_used_when_all_primary_protocols_excluded():
    profile = _profile(
        "android",
        excluded={
            "wdtt",
            "cdn",
            "cdn_xhttp",
            "mrtt",
            "xdrive",
            "bs_entry",
            "vless_reality",
            "cloud_gateway",
            "vless_xhttp",
            "vless_ws_front",
            "vless_ws",
        },
    )
    outbounds = profile["outbounds"]
    assert any(item.get("tag") == "0-vless-reality-fallback" for item in outbounds)
    assert profile["route"]["final"] == "0-vless-reality-fallback"
    dns_remote = next(
        server for server in profile["dns"]["servers"] if server.get("tag") == "dns-remote"
    )
    assert dns_remote["detour"] == "0-vless-reality-fallback"


def test_stock_outbound_text_remaps_dropped_final_and_dns_detour():
    profile = _profile("android")
    text = json.dumps(profile)
    cleaned = json.loads(sg._stock_outbound_text(text))
    tags = {item.get("tag") for item in cleaned["outbounds"]}
    if cleaned["route"]["final"] != "direct":
        assert cleaned["route"]["final"] in tags
    dns_remote = next(
        server for server in cleaned["dns"]["servers"] if server.get("tag") == "dns-remote"
    )
    if "detour" in dns_remote:
        assert dns_remote["detour"] in tags


def test_happ_has_no_hysteria2_profile(monkeypatch):
    for key, value in BASE_CFG.items():
        monkeypatch.setattr(config, key, value, raising=False)
    payload = hs.build_happ_subscription(_Cfg(), personal_uuid=BASE_CFG["VLESS_UUID"])
    assert payload is not None
    remarks = [item["remarks"] for item in payload]
    assert "K.O. Gateway · Hysteria2" not in remarks
    for item in payload:
        protocols = {out.get("protocol") for out in item.get("outbounds", [])}
        assert "hysteria" not in protocols
        assert "hysteria2" not in protocols


def test_vless_links_have_no_hysteria2(monkeypatch):
    for key, value in BASE_CFG.items():
        monkeypatch.setattr(config, key, value, raising=False)
    links = vless_links.subscription_links(BASE_CFG["VLESS_UUID"])
    assert not any(link.startswith("hy2://") for link in links)
    assert getattr(vless_links, "build_hysteria2_link", None) is None


def test_health_checker_drops_removed_protocols():
    assert "hysteria2" not in health_checker.PROTOCOLS
    assert "aivpn" not in health_checker.PROTOCOLS
