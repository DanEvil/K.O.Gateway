"""Кодирование/декодирование ссылок OpenFlux и конвертация в VLESS.

Формат openflux://v1/<urlsafe-b64(zlib(raw-deflate JSON))>.
Ссылка содержит общий secret exit-ноды и список транспортов; персонализация
меняет только name/context (URL документа Яндекс.Диска) — secret общий.
"""

from __future__ import annotations

import base64
import json
import zlib
from urllib.parse import quote, urlencode

PREFIX = "openflux://v1/"


class LinkError(ValueError):
    """Некорректная или неподдерживаемая ссылка."""


def _b64decode(value: str) -> bytes:
    body = "".join(value.split())
    body += "=" * (-len(body) % 4)
    try:
        return base64.urlsafe_b64decode(body)
    except (ValueError, TypeError) as exc:
        raise LinkError(f"bad base64: {exc}") from exc


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def encode_openflux(config: dict) -> str:
    """Собрать openflux://v1/ ссылку из конфига."""
    if not isinstance(config, dict):
        raise LinkError("openflux config must be a dict")
    raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = packer.compress(raw) + packer.flush()
    return PREFIX + _b64encode(body)


def decode_openflux(link: str) -> dict:
    """Разобрать openflux://v1/ ссылку (терпит padding и пробелы)."""
    if not isinstance(link, str):
        raise LinkError("link must be a string")
    text = "".join(link.split())
    if not text.startswith(PREFIX):
        raise LinkError("not an openflux://v1/ link")
    body = text[len(PREFIX):]
    if not body:
        raise LinkError("empty openflux payload")
    try:
        raw = zlib.decompress(_b64decode(body), -15)
    except zlib.error as exc:
        raise LinkError(f"bad zlib payload: {exc}") from exc
    try:
        config = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LinkError(f"bad json payload: {exc}") from exc
    if not isinstance(config, dict):
        raise LinkError("openflux payload must be an object")
    return config


def openflux_exit_host(config: dict) -> str | None:
    """Хост direct-транспорта (exit-нода) из конфига OpenFlux."""
    for transport in config.get("transports") or []:
        if not isinstance(transport, dict):
            continue
        if transport.get("type") != "direct":
            continue
        dial = str(transport.get("dial") or "")
        if not dial:
            continue
        host = dial.rsplit(":", 1)[0] if ":" in dial else dial
        host = host.strip("[]")
        if host:
            return host
    return None


def personalize_link(base_link: str, name: str, doc_url: str | None = None) -> str:
    """Персональная копия ссылки: свой name и (опционально) свой документ."""
    config = decode_openflux(base_link)
    config["name"] = name
    if doc_url:
        config["context"] = doc_url
        for transport in config.get("transports") or []:
            if isinstance(transport, dict) and transport.get("type") == "yandex":
                transport["url"] = doc_url
    return encode_openflux(config)


def build_vless_url(
    uuid: str,
    host: str,
    port: int = 443,
    *,
    security: str = "reality",
    flow: str = "xtls-rprx-vision",
    sni: str = "",
    fp: str = "chrome",
    pbk: str = "",
    sid: str = "",
    type_: str = "tcp",
    remark: str = "OpenFlux->VLESS",
    path: str = "",
    host_header: str = "",
    extra: dict | None = None,
) -> str:
    """Собрать vless:// ссылку из параметров."""
    if not uuid:
        raise LinkError("uuid is required")
    if not host:
        raise LinkError("host is required")
    params: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("security", security or "none"),
        ("type", type_ or "tcp"),
        ("fp", fp or "chrome"),
    ]
    if flow:
        params.append(("flow", flow))
    if sni:
        params.append(("sni", sni))
    if pbk:
        params.append(("pbk", pbk))
    if sid:
        params.append(("sid", sid))
    if path:
        params.append(("path", path))
    if host_header:
        params.append(("host", host_header))
    for key, value in (extra or {}).items():
        if value not in (None, ""):
            params.append((str(key), str(value)))
    query = urlencode(params)
    return f"vless://{uuid}@{host}:{int(port)}?{query}#{quote(remark or '', safe='')}"


