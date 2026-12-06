"""Проверка структуры sing-box-конфигов и `sing-box check`."""

import json
import shutil
import subprocess

import pytest

from app.core import config
from app.services import sub_generator as sg

# Валидный Reality public key (32 байта base64url) — не секрет, тестовая пара.
TEST_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"
TEST_SHORT_ID = "deadbeef"

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "randomized",
    "VLESS_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "VLESS_SHORT_ID": TEST_SHORT_ID,
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_XHTTP_ENABLED": True,
    "VLESS_XHTTP_HOST": "app.example.test",
    "VLESS_XHTTP_PORT": 443,
    "VLESS_XHTTP_PATH": "/xhttp",
    "CDN_HOST": "cdn.example.test",
    "OPENFLUX_BASE_LINK": "",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "HYSTERIA2_ENABLED": True,
    "HYSTERIA2_SERVER": "168.80.1.143",
    "HYSTERIA2_PORT": 443,
    "HYSTERIA2_PASSWORD": "hy-secret",
    "HYSTERIA2_OBFS": "salamander",
    "HYSTERIA2_OBFS_PASSWORD": "hy-obfs",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


@pytest.fixture(autouse=True)
def active_domain(monkeypatch):
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")


def _profile(platform: str, user: dict | None = None) -> dict:
    return json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=_Cfg(), user=user))


def test_android_profile_engineering_guards():
    profile = _profile("android", {"low_data_mode": True})
    outbounds = profile["outbounds"]
    auto = next(item for item in outbounds if item["tag"] == "auto-select")
    assert auto["type"] == "urltest"
    assert auto["url"] == "https://gstatic.com"
    assert auto["interval"] == "45s" and auto["tolerance"] == 50
    assert auto["interrupt_exist_connections"] is True
    assert any(item["tag"] == "reserve-manual" and item["type"] == "selector" for item in outbounds)
    assert any(item["tag"] == "2-hysteria2" for item in outbounds)

    reality = next(item for item in outbounds if item.get("tag") == "1-vless-reality")
    assert reality["tcp_keep_alive"] == "15s"
    assert reality["tcp_keep_alive_interval"] == "5s"
    assert reality["connect_timeout"] == "2s"
    assert reality["multiplex"]["protocol"] == "h2mux"
    assert reality["multiplex"]["min_streams"] == 2
    assert reality["multiplex"]["max_connections"] == 4
    assert reality["multiplex"]["padding"] is True
    assert reality["tls"]["utls"]["fingerprint"] == "randomized"
    assert reality["tls"]["fragment"] is True
    assert reality["tls"]["fragment_fallback_delay"] == "10ms"

    ws = next(item for item in outbounds if item.get("tag") == "r-vless-ws")
    assert ws["multiplex"]["min_streams"] == 2
    assert ws["multiplex"]["max_connections"] == 4
    assert ws["connect_timeout"] == "2s"
    assert ws["transport"]["max_early_data"] == 2048
    assert ws["transport"]["early_data_header_name"] == "Sec-WebSocket-Protocol"
    assert ws["tls"]["utls"]["fingerprint"] == "randomized"

    tun = next(item for item in profile["inbounds"] if item["type"] == "tun")
    assert tun["mtu"] == 1320
    assert profile["route"]["auto_detect_interface"] is True
    assert profile["dns"]["strategy"] == "ipv4_only"
    assert profile["dns"]["independent_cache"] is True
    assert any(rule.get("ip_version") == 6 and rule.get("action") == "reject"
               for rule in profile["route"]["rules"])
    dns_types = {server.get("type") for server in profile["dns"]["servers"]}
    assert {"local", "https"} <= dns_types
    assert any("HTTPS" in rule.get("query_type", []) and rule.get("action") == "reject"
               for rule in profile["dns"]["rules"])
    telemetry = [rule for rule in profile["route"]["rules"]
                 if rule.get("action") == "reject" and "app-measurement.com" in rule.get("domain_suffix", [])]
    assert telemetry, "телеметрия должна блокироваться"


