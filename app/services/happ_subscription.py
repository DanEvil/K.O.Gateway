"""Multi-profile Happ subscription: XDRIVE plus Xray-compatible VLESS configs.

Happ imports a JSON array of full Xray configurations as separate CUSTOM
profiles, naming each one from ``remarks``. XDRIVE (``S3BOOST_XRAY_JSON``) is
kept first and unchanged so existing imports keep working. Every other enabled
VLESS profile that can be expressed as an Xray client config is appended with
its own remark, personal UUID where applicable, and the flat ``settings`` form
accepted by current Xray releases.
"""

from __future__ import annotations

import copy
import json
from typing import Any
from urllib.parse import urlsplit

from app.core import config
from app.services.sub_generator import (
    S3BOOST_HAPP_REMARK,
    _cdn_xhttp_outbound,
    _cfg_get,
    build_happ_xdrive_config,
)

_XRAY_LOG = {"loglevel": "warning"}
_XRAY_INBOUNDS = [
    {
        "tag": "socks-in",
        "protocol": "socks",
        "listen": "127.0.0.1",
        "port": 10808,
        "settings": {"udp": True},
    },
    {
        "tag": "http-in",
        "protocol": "http",
        "listen": "127.0.0.1",
        "port": 10809,
    },
]
_XRAY_ROUTING = {
    "domainStrategy": "AsIs",
    "rules": [{"type": "field", "network": "tcp,udp", "outboundTag": "proxy"}],
}
_DIRECT = {"tag": "direct", "protocol": "freedom"}
_BLOCK = {"tag": "block", "protocol": "blackhole"}


def _base_config(template: dict, outbound: dict, remark: str) -> dict:
    """Wrap one VLESS outbound into a standalone Xray client config."""
    log = template.get("log")
    inbounds = template.get("inbounds")
    return {
        "log": copy.deepcopy(log) if isinstance(log, dict) and log else dict(_XRAY_LOG),
        "inbounds": copy.deepcopy(inbounds)
        if isinstance(inbounds, list) and inbounds
        else copy.deepcopy(_XRAY_INBOUNDS),
        "outbounds": [
            outbound,
            copy.deepcopy(_DIRECT),
            copy.deepcopy(_BLOCK),
        ],
        "routing": copy.deepcopy(_XRAY_ROUTING),
        "remarks": remark,
    }


def _vless_outbound(
    *,
    address: str,
    port: int,
    uuid_value: str,
    stream: dict,
    flow: str = "",
) -> dict:
    settings: dict[str, Any] = {
        "address": address,
        "port": int(port),
        "id": uuid_value,
        "encryption": "none",
    }
    if flow:
        settings["flow"] = flow
    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": settings,
        "streamSettings": stream,
    }


def _tls_stream(
    network: str,
    *,
    server_name: str,
    fingerprint: str,
    alpn: list[str] | None = None,
    ws: dict | None = None,
    xhttp: dict | None = None,
) -> dict:
    tls: dict[str, Any] = {"serverName": server_name}
    if fingerprint:
        tls["fingerprint"] = fingerprint
    if alpn:
        tls["alpn"] = alpn
    stream: dict[str, Any] = {
        "network": network,
        "security": "tls",
        "tlsSettings": tls,
    }
    if ws is not None:
        stream["wsSettings"] = ws
    if xhttp is not None:
        stream["xhttpSettings"] = xhttp
    return stream


def _reality_stream(
    network: str,
    *,
    server_name: str,
    fingerprint: str,
    public_key: str,
    short_id: str,
    xhttp: dict | None = None,
) -> dict:
    reality: dict[str, Any] = {
        "serverName": server_name,
        "fingerprint": fingerprint or "chrome",
        "publicKey": public_key,
        "shortId": short_id or "",
        "spiderX": "/",
    }
    stream: dict[str, Any] = {
        "network": network,
        "security": "reality",
        "realitySettings": reality,
    }
    if xhttp is not None:
        stream["xhttpSettings"] = xhttp
    return stream


