"""vless:// link builders and the legacy base64 subscription format.

Happ and other Xray cores do not parse sing-box JSON, so ``/s/{token}`` has to
answer them with a base64 list of ``vless://`` links instead. Everything here
is derived from ``config`` so links always match the live node inbounds.
"""

from __future__ import annotations

import base64
import json
import logging
import uuid as uuid_module
from urllib.parse import quote, urlencode, urlsplit

from app.core import config

log = logging.getLogger(__name__)

# User agents of Xray-family clients that expect a vless:// list, not sing-box
# JSON. Matching is lowercase substring based.
XRAY_USER_AGENT_MARKERS = (
    "happ",
    "v2rayng",
    "v2ray",
    "v2box",
    "streisand",
    "nekobox",
    "nekoray",
    "shadowrocket",
    "hiddify",
    "foxray",
    "xray",
)

# Query switches that force the link list regardless of user agent.
XRAY_FORMAT_VALUES = {"vless", "base64", "xray", "links", "legacy"}

# Clients that must always receive the full multi-protocol profile. The K.O.
# Gateway app introduces itself as `Happ/3.0 KOGateway/… (Android)` because the
# Happ panel dialect is what most subscriptions expect, so the generic "happ"
# marker above would otherwise downgrade it to the vless:// list and hide
# WDTT, AIVPN and MRTT from its profile screen.
SINGBOX_FULL_UA_MARKERS = (
    "kogateway",
)


def wants_vless_links(user_agent: str | None, requested_format: str | None = None) -> bool:
    """True when the caller should receive the vless:// list."""
    fmt = (requested_format or "").strip().lower()
    if fmt in XRAY_FORMAT_VALUES:
        return True
    ua = (user_agent or "").lower()
    if any(marker in ua for marker in SINGBOX_FULL_UA_MARKERS):
        return False
    return any(marker in ua for marker in XRAY_USER_AGENT_MARKERS)


def _common_xhttp_params(host: str) -> list[tuple[str, str]]:
    return [
        ("mode", config.VLESS_XHTTP_MODE or "auto"),
        ("uplinkDataPlacement", config.VLESS_XHTTP_UPLINK_PLACEMENT or "body"),
        ("uplinkChunkSize", str(config.VLESS_XHTTP_CHUNK)),
        ("scMaxEachPostBytes", str(config.VLESS_XHTTP_SC_MAX)),
        ("scMinPostsIntervalMs", str(config.VLESS_XHTTP_SC_MIN_MS)),
    ]


def _link(uuid_value: str, host: str, port: int, params: list[tuple[str, str]], remark: str) -> str:
    query = urlencode(params)
    return (
        f"vless://{uuid_value}@{host}:{int(port)}?{query}"
        f"#{quote(remark or '', safe='')}"
    )


def build_reality_link(vless_uuid: str | None = None, remark: str | None = None) -> str | None:
    """VLESS + REALITY over TCP with xtls-rprx-vision (port 444 on the node)."""
    if not config.VLESS_ENABLED or not config.VLESS_SERVER:
        return None
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()
    if not uuid_value:
        log.warning("VLESS is enabled but no UUID is configured")
        return None

    security = (config.VLESS_SECURITY or "reality").strip().lower()
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("type", (config.VLESS_PROTOCOL or "tcp").strip()),
        ("security", security),
    ]
    if security == "reality":
        if config.VLESS_PUBLIC_KEY:
            params.append(("pbk", config.VLESS_PUBLIC_KEY))
        if config.VLESS_SHORT_ID:
            params.append(("sid", config.VLESS_SHORT_ID))
        if config.VLESS_SNI:
            params.append(("sni", config.VLESS_SNI))
        if config.VLESS_FINGERPRINT:
            params.append(("fp", config.VLESS_FINGERPRINT))
        if config.VLESS_FLOW:
            params.append(("flow", config.VLESS_FLOW))
    else:
        if config.VLESS_FINGERPRINT:
            params.append(("fp", config.VLESS_FINGERPRINT))
        if config.VLESS_ALPN:
            params.append(("alpn", config.VLESS_ALPN))
        if config.VLESS_PATH:
            params.append(("path", config.VLESS_PATH))
        if config.VLESS_HOST:
            params.append(("host", config.VLESS_HOST))
    if (config.VLESS_PROTOCOL or "").strip().lower() == "tcp":
        params.append(("headerType", "none"))

    return _link(
        uuid_value,
        config.VLESS_SERVER,
        config.VLESS_PORT,
        params,
        remark or config.VLESS_REMARK or "Reality",
    )


