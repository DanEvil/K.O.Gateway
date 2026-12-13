"""Проверка структуры sing-box-конфигов и `sing-box check`."""

import json
import shutil
import subprocess

import pytest

from app.core import config
from app.services import sub_generator as sg
from app.services import vless_links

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


def test_ru_exit_disabled_keeps_direct_route():
    profile = _profile("android")
    assert not any(item.get("tag") == "4-ru-exit" for item in profile["outbounds"])
    assert all(rule.get("outbound") != "4-ru-exit" for rule in profile["route"]["rules"])


def test_ru_exit_enabled_is_manual_location_and_routes_ru():
    cfg = dict(
        CFG,
        RU_EXIT_ENABLED=True,
        RU_EXIT_HOST="ru.example.test",
        RU_EXIT_PORT=443,
        RU_EXIT_UUID="00000000-0000-4000-8000-000000000002",
        RU_EXIT_PUBLIC_KEY=TEST_PUBLIC_KEY,
        RU_EXIT_SHORT_ID="cafebabe",
        RU_EXIT_SNI="ya.ru",
        RU_EXIT_FLOW="xtls-rprx-vision",
    )
    profile = json.loads(
        sg.build_smart_subscription("android", "K.O.", cfg=type("C", (), {k: v for k, v in cfg.items()})())
    )
    outbounds = profile["outbounds"]
    ru = next(item for item in outbounds if item.get("tag") == "4-ru-exit")
    assert ru["server"] == "ru.example.test"
    assert ru["uuid"] == cfg["RU_EXIT_UUID"]
    assert ru["flow"] == "xtls-rprx-vision"
    assert ru["tls"]["reality"]["public_key"] == TEST_PUBLIC_KEY
    assert ru["tls"]["reality"]["short_id"] == "cafebabe"
    auto = next(item for item in outbounds if item["tag"] == "auto-select")
    assert "4-ru-exit" not in auto["outbounds"], "RU-нода не должна попадать в авто-выбор"
    reserve = next(item for item in outbounds if item["tag"] == "reserve-manual")
    assert "4-ru-exit" in reserve["outbounds"]
    for rule in profile["route"]["rules"]:
        if rule.get("rule_set") in ("geosite-ru", "geoip-ru"):
            assert rule["outbound"] == "4-ru-exit"


def test_ru_exit_route_can_stay_direct():
    cfg = dict(
        CFG,
        RU_EXIT_ENABLED=True,
        RU_EXIT_HOST="ru.example.test",
        RU_EXIT_UUID="00000000-0000-4000-8000-000000000002",
        RU_EXIT_PUBLIC_KEY=TEST_PUBLIC_KEY,
        RU_EXIT_ROUTE="direct",
    )
    profile = json.loads(
        sg.build_smart_subscription("android", "K.O.", cfg=type("C", (), {k: v for k, v in cfg.items()})())
    )
    rule = next(rule for rule in profile["route"]["rules"] if rule.get("rule_set") == "geosite-ru")
    assert rule["outbound"] == "direct"
    assert any(item.get("tag") == "4-ru-exit" for item in profile["outbounds"])


BS_CFG = dict(
    CFG,
    BS_ENTRY_ENABLED=True,
    BS_ENTRY_HOST="ru.example.test",
    BS_ENTRY_PORT=443,
    BS_ENTRY_UUID="00000000-0000-4000-8000-000000000003",
    BS_ENTRY_PUBLIC_KEY=TEST_PUBLIC_KEY,
    BS_ENTRY_SHORT_ID="cafebabe",
    BS_ENTRY_SNI="ya.ru",
    BS_ENTRY_FLOW="xtls-rprx-vision",
    BS_ENTRY_SUB_URL="https://m.example.test",
)


def _bs_profile(platform: str = "android") -> dict:
    cfg = type("C", (), {k: v for k, v in BS_CFG.items()})()
    return json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=cfg))