def _xhttp_settings(
    cfg: Any,
    host: str,
    path: str,
    *,
    mode: str | None = None,
) -> dict:
    return {
        "host": host,
        "path": path,
        "mode": mode
        or str(_cfg_get(cfg, "VLESS_XHTTP_MODE", "auto") or "auto"),
        "uplinkDataPlacement": str(
            _cfg_get(cfg, "VLESS_XHTTP_UPLINK_PLACEMENT", "body") or "body"
        ),
        "uplinkChunkSize": int(_cfg_get(cfg, "VLESS_XHTTP_CHUNK", 262144) or 262144),
        "scMaxEachPostBytes": int(
            _cfg_get(cfg, "VLESS_XHTTP_SC_MAX", 4194304) or 4194304
        ),
        "scMinPostsIntervalMs": int(
            _cfg_get(cfg, "VLESS_XHTTP_SC_MIN_MS", 0) or 0
        ),
    }


def _ws_settings(host: str, path: str, *, early_data: bool = True) -> dict:
    settings: dict[str, Any] = {
        "path": path,
        "headers": {"Host": host},
    }
    if early_data:
        settings["maxEarlyData"] = 2048
        settings["earlyDataHeaderName"] = "Sec-WebSocket-Protocol"
    return settings


def _unique_remark(used: set[str], desired: str, fallback: str) -> str:
    base = (desired or "").strip() or fallback
    candidate = base
    index = 2
    while candidate in used:
        candidate = f"{base} ({index})"
        index += 1
    used.add(candidate)
    return candidate


def _flatten_outbound(item: dict, uuid_value: str) -> dict | None:
    """Convert a legacy ``vnext`` Xray outbound to flat settings."""
    if str(item.get("protocol") or "").strip().lower() != "vless":
        return None
    outbound = copy.deepcopy(item)
    outbound["tag"] = "proxy"
    settings = outbound.get("settings")
    if not isinstance(settings, dict):
        return None
    vnext = settings.get("vnext")
    if isinstance(vnext, list) and vnext and isinstance(vnext[0], dict):
        first = vnext[0]
        users = first.get("users")
        user = users[0] if isinstance(users, list) and users and isinstance(users[0], dict) else {}
        address = str(first.get("address") or "").strip()
        port = first.get("port")
        flow = str(user.get("flow") or "").strip()
        if not address or not port or not uuid_value:
            return None
        flat: dict[str, Any] = {
            "address": address,
            "port": int(port),
            "id": uuid_value,
            "encryption": str(user.get("encryption") or "none"),
        }
        if flow:
            flat["flow"] = flow
        outbound["settings"] = flat
        return outbound
    if not uuid_value:
        return None
    settings["id"] = uuid_value
    settings.setdefault("encryption", "none")
    return outbound


def _host_only(value: Any) -> str:
    host = str(value or "").strip()
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    return host.rstrip("/")


