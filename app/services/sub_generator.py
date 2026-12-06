"""Генератор умной подписки sing-box для /s/{token}.

Две группы:
* auto-select (urltest) — быстрый автовыбор из главных эшелонов;
* reserve-manual (selector) — ручной резерв дополнительных транспортов.

Конфиг валидируется `sing-box check` перед записью в кэш Redis (если бинарник
доступен в окружении).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import redis.asyncio as redis

from app.core import config

log = logging.getLogger(__name__)

SUB_CACHE_TTL = 600
MAX_CUSTOM_DOMAINS = 20

# Системные проверки сети: ОС обязана получать их напрямую, иначе при
# включённых белых списках она решает, что мобильный интернет мёртв,
# и отключает передачу данных при активном туннеле.
OS_CONNECTIVITY_DOMAINS = [
    "apple.com",
    "captive.apple.com",
    "gstatic.com",
    "connectivitycheck.gstatic.com",
    "clients3.google.com",
    "msftconnecttest.com",
    "msftncsi.com",
    "detectportal.firefox.com",
]

# Простой auto-select: пока экран заблокирован, urltest не дёргает ноды.
URLTEST_IDLE_TIMEOUT = "15m"

ANDROID_PATTERNS = [r"Rawline", r"Android", r"OkHttp"]
IOS_PATTERNS = [r"Happ", r"sing-box", r"iOS", r"iPhone", r"iPad", r"Darwin"]
# Жёсткие маркеры Windows — проверяются до iOS, потому что десктопный
# sing-box тоже содержит "sing-box" в User-Agent.
WINDOWS_PATTERNS = [r"Windows NT", r"Win64", r"WOW64", r"Windows"]
# Клиенты, которые ставятся и на десктоп, и на мобильные: решаем после iOS.
WINDOWS_CLIENT_PATTERNS = [r"v2rayN", r"Nekoray", r"NekoRay", r"Clash", r"Hiddify"]

RU_DOMAIN_SUFFIXES = [
    ".ru",
    ".рф",
    ".su",
    ".xn--p1ai",
    "ozon.ru",
    "wildberries.ru",
    "gosuslugi.ru",
    "sberbank.ru",
]

ANDROID_RU_PACKAGES = [
    "ru.sberbankmobile",
    "com.idamob.tinkoff.android",
    "ru.rostel",
    "ru.ozon.app.android",
    "com.wildberries.ru",
    "ru.yandex.taxi",
    "ru.alfabank.mobile.android",
    "ru.vtb24.mobilebanking.android",
]


def detect_platform(user_agent: str | None) -> str:
    ua = (user_agent or "").lower()
    for pattern in ANDROID_PATTERNS:
        if re.search(pattern, ua, re.IGNORECASE):
            return "android"
    for pattern in WINDOWS_PATTERNS:
        if re.search(pattern, ua, re.IGNORECASE):
            return "windows"
    for pattern in IOS_PATTERNS:
        if re.search(pattern, ua, re.IGNORECASE):
            return "ios"
    for pattern in WINDOWS_CLIENT_PATTERNS:
        if re.search(pattern, ua, re.IGNORECASE):
            return "windows"
    return "ios"


def _cfg_get(cfg: Any, name: str, default: Any = "") -> Any:
    value = getattr(cfg, name, default)
    return default if value in (None, "") else value


def _test_url(cfg: Any) -> str:
    custom = _cfg_get(cfg, "SUB_URLTEST_URL", "")
    if custom:
        return str(custom)
    return "https://gstatic.com"


# Базовые домены Telegram и известные IP DC — выживают при подмене DNS.
TELEGRAM_STATIC_HOSTS: dict[str, list[str]] = {
    "api.telegram.org": ["149.154.167.220"],
    "telegram.org": ["149.154.167.220"],
    "core.telegram.org": ["149.154.167.220"],
    "web.telegram.org": ["149.154.167.220"],
    "t.me": ["149.154.167.220"],
    "td.telegram.org": ["149.154.167.220"],
    # DC1-DC5
    "pluto.web.telegram.org": ["149.154.175.50"],
    "venus.web.telegram.org": ["149.154.167.51"],
    "aurora.web.telegram.org": ["149.154.175.100"],
    "vesta.web.telegram.org": ["149.154.167.91"],
    "flora.web.telegram.org": ["91.108.56.130"],
}


def _valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(str(value).strip())
        return True
    except ValueError:
        return False


def _static_hosts(cfg: Any) -> dict[str, list[str]]:
    """Статические IP для доменов подписки, cloud-шлюза и Telegram."""
    hosts: dict[str, list[str]] = {name: list(ips) for name, ips in TELEGRAM_STATIC_HOSTS.items()}
    raw = _cfg_get(cfg, "DNS_STATIC_HOSTS", "")
    if raw:
        try:
            extra = json.loads(raw)
            if isinstance(extra, dict):
                for domain, ips in extra.items():
                    values = ips if isinstance(ips, list) else [ips]
                    clean = [str(ip).strip() for ip in values if _valid_ip(str(ip))]
                    if domain and clean:
                        hosts[str(domain).strip()] = clean
        except (TypeError, ValueError):
            log.warning("DNS_STATIC_HOSTS: bad JSON, пропускаю")
    sub_ip = str(_cfg_get(cfg, "SUBSCRIPTION_HOST_IP", "") or "").strip()
    sub_domain = str(_cfg_get(cfg, "SUB_DOMAIN", "") or "").strip()
    if not sub_domain:
        sub_domain = str(_cfg_get(cfg, "ACTIVE_SUB_DOMAIN", "") or "").strip()
    if sub_domain and _valid_ip(sub_ip):
        hosts[sub_domain.replace("https://", "").replace("http://", "").rstrip("/")] = [sub_ip]
    cloud_ip = str(_cfg_get(cfg, "CLOUD_GATEWAY_IP", "") or "").strip()
    cloud_domain = str(_cfg_get(cfg, "CLOUD_GATEWAY_HOST", "") or "").strip()
    if cloud_domain and _valid_ip(cloud_ip):
        hosts[cloud_domain] = [cloud_ip]
    return hosts



def _vless_reality(tag: str, cfg: Any) -> dict:
    return {
        "type": "vless",
        "tag": tag,
        "server": _cfg_get(cfg, "VLESS_SERVER"),
        "server_port": int(_cfg_get(cfg, "VLESS_PORT", 443)),
        "uuid": _cfg_get(cfg, "VLESS_UUID"),
        "flow": _cfg_get(cfg, "VLESS_FLOW", "xtls-rprx-vision"),
        "packet_encoding": "xudp",
        "tcp_keep_alive": "15s",
        "tcp_keep_alive_interval": "5s",
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": _cfg_get(cfg, "VLESS_SNI", "ya.ru"),
            "utls": {"enabled": True, "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized")},
            "reality": {
                "enabled": _cfg_get(cfg, "VLESS_SECURITY", "reality") == "reality",
                "public_key": _cfg_get(cfg, "VLESS_PUBLIC_KEY"),
                "short_id": _cfg_get(cfg, "VLESS_SHORT_ID"),
            },
            "fragment": True,
            "fragment_fallback_delay": "10ms",
        },
        "multiplex": {
            "enabled": True,
            "protocol": "h2mux",
            "max_connections": 4,
            "min_streams": 2,
            "padding": True,
        },
    }


def _vless_xhttp(tag: str, cfg: Any, uuid: str | None = None) -> dict:
    return {
        "type": "vless",
        "tag": tag,
        "server": _cfg_get(cfg, "VLESS_XHTTP_HOST") or _cfg_get(cfg, "VLESS_SERVER"),
        "server_port": int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443)),
        "uuid": uuid or _cfg_get(cfg, "VLESS_UUID"),
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": _cfg_get(cfg, "VLESS_XHTTP_HOST"),
            "utls": {"enabled": True, "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized")},
        },
        "transport": {
            "type": _cfg_get(cfg, "VLESS_XHTTP_TRANSPORT", "http"),
            "path": _cfg_get(cfg, "VLESS_XHTTP_PATH", "/xhttp"),
            "host": [_cfg_get(cfg, "VLESS_XHTTP_HOST")] if _cfg_get(cfg, "VLESS_XHTTP_HOST") else [],
        },
    }


def _vless_ws(tag: str, cfg: Any) -> dict | None:
    host = _cfg_get(cfg, "CDN_HOST", "") or _cfg_get(cfg, "VLESS_HOST", "")
    if not host:
        return None
    return {
        "type": "vless",
        "tag": tag,
        "server": host,
        "server_port": int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443)),
        "uuid": _cfg_get(cfg, "VLESS_UUID"),
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": host,
            "utls": {"enabled": True, "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized")},
        },
        "transport": {
            "type": "ws",
            "path": _cfg_get(cfg, "WS_PATH", "/ws"),
            "headers": {"Host": host},
            "max_early_data": 2048,
            "early_data_header_name": "Sec-WebSocket-Protocol",
        },
        "multiplex": {
            "enabled": True,
            "protocol": "h2mux",
            "max_connections": 4,
            "min_streams": 2,
            "padding": True,
        },
    }


def _openflux_outbound(cfg: Any) -> dict | None:
    link = _cfg_get(cfg, "OPENFLUX_BASE_LINK", "")
    if not link:
        return None
    port = int(_cfg_get(cfg, "OPENFLUX_SOCKS_PORT", 10808))
    return {
        "type": "socks",
        "tag": "2-openflux",
        "server": "127.0.0.1",
        "server_port": port,
        "version": "5",
        "connect_timeout": "2s",
    }


def _hysteria2_outbound(cfg: Any) -> dict | None:
    if not _cfg_get(cfg, "HYSTERIA2_ENABLED", False):
        return None
    server = _cfg_get(cfg, "HYSTERIA2_SERVER", "")
    password = _cfg_get(cfg, "HYSTERIA2_PASSWORD", "")
    if not server or not password:
        return None
    port = int(_cfg_get(cfg, "HYSTERIA2_PORT", 443) or 443)
    sni = _cfg_get(cfg, "HYSTERIA2_SNI", "") or server
    outbound = {
        "type": "hysteria2",
        "tag": "2-hysteria2",
        "server": server,
        "server_port": port,
        "password": password,
        "connect_timeout": "2s",
        # В sing-box 1.14 нет поля heartbeat: QUIC keep-alive (10s) встроен в ядро.
        "up_mbps": int(_cfg_get(cfg, "HYSTERIA2_UP_MBPS", 100) or 100),
        "down_mbps": int(_cfg_get(cfg, "HYSTERIA2_DOWN_MBPS", 100) or 100),
        "tls": {
            "enabled": True,
            "server_name": sni,
            "insecure": bool(_cfg_get(cfg, "HYSTERIA2_INSECURE", False)),
        },
    }
    obfs = _cfg_get(cfg, "HYSTERIA2_OBFS", "")
    if obfs:
        outbound["obfs"] = {"type": obfs, "password": _cfg_get(cfg, "HYSTERIA2_OBFS_PASSWORD", "")}
    return outbound


def _cloud_gateway_outbound(cfg: Any, host: str) -> dict | None:
    """VLESS+XHTTP через облачный шлюз из белых списков (Yandex/VK Cloud)."""
    host = (host or "").strip()
    uuid = _cfg_get(cfg, "VLESS_XHTTP_OF_UUID", "") or _cfg_get(cfg, "VLESS_UUID", "")
    if not host or not uuid:
        return None
    return {
        "type": "vless",
        "tag": "0-cloud-gateway",
        "server": host,
        "server_port": int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443) or 443),
        "uuid": uuid,
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": host,
            "utls": {"enabled": True, "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized")},
            "fragment": True,
            "fragment_fallback_delay": "10ms",
        },
        "transport": {
            "type": "http",
            "path": _cfg_get(cfg, "VLESS_XHTTP_PATH", "/xhttp"),
            "host": [host],
        },
        "multiplex": {
            "enabled": True,
            "protocol": "h2mux",
            "max_connections": 4,
            "min_streams": 2,
            "padding": True,
        },
    }


def _geo_node_outbound(server: dict, cfg: Any) -> dict | None:
    """Reality-нода, ближайшая к клиенту по GeoIP (для первого места auto-select)."""
    raw = str(server.get("base_url") or "").strip()
    if not raw:
        return None
    host = urlsplit(raw if "://" in raw else f"//{raw}").hostname or ""
    if not host or host == _cfg_get(cfg, "VLESS_SERVER", ""):
        return None
    uuid = _cfg_get(cfg, "VLESS_UUID", "")
    pbk = str(server.get("reality_pbk") or _cfg_get(cfg, "VLESS_PUBLIC_KEY", "")).strip()
    if not uuid or not pbk:
        return None
    sni = str(server.get("reality_sni") or _cfg_get(cfg, "VLESS_SNI", "ya.ru")).strip()
    sid = str(server.get("reality_sid") or _cfg_get(cfg, "VLESS_SHORT_ID", "")).strip()
    return {
        "type": "vless",
        "tag": f"0-geo-{int(server.get('id') or 0)}",
        "server": host,
        "server_port": int(_cfg_get(cfg, "VLESS_PORT", 443) or 443),
        "uuid": uuid,
        "flow": _cfg_get(cfg, "VLESS_FLOW", "xtls-rprx-vision"),
        "packet_encoding": "xudp",
        "tcp_keep_alive": "15s",
        "tcp_keep_alive_interval": "5s",
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": sni,
            "utls": {"enabled": True, "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized")},
            "reality": {"enabled": True, "public_key": pbk, "short_id": sid},
            "fragment": True,
            "fragment_fallback_delay": "10ms",
        },
        "multiplex": {
            "enabled": True,
            "protocol": "h2mux",
            "max_connections": 4,
            "min_streams": 2,
            "padding": True,
        },
    }


def _server_reserve_outbounds(server: dict | None, cfg: Any) -> list[dict]:
    """Резервные транспорты из полей ноды: TrustTunnel, S3, AmneziaWG, AnyTLS, DNSTT.

    Строятся только для того, что реально включено на ноде, чтобы `sing-box check`
    не падал на пустых обязательных полях.
    """
    if not server:
        return []
    host = str(server.get("base_url") or "").strip()
    host = urlsplit(host if "://" in host else f"//{host}").hostname or ""
    if not host:
        return []
    result: list[dict] = []

    trusttunnel_port = int(server.get("trusttunnel_port") or 0)
    if trusttunnel_port:
        result.append({
            "type": "trusttunnel",
            "tag": "r-trusttunnel",
            "server": host,
            "server_port": trusttunnel_port,
            "tls": {"enabled": True, "server_name": host},
            "connect_timeout": "3s",
        })

    s3_cfg = server.get("s3_bypass_config")
    if isinstance(s3_cfg, str):
        try:
            s3_cfg = json.loads(s3_cfg)
        except ValueError:
            s3_cfg = None
    if isinstance(s3_cfg, dict) and s3_cfg.get("server"):
        outbound = dict(s3_cfg)
        outbound.setdefault("tag", "r-s3-bypass")
        result.append(outbound)

    awg_cfg = server.get("amneziawg_config")
    if isinstance(awg_cfg, str):
        try:
            awg_cfg = json.loads(awg_cfg)
        except ValueError:
            awg_cfg = None
    if isinstance(awg_cfg, dict) and awg_cfg.get("server"):
        outbound = dict(awg_cfg)
        outbound.setdefault("tag", "r-amneziawg")
        result.append(outbound)

    anytls_port = int(server.get("anytls_port") or 0)
    if anytls_port:
        result.append({
            "type": "anytls",
            "tag": "r-anytls",
            "server": host,
            "server_port": anytls_port,
            "password": _cfg_get(cfg, "ANYTLS_PASSWORD", ""),
            "tls": {"enabled": True, "server_name": host},
            "connect_timeout": "3s",
        })

    dnstt_domain = str(server.get("dnstt_domain") or "").strip()
    dnstt_pubkey = str(server.get("dnstt_pubkey") or "").strip()
    if dnstt_domain and dnstt_pubkey:
        result.append({
            "type": "dnstt",
            "tag": "r-dnstt",
            "server": host,
            "server_port": 53,
            "domain": dnstt_domain,
            "public_key": dnstt_pubkey,
            "connect_timeout": "5s",
        })
    return result


def _extra_outbounds(cfg: Any) -> list[dict]:
    raw = _cfg_get(cfg, "EXTRA_SINGBOX_OUTBOUNDS", "")
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("EXTRA_SINGBOX_OUTBOUNDS: bad JSON, пропускаю")
        return []
    if isinstance(data, dict):
        data = [data]
    return [item for item in data if isinstance(item, dict) and item.get("tag")]


def _custom_domains(user: dict | None) -> list[str]:
    if not user:
        return []
    value = user.get("custom_direct_domains") or []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = []
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:MAX_CUSTOM_DOMAINS]:
        item = str(item).strip()
        if item:
            result.append(item)
    return result


def build_smart_subscription(
    platform: str,
    brand: str,
    cfg: Any = None,
    user: dict | None = None,
    excluded: set[str] | None = None,
    cloud_host: str = "",
    ranked_servers: list[dict] | None = None,
    server: dict | None = None,
) -> str:
    """Собрать JSON sing-box с auto-select и reserve-manual.

    excluded — протоколы, помеченные health-checker'ом как down
    (3 сбоя подряд), они не попадают в выдачу.
    """
    cfg = cfg or config
    excluded = excluded or set()
    android = platform == "android"
    windows = platform == "windows"
    outbounds: list[dict] = []

    primary_tags: list[str] = []
    if ranked_servers and "vless_reality" not in excluded:
        geo_outbound = _geo_node_outbound(ranked_servers[0], cfg)
        if geo_outbound:
            outbounds.append(geo_outbound)
            primary_tags.append(str(geo_outbound["tag"]))

    cloud_host = (cloud_host or _cfg_get(cfg, "CLOUD_GATEWAY_HOST", "")).strip()
    gateway = _cloud_gateway_outbound(cfg, cloud_host)
    if gateway:
        outbounds.append(gateway)
        primary_tags.append("0-cloud-gateway")

    if "vless_reality" not in excluded:
        reality = _vless_reality("1-vless-reality", cfg)
        outbounds.append(reality)
        primary_tags.append("1-vless-reality")

    hysteria2 = _hysteria2_outbound(cfg)
    if hysteria2 and "hysteria2" not in excluded:
        outbounds.append(hysteria2)
        primary_tags.append("2-hysteria2")

    openflux = _openflux_outbound(cfg)
    if openflux and android and "openflux" not in excluded:
        outbounds.append(openflux)
        primary_tags.append("2-openflux")

    if (
        _cfg_get(cfg, "VLESS_XHTTP_ENABLED", False)
        and _cfg_get(cfg, "VLESS_XHTTP_HOST", "")
        and "vless_xhttp" not in excluded
    ):
        xhttp_tag = "3-vless-xhttp-front" if android else "2-vless-xhttp-front"
        outbounds.append(_vless_xhttp(xhttp_tag, cfg, _cfg_get(cfg, "VLESS_XHTTP_OF_UUID", "") or None))
        primary_tags.append(xhttp_tag)

    # reserve-manual: только реально поддержанные/сконфигурированные транспорты
    reserve_tags: list[str] = []
    ws = None if "vless_ws" in excluded else _vless_ws("r-vless-ws", cfg)
    if ws:
        outbounds.append(ws)
        reserve_tags.append(ws["tag"])
        if not android:
            primary_tags.append(ws["tag"])
    for extra in _extra_outbounds(cfg):
        outbounds.append(extra)
        reserve_tags.append(str(extra["tag"]))
    node = server or (ranked_servers[0] if ranked_servers else None)
    for extra in _server_reserve_outbounds(node, cfg):
        if any(item.get("tag") == extra["tag"] for item in outbounds):
            continue
        outbounds.append(extra)
        reserve_tags.append(str(extra["tag"]))

    # reserve-manual: все дополнительные методы; direct — чтобы группа была всегда.
    outbounds.append(
        {
            "type": "selector",
            "tag": "reserve-manual",
            "outbounds": reserve_tags or ["direct"],
            "interrupt_exist_connections": False,
        }
    )

    if not primary_tags:
        log.warning("sub: все основные протоколы помечены down — отдаю аварийный Reality")
        outbounds.append(_vless_reality("0-vless-reality-fallback", cfg))
        primary_tags.append("0-vless-reality-fallback")

    outbounds.insert(
        0,
        {
            "type": "urltest",
            "tag": "auto-select",
            "outbounds": primary_tags,
            "url": _test_url(cfg),
            "interval": "45s",
            "tolerance": 50,
            "idle_timeout": URLTEST_IDLE_TIMEOUT,
            "interrupt_exist_connections": True,
        },
    )

    outbounds.append({"type": "direct", "tag": "direct"})

    custom = _custom_domains(user)
    route_rules: list[dict] = [
        {"ip_version": 6, "action": "reject"},
        {"protocol": "bittorrent", "action": "reject"},
    ]

    # Зеркало .srs: свой домен, а до его выбора — jsDelivr (не GitHub raw).
    rule_sets: list[dict] = []
    active_domain = config.get_active_sub_domain() if hasattr(config, "get_active_sub_domain") else ""
    active_domain = (active_domain or "").rstrip("/")
    if active_domain.startswith("http"):
        base = active_domain
    elif active_domain:
        base = f"https://{active_domain}"
    else:
        base = ""
    sources = (
        ("geoip-ru", "geoip-ru.srs", "SagerNet/sing-geoip"),
        ("geosite-ru", "geosite-category-ru.srs", "SagerNet/sing-geosite"),
        ("geosite-ads", "geosite-category-ads-all.srs", "SagerNet/sing-geosite"),
        ("geosite-openai", "geosite-openai.srs", "SagerNet/sing-geosite"),
    )
    for tag, filename, repo in sources:
        if base:
            url = f"{base}/static/rulesets/{filename}"
        else:
            url = f"https://cdn.jsdelivr.net/gh/{repo}@rule-set/{filename}"
        rule_sets.append({"tag": tag, "type": "remote", "format": "binary", "url": url})

    route_rules.extend([
        {"domain_suffix": OS_CONNECTIVITY_DOMAINS, "outbound": "direct"},
        {"rule_set": "geosite-ads", "action": "reject"},
        {"rule_set": "geosite-ru", "outbound": "direct"},
        {"rule_set": "geoip-ru", "outbound": "direct"},
        {
            "domain_suffix": RU_DOMAIN_SUFFIXES + custom,
            "outbound": "direct",
        },
    ])
    if android:
        route_rules.append({"package_name": ANDROID_RU_PACKAGES, "outbound": "direct"})

    # Нейросети через warp-clean, если нода его предоставила.
    warp_tag = next(
        (str(item["tag"]) for item in outbounds if "warp" in str(item.get("tag", "")).lower()),
        "",
    )
    if warp_tag:
        if rule_sets:
            route_rules.insert(0, {"rule_set": "geosite-openai", "outbound": warp_tag})
        else:
            route_rules.insert(0, {"geosite": "geosite-openai", "outbound": warp_tag})
        route_rules.insert(1, {
            "domain_suffix": ["openai.com", "chatgpt.com", "anthropic.com", "claude.ai"],
            "outbound": warp_tag,
        })

    # Экономный режим: не тратим трафик на обновления ОС.
    if user and bool(user.get("low_data_mode")):
        route_rules.insert(0, {
            "domain_suffix": [
                "windowsupdate.com", "update.microsoft.com", "delivery.mp.microsoft.com",
                "swscan.apple.com", "swdist.apple.com", "mesu.apple.com", "gdmf.apple.com",
                "android.clients.google.com",
            ],
            "action": "reject",
        })

    # Телеметрия — в мусор, не тратим батарею и канал.
    route_rules.insert(0, {
        "domain_suffix": ["app-measurement.com", "googleapis.com", "icloud.com"],
        "action": "reject",
    })

    static_hosts = _static_hosts(cfg)
    dns_servers = [
        # Статические IP: Telegram/подписка/cloud gateway отвечают даже при подмене DNS.
        {"type": "hosts", "tag": "dns-hosts", "predefined": static_hosts},
        # local = системный DNS оператора: работает даже в жёстких белых списках.
        {"type": "local", "tag": "dns-direct"},
        {"type": "https", "tag": "dns-remote", "server": "1.1.1.1", "detour": "auto-select"},
    ]
    dns_rules = [
        # 0-RTT блокировка рекламы: NXDOMAIN на устройстве, без запроса в туннель.
        {"rule_set": ["geosite-ads"], "action": "predefined", "rcode": "NXDOMAIN"},
        {"domain": list(static_hosts), "server": "dns-hosts"},
        # HTTPS/SVCB-запросы только тормозят старт; A/AAAA резолвим напрямую.
        {"query_type": ["HTTPS"], "action": "reject"},
    ]
    if rule_sets:
        dns_rules.append({"rule_set": "geosite-ru", "server": "dns-direct"})
    else:
        dns_rules.append({"geosite": "geosite-category-ru", "server": "dns-direct"})
    dns_rules.append({"domain_suffix": [".ru", ".рф", ".su"], "server": "dns-direct"})
    dns_rules.append({"domain_suffix": OS_CONNECTIVITY_DOMAINS, "server": "dns-direct"})
    if custom:
        dns_rules.append({"domain_suffix": custom, "server": "dns-direct"})
    dns_rules.append({"server": "dns-remote"})

    inbounds: list[dict] = [
        {
            "type": "tun",
            "tag": "tun-in",
            "address": ["172.19.0.1/30"],
            "mtu": 1320,
            "auto_route": True,
            "strict_route": True,
            "stack": "mixed",
        }
    ]
    if windows:
        # TUN требует прав администратора; mixed-in даёт системный прокси
        # без них и перехватывает DNS Windows — утечек нет в обоих режимах.
        inbounds.append(
            {
                "type": "mixed",
                "tag": "mixed-in",
                "listen": "127.0.0.1",
                "listen_port": 2080,
                "set_system_proxy": True,
            }
        )

    profile = {
        "log": {"level": "warn"},
        "dns": {
            "servers": dns_servers,
            "rules": dns_rules,
            "strategy": "ipv4_only",
            "independent_cache": True,
            "final": "dns-remote",
        },
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {
            "rules": route_rules,
            "rule_set": rule_sets,
            "final": "auto-select",
            "auto_detect_interface": True,
            "default_domain_resolver": "dns-direct",
        },
        "experimental": {
            "cache_file": {"enabled": True, "path": "cache.db", "store_fakeip": True}
        },
    }
    return json.dumps(profile, ensure_ascii=False, separators=(",", ":"))


def validate_config(text: str) -> bool:
    """Проверить JSON через `sing-box check` (если бинарник доступен)."""
    binary = shutil.which("sing-box")
    if not binary:
        log.debug("sing-box не найден — пропускаю валидацию конфига")
        return True
    path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            handle.write(text)
            path = handle.name
        result = subprocess.run(
            [binary, "check", "-c", path],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("sing-box check failed to run: %s", exc)
        return True
    finally:
        if path:
            Path(path).unlink(missing_ok=True)
    if result.returncode != 0:
        log.error("sing-box check: %s", (result.stderr or result.stdout).strip()[:500])
        return False
    return True


_generator_instance = None


def get_sub_generator(redis_client: redis.Redis) -> "SubGenerator":
    return SubGenerator(redis_client)


class SubGenerator:
    def __init__(self, redis_client: redis.Redis):
        self.redis = redis_client

    async def disabled_protocols(self) -> set[str]:
        """Протоколы: отключённые health-checker'ом или вручную админом."""
        if self.redis is None:
            return set()
        names: set[str] = set()
        for key in ("protocols:disabled", "protocols:manual_off"):
            try:
                raw = await self.redis.smembers(key)
            except Exception:
                continue
            names |= {item.decode() if isinstance(item, bytes) else str(item) for item in raw}
        return names

    async def invalidate(self, token: str) -> None:
        if not token or self.redis is None:
            return
        keys: list = []
        try:
            scan = getattr(self.redis, "scan_iter", None)
            if scan is not None:
                async for key in scan(match=f"sub:{token}:*"):
                    keys.append(key)
            if not keys:
                keys = list(await self.redis.keys(f"sub:{token}:*"))
        except Exception:
            keys = []
        if not keys:
            keys = [f"sub:{token}:android", f"sub:{token}:ios"]
        if keys:
            try:
                await self.redis.delete(*keys)
            except Exception:
                pass

    async def resolve_cloud_host(self, user: dict | None) -> str:
        host = str(getattr(config, "CLOUD_GATEWAY_HOST", "") or "").strip()
        server_id = (user or {}).get("server_id")
        if server_id:
            try:
                from app.db.database import get_server

                server = await get_server(int(server_id))
                if server and server.get("cloud_gateway_host"):
                    host = str(server["cloud_gateway_host"]).strip()
            except Exception:
                pass
        return host

    async def generate(
        self,
        token: str,
        user_agent: str | None,
        user: dict | None,
        client_ip: str = "",
        platform_override: str | None = None,
    ) -> str:
        platform = platform_override or detect_platform(user_agent)
        balancer = None
        country = ""
        if client_ip:
            try:
                from app.services.geo_balancer import GeoBalancer

                balancer = GeoBalancer()
                found = balancer.lookup(client_ip) or {}
                country = str(found.get("country_code") or "")
            except Exception:
                balancer = None
        cache_key = f"sub:{token}:{platform}" + (f":{country}" if country else "")
        # Последний запрос подписки — для диагностической карточки фидбэка.
        if self.redis is not None and user and user.get("telegram_id"):
            try:
                await self.redis.set(
                    f"sub:last:{int(user['telegram_id'])}",
                    json.dumps({
                        "ts": int(time.time()),
                        "platform": platform,
                        "token": token,
                    }),
                    ex=7 * 86400,
                )
            except Exception as exc:
                log.debug("sub:last не записан: %s", exc)
        if self.redis is not None:
            cached = await self.redis.get(cache_key)
            if cached:
                return cached.decode("utf-8") if isinstance(cached, bytes) else str(cached)
        excluded = await self.disabled_protocols()
        cloud_host = await self.resolve_cloud_host(user)
        if user and not str(user.get("aivpn_uri") or "").strip():
            try:
                from app.services.aivpn import ensure_aivpn_uri

                user = await ensure_aivpn_uri(user)
            except Exception:
                log.warning("aivpn: ленивый провижининг не удался для tg %s", user.get("telegram_id"), exc_info=True)
        server_row = None
        if user and user.get("server_id"):
            try:
                from app.db.database import get_server

                server_row = await get_server(int(user["server_id"]))
            except Exception:
                server_row = None
        ranked_servers = None
        if balancer is not None and client_ip:
            try:
                ranked_servers = await balancer.rank_servers(client_ip=client_ip)
            except Exception:
                ranked_servers = None
        body = build_smart_subscription(
            platform, config.BRAND_NAME, user=user, excluded=excluded,
            cloud_host=cloud_host, ranked_servers=ranked_servers, server=server_row,
        )
        if await asyncio.to_thread(validate_config, body) and self.redis is not None:
            await self.redis.set(cache_key, body, ex=SUB_CACHE_TTL)
        return body
