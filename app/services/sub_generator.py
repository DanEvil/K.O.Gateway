"""Конвертер ссылок openflux:// -> vless://.

OpenFlux раздаёт клиентам ссылки вида openflux://v1/<base64url(raw DEFLATE(JSON))>.
Внутри JSON: {name, negotiate, codec, secret, context, transports:[{type,url,dial,...}]}.
Для direct-транспорта в поле dial лежит host:port выходной ноды.

Задача плагина: по openflux:// ссылке выходной ноды сформировать эквивалентную
vless:// ссылку на xray (VLESS+Reality), который крутится на той же ноде
(порт 443), чтобы клиенты Happ/v2rayNG могли подключаться обычным vless://.

Формат vless:// (см. bot._build_vless_url):
  vless://<uuid>@<server>:<port>?encryption=none&security=reality&type=tcp
          &flow=xtls-rprx-vision&sni=<sni>&fp=chrome&pbk=<pbk>&sid=<sid>#<remark>

Использование как модуль:
    from link_converter import openflux_to_vless, decode_openflux
    vless = openflux_to_vless(of_link, vless_params={...})

CLI:
    python link_converter.py "openflux://v1/..." [--server H] [--port P] --uuid U --pbk K --sid S --sni N
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import uuid
import zlib
from urllib.parse import quote

PREFIX = "openflux://v1/"


def resolve_subscription_platform(user_agent: str, platform: str | None = None) -> str:
    """Resolve the requested client platform for subscription cache isolation."""
    if platform is not None:
        normalized = platform.strip().lower()
        if normalized in {"android", "ios"}:
            return normalized
        raise ValueError("platform must be 'android' or 'ios'")

    agent = user_agent.lower()
    if any(marker in agent for marker in ("iphone", "ipad", "darwin", "happ", "sing-box", "streisand")):
        return "ios"
    if any(marker in agent for marker in ("android", "rawline")):
        return "android"
    return "android"


def build_singbox_profile(
    *,
    platform: str,
    server: str,
    port: int,
    client_uuid: str,
    profile_name: str,
) -> str:
    """Build a minimal sing-box profile for an explicitly configured TLS VLESS node."""
    if platform not in {"android", "ios"}:
        raise ValueError("platform must be 'android' or 'ios'")
    if not server.strip():
        raise ValueError("VLESS server is not configured")
    if not 1 <= int(port) <= 65535:
        raise ValueError("VLESS port must be between 1 and 65535")
    try:
        normalized_uuid = str(uuid.UUID(client_uuid))
    except (ValueError, AttributeError) as exc:
        raise ValueError("a valid VLESS client UUID is required") from exc

    proxy_tag = f"{profile_name.strip() or 'proxy'} ({platform})"
    profile = {
        "log": {"level": "warn"},
        "outbounds": [
            {
                "type": "vless",
                "tag": proxy_tag,
                "server": server.strip(),
                "server_port": int(port),
                "uuid": normalized_uuid,
                "tls": {
                    "enabled": True,
                    "server_name": server.strip(),
                },
            },
            {"type": "direct", "tag": "direct"},
        ],
        "route": {"final": proxy_tag},
    }
    return json.dumps(profile, ensure_ascii=False, separators=(",", ":"))


# ---------- Умный генератор подписки (urltest + split-tunneling) ----------

URLTEST_URL = "https://gstatic.com/generate_204"
URLTEST_INTERVAL = "3m"
URLTEST_TOLERANCE = 150

# Split-tunneling: RU-трафик идёт напрямую, не нагружая узкие каналы обхода.
RU_DIRECT_RULES = [
    {"geoip": ["ru"], "outbound": "direct"},
    {"domain_suffix": [".ru", ".xn--p1ai"], "outbound": "direct"},
]


def _vless_outbound(
    tag: str,
    *,
    server: str,
    port: int,
    uuid_value: str,
    security: str = "reality",
    protocol: str = "tcp",
    sni: str = "",
    fp: str = "chrome",
    pbk: str = "",
    sid: str = "",
    flow: str = "xtls-rprx-vision",
    path: str = "",
    host: str = "",
) -> dict:
    """Один vless-аутбаунд sing-box (reality / tls, tcp / xhttp / ws)."""
    try:
        normalized_uuid = str(uuid.UUID(uuid_value))
    except (ValueError, AttributeError) as exc:
        raise ValueError("a valid VLESS client UUID is required") from exc
    if not server.strip():
        raise ValueError("VLESS server is not configured")
    tls: dict = {"enabled": True, "server_name": sni or server.strip()}
    if fp:
        tls["utls"] = {"enabled": True, "fingerprint": fp}
    if security.lower() == "reality":
        reality: dict = {"enabled": True}
        if pbk:
            reality["public_key"] = pbk
        if sid:
            reality["short_id"] = sid
        tls["reality"] = reality
    ob: dict = {
        "type": "vless",
        "tag": tag,
        "server": server.strip(),
        "server_port": int(port),
        "uuid": normalized_uuid,
        "tls": tls,
    }
    if security.lower() == "reality" and protocol.lower() == "tcp" and flow:
        ob["flow"] = flow
    if protocol.lower() in ("xhttp", "ws"):
        transport: dict = {"type": protocol.lower()}
        if path:
            transport["path"] = path
        if protocol.lower() == "ws" and host:
            transport["headers"] = {"Host": host}
        if protocol.lower() == "xhttp":
            transport["headers"] = {"Host": host} if host else {}
            transport["mode"] = "auto"
        ob["transport"] = transport
    return ob


def build_platform_outbounds(platform: str, *, cfg: dict | None = None) -> list[dict]:
    """Эшелоны outbound-ов под платформу (приоритет сверху вниз).

    Android (Rawline): 1) VLESS Reality, 2) OpenFlux (как vless на exit-ноде),
    3) VLESS XHTTP/WS через облачный фронт, 4) доп. аварийные (DNSTT/Hysteria2/S3) из EXTRA_SINGBOX_OUTBOUNDS.
    iOS (sing-box/Happ): 1) VLESS Reality, 2) VLESS XHTTP/WS через фронт,
    3) Hysteria2/AnyTLS/DNSTT из EXTRA_SINGBOX_OUTBOUNDS.
    """
    import config as _c  # lazy: корневой shim -> app.core.config
    c = cfg or _c

    def g(name, default=""):
        return str(getattr(c, name, default) or default).strip()

    uuid_value = g("VLESS_UUID")
    per_user = getattr(c, "VLESS_PER_USER", False)
    if per_user:
        uuid_value = g("VLESS_XHTTP_OF_UUID") or uuid_value
    server = g("VLESS_SERVER")
    port = int(getattr(c, "VLESS_PORT", 443) or 443)
    security = g("VLESS_SECURITY", "reality") or "reality"
    sni = g("VLESS_SNI")
    fp = g("VLESS_FINGERPRINT", "chrome")
    pbk = g("VLESS_PUBLIC_KEY")
    sid = g("VLESS_SHORT_ID")
    flow = g("VLESS_FLOW", "xtls-rprx-vision")

    outbounds: list[dict] = []
    # Эшелон 1: VLESS Reality (Wi-Fi / свободный интернет)
    if server and uuid_value and security.lower() == "reality":
        outbounds.append(_vless_outbound(
            "1-vless-reality", server=server, port=port, uuid_value=uuid_value,
            security="reality", protocol="tcp", sni=sni, fp=fp, pbk=pbk, sid=sid, flow=flow,
        ))
    # Эшелон 2 (Android): OpenFlux -> vless на той же exit-ноде (без RU-сервера)
    if platform == "android":
        of_link = g("OPENFLUX_BASE_LINK")
        if of_link and server:
            try:
                vless = openflux_to_vless(
                    of_link, vless_server=server, vless_port=port, uuid=uuid_value or "",
                    pbk=pbk, sid=sid, sni=sni, fp=fp, flow=flow, security="reality",
                    remark="2-openflux",
                )
                outbounds.append(_vless_outbound(
                    "2-openflux", server=server, port=port, uuid_value=uuid_value,
                    security="reality", protocol="tcp", sni=sni, fp=fp, pbk=pbk, sid=sid, flow=flow,
                ))
            except LinkError:
                pass
    # VLESS XHTTP/WS через облачный/CDN фронт (белый SNI)
    if getattr(c, "VLESS_XHTTP_ENABLED", False):
        xh_host = g("VLESS_XHTTP_HOST") or server
        xh_port = int(getattr(c, "VLESS_XHTTP_PORT", 443) or 443)
        xh_path = g("VLESS_XHTTP_PATH", "/xhttp") or "/xhttp"
        xh_uuid = g("VLESS_XHTTP_OF_UUID") or uuid_value
        if xh_host and xh_uuid:
            tag = "3-vless-xhttp-front" if platform == "android" else "2-vless-xhttp-front"
            outbounds.append(_vless_outbound(
                tag, server=xh_host, port=xh_port, uuid_value=xh_uuid,
                security="tls", protocol="xhttp", sni=xh_host, fp=fp,
                path=xh_path, host=xh_host,
            ))
    elif server and uuid_value and security.lower() == "tls":
        outbounds.append(_vless_outbound(
            "2-vless-tls", server=server, port=port, uuid_value=uuid_value,
            security="tls", protocol="tcp", sni=sni or server, fp=fp,
        ))
    # Аварийный канал: Hysteria2/AnyTLS/DNSTT/S3 из EXTRA_SINGBOX_OUTBOUNDS (JSON-массив)
    extra = g("EXTRA_SINGBOX_OUTBOUNDS")
    if extra:
        try:
            for i, ob in enumerate(json.loads(extra)):
                if isinstance(ob, dict) and ob.get("type"):
                    ob = dict(ob)
                    ob.setdefault("tag", f"9-extra-{i}")
                    outbounds.append(ob)
        except (ValueError, TypeError):
            pass
    if not outbounds:
        raise ValueError("no outbounds configured for platform " + platform)
    return outbounds


def _default_urltest_url(c) -> str:
    """URL urltest-чека: SUB_URLTEST_URL, иначе whitelisted-домен фронта, иначе gstatic."""
    explicit = str(getattr(c, "SUB_URLTEST_URL", "") or "").strip()
    if explicit:
        return explicit
    front = str(getattr(c, "VLESS_XHTTP_HOST", "") or "").strip()
    if front:
        return f"https://{front}/generate_204"
    return URLTEST_URL


def build_urltest_profile(platform: str, profile_name: str, outbounds: list[dict], *, urltest_url: str | None = None) -> str:
    """sing-box JSON с urltest-группой автовыбора и direct-маршрутом для RU."""
    if platform not in {"android", "ios"}:
        raise ValueError("platform must be 'android' or 'ios'")
    tags = [ob["tag"] for ob in outbounds]
    profile = {
        "log": {"level": "warn"},
        "outbounds": [
            {
                "type": "urltest",
                "tag": "auto-select",
                "outbounds": tags,
                "url": urltest_url or URLTEST_URL,
                "interval": URLTEST_INTERVAL,
                "tolerance": URLTEST_TOLERANCE,
            },
            *outbounds,
            {"type": "direct", "tag": "direct"},
        ],
        "route": {
            "rules": [*RU_DIRECT_RULES],
            "final": "auto-select",
            "auto_detect_interface": True,
        },
    }
    return json.dumps(profile, ensure_ascii=False, separators=(",", ":"))


def build_smart_subscription(platform: str, profile_name: str, *, cfg: dict | None = None) -> str:
    """Полная подписка: urltest-профиль под платформу."""
    import config as _c  # lazy: корневой shim -> app.core.config
    c = cfg or _c
    return build_urltest_profile(
        platform, profile_name,
        build_platform_outbounds(platform, cfg=cfg),
        urltest_url=_default_urltest_url(c),
    )


class LinkError(ValueError):
    """Невалидная openflux:// ссылка."""