def test_rf_split_tunneling_and_per_app():
    profile = _profile("android")
    rules = profile["route"]["rules"]
    assert any(rule.get("rule_set") == "geosite-ru" and rule.get("outbound") == "direct" for rule in rules)
    assert any(rule.get("rule_set") == "geoip-ru" and rule.get("outbound") == "direct" for rule in rules)
    suffixes = [suffix for rule in rules for suffix in rule.get("domain_suffix", [])]
    assert "ozon.ru" in suffixes and "wildberries.ru" in suffixes and "gosuslugi.ru" in suffixes
    packages = [pkg for rule in rules for pkg in rule.get("package_name", [])]
    assert "ru.sberbankmobile" in packages and "com.wildberries.ru" in packages
    urls = {item["tag"]: item["url"] for item in profile["route"]["rule_set"]}
    assert urls["geoip-ru"].startswith("https://sub.example.test/static/rulesets/")
    # DoH — только шифрованный, без plaintext 8.8.8.8.
    assert any(server.get("type") == "https" for server in profile["dns"]["servers"])
    assert profile["dns"]["final"] == "dns-remote"


def test_relay_defaults():
    assert config.RELAY_HOST == "168.80.1.143"
    assert config.RELAY_PORT == 8000


@pytest.mark.skipif(shutil.which("sing-box") is None, reason="sing-box binary недоступен")
def test_singbox_check_android_and_ios(tmp_path):
    binary = shutil.which("sing-box")
    for platform in ("android", "ios"):
        path = tmp_path / f"{platform}.json"
        path.write_text(json.dumps(_profile(platform)), encoding="utf-8")
        result = subprocess.run([binary, "check", "-c", str(path)], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr + result.stdout


def test_dns_uses_operator_local_for_russian_domains():
    profile = _profile("android")
    rule = next(rule for rule in profile["dns"]["rules"]
                if ".ru" in rule.get("domain_suffix", []))
    assert rule["server"] == "dns-direct"
    local = next(server for server in profile["dns"]["servers"] if server["tag"] == "dns-direct")
    assert local["type"] == "local"


def test_cloud_gateway_is_first_priority():
    cfg = dict(CFG, CLOUD_GATEWAY_HOST="gw.example.test")
    c = type("C", (), {k: v for k, v in cfg.items()})()
    for platform in ("android", "ios"):
        profile = json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=c))
        auto = next(item for item in profile["outbounds"] if item["tag"] == "auto-select")
        assert auto["outbounds"][0] == "0-cloud-gateway"
        gateway = next(item for item in profile["outbounds"] if item["tag"] == "0-cloud-gateway")
        assert gateway["server"] == "gw.example.test"
        assert gateway["transport"]["type"] == "http"
        assert gateway["connect_timeout"] == "2s"
        assert gateway["multiplex"]["min_streams"] == 2


def test_dns_ads_nxdomain_and_static_hosts():
    cfg = dict(CFG, SUB_DOMAIN="sub.example.test", SUBSCRIPTION_HOST_IP="203.0.113.20",
               CLOUD_GATEWAY_HOST="gw.example.test", CLOUD_GATEWAY_IP="203.0.113.10")
    profile = json.loads(sg.build_smart_subscription(
        "android", "K.O.", cfg=type("C", (), {k: v for k, v in cfg.items()})()
    ))
    first_rule = profile["dns"]["rules"][0]
    assert first_rule["rule_set"] == ["geosite-ads"]
    assert first_rule["action"] == "predefined"
    assert first_rule["rcode"] == "NXDOMAIN"
    hosts = next(server for server in profile["dns"]["servers"] if server["type"] == "hosts")
    assert "api.telegram.org" in hosts["predefined"]
    assert hosts["predefined"]["sub.example.test"] == ["203.0.113.20"]
    assert hosts["predefined"]["gw.example.test"] == ["203.0.113.10"]
