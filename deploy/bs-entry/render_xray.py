#!/usr/bin/env python3
"""Render the RU whitelisted entry Xray config.

The RU entry is the only node inside a carrier whitelist. It accepts
VLESS+Reality from phones, sends Russian destinations out directly (so banks
and Gosuslugi see a Russian IP), and sends everything else through a
WireGuard tunnel to the NL exit.

All values come from the environment so the same renderer is used by the
bootstrap script and by the verification tests.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Mapping

REQUIRED = (
    "BS_UUID",
    "REALITY_PRIVATE_KEY",
    "REALITY_SHORT_ID",
    "RU_WG_PRIVATE_KEY",
    "NL_WG_PUBLIC_KEY",
    "NL_WG_ENDPOINT",
)


def _require(env: Mapping[str, str], key: str) -> str:
    value = str(env.get(key, "")).strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = str(env.get(key, "")).strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer, got {raw!r}") from exc


def render(env: Mapping[str, str] | None = None) -> dict:
    """Build the Xray server config for the RU entry."""
    env = os.environ if env is None else env
    uuid_value = _require(env, "BS_UUID")
    reality_private = _require(env, "REALITY_PRIVATE_KEY")
    reality_short_id = _require(env, "REALITY_SHORT_ID")
    ru_wg_private = _require(env, "RU_WG_PRIVATE_KEY")
    nl_wg_public = _require(env, "NL_WG_PUBLIC_KEY")
    nl_endpoint = _require(env, "NL_WG_ENDPOINT")

    reality_dest = str(env.get("REALITY_DEST", "ya.ru:443")).strip() or "ya.ru:443"
    reality_sni = str(env.get("REALITY_SNI", "ya.ru")).strip() or "ya.ru"
    inbound_port = _int(env, "INBOUND_PORT", 10443)
    socks_port = _int(env, "SOCKS_PORT", 10808)
    wg_address = str(env.get("WG_ADDRESS", "10.66.0.2/32")).strip() or "10.66.0.2/32"
    wg_mtu = _int(env, "WG_MTU", 1420)
    api_port = _int(env, "API_PORT", 10085)
    dns_servers = [
        item.strip()
        for item in str(env.get("RU_DNS", "77.88.8.8,77.88.8.1")).split(",")
        if item.strip()
    ] or ["77.88.8.8"]

    return {
        "log": {"loglevel": "warning"},
        "dns": {
            "servers": dns_servers,
            "queryStrategy": "UseIPv4",
        },
        # Local API for the bot's per-user sync: adds and removes clients
        # without restarting Xray, so live sessions survive.
        "api": {"tag": "api", "services": ["HandlerService"]},
        "inbounds": [
            {
                "tag": "bs-in",
                "listen": "0.0.0.0",
                "port": inbound_port,
                "protocol": "vless",
                "settings": {
                    "clients": [
                        {
                            "id": uuid_value,
                            "flow": "xtls-rprx-vision",
                            "email": "bs-entry",
                        }
                    ],
                    "decryption": "none",
                },
                "streamSettings": {
                    "network": "tcp",
                    "security": "reality",
                    "realitySettings": {
                        "show": False,
                        "dest": reality_dest,
                        "xver": 0,
                        "serverNames": [reality_sni],
                        "privateKey": reality_private,
                        "shortIds": [reality_short_id],
                    },
                },
                "sniffing": {
                    "enabled": True,
                    "destOverride": ["http", "tls", "quic"],
                },
            },
            {
                # Local-only smoke test: curl through this SOCKS must exit via
                # the NL node for foreign hosts and directly for RU hosts.
                "tag": "bs-socks",
                "listen": "127.0.0.1",
                "port": socks_port,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": False},
            },
            {
                # Loopback only; the bot reaches it over SSH. Clients arrive
                # through `xray api adu/rmu`, never over the network.
                "tag": "api",
                "listen": "127.0.0.1",
                "port": api_port,
                "protocol": "dokodemo-door",
                "settings": {"address": "127.0.0.1"},
            },
        ],
        "outbounds": [
            {
                "tag": "direct",
                "protocol": "freedom",
                "settings": {"domainStrategy": "UseIPv4"},
            },
            {
                "tag": "wg-nl",
                "protocol": "wireguard",
                "settings": {
                    "secretKey": ru_wg_private,
                    "address": [wg_address],
                    "mtu": wg_mtu,
                    "peers": [
                        {
                            "publicKey": nl_wg_public,
                            "endpoint": nl_endpoint,
                            "allowedIPs": ["0.0.0.0/0"],
                            "keepAlive": 25,
                        }
                    ],
                },
            },
        ],
        "routing": {
            "domainStrategy": "IPIfNonMatch",
            "rules": [
                {
                    "type": "field",
                    "inboundTag": ["api"],
                    "outboundTag": "api",
                },
                {
                    "type": "field",
                    "ip": ["geoip:private"],
                    "outboundTag": "direct",
                },
                {
                    "type": "field",
                    "domain": [
                        "geosite:ru",
                        r"regexp:\.ru$",
                        r"regexp:\.рф$",
                        r"regexp:\.su$",
                    ],
                    "outboundTag": "direct",
                },
                {
                    "type": "field",
                    "ip": ["geoip:ru"],
                    "outboundTag": "direct",
                },
                {
                    "type": "field",
                    "network": "tcp,udp",
                    "outboundTag": "wg-nl",
                },
            ],
        },
    }


def main() -> int:
    try:
        config = render()
    except ValueError as exc:
        print(f"render_xray: {exc}", file=sys.stderr)
        return 2
    json.dump(config, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