def build_xhttp_link(
    vless_uuid: str | None = None,
    remark: str | None = None,
    path: str | None = None,
) -> str | None:
    """VLESS + XHTTP behind the TLS front (sub.ko-gateway.ru:443)."""
    if not config.VLESS_ENABLED or not config.VLESS_XHTTP_ENABLED:
        return None
    host = config.VLESS_XHTTP_HOST or config.VLESS_SERVER
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()
    if not host or not uuid_value:
        log.warning("VLESS XHTTP is enabled but host or UUID is missing")
        return None

    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("type", "xhttp"),
        ("security", "tls"),
        ("sni", host),
        ("path", (path or config.VLESS_XHTTP_PATH or "/xhttp").strip()),
        ("host", host),
    ]
    params.extend(_common_xhttp_params(host))
    if config.VLESS_FINGERPRINT:
        params.append(("fp", config.VLESS_FINGERPRINT))
    if config.VLESS_ALPN:
        params.append(("alpn", config.VLESS_ALPN))

    return _link(
        uuid_value,
        host,
        config.VLESS_XHTTP_PORT,
        params,
        remark or config.VLESS_XHTTP_REMARK or "XHTTP",
    )


def build_yc_serverless_link(remark: str | None = None) -> str | None:
    """VLESS + XHTTP (packet-up) через Yandex Serverless Container.

    Клиент видит только домен контейнера: TLS терминирует балансировщик
    Яндекса, контейнер снимает VLESS и уходит на NL Reality. Поэтому здесь
    нет reality-полей и flow — только tls + xhttp.
    """
    host = (config.YC_SERVERLESS_HOST or "").strip().rstrip("/")
    uuid_value = (config.YC_SERVERLESS_UUID or "").strip()
    if not host or not uuid_value:
        return None
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    if not host:
        return None
    path = (config.YC_SERVERLESS_PATH or "/api/v1/stream").strip() or "/api/v1/stream"
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("security", "tls"),
        ("sni", host),
        ("type", "xhttp"),
        ("host", host),
        ("path", path),
        ("mode", "packet-up"),
    ]
    return _link(
        uuid_value,
        host,
        443,
        params,
        remark or "YC_WhiteList_Fast",
    )


def build_cdn_link(
    remark: str | None = None, vless_uuid: str | None = None
) -> str | None:
    """VLESS + WS через российский CDN (EdgeCenter/Gcore).

    CDN терминирует TLS и проксирует WS на NL-ноду. Reality и flow здесь
    не нужны: клиент видит только CDN-домен из белого списка.
    """
    host = (config.CDN_HOST or "").strip().rstrip("/")
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()
    if not host or not uuid_value:
        return None
    path = (config.CDN_WS_PATH or "/cdn-stream-v1").strip() or "/cdn-stream-v1"
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("security", "tls"),
        ("sni", host),
        ("type", "ws"),
        ("host", host),
        ("path", path),
    ]
    return _link(uuid_value, host, 443, params, remark or "RU_CDN_Fast")


def build_cdn_xhttp_link(
    remark: str | None = None, vless_uuid: str | None = None
) -> str | None:
    """VLESS + XHTTP (packet-up) through the whitelisted CDN front.

    The endpoint is the CDN domain; TLS terminates at the CDN balancer and
    the origin only sees plain XHTTP. ``extra`` is the same object handed to
    the node inbound so client and server padding/session keys match.
    """
    if not config.CDN_XHTTP_ENABLED:
        return None
    host = (config.CDN_XHTTP_HOST or config.CDN_HOST or "").strip()
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    host = host.rstrip("/")
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()
    if not host or not uuid_value:
        return None
    path = (
        (config.CDN_XHTTP_PATH or "/cdn-xhttp-v1.json").strip()
        or "/cdn-xhttp-v1.json"
    )
    from app.services.sub_generator import _cdn_xhttp_extra

    extra = _cdn_xhttp_extra(config, host, path)
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("type", "xhttp"),
        ("security", "tls"),
        ("sni", host),
        ("host", host),
        ("path", path),
        ("mode", "packet-up"),
        ("extra", json.dumps(extra, ensure_ascii=False, separators=(",", ":"))),
    ]
    if config.VLESS_FINGERPRINT:
        params.append(("fp", config.VLESS_FINGERPRINT))
    if config.VLESS_ALPN:
        params.append(("alpn", config.VLESS_ALPN))
    return _link(
        uuid_value,
        host,
        443,
        params,
        remark or "K.O. Gateway · CDN XHTTP",
    )