def _normalize_body(body: str) -> str:
    # как в share.Decode: терпим пробелы/переносы, padding и стандартный алфавит base64
    body = "".join(body.split())
    body = body.replace("+", "-").replace("/", "_").rstrip("=")
    return body


def decode_openflux(link: str) -> dict:
    """Парсит openflux://v1/... в dict конфигурации. Бросает LinkError."""
    link = (link or "").strip()
    if not link.startswith(PREFIX):
        raise LinkError("not an openflux://v1/ link")
    body = _normalize_body(link[len(PREFIX):])
    try:
        packed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except Exception as e:
        raise LinkError(f"bad base64: {e}") from e
    try:
        raw = zlib.decompress(packed, -15)  # raw DEFLATE, как в share.Encode
    except Exception as e:
        raise LinkError(f"bad deflate payload: {e}") from e
    try:
        cfg = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise LinkError(f"bad json payload: {e}") from e
    if not isinstance(cfg, dict) or not cfg.get("transports"):
        raise LinkError("payload has no transports")
    return cfg


def encode_openflux(cfg: dict) -> str:
    """Сериализует dict обратно в openflux://v1/... (зеркало share.Encode)."""
    raw = json.dumps(cfg, separators=(",", ":")).encode()
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = comp.compress(raw) + comp.flush()
    return PREFIX + base64.urlsafe_b64encode(packed).decode().rstrip("=")