def test_bs_entry_disabled_keeps_old_route():
    profile = _profile("android")
    assert not any(item.get("tag") == "0-bs-entry" for item in profile["outbounds"])
    for rule in profile["route"]["rules"]:
        if rule.get("rule_set") in ("geosite-ru", "geoip-ru"):
            assert rule["outbound"] == "direct"


def test_bs_entry_enabled_is_first_and_routes_ru():
    # БС-вход есть только у Android: iOS собирает профиль вокруг WDTT/CallBridge.
    profile = _bs_profile("android")
    outbounds = profile["outbounds"]
    entry = next(item for item in outbounds if item.get("tag") == "0-bs-entry")
    assert entry["server"] == "ru.example.test"
    assert entry["uuid"] == BS_CFG["BS_ENTRY_UUID"]
    assert entry["flow"] == "xtls-rprx-vision"
    assert entry["tls"]["reality"]["public_key"] == TEST_PUBLIC_KEY
    assert entry["tls"]["reality"]["short_id"] == "cafebabe"
    auto = next(item for item in outbounds if item["tag"] == "auto-select")
    assert "0-bs-entry" in auto["outbounds"]
    for rule in profile["route"]["rules"]:
        if rule.get("rule_set") in ("geosite-ru", "geoip-ru"):
            assert rule["outbound"] == "0-bs-entry"
    assert not any(item.get("tag") == "4-ru-exit" for item in outbounds)
    ruleset_urls = [
        server.get("url", "")
        for server in profile["route"]["rule_set"]
        if server.get("type") == "remote"
    ]
    assert ruleset_urls and all("m.example.test" in url for url in ruleset_urls)

    ios = _bs_profile("ios")
    assert not any(item.get("tag") == "0-bs-entry" for item in ios["outbounds"])


def test_bs_entry_link(monkeypatch):
    monkeypatch.setattr(config, "BS_ENTRY_ENABLED", True)
    monkeypatch.setattr(config, "BS_ENTRY_HOST", "ru.example.test")
    monkeypatch.setattr(config, "BS_ENTRY_PORT", 443)
    monkeypatch.setattr(config, "BS_ENTRY_UUID", BS_CFG["BS_ENTRY_UUID"])
    monkeypatch.setattr(config, "BS_ENTRY_PUBLIC_KEY", TEST_PUBLIC_KEY)
    monkeypatch.setattr(config, "BS_ENTRY_SHORT_ID", "cafebabe")
    monkeypatch.setattr(config, "BS_ENTRY_SNI", "ya.ru")
    monkeypatch.setattr(config, "BS_ENTRY_FLOW", "xtls-rprx-vision")
    monkeypatch.setattr(config, "BS_ENTRY_REMARK", "Мобильный (БС)")
    link = vless_links.build_bs_entry_link()
    assert link.startswith(
        f"vless://{BS_CFG['BS_ENTRY_UUID']}@ru.example.test:443?"
    ), link
    for part in ("security=reality", "pbk=", "sid=cafebabe", "sni=ya.ru", "flow=xtls-rprx-vision"):
        assert part in link, part
    monkeypatch.setattr(config, "BS_ENTRY_ENABLED", False)
    assert vless_links.build_bs_entry_link() is None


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


def test_cloud_gateway_goes_before_reality():
    cfg = dict(CFG, CLOUD_GATEWAY_HOST="gw.example.test")
    c = type("C", (), {k: v for k, v in cfg.items()})()
    for platform in ("android", "ios"):
        profile = json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=c))
        tags = next(
            item for item in profile["outbounds"] if item["tag"] == "auto-select"
        )["outbounds"]
        assert "0-cloud-gateway" in tags
        assert tags.index("0-cloud-gateway") < tags.index("1-vless-reality")
        gateway = next(item for item in profile["outbounds"] if item["tag"] == "0-cloud-gateway")
        assert gateway["server"] == "gw.example.test"
        assert gateway["transport"]["type"] == "http"
        assert gateway["connect_timeout"] == "2s"
        # Cloud gateway без multiplex и fragment (балансировщик рвёт их).
        assert "multiplex" not in gateway
        assert "fragment" not in gateway.get("tls", {})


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