def build_happ_subscription(
    cfg: Any = None, *, personal_uuid: str = ""
) -> list[dict] | None:
    """Return Happ's JSON array: XDRIVE first, then other enabled VLESS profiles.

    ``None`` when XDRIVE is not configured, preserving the endpoint's 503.
    """
    cfg = cfg or config
    xdrive = build_happ_xdrive_config(cfg)
    if not xdrive:
        return None

    personal = str(personal_uuid or "").strip()
    used_remarks: set[str] = {S3BOOST_HAPP_REMARK}
    profiles: list[dict] = [xdrive]
    base_uuid = personal or str(_cfg_get(cfg, "VLESS_UUID", "") or "").strip()
    fingerprint = str(_cfg_get(cfg, "VLESS_FINGERPRINT", "chrome") or "chrome")

    def add(outbound: dict | None, remark: str, fallback: str) -> None:
        if not outbound:
            return
        unique = _unique_remark(used_remarks, remark, fallback)
        profiles.append(_base_config(xdrive, outbound, unique))

    # 1. CDN WS (EdgeCenter/Gcore front).
    cdn_host = _host_only(_cfg_get(cfg, "CDN_HOST", ""))
    cdn_uuid = base_uuid or str(_cfg_get(cfg, "VLESS_UUID", "") or "").strip()
    if cdn_host and cdn_uuid:
        cdn_path = str(
            _cfg_get(cfg, "CDN_WS_PATH", "/cdn-stream-v1") or "/cdn-stream-v1"
        ).strip() or "/cdn-stream-v1"
        add(
            _vless_outbound(
                address=cdn_host,
                port=443,
                uuid_value=cdn_uuid,
                stream=_tls_stream(
                    "ws",
                    server_name=cdn_host,
                    fingerprint="chrome",
                    ws=_ws_settings(cdn_host, cdn_path),
                ),
            ),
            "K.O. Gateway · CDN WS",
            "CDN WS",
        )

    # 2. Yandex Serverless Container (XHTTP packet-up to its own UUID).
    yc_host = _host_only(_cfg_get(cfg, "YC_SERVERLESS_HOST", ""))
    yc_uuid = str(_cfg_get(cfg, "YC_SERVERLESS_UUID", "") or "").strip()
    if yc_host and yc_uuid:
        yc_path = str(
            _cfg_get(cfg, "YC_SERVERLESS_PATH", "/api/v1/stream")
            or "/api/v1/stream"
        ).strip() or "/api/v1/stream"
        add(
            _vless_outbound(
                address=yc_host,
                port=443,
                uuid_value=yc_uuid,
                stream=_tls_stream(
                    "xhttp",
                    server_name=yc_host,
                    fingerprint="chrome",
                    xhttp={"host": yc_host, "path": yc_path, "mode": "packet-up"},
                ),
            ),
            "K.O. Gateway · YC Serverless",
            "YC Serverless",
        )

    # 3. RU whitelisted entry (VLESS Reality TCP).
    bs_host = str(_cfg_get(cfg, "BS_ENTRY_HOST", "") or "").strip()
    bs_uuid = personal or str(_cfg_get(cfg, "BS_ENTRY_UUID", "") or "").strip()
    bs_pbk = str(_cfg_get(cfg, "BS_ENTRY_PUBLIC_KEY", "") or "").strip()
    if (
        _cfg_get(cfg, "BS_ENTRY_ENABLED", False)
        and bs_host
        and bs_uuid
        and bs_pbk
    ):
        add(
            _vless_outbound(
                address=bs_host,
                port=int(_cfg_get(cfg, "BS_ENTRY_PORT", 443) or 443),
                uuid_value=bs_uuid,
                flow=str(_cfg_get(cfg, "BS_ENTRY_FLOW", "xtls-rprx-vision") or ""),
                stream=_reality_stream(
                    "tcp",
                    server_name=str(_cfg_get(cfg, "BS_ENTRY_SNI", "ya.ru") or "ya.ru"),
                    fingerprint=fingerprint,
                    public_key=bs_pbk,
                    short_id=str(_cfg_get(cfg, "BS_ENTRY_SHORT_ID", "") or ""),
                ),
            ),
            str(_cfg_get(cfg, "BS_ENTRY_REMARK", "") or ""),
            "K.O. Gateway · BS Entry",
        )

    # 4. VLESS XHTTP front paths (sub.ko-gateway.ru or YC container).
    xhttp_enabled = bool(_cfg_get(cfg, "VLESS_XHTTP_ENABLED", False))
    xhttp_host = _host_only(
        _cfg_get(cfg, "VLESS_XHTTP_HOST", "")
        or _cfg_get(cfg, "VLESS_SERVER", "")
    )
    if xhttp_enabled and xhttp_host:
        raw_paths = str(_cfg_get(cfg, "VLESS_XHTTP_SUB_PATHS", "") or "")
        pairs: list[tuple[str, str]] = []
        for chunk in raw_paths.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            path_part, _, remark_part = chunk.partition(":")
            path = path_part.strip()
            if not path:
                continue
            pairs.append((path, remark_part.strip()))
        if not pairs:
            default_path = str(
                _cfg_get(cfg, "VLESS_XHTTP_PATH", "/xhttp") or "/xhttp"
            ).strip() or "/xhttp"
            pairs.append(
                (
                    default_path,
                    str(_cfg_get(cfg, "VLESS_XHTTP_REMARK", "") or ""),
                )
            )
        for path, pair_remark in pairs:
            link_uuid = base_uuid
            if not link_uuid and path == "/xhttp-of":
                link_uuid = str(
                    _cfg_get(cfg, "VLESS_XHTTP_OF_UUID", "") or ""
                ).strip()
            if not link_uuid:
                continue
            remark = pair_remark or str(
                _cfg_get(cfg, "VLESS_XHTTP_REMARK", "") or ""
            )
            add(
                _vless_outbound(
                    address=xhttp_host,
                    port=int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443) or 443),
                    uuid_value=link_uuid,
                    stream=_tls_stream(
                        "xhttp",
                        server_name=xhttp_host,
                        fingerprint=fingerprint,
                        alpn=["h2", "http/1.1"],
                        xhttp=_xhttp_settings(cfg, xhttp_host, path),
                    ),
                ),
                remark,
                f"K.O. Gateway · XHTTP {path}",
            )

    # 5. VLESS Reality + XHTTP (port 20443, whitelisted SNI).
    vless_enabled = bool(_cfg_get(cfg, "VLESS_ENABLED", True))
    vless_server = str(_cfg_get(cfg, "VLESS_SERVER", "") or "").strip()
    public_key = str(_cfg_get(cfg, "VLESS_PUBLIC_KEY", "") or "").strip()
    sni = str(_cfg_get(cfg, "VLESS_SNI", "ya.ru") or "ya.ru").strip() or "ya.ru"
    if vless_enabled and vless_server and base_uuid and public_key:
        rx_host = _host_only(
            _cfg_get(cfg, "VLESS_REALITY_XHTTP_HOST", "") or vless_server
        )
        rx_path = str(
            _cfg_get(cfg, "VLESS_REALITY_XHTTP_PATH", "/xhttp") or "/xhttp"
        ).strip() or "/xhttp"
        add(
            _vless_outbound(
                address=rx_host,
                port=int(_cfg_get(cfg, "VLESS_REALITY_XHTTP_PORT", 20443) or 20443),
                uuid_value=base_uuid,
                stream=_reality_stream(
                    "xhttp",
                    server_name=sni,
                    fingerprint=fingerprint,
                    public_key=public_key,
                    short_id=str(_cfg_get(cfg, "VLESS_SHORT_ID", "") or ""),
                    xhttp=_xhttp_settings(cfg, sni, rx_path),
                ),
            ),
            "K.O. Gateway · Reality XHTTP",
            "Reality XHTTP",
        )

    # 6. Cloud gateway (legacy HTTP/2 transport mapped to current XHTTP).
    cloud_host = _host_only(_cfg_get(cfg, "CLOUD_GATEWAY_HOST", ""))
    cloud_uuid = (
        personal
        or str(_cfg_get(cfg, "VLESS_XHTTP_OF_UUID", "") or "").strip()
        or base_uuid
    )
    if cloud_host and cloud_uuid:
        cloud_path = str(
            _cfg_get(cfg, "VLESS_XHTTP_PATH", "/xhttp") or "/xhttp"
        ).strip() or "/xhttp"
        add(
            _vless_outbound(
                address=cloud_host,
                port=int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443) or 443),
                uuid_value=cloud_uuid,
                stream=_tls_stream(
                    "xhttp",
                    server_name=cloud_host,
                    fingerprint=fingerprint,
                    alpn=["h2", "http/1.1"],
                    xhttp=_xhttp_settings(cfg, cloud_host, cloud_path),
                ),
            ),
            "K.O. Gateway · Cloud Gateway",
            "Cloud Gateway",
        )

    # 7. VLESS Reality TCP.
    if vless_enabled and vless_server and base_uuid:
        security = str(
            _cfg_get(cfg, "VLESS_SECURITY", "reality") or "reality"
        ).strip().lower()
        flow = str(_cfg_get(cfg, "VLESS_FLOW", "xtls-rprx-vision") or "").strip()
        if security == "reality" and public_key:
            stream = _reality_stream(
                "tcp",
                server_name=sni,
                fingerprint=fingerprint,
                public_key=public_key,
                short_id=str(_cfg_get(cfg, "VLESS_SHORT_ID", "") or ""),
            )
        elif security != "reality":
            stream = _tls_stream(
                str(_cfg_get(cfg, "VLESS_PROTOCOL", "tcp") or "tcp"),
                server_name=str(_cfg_get(cfg, "VLESS_HOST", "") or vless_server),
                fingerprint=fingerprint,
            )
        else:
            stream = {}
        if stream:
            add(
                _vless_outbound(
                    address=vless_server,
                    port=int(_cfg_get(cfg, "VLESS_PORT", 443) or 443),
                    uuid_value=base_uuid,
                    flow=flow if stream.get("network") == "tcp" else "",
                    stream=stream,
                ),
                "K.O. Gateway · Reality",
                "Reality",
            )

    # 8. RU exit (VLESS Reality to the RU IP).
    ru_host = str(_cfg_get(cfg, "RU_EXIT_HOST", "") or "").strip()
    ru_uuid = personal or str(_cfg_get(cfg, "RU_EXIT_UUID", "") or "").strip()
    ru_pbk = str(_cfg_get(cfg, "RU_EXIT_PUBLIC_KEY", "") or "").strip()
    if (
        _cfg_get(cfg, "RU_EXIT_ENABLED", False)
        and ru_host
        and ru_uuid
        and ru_pbk
    ):
        add(
            _vless_outbound(
                address=ru_host,
                port=int(_cfg_get(cfg, "RU_EXIT_PORT", 443) or 443),
                uuid_value=ru_uuid,
                flow=str(_cfg_get(cfg, "RU_EXIT_FLOW", "xtls-rprx-vision") or ""),
                stream=_reality_stream(
                    "tcp",
                    server_name=str(_cfg_get(cfg, "RU_EXIT_SNI", "ya.ru") or "ya.ru"),
                    fingerprint=fingerprint,
                    public_key=ru_pbk,
                    short_id=str(_cfg_get(cfg, "RU_EXIT_SHORT_ID", "") or ""),
                ),
            ),
            str(_cfg_get(cfg, "RU_EXIT_REMARK", "") or ""),
            "K.O. Gateway · RU Exit",
        )

    # 9. VLESS WebSocket on the subscription front.
    ws_front_enabled = bool(
        _cfg_get(cfg, "VLESS_WS_FRONT_ENABLED", True)
    )
    if ws_front_enabled and xhttp_enabled and xhttp_host and base_uuid:
        ws_path = str(
            _cfg_get(cfg, "VLESS_WS_PATH", "/ws") or "/ws"
        ).strip() or "/ws"
        add(
            _vless_outbound(
                address=xhttp_host,
                port=int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443) or 443),
                uuid_value=base_uuid,
                stream=_tls_stream(
                    "ws",
                    server_name=xhttp_host,
                    fingerprint=fingerprint,
                    ws=_ws_settings(xhttp_host, ws_path),
                ),
            ),
            "K.O. Gateway · WS Front",
            "WS Front",
        )

    # 10. Standalone VLESS WebSocket host.
    ws_host = _host_only(_cfg_get(cfg, "VLESS_HOST", ""))
    if ws_host and base_uuid:
        ws_path = str(
            _cfg_get(cfg, "WS_PATH", _cfg_get(cfg, "VLESS_WS_PATH", "/ws"))
            or "/ws"
        ).strip() or "/ws"
        add(
            _vless_outbound(
                address=ws_host,
                port=int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443) or 443),
                uuid_value=base_uuid,
                stream=_tls_stream(
                    "ws",
                    server_name=ws_host,
                    fingerprint=fingerprint,
                    ws=_ws_settings(ws_host, ws_path),
                ),
            ),
            "K.O. Gateway · WS",
            "WS",
        )

    # 11. CDN XHTTP packet-up (Android custom/xrayoutbound wrapper unpacked).
    if _cfg_get(cfg, "CDN_XHTTP_ENABLED", False):
        wrapper = _cdn_xhttp_outbound(cfg)
        config_json = str((wrapper or {}).get("config") or "").strip()
        if config_json:
            try:
                raw_outbound = json.loads(config_json)
            except ValueError:
                raw_outbound = None
            if isinstance(raw_outbound, dict):
                cdn_uuid = base_uuid or str(
                    _cfg_get(cfg, "VLESS_UUID", "") or ""
                ).strip()
                flat = _flatten_outbound(raw_outbound, cdn_uuid)
                add(flat, "K.O. Gateway · CDN XHTTP", "CDN XHTTP")

    return profiles