def personalize_link(base_link: str, *, name: str | None = None, doc_url: str | None = None) -> str:
    """Клонирует базовую openflux:// ссылку exit-ноды под пользователя.

    name    — метка профиля (например, tg<id>); отличается у каждого клиента.
    doc_url — если у пользователя свой документ-транспорт (Yandex), он
              подставляется в yandex-транспорт и в context ссылки. Secret
              трогать нельзя: он общий с exit-нодой (иначе exit не
              расшифрует трафик).
    """
    cfg = decode_openflux(base_link)
    if name:
        cfg["name"] = name
    if doc_url:
        for t in cfg.get("transports", []):
            if t.get("type") == "yandex":
                t["url"] = doc_url
        cfg["context"] = doc_url
    return encode_openflux(cfg)


def openflux_exit_host(cfg: dict) -> str | None:
    """host выходной ноды из direct-транспорта (поле dial), иначе None."""
    for t in cfg.get("transports", []):
        dial = (t or {}).get("dial") or ""
        if dial:
            return dial.rsplit(":", 1)[0]
    return None


def build_vless_url(
    uuid: str,
    server: str,
    port: int = 443,
    *,
    security: str = "reality",
    protocol: str = "tcp",
    sni: str = "",
    fp: str = "chrome",
    pbk: str = "",
    sid: str = "",
    flow: str = "xtls-rprx-vision",
    remark: str = "OpenFlux->VLESS",
) -> str:
    """Собирает vless:// ссылку (формат совместим с bot._build_vless_url)."""
    params = [
        "encryption=none",
        f"security={security}",
        f"type={protocol}",
    ]
    if flow:
        params.append(f"flow={flow}")
    if sni:
        params.append(f"sni={quote(sni, safe='')}")
    if fp:
        params.append(f"fp={fp}")
    if security == "reality":
        if pbk:
            params.append(f"pbk={pbk}")
        if sid:
            params.append(f"sid={sid}")
    return f"vless://{uuid}@{server}:{port}?{'&'.join(params)}#{quote(remark, safe='')}"


