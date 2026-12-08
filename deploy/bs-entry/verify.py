#!/usr/bin/env python3
"""Runnable gates for the mobile whitelist entry (see .unlazy/bs-entry/GATES.md)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = Path(__file__).resolve().parent

BOT_ENV = {
    "BS_ENTRY_ENABLED": "true",
    "BS_ENTRY_HOST": "ru.example.test",
    "BS_ENTRY_PORT": "443",
    "BS_ENTRY_UUID": "00000000-0000-4000-8000-000000000003",
    "BS_ENTRY_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "BS_ENTRY_SHORT_ID": "cafebabe",
    "BS_ENTRY_SNI": "ya.ru",
    "BS_ENTRY_FLOW": "xtls-rprx-vision",
    "BS_ENTRY_REMARK": "Мобильный (БС)",
    "VLESS_ENABLED": "true",
    "VLESS_SERVER": "nl.example.test",
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_PUBLIC_KEY": "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_SNI": "ya.ru",
    "SUB_DOMAIN": "sub.example.test",
}


def check_bot() -> None:
    for key, value in BOT_ENV.items():
        os.environ[key] = value
    sys.path.insert(0, str(ROOT))
    from app.core import config
    from app.services import sub_generator, vless_links

    link = vless_links.build_bs_entry_link()
    assert link, "BS entry link is empty while enabled"
    assert link.startswith(
        "vless://00000000-0000-4000-8000-000000000003@ru.example.test:443?"
    ), link
    for part in (
        "encryption=none",
        "type=tcp",
        "security=reality",
        "pbk=548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A",
        "sid=cafebabe",
        "sni=ya.ru",
        "flow=xtls-rprx-vision",
        "headerType=none",
    ):
        assert part in link, f"missing {part} in {link}"

    profile = json.loads(sub_generator.build_smart_subscription("android", "Test"))
    tags = {item.get("tag"): item for item in profile["outbounds"]}
    assert "0-bs-entry" in tags, "BS entry outbound is missing"
    auto = tags["auto-select"]
    assert "0-bs-entry" in auto["outbounds"], auto
    ru_rules = [
        rule for rule in profile["route"]["rules"] if rule.get("rule_set") == "geosite-ru"
    ]
    assert ru_rules and ru_rules[0].get("outbound") == "0-bs-entry", ru_rules

    config.BS_ENTRY_ENABLED = False
    assert vless_links.build_bs_entry_link() is None
    profile_off = json.loads(sub_generator.build_smart_subscription("android", "Test"))
    tags_off = {item.get("tag"): item for item in profile_off["outbounds"]}
    assert "0-bs-entry" not in tags_off, "BS entry leaked while disabled"
    ru_rules_off = [
        rule for rule in profile_off["route"]["rules"] if rule.get("rule_set") == "geosite-ru"
    ]
    assert ru_rules_off and ru_rules_off[0].get("outbound") == "direct", ru_rules_off
    print("bs-entry bot verification passed")


def check_config() -> None:
    spec = importlib.util.spec_from_file_location(
        "bs_render_xray", SKILL_DIR / "render_xray.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    fixture = {
        "BS_UUID": "00000000-0000-4000-8000-000000000003",
        "REALITY_PRIVATE_KEY": "MK_NI31AFKWeWsvc1KNpSc4Tc4JCEAJZDZxgo_Xrfl8",
        "REALITY_SHORT_ID": "cafebabe",
        "RU_WG_PRIVATE_KEY": "yAnz5TF+lXXJte14tji3zlMNq+hd2rYUIgJBgB3fBmk=",
        "NL_WG_PUBLIC_KEY": "xTIBA5rboUvnH4htodjb6e697QjLERt1NAB4mZqp8Dg=",
        "NL_WG_ENDPOINT": "78.17.16.23:51820",
    }
    config = module.render(fixture)
    inbound = config["inbounds"][0]
    assert inbound["port"] == 10443
    assert inbound["protocol"] == "vless"
    assert inbound["settings"]["clients"][0]["id"] == fixture["BS_UUID"]
    assert inbound["settings"]["clients"][0]["flow"] == "xtls-rprx-vision"
    reality = inbound["streamSettings"]["realitySettings"]
    assert reality["privateKey"] == fixture["REALITY_PRIVATE_KEY"]
    assert reality["shortIds"] == [fixture["REALITY_SHORT_ID"]]
    assert reality["dest"] == "ya.ru:443"
    assert config["inbounds"][1]["tag"] == "bs-socks"
    assert config["inbounds"][1]["listen"] == "127.0.0.1"
    api_inbound = config["inbounds"][2]
    assert api_inbound["tag"] == "api"
    assert api_inbound["port"] == 10085
    assert api_inbound["protocol"] == "dokodemo-door"
    assert config["api"]["tag"] == "api"

    outbounds = {item["tag"]: item for item in config["outbounds"]}
    assert outbounds["direct"]["protocol"] == "freedom"
    wg = outbounds["wg-nl"]
    assert wg["protocol"] == "wireguard"
    assert wg["settings"]["secretKey"] == fixture["RU_WG_PRIVATE_KEY"]
    peer = wg["settings"]["peers"][0]
    assert peer["publicKey"] == fixture["NL_WG_PUBLIC_KEY"]
    assert peer["endpoint"] == fixture["NL_WG_ENDPOINT"]
    assert peer["allowedIPs"] == ["0.0.0.0/0"]
    assert peer["keepAlive"] == 25

    rules = config["routing"]["rules"]
    api_rule = next(rule for rule in rules if rule.get("inboundTag") == ["api"])
    assert api_rule["outboundTag"] == "api"
    assert rules.index(api_rule) == 0
    domain_rule = next(rule for rule in rules if "geosite:ru" in rule.get("domain", []))
    assert domain_rule["outboundTag"] == "direct"
    ip_rule = next(rule for rule in rules if "geoip:ru" in rule.get("ip", []))
    assert ip_rule["outboundTag"] == "direct"
    assert rules[-1]["outboundTag"] == "wg-nl"
    json.dumps(config, ensure_ascii=False)

    broken = dict(fixture)
    broken.pop("NL_WG_PUBLIC_KEY")
    try:
        module.render(broken)
    except ValueError:
        pass
    else:
        raise AssertionError("render() accepted a config without NL_WG_PUBLIC_KEY")
    print("bs-entry config verification passed")


def check_docs() -> None:
    text = (ROOT / "docs" / "mobile-whitelist.md").read_text(encoding="utf-8").lower()
    required = (
        "android",
        "ios",
        "yandex cloud",
        "wireguard",
        "reality",
        "подписк",
        "откат",
        "бс",
        "happ",
        "shadowrocket",
        "bbr",
        "51820",
        "openflux",
        "wdtt",
    )
    missing = [item for item in required if item not in text]
    assert not missing, f"docs missing: {missing}"
    print("bs-entry docs verification passed")


def check_tests() -> None:
    # Windows blocks pytest's own temp-root cleanup when a stale
    # pytest-current symlink is left behind, so keep every run isolated.
    base_temp = ROOT / ".pytest-tmp"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--basetemp", str(base_temp)],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    output = (result.stdout or "") + (result.stderr or "")
    print(output.strip())
    if result.returncode != 0:
        raise SystemExit(result.returncode)
    print("full test suite passed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--bot", action="store_true", help="verify link and sing-box integration"
    )
    parser.add_argument(
        "--config", action="store_true", help="verify the RU entry xray renderer"
    )
    parser.add_argument("--docs", action="store_true", help="verify the runbook")
    parser.add_argument("--tests", action="store_true", help="run the pytest suite")
    args = parser.parse_args()
    if not any((args.bot, args.config, args.docs, args.tests)):
        parser.error("pick at least one check")
    if args.bot:
        check_bot()
    if args.config:
        check_config()
    if args.docs:
        check_docs()
    if args.tests:
        check_tests()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
