"""Российский CDN (EdgeCenter/Gcore): WS-вход первым приоритетом.

CDN-домен в белых списках операторов, поэтому маршрут идёт раньше YC и
прямых NL-входов. TLS терминирует балансировщик CDN: fragment и multiplex
здесь запрещены, транспорт — чистый WebSocket.
"""

import json
import shutil
import subprocess

from app.core import config
from app.services import sub_generator as sg
from app.services import vless_links

CDN_HOST = "cdn.example.test"
CDN_PATH = "/cdn-stream-v1"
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
            "CDN_HOST": CDN_HOST,
            "CDN_WS_PATH": CDN_PATH,
        }
        self.values.update(values)

    def __getattr__(self, name):
        return self.values.get(name, "")


def _profile(platform: str = "android", **values) -> dict:
    return json.loads(
        sg.build_smart_subscription(platform, "K.O. Gateway", cfg=_Cfg(**values))
    )


def _cdn(profile: dict) -> dict:
    return next(item for item in profile["outbounds"] if item.get("tag") == "0-ru-cdn")


def test_cdn_is_first_priority_for_all_platforms():
    for platform in ("android", "ios", "windows"):
        profile = _profile(platform)
        auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
        assert auto["outbounds"][0] == "0-ru-cdn"

        cdn = _cdn(profile)
        assert cdn["type"] == "vless"
        assert cdn["server"] == CDN_HOST
        assert cdn["server_port"] == 443
        assert cdn["uuid"] == CDN_UUID
        assert cdn["tls"] == {
            "enabled": True,
            "server_name": CDN_HOST,
            "utls": {"enabled": True, "fingerprint": "chrome"},
        }
        assert "fragment" not in cdn["tls"], "CDN отклоняет фрагментированный ClientHello"
        assert "reality" not in cdn["tls"]
        assert "multiplex" not in cdn
        assert cdn["transport"] == {
            "type": "ws",
            "path": CDN_PATH,
            "headers": {"Host": CDN_HOST},
            "max_early_data": 2048,
            "early_data_header_name": "Sec-WebSocket-Protocol",
        }


def test_cdn_host_with_scheme_is_normalized():
    profile = _profile(CDN_HOST=f"https://{CDN_HOST}/")
    assert _cdn(profile)["server"] == CDN_HOST


def test_cdn_absent_keeps_previous_order():
    profile = _profile(CDN_HOST="")
    auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
    assert "0-ru-cdn" not in auto["outbounds"]
    assert not any(item.get("tag") == "0-ru-cdn" for item in profile["outbounds"])


def test_cdn_vless_link_contract(monkeypatch):
    monkeypatch.setattr(config, "CDN_HOST", f"https://{CDN_HOST}/")
    monkeypatch.setattr(config, "CDN_WS_PATH", CDN_PATH)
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


def test_cdn_profile_passes_singbox_check(tmp_path):
    profile = _profile("android")
    cdn = _cdn(profile)
    assert cdn["tls"]["server_name"] == CDN_HOST

    config_path = tmp_path / "singbox-cdn.json"
    config_path.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
    binary = shutil.which("sing-box")
    if binary:
        result = subprocess.run(
            [binary, "check", "-c", str(config_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr or result.stdout
    else:
        # Бинаря нет (Windows-разработка): проверяем схему, которую он валидирует.
        assert profile["outbounds"]
        assert cdn["transport"]["type"] == "ws"
        assert cdn["tls"]["utls"]["fingerprint"] == "chrome"