def openflux_to_vless(
    of_link: str,
    *,
    vless_server: str,
    vless_port: int = 443,
    uuid: str,
    pbk: str = "",
    sid: str = "",
    sni: str = "",
    fp: str = "chrome",
    flow: str = "xtls-rprx-vision",
    security: str = "reality",
    remark: str = "OpenFlux->VLESS",
    strict_host: bool = False,
) -> str:
    """Конвертирует openflux:// ссылку в vless://.

    vless_server — адрес xray-ноды (обычно та же машина, что и openflux exit).
    Если strict_host=True и в ссылке есть direct dial с другим host — LinkError.
    """
    cfg = decode_openflux(of_link)
    host = openflux_exit_host(cfg)
    if strict_host and host and host != vless_server:
        raise LinkError(f"openflux exit host {host!r} != vless server {vless_server!r}")
    return build_vless_url(
        uuid, vless_server, vless_port,
        security=security, sni=sni, fp=fp, pbk=pbk, sid=sid,
        flow=flow, remark=remark,
    )


def wdtt_to_vless(
    link: str,
    *,
    vless_server: str = "",
    vless_port: int = 443,
    uuid: str,
    pbk: str = "",
    sid: str = "",
    sni: str = "",
    fp: str = "chrome",
    flow: str = "xtls-rprx-vision",
    security: str = "reality",
    remark: str = "",
) -> str:
    """Конвертирует wdtt:// ссылку в vless:// на xray той же ноды.

    Поддерживает оба формата панели:
      универсальный  wdtt://base64({"add": host, "dtls": …, "wg": …, "pass": …, "hash": …})
      colon         wdtt://host:dtls:wg:local:pass:hash[,hash…][#имя]
    Хост для vless берётся из vless_server, иначе из поля add/host ссылки.
    uuid — персональный vless_uuid клиента из панели (обязателен).
    Пароль/hash из wdtt-ссылки в vless не переносятся — они не нужны xray.
    """
    d = decode_wdtt(link)
    host = (vless_server or "").strip() or d["host"]
    if not host:
        raise LinkError("wdtt link has no host and vless_server is empty")
    if not (uuid or "").strip():
        raise LinkError("uuid (vless_uuid клиента) is required")
    return build_vless_url(
        uuid=uuid.strip(),
        server=host,
        port=int(vless_port or 443),
        security=security,
        sni=sni,
        fp=fp,
        pbk=pbk,
        sid=sid,
        flow=flow,
        remark=remark or d.get("name") or "WDTT->VLESS",
    )