def build_hysteria2_link(remark: str | None = None) -> str | None:
    """Hysteria2 URI (hy2://) gated by HYSTERIA2_* configuration."""
    if not config.HYSTERIA2_ENABLED:
        return None
    server = (config.HYSTERIA2_SERVER or "").strip()
    password = (config.HYSTERIA2_PASSWORD or "").strip()
    if not server or not password:
        return None
    port = int(config.HYSTERIA2_PORT or 443)
    params: list[tuple[str, str]] = []
    sni = (config.HYSTERIA2_SNI or "").strip()
    if sni:
        params.append(("sni", sni))
    obfs = (config.HYSTERIA2_OBFS or "").strip()
    obfs_password = (config.HYSTERIA2_OBFS_PASSWORD or "").strip()
    if obfs:
        params.append(("obfs", obfs))
        if obfs_password:
            params.append(("obfs-password", obfs_password))
    if config.HYSTERIA2_INSECURE:
        params.append(("insecure", "1"))
    query = urlencode(params)
    auth = quote(password, safe="")
    suffix = f"?{query}" if query else ""
    label = quote(remark or "K.O. Gateway · Hysteria2", safe="")
    return f"hy2://{auth}@{server}:{port}/{suffix}#{label}"


def build_reality_xhttp_link(
    vless_uuid: str | None = None, remark: str | None = None
) -> str | None:
    """VLESS + XHTTP + REALITY on port 20443 with a whitelisted SNI."""
    if not config.VLESS_ENABLED or not config.VLESS_SERVER:
        return None
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()
    if not uuid_value or not config.VLESS_PUBLIC_KEY:
        return None
    host = config.VLESS_REALITY_XHTTP_HOST or config.VLESS_SERVER
    sni = config.VLESS_SNI or "ya.ru"
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("type", "xhttp"),
        ("security", "reality"),
        ("pbk", config.VLESS_PUBLIC_KEY),
    ]
    if config.VLESS_SHORT_ID:
        params.append(("sid", config.VLESS_SHORT_ID))
    params.extend(
        [
            ("sni", sni),
            ("path", config.VLESS_REALITY_XHTTP_PATH or "/xhttp"),
            ("host", sni),
        ]
    )
    params.extend(_common_xhttp_params(host))
    if config.VLESS_FINGERPRINT:
        params.append(("fp", config.VLESS_FINGERPRINT))

    return _link(
        uuid_value,
        host,
        config.VLESS_REALITY_XHTTP_PORT,
        params,
        remark or "K.O. Gateway (Reality+XHTTP)",
    )


def build_bs_entry_link(remark: str | None = None, vless_uuid: str | None = None) -> str | None:
    """VLESS+Reality на RU-ноде внутри белого списка оператора (БС).

    Это вход, а не просто выход: нода сама разводит RU-трафик напрямую,
    остальное отправляет в NL через WireGuard. UUID личный; общий
    BS_ENTRY_UUID остаётся только запасным до включения синхронизации.
    """
    if not config.BS_ENTRY_ENABLED or not config.BS_ENTRY_HOST:
        return None
    uuid_value = (vless_uuid or config.BS_ENTRY_UUID or "").strip()
    if not uuid_value or not config.BS_ENTRY_PUBLIC_KEY:
        log.warning("BS entry is enabled but UUID or public key is missing")
        return None
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("type", "tcp"),
        ("security", "reality"),
        ("pbk", config.BS_ENTRY_PUBLIC_KEY),
    ]
    if config.BS_ENTRY_SHORT_ID:
        params.append(("sid", config.BS_ENTRY_SHORT_ID))
    params.append(("sni", config.BS_ENTRY_SNI or "ya.ru"))
    if config.VLESS_FINGERPRINT:
        params.append(("fp", config.VLESS_FINGERPRINT))
    if config.BS_ENTRY_FLOW:
        params.append(("flow", config.BS_ENTRY_FLOW))
    params.append(("headerType", "none"))
    return _link(
        uuid_value,
        config.BS_ENTRY_HOST,
        config.BS_ENTRY_PORT,
        params,
        remark or config.BS_ENTRY_REMARK or "Mobile (BS)",
    )


def build_ru_exit_link(remark: str | None = None, vless_uuid: str | None = None) -> str | None:
    """VLESS+Reality на ноде с российским IP (локация «Россия»).

    UUID личный; общий ``RU_EXIT_UUID`` остаётся запасным, пока воркер
    синхронизации не настроен.
    """
    if not config.RU_EXIT_ENABLED or not config.RU_EXIT_HOST:
        return None
    uuid_value = (vless_uuid or config.RU_EXIT_UUID or "").strip()
    if not uuid_value or not config.RU_EXIT_PUBLIC_KEY:
        log.warning("RU exit is enabled but UUID or public key is missing")
        return None
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("type", "tcp"),
        ("security", "reality"),
        ("pbk", config.RU_EXIT_PUBLIC_KEY),
    ]
    if config.RU_EXIT_SHORT_ID:
        params.append(("sid", config.RU_EXIT_SHORT_ID))
    params.append(("sni", config.RU_EXIT_SNI or "ya.ru"))
    if config.VLESS_FINGERPRINT:
        params.append(("fp", config.VLESS_FINGERPRINT))
    if config.RU_EXIT_FLOW:
        params.append(("flow", config.RU_EXIT_FLOW))
    params.append(("headerType", "none"))
    return _link(
        uuid_value,
        config.RU_EXIT_HOST,
        config.RU_EXIT_PORT,
        params,
        remark or config.RU_EXIT_REMARK or "RU",
    )


