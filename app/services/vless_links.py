"""vless:// link builders and the legacy base64 subscription format.

Happ and other Xray cores do not parse sing-box JSON, so ``/s/{token}`` has to
answer them with a base64 list of ``vless://`` links instead. Everything here
is derived from ``config`` so links always match the live node inbounds.
"""

from __future__ import annotations

import base64
import logging
import uuid as uuid_module
from urllib.parse import quote, urlencode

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


def wants_vless_links(user_agent: str | None, requested_format: str | None = None) -> bool:
    """True when the caller should receive the vless:// list."""
    fmt = (requested_format or "").strip().lower()
    if fmt in XRAY_FORMAT_VALUES:
        return True
    ua = (user_agent or "").lower()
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


def subscription_links(vless_uuid: str | None = None) -> list[str]:
    """All transport links for one client, in display order."""
    links: list[str] = []
    uuid_value = (vless_uuid or config.VLESS_UUID or "").strip()

    for pair in (config.VLESS_XHTTP_SUB_PATHS or "").split(","):
        pair = pair.strip()
        if not pair:
            continue
        path, _, remark = pair.partition(":")
        link_uuid = uuid_value
        if path.strip() == "/xhttp-of" and config.VLESS_XHTTP_OF_UUID:
            link_uuid = config.VLESS_XHTTP_OF_UUID
        url = build_xhttp_link(
            vless_uuid=link_uuid or None,
            remark=remark.strip() or None,
            path=path.strip() or None,
        )
        if url:
            links.append(url)

    reality_xhttp = build_reality_xhttp_link(vless_uuid=uuid_value or None)
    reality = build_reality_link(vless_uuid=uuid_value or None)
    if reality_xhttp:
        links.append(reality_xhttp)
    if reality:
        links.append(reality)
    return links


def encode_subscription(links: list[str]) -> str:
    """Base64 body expected by Happ/v2ray-style subscription import."""
    return base64.b64encode("\n".join(links).encode("utf-8")).decode("ascii")


def build_subscription(vless_uuid: str | None = None) -> str:
    """Base64 subscription body, empty string when nothing is configured."""
    links = subscription_links(vless_uuid)
    return encode_subscription(links) if links else ""


async def ensure_user_uuid(telegram_id: int) -> str | None:
    """Return the client's personal VLESS UUID, creating it when needed.

    With per-user mode the UUID is registered on the node too. When per-user is
    off the shared ``VLESS_UUID`` is returned (or None if it is unset).
    """
    from app.db import database
    from app.services import vless_server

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
        try:
            emails = await vless_server.list_emails()
        except Exception:  # noqa: BLE001 - node may be restarting
            emails = []
        if emails and email not in emails:
            try:
                if await vless_server.add_user(existing, email):
                    log.info("VLESS access restored for tg %s", telegram_id)
            except Exception:  # noqa: BLE001
                log.warning("cannot restore VLESS access for tg %s", telegram_id, exc_info=True)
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