def decode_wdtt(link: str) -> dict:
    """Парсит wdtt:// ссылку (оба формата панели) в dict.

    Возвращает {'host','dtls','wg','raw','pass','hash','name'}.
    raw = DTLS+3 (прямой порт, как в wdtt-socks RawDirectPort=auto).
    """
    link = (link or "").strip()
    if not link.startswith("wdtt://"):
        raise LinkError("not a wdtt:// link")
    core, _, name = link[len("wdtt://"):].partition("#")
    # универсальный формат — base64 JSON (в base64 нет ':')
    if core and ":" not in core:
        try:
            obj = json.loads(base64.b64decode(core + "=" * (-len(core) % 4)).decode("utf-8"))
        except Exception as e:
            raise LinkError(f"bad wdtt base64/json payload: {e}") from e
        if not isinstance(obj, dict):
            raise LinkError("wdtt payload is not an object")
        host = str(obj.get("add") or obj.get("ip") or obj.get("host") or obj.get("server") or "")
        if not host:
            raise LinkError("wdtt payload has no host field (add/ip)")
        dtls = int(obj.get("dtls") or 0)
        return {
            "host": host,
            "dtls": dtls,
            "wg": int(obj.get("wg") or 0),
            "raw": int(obj.get("raw") or (dtls + 3)),
            "pass": str(obj.get("pass") or ""),
            "hash": str(obj.get("hash") or ""),
            "name": name or str(obj.get("name") or ""),
        }
    # colon-формат: host:dtls:wg[:raw]:local:pass:hash[,hash…]  (raw опционален, иначе dtls+3)
    f = core.split(":")
    if len(f) < 3 or not f[0]:
        raise LinkError("bad wdtt colon link (need host:dtls:wg:…)")
    try:
        dtls = int(f[1])
        wg = int(f[2])
    except ValueError as e:
        raise LinkError(f"bad ports in wdtt link: {e}") from e
    raw = int(f[3]) if len(f) > 3 and f[3].isdigit() else dtls + 3
    return {
        "host": f[0],
        "dtls": dtls,
        "wg": wg,
        "raw": raw,
        "pass": f[-2] if len(f) >= 6 else "",
        "hash": f[-1] if len(f) >= 6 else "",
        "name": name,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="openflux:// -> vless:// converter")
    p.add_argument("link", help="openflux://v1/... link")
    p.add_argument("--server", required=True, help="vless server (xray node)")
    p.add_argument("--port", type=int, default=443)
    p.add_argument("--uuid", required=True)
    p.add_argument("--pbk", default="", help="reality public key")
    p.add_argument("--sid", default="", help="reality short id")
    p.add_argument("--sni", default="")
    p.add_argument("--fp", default="chrome")
    p.add_argument("--flow", default="xtls-rprx-vision")
    p.add_argument("--security", default="reality")
    p.add_argument("--remark", default="OpenFlux->VLESS")
    p.add_argument("--strict-host", action="store_true")
    a = p.parse_args(argv)
    try:
        cfg = decode_openflux(a.link)
        print(json.dumps(cfg, ensure_ascii=False, indent=2), file=sys.stderr)
        print(openflux_to_vless(
            a.link, vless_server=a.server, vless_port=a.port, uuid=a.uuid,
            pbk=a.pbk, sid=a.sid, sni=a.sni, fp=a.fp, flow=a.flow,
            security=a.security, remark=a.remark, strict_host=a.strict_host,
        ))
        return 0
    except LinkError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