def build_socks_uri() -> str | None:
    """Готовый socks:// URI для iOS-кнопки «Подключить через звонок».

    whitelist-bypass-proxy.ipa принимает эту ссылку и поднимает локальный
    прокси, через который sing-box ходит в интернет по вызову Телемост /
    WB Stream / VK Call.
    """
    if not config.WB_BRIDGE_ENABLED and not config.TELEMOST_BRIDGE_ENABLED:
        return None
    return "socks://127.0.0.1:1080#CallBridge_Telemost_WB"


def subscription_links(
    vless_uuid: str | None = None, extra_links: list[str] | None = None
) -> list[str]:
    """All transport links for one client, in display order.

    ``extra_links`` — дополнительные ссылки, которые добавляются в конец
    списка (например, socks:// URI для iOS при ?format=vless).
    """
    links: list[str] = []
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()

    # Direct FI/NL VLESS endpoints do not pass RU mobile whitelists and are
    # intentionally never advertised here. Whitelisted channels come first.
    cdn_xhttp = build_cdn_xhttp_link(vless_uuid=uuid_value or None)
    if cdn_xhttp:
        links.append(cdn_xhttp)

    hysteria2 = build_hysteria2_link()
    if hysteria2:
        links.append(hysteria2)

    # Legacy whitelisted channels stay gated by their own configuration.
    cdn = build_cdn_link(vless_uuid=uuid_value or None)
    if cdn:
        links.append(cdn)

    yc_serverless = build_yc_serverless_link()
    if yc_serverless:
        links.append(yc_serverless)

    bs_entry = build_bs_entry_link(vless_uuid=uuid_value or None)
    if bs_entry:
        links.append(bs_entry)

    ru_exit = build_ru_exit_link(vless_uuid=uuid_value or None)
    if ru_exit:
        links.append(ru_exit)

    if extra_links:
        links.extend(extra_links)
    return links


def encode_subscription(links: list[str]) -> str:
    """Base64 body expected by Happ/v2ray-style subscription import."""
    return base64.b64encode("\n".join(links).encode("utf-8")).decode("ascii")


def build_subscription(
    vless_uuid: str | None = None, extra_links: list[str] | None = None
) -> str:
    """Base64 subscription body, empty string when nothing is configured."""
    links = subscription_links(vless_uuid, extra_links=extra_links)
    return encode_subscription(links) if links else ""


async def ensure_user_uuid(telegram_id: int) -> str | None:
    """Return the client's personal VLESS UUID, creating it when needed.

    With per-user mode the UUID is registered on the node too. When per-user is
    off the shared ``VLESS_UUID`` is returned (or None if it is unset).
    """
    from app.db import database
    from app.services import vless_server

    if telegram_id and (config.BS_ENTRY_ENABLED or config.RU_EXIT_ENABLED):
        try:
            from app.services.ru_node_sync import ensure_personal_uuid

            personal_uuid = await ensure_personal_uuid(int(telegram_id))
            if personal_uuid:
                return personal_uuid
        except Exception:  # noqa: BLE001 - DB hiccup must not break links
            log.warning("cannot read per-user UUID for tg %s", telegram_id, exc_info=True)
    if not vless_server.enabled():
        return (config.VLESS_UUID or "").strip() or None
    if not telegram_id:
        return None

    customer = await database.get_customer(int(telegram_id))
    if not customer:
        return None

    email = vless_server.email_for(int(telegram_id))
    existing = (customer.get("vless_uuid") or "").strip()
    if existing:
        # ``adu`` is idempotent per inbound: it adds the user where missing and
        # reports "already exist" elsewhere. This backfills transports added
        # after the UUID was first issued.
        try:
            await vless_server.add_user(existing, email)
        except Exception:  # noqa: BLE001 - node may be restarting
            log.warning("cannot sync VLESS access for tg %s", telegram_id, exc_info=True)
        return existing

    new_uuid = str(uuid_module.uuid4())
    try:
        if not await vless_server.add_user(new_uuid, email):
            return None
    except Exception:  # noqa: BLE001
        log.warning("cannot create VLESS access for tg %s", telegram_id, exc_info=True)
        return None
    try:
        await database.set_customer_vless_uuid(int(telegram_id), new_uuid)
    except Exception:  # noqa: BLE001
        log.warning("cannot persist VLESS UUID for tg %s", telegram_id, exc_info=True)
        return None
    log.info("personal VLESS access issued to tg %s", telegram_id)
    return new_uuid