def openflux_to_vless(
    link: str,
    vless_server: str = "",
    vless_port: int = 443,
    *,
    uuid: str = "",
    pbk: str = "",
    sid: str = "",
    sni: str = "",
    remark: str = "WDTT-Happ",
    strict_host: bool = False,
    security: str = "reality",
) -> str:
    """Превратить openflux:// ссылку в vless:// Reality на exit-ноде."""
    config = decode_openflux(link)
    exit_host = openflux_exit_host(config)
    if strict_host and vless_server and exit_host and exit_host != vless_server:
        raise LinkError(f"exit host {exit_host} != {vless_server}")
    target = vless_server or exit_host
    if not target:
        raise LinkError("openflux link has no direct transport host")
    flow = "xtls-rprx-vision" if (security or "").lower() == "reality" else ""
    return build_vless_url(
        uuid,
        target,
        vless_port,
        security=security,
        flow=flow,
        sni=sni,
        pbk=pbk,
        sid=sid,
        remark=remark,
    )


def decode_wdtt(link: str) -> dict:
    """Разобрать wdtt:// ссылку: base64(JSON) или colon-формат панели."""
    if not isinstance(link, str):
        raise LinkError("link must be a string")
    text = link.strip()
    if not text.startswith("wdtt://"):
        raise LinkError("not a wdtt:// link")
    body, _, fragment = text[len("wdtt://"):].partition("#")
    body = body.strip()
    if not body:
        raise LinkError("empty wdtt payload")

    if ":" in body:
        parts = body.split(":")
        if len(parts) < 5:
            raise LinkError("bad wdtt colon payload")

        def _int(value: str) -> int | None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        dtls = _int(parts[1])
        return {
            "host": parts[0],
            "dtls": dtls,
            "wg": _int(parts[2]),
            "raw": _int(parts[3]) if len(parts) > 3 else (dtls + 3 if dtls is not None else None),
            "local": parts[4] if len(parts) > 4 else None,
            "pass": parts[5] if len(parts) > 5 else None,
            "hash": parts[6] if len(parts) > 6 else None,
            "name": fragment or None,
        }

    # base64 JSON (панель использует стандартный base64)
    encoded = body + "=" * (-len(body) % 4)
    try:
        raw = base64.b64decode(encoded, validate=False)
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LinkError(f"bad wdtt payload: {exc}") from exc
    if not isinstance(payload, dict):
        raise LinkError("wdtt payload must be an object")

    def _num(key: str) -> int | None:
        try:
            return int(payload[key])
        except (KeyError, TypeError, ValueError):
            return None

    dtls = _num("dtls")
    raw_port = _num("raw")
    if raw_port is None and dtls is not None:
        raw_port = dtls + 3
    return {
        "host": str(payload.get("add") or payload.get("ip") or ""),
        "dtls": dtls,
        "wg": _num("wg"),
        "raw": raw_port,
        "csqtt": _num("csqtt"),
        "local": payload.get("local"),
        "pass": payload.get("pass"),
        "hash": payload.get("hash"),
        "name": payload.get("ps") or payload.get("name"),
        "raw_payload": payload,
    }


def wdtt_to_vless(
    link: str,
    uuid: str = "",
    *,
    vless_server: str = "",
    vless_port: int = 443,
    pbk: str = "",
    sid: str = "",
    sni: str = "",
    security: str = "reality",
    remark: str = "",
) -> str:
    """Превратить wdtt:// ссылку в vless:// (пароль/hash не утекают)."""
    if not uuid:
        raise LinkError("uuid is required")
    decoded = decode_wdtt(link)
    host = vless_server or decoded.get("host")
    if not host:
        raise LinkError("wdtt link has no host")
    flow = "xtls-rprx-vision" if (security or "").lower() == "reality" else ""
    return build_vless_url(
        uuid,
        host,
        vless_port,
        security=security,
        flow=flow,
        sni=sni,
        pbk=pbk,
        sid=sid,
        remark=remark or decoded.get("name") or "WDTT",
    )
