"""Генератор умной подписки sing-box для /s/{token}.

Две группы:
* auto-select (urltest) — быстрый автовыбор из главных эшелонов;
* reserve-manual (selector) — ручной резерв дополнительных транспортов.

Конфиг валидируется `sing-box check` перед записью в кэш Redis (если бинарник
доступен в окружении).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import copy
import hashlib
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
from urllib.parse import parse_qs, quote, unquote, urlsplit

import redis.asyncio as redis

from app.core import config

log = logging.getLogger(__name__)

SUB_CACHE_TTL = 600
MAX_CUSTOM_DOMAINS = 20


def _wdtt_hash_pieces(value: str) -> list[str]:
    """Кусочки VK-хэша: пустые и плейсхолдер панели ``VK_HASH`` отбрасываем."""
    out: list[str] = []
    seen: set[str] = set()
    for piece in str(value or "").split(","):
        piece = piece.strip()
        if piece and piece.upper() != "VK_HASH" and piece not in seen:
            seen.add(piece)
            out.append(piece)
    return out


def _wdtt_link_body(link: str) -> tuple[str, str, str] | None:
    """Разделить ``wdtt://`` на тело, фрагмент и признак наличия ``#``."""
    text = str(link or "").strip()
    if not text.startswith("wdtt://"):
        return None
    body, sep, name = text[len("wdtt://"):].partition("#")
    body = body.strip()
    return (body, sep, name) if body else None


def _wdtt_qwdtt_query(link: str) -> dict[str, str] | None:
    """Поля ``qwdtt://config?...`` (Android-экспорт Rawline) как словарь."""
    text = str(link or "").strip()
    if not text.startswith("qwdtt://config?"):
        return None
    parsed = parse_qs(urlsplit(text).query)
    return {key: values[0] for key, values in parsed.items() if values}


def _wdtt_link_hashes(link: str) -> list[str]:
    """Реальные VK-хэши из wdtt:// ссылки (colon-формат панели или base64 JSON).

    Colon-формат встречается в двух нарезках — с raw-портом и без, — поэтому
    хэш всегда берём как последнее поле перед ``#``. Для base64 смотрим ключ
    ``hash``, для ``qwdtt://config?`` — параметр ``hashes``. Ошибки разбора
    не поднимаем: пустой список = «хэшей нет».
    """
    qwdtt = _wdtt_qwdtt_query(link)
    if qwdtt is not None:
        return _wdtt_hash_pieces(qwdtt.get("hashes") or "")
    split = _wdtt_link_body(link)
    if split is None:
        return []
    body, _sep, _name = split
    if ":" in body:
        fields = body.split(":")
        # Colon-форма: ip:dtls:wg:local:pass[:hashes]. Хеши живут только в
        # шестом поле и дальше; короткая форма (аварийная ссылка без панели)
        # оканчивается паролем, и его нельзя принимать за хеш — иначе iOS
        # решит, что WDTT готов, и выкинет все остальные каналы.
        if len(fields) < 6:
            return []
        return _wdtt_hash_pieces(fields[-1])
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4)).decode("utf-8")
        payload = json.loads(raw)
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    return _wdtt_hash_pieces(str(payload.get("hash") or ""))


def _wdtt_link_with_hashes(link: str, hashes: list[str] | str) -> str:
    """Подставить выданные VK-хэши в wdtt:// ссылку, сохранив фрагмент."""
    cleaned = (
        _wdtt_hash_pieces(",".join(hashes))
        if isinstance(hashes, (list, tuple))
        else _wdtt_hash_pieces(str(hashes))
    )
    split = _wdtt_link_body(link)
    if not cleaned or split is None:
        return link
    body, sep, name = split
    if ":" in body:
        fields = body.split(":")
        if len(fields) < 6:
            return link
        fields[-1] = ",".join(cleaned)
        out = "wdtt://" + ":".join(fields)
        return out + ("#" + name if sep else "")
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4)).decode("utf-8")
        payload = json.loads(raw)
    except Exception:
        return link
    if not isinstance(payload, dict):
        return link
    payload["hash"] = ",".join(cleaned)
    encoded = base64.b64encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    return "wdtt://" + encoded + ("#" + name if sep else "")


WDTT_FALLBACK_LOCAL_PORT = 9000


def _wdtt_windows_link(link: str) -> str:
    """Colon-форма для PWDTT: панель отдаёт local_port=0, а парсер ждёт 1..65535.

    Нулевой локальный порт PWDTT считает битой ссылкой («ссылка недействительна»),
    поэтому подставляем рабочий SOCKS-порт по умолчанию.
    """
    split = _wdtt_link_body(link)
    if split is None:
        return link
    body, sep, name = split
    if ":" not in body:
        return link
    fields = body.split(":")
    if len(fields) < 6:
        return link
    try:
        local = int(fields[3])
    except (TypeError, ValueError):
        return link
    if local > 0:
        return link
    fields[3] = str(WDTT_FALLBACK_LOCAL_PORT)
    out = "wdtt://" + ":".join(fields)
    return out + ("#" + name if sep else "")


WDTT_SERVER_NAME_MAX = 64


def wdtt_link_is_ready(link: str) -> bool:
    """В ключе есть настоящий VK-хеш (не плейсхолдер панели ``VK_HASH``).

    Пока хеша нет, любой клиент ответит «ссылка недействительна»: такую
    ссылку нельзя показывать как готовую к подключению кнопку.
    """
    return bool(_wdtt_link_hashes(link))


def wdtt_link_with_name(link: str, name: str) -> str:
    """Подписать ``wdtt://`` ссылку именем сервера (фрагмент ``#…``).

    vk-turn-proxy-ios читает фрагмент как имя сервера, который создаётся при
    импорте (``ConnectionLinkFragment``): имя процент-декодируется, чистится
    от управляющих символов и режется по 64 символам. Без фрагмента клиент
    назовёт сервер «ServerN», а в списке должно стоять наше имя.
    """
    split = _wdtt_link_body(link)
    if split is None:
        return link
    clean = " ".join(str(name or "").split())[:WDTT_SERVER_NAME_MAX].strip()
    if not clean:
        return link
    body, _sep, _old = split
    return "wdtt://" + body + "#" + quote(clean, safe="")


VKTURN_LINK_VERSION = 1
VKTURN_CALL_JOIN_BASE = "https://vk.ru/call/join/"


def wdtt_vkturnproxy_link(link: str, name: str = "") -> str:
    """Ссылка для тапа в Safari: ``vkturnproxy://import?data=<base64url>``.

    Colon-форма ``wdtt://host:56000:56001:9000:pwd:hash`` — валидная строка для
    приложения, но НЕ валидный URL: авторитет «host:56000:56001:9000:…» содержит
    нечисловой порт, и Safari отказывается переходить, показывая «адрес
    недействителен» — приложение даже не запускается. Поэтому на iPhone отдаём
    нативную ссылку приложения: хост ``import`` обычный, payload в query,
    а разбирает его ``BackupManager.parseConnectionLinkBase64``.
    """
    split = _wdtt_link_body(link)
    if split is None:
        return ""
    body, _sep, existing = split
    if ":" not in body:
        return ""
    fields = body.split(":")
    if len(fields) < 6:
        return ""
    host = fields[0].strip()
    dtls = fields[1].strip()
    password = fields[4]
    hashes = _wdtt_hash_pieces(fields[-1])
    if not host or not password or not hashes:
        return ""
    try:
        if not 0 < int(dtls) < 65536:
            return ""
    except (TypeError, ValueError):
        return ""
    server_name = " ".join(
        str(name or unquote(existing) or "").split()
    )[:WDTT_SERVER_NAME_MAX].strip()
    settings: dict[str, object] = {
        "vkLink": VKTURN_CALL_JOIN_BASE + hashes[0],
        "peerAddress": f"{host}:{dtls}",
        "useWrapA": True,
        "wrapAPassword": password,
    }
    if server_name:
        settings["serverName"] = server_name
    payload = {
        "version": VKTURN_LINK_VERSION,
        "type": "connection",
        "settings": settings,
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    data = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "vkturnproxy://import?data=" + data


def wdtt_obfs_mode() -> str:
    """Wire mask for the WDTT link: ``video`` (PT 96) or ``audio`` (PT 111)."""
    value = str(getattr(config, "WDTT_OBFS_MODE", "video") or "video").strip().lower()
    return value if value in ("audio", "video") else "video"


def wdtt_workers() -> int:
    """Parallel TURN sessions per client (real throughput knob)."""
    try:
        value = int(getattr(config, "WDTT_WORKERS", 9) or 9)
    except (TypeError, ValueError):
        value = 9
    return max(1, min(value, 108))


def _wdtt_link_parts(link: str) -> dict[str, str] | None:
    """Разложить ``wdtt://`` ссылку (colon или base64 JSON) на поля."""
    qwdtt = _wdtt_qwdtt_query(link)
    if qwdtt is not None:
        peer = str(qwdtt.get("peer") or "").strip()
        host, _sep, dtls = peer.rpartition(":")
        if not host:
            host, dtls = peer, ""
        if not host:
            return None
        dtls = dtls or "56000"
        return {
            "ip": host,
            "dtls": dtls,
            "wg": str(qwdtt.get("wg_port") or ""),
            "raw_direct": str(qwdtt.get("raw_port") or _wdtt_raw_port(dtls)),
            "local": str(qwdtt.get("socks_port") or ""),
            "pass": str(qwdtt.get("pass") or ""),
            "hash": str(qwdtt.get("hashes") or ""),
        }
    split = _wdtt_link_body(link)
    if split is None:
        return None
    body = split[0]
    if ":" in body:
        fields = body.split(":")
        if len(fields) < 5:
            return None
        dtls = fields[1].strip()
        return {
            "ip": fields[0].strip(),
            "dtls": dtls,
            "wg": fields[2].strip(),
            "raw_direct": str(_wdtt_raw_port(dtls)),
            "local": fields[3].strip(),
            "pass": unquote(fields[4].strip()),
            "hash": fields[5].strip() if len(fields) > 5 else "",
        }
    try:
        payload = json.loads(base64.b64decode(body + "=" * (-len(body) % 4)).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None

    def pick(*keys: str) -> str:
        for key in keys:
            value = payload.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    return {
        "ip": pick("ip", "add", "server"),
        "dtls": pick("dtls", "dtls_port", "server_port"),
        "wg": pick("wg_port"),
        "raw_direct": pick("raw_port", "raw"),
        "local": pick("local", "local_port", "socks_port"),
        "pass": pick("pass", "password", "id"),
        "hash": pick("hash", "hashes", "vk_hash"),
    }


WDTT_OUTBOUND_TAG = "0-wdtt"
WDTT_IOS_SOCKS_PORT = 19001


def _wdtt_outbound_from_link(link: str) -> dict | None:
    """Нативный Android-outbound ``wdttplus`` из панельной ``wdtt://`` ссылки.

    Без VK-хеша канал не поднимется (Qwdtt.privateConfig требует список
    хешей), поэтому такая ссылка не превращается в outbound. Поля
    ``wg_port``/``local_port`` панель уже кладёт в colon-форму; нули
    заменяются проверенными значениями узла.
    """
    parts = _wdtt_link_parts(link)
    if parts is None:
        return None
    host = parts["ip"]
    password = parts["pass"]
    if not host or not password:
        return None
    hashes = _wdtt_hash_pieces(parts["hash"])[:WDTT_MAX_HASHES]
    if not hashes:
        return None
    dtls = parts["dtls"] or "56000"
    try:
        wg_port = int(parts.get("wg") or 0) or 56001
    except (TypeError, ValueError):
        wg_port = 56001
    try:
        local_port = int(parts.get("local") or 0) or 9000
    except (TypeError, ValueError):
        local_port = 9000
    try:
        raw_port = int(parts.get("raw_direct") or 0) or _wdtt_raw_port(dtls)
    except (TypeError, ValueError):
        raw_port = _wdtt_raw_port(dtls)
    split = _wdtt_link_body(link)
    name = unquote(split[2]) if split and split[1] else ""
    if not name:
        name = unquote(str((_wdtt_qwdtt_query(link) or {}).get("name") or ""))
    outbound: dict[str, Any] = {
        "type": "wdttplus",
        "tag": WDTT_OUTBOUND_TAG,
        "peer": f"{host}:{dtls}",
        "wg_port": wg_port,
        "local_port": local_port,
        "raw_port": raw_port,
        "password": password,
        "hashes": ",".join(hashes),
        # VK отключил анонимный вход в звонки (9005/960): хеши сами по себе
        # больше не поднимают канал. hash_source=auto заставляет приложение
        # создавать звонки через привязанный VK-аккаунт пользователя.
        "hash_source": "auto",
        "obfs": wdtt_obfs_mode(),
        "workers": wdtt_workers(),
        "engine": "qwdtt",
        "legacy": True,
    }
    if name:
        outbound["name"] = name
    return outbound


def _wdtt_ios_socks() -> dict:
    """Libbox не знает ``wdttplus``: iOS ходит на loopback-движок приложения."""
    return {
        "type": "socks",
        "tag": "1-wdtt",
        "server": "127.0.0.1",
        "server_port": WDTT_IOS_SOCKS_PORT,
        "version": "5",
    }


def _wdtt_link_as_json(link: str, extra: dict[str, Any] | None = None) -> str:
    """Перевести ссылку в base64-JSON форму и добавить поля (obfs, workers)."""
    parts = _wdtt_link_parts(link)
    if parts is None:
        return link
    payload: dict[str, Any] = {
        "ip": parts["ip"],
        "dtls": parts["dtls"],
        "raw": parts["wg"],
        "pass": parts["pass"],
        "hash": parts["hash"],
    }
    for key, value in (extra or {}).items():
        if value not in (None, ""):
            payload[key] = value
    encoded = base64.b64encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    split = _wdtt_link_body(link)
    name = split[2] if split and split[1] else ""
    return "wdtt://" + encoded + ("#" + name if name else "")


# Qwdtt.MAX_HASHES в Rawline: больше шести хешей приложение отвергает.
WDTT_MAX_HASHES = 6


def _wdtt_raw_port(dtls: str) -> int:
    """RAW-порт узла: ``raw_direct_port`` = DTLS+3 (56000 → 56003)."""
    try:
        configured = int(getattr(config, "WDTT_RAW_PORT", 0) or 0)
    except (TypeError, ValueError):
        configured = 0
    if configured > 0:
        return configured
    try:
        return int(dtls) + 3
    except (TypeError, ValueError):
        return 56003


def _wdtt_qwdtt_link(link: str, obfs: str, workers: int) -> str:
    """Android-импорт: ``qwdtt://config?...`` в формате экспорта Rawline.

    Rawline читает ``obfs``/``workers`` только из query-формы; colon-форма
    ``wdtt://`` их не несёт. ``mode=raw`` — проверенный на узле путь:
    DTLS на 56000 плюс RAW на ``raw_direct_port`` (DTLS+3).
    """
    parts = _wdtt_link_parts(link)
    if parts is None or not parts["ip"] or not parts["pass"]:
        return link
    split = _wdtt_link_body(link)
    name = unquote(split[2]) if split and split[1] else ""
    dtls = parts["dtls"] or "56000"
    hashes = _wdtt_hash_pieces(parts["hash"])[:WDTT_MAX_HASHES]
    query = [
        ("peer", f"{parts['ip']}:{dtls}"),
        ("pass", parts["pass"]),
        ("hashes", ",".join(hashes)),
        ("hash_source", "auto"),
        ("mode", "raw"),
        ("raw_port", str(_wdtt_raw_port(dtls))),
        ("workers", str(max(9, min(int(workers), 108)))),
        ("obfs", obfs),
        ("go_dns", "yandex"),
        ("vk_anon_path", "vkcalls"),
        ("captcha_mode", "auto"),
        ("turn_tcp", "1"),
    ]
    if name:
        query.append(("name", name))
    body = "&".join(f"{key}={quote(str(value), safe='')}" for key, value in query)
    return "qwdtt://config?" + body


def wdtt_link_for_platform(link: str, platform: str) -> str:
    """Преобразовать панельную ссылку под клиент платформы."""
    if not str(link or "").startswith("wdtt://"):
        return link
    obfs = wdtt_obfs_mode()
    workers = wdtt_workers()
    if platform == "android":
        # Без хешей qWDTT не собирается (privateConfig требует VK-хеши),
        # поэтому оставляем рабочую colon-ссылку как есть.
        parts = _wdtt_link_parts(link)
        if not parts or not parts["hash"]:
            return link
        return _wdtt_qwdtt_link(link, obfs, workers)
    if platform == "ios":
        # vk-turn-proxy-ios (anton48) принимает wdtt:// только как шесть
        # colon-полей: ip:dtls:wg:local:pass:hashes. base64-JSON он отвергает
        # как «Connection Link Invalid». Наш ios_client понимает обе формы.
        return _wdtt_windows_link(link)
    return _wdtt_link_as_json(link, {"obfs": obfs, "workers": workers})


def wdtt_ios_engine_link(link: str) -> str:
    """base64-JSON для ``X-WDTT-Link`` — форма, которую читает ios_client.

    Ручной ключ на странице отдаётся colon-формой (её требует vk-turn-proxy-ios),
    а собственный движок берёт obfs/workers только из JSON, поэтому заголовок
    подписки остаётся JSON-формой.
    """
    if not str(link or "").startswith("wdtt://"):
        return link
    return _wdtt_link_as_json(link, {"obfs": wdtt_obfs_mode(), "workers": wdtt_workers()})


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

# Types a stock sing-box understands. Anything else (native app transports such
# as wdttplus, trusttunnel, s3bypass, aivpn) is pruned only for the
# `sing-box check` pass; the shipped profile keeps every outbound.
STOCK_OUTBOUND_TYPES = {
    "direct", "block", "socks", "http", "shadowsocks", "vmess", "trojan",
    "vless", "hysteria", "hysteria2", "tuic", "wireguard", "anytls", "ssh",
    "tor", "tailscale", "selector", "urltest",
}

# V2Ray/Xray transports stock sing-box knows. Custom transports (`xhttp`,
# `s3`, `s3bypass`, ...) are dropped only for the `sing-box check` pass; the
# shipped profile still carries them for the app engine.
STOCK_TRANSPORT_TYPES = {"http", "ws", "quic", "grpc", "httpupgrade"}

ANDROID_PATTERNS = [r"KOGateway", r"Rawline", r"Android", r"OkHttp"]
# Сильные маркеры Apple проверяются первыми: "RawlineIOS" содержит "Rawline",
# а десктопный sing-box при этом обязан остаться Windows.
IOS_STRONG_PATTERNS = [r"iPhone", r"iPad", r"iOS", r"Darwin", r"Happ"]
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

# Приложения, которые не работают под включённым VPN: банки ищут VPN-транспорт,
# маркетплейсы и MAX режут доступ по нему. Их трафик идёт мимо туннеля.
# Пакеты подтверждены по RuStore; лишний/неизвестный пакет безвреден —
# Android просто не найдёт его при установке VPN.
ANDROID_VPN_BYPASS_PACKAGES = [
    # маркетплейсы
    "ru.ozon.app.android",
    "com.wildberries.ru",
    "ru.wildberries.bank",
    "com.avito.android",
    "ru.yandex.market",
    # MAX (VK)
    "ru.oneme.app",
    # Госуслуги: в RuStore пакет ru.rostel, в Google Play — ru.gosuslugi.gosuslugi
    "ru.rostel",
    "ru.gosuslugi.gosuslugi",
    # банки
    "ru.sberbankmobile",
    "com.idamob.tinkoff.android",
    "ru.alfabank.mobile.android",
    "ru.vtb24.mobilebanking.android",
    "ru.raiffeisennews",
    "ru.mtsbank.mobile",
    "mtsit.com.finservice",
    "ru.gazprombank.android.mobilebank.app",
    "ru.gazprombank.android.mobilebank",
    "ru.pochta.bank",
    "halva.bank.online",
    "ru.sovcombank.mobile",
    "ru.rshb.dbo",
    "ru.otpbank.mobile",
    "ru.rosbank.android",
    "ru.openbank.mobile",
]


def detect_platform(user_agent: str | None) -> str:
    ua = (user_agent or "").lower()
    # K.O. Gateway говорит с панелями на диалекте Happ: `Happ/3.0 KOGateway/…
    # (Android)`. Префикс совместимости не должен превращать наше приложение в
    # iOS-клиент — иначе вместо wdttplus/AIVPN приходит loopback-профиль.
    if "kogateway" in ua or "rawline" in ua:
        ua = re.sub(r"happ/[\d.]+", " ", ua)
        if re.search(r"windows|win64|wow64", ua):
            return "windows"
        if re.search(r"iphone|ipad|ios|darwin", ua):
            return "ios"
        return "android"
    for pattern in IOS_STRONG_PATTERNS:
        if re.search(pattern, ua, re.IGNORECASE):
            return "ios"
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


def android_vpn_bypass_packages(cfg: Any = None) -> list[str]:
    """Пакеты, которые приложение выводит из туннеля (per-app-proxy bypass).

    Список приходит в подписке HTTP-заголовками `per-app-proxy-mode: bypass` и
    `per-app-proxy-list`; клиент применяет его к VpnService и выключает эти
    приложения из туннеля. ANDROID_VPN_BYPASS дополняет базовый список без
    пересборки APK.
    """
    extra = str(_cfg_get(cfg, "ANDROID_VPN_BYPASS", "") or "").strip()
    if not extra:
        return list(ANDROID_VPN_BYPASS_PACKAGES)
    added = [item.strip() for item in extra.replace(";", ",").split(",") if item.strip()]
    return list(dict.fromkeys(list(ANDROID_VPN_BYPASS_PACKAGES) + added))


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


def _bs_entry_outbound(cfg: Any, personal_uuid: str = "") -> dict | None:
    """Мобильный вход из белых списков: VLESS+Reality на RU-ноде.

    Нода сама отправляет RU-домены напрямую и льёт остальное в NL через
    WireGuard, поэтому клиенту достаточно одного outbound. В auto-select он
    идёт первым: под БС прямой NL-узел всё равно недоступен, urltest выберет
    этот вход, а вне БС может выбрать более быстрый прямой маршрут.

    ``personal_uuid`` — личный UUID клиента (customers.vless_uuid). Пока его
    нет, используется общий BS_ENTRY_UUID для обратной совместимости.
    """
    if not _cfg_get(cfg, "BS_ENTRY_ENABLED", False):
        return None
    host = str(_cfg_get(cfg, "BS_ENTRY_HOST", "")).strip()
    uuid_value = (personal_uuid or str(_cfg_get(cfg, "BS_ENTRY_UUID", ""))).strip()
    public_key = str(_cfg_get(cfg, "BS_ENTRY_PUBLIC_KEY", "")).strip()
    if not host or not uuid_value or not public_key:
        return None
    return {
        "type": "vless",
        "tag": "0-bs-entry",
        "server": host,
        "server_port": int(_cfg_get(cfg, "BS_ENTRY_PORT", 443) or 443),
        "uuid": uuid_value,
        "flow": _cfg_get(cfg, "BS_ENTRY_FLOW", "xtls-rprx-vision"),
        "packet_encoding": "xudp",
        "tcp_keep_alive": "15s",
        "tcp_keep_alive_interval": "5s",
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": _cfg_get(cfg, "BS_ENTRY_SNI", "ya.ru"),
            "utls": {
                "enabled": True,
                "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized"),
            },
            "reality": {
                "enabled": True,
                "public_key": public_key,
                "short_id": str(_cfg_get(cfg, "BS_ENTRY_SHORT_ID", "")).strip(),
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


def _ru_exit_outbound(cfg: Any, personal_uuid: str = "") -> dict | None:
    """Отдельная локация «Россия»: VLESS+Reality на ноде с RU-IP.

    В auto-select не попадает — только ручной выбор и маршрут российских
    доменов, чтобы весь трафик не уходил в РФ. ``personal_uuid`` заменяет
    общий RU_EXIT_UUID, когда воркер уже синхронизирует личные UUID.
    """
    if not _cfg_get(cfg, "RU_EXIT_ENABLED", False):
        return None
    host = str(_cfg_get(cfg, "RU_EXIT_HOST", "")).strip()
    uuid_value = (personal_uuid or str(_cfg_get(cfg, "RU_EXIT_UUID", ""))).strip()
    public_key = str(_cfg_get(cfg, "RU_EXIT_PUBLIC_KEY", "")).strip()
    if not host or not uuid_value or not public_key:
        return None
    return {
        "type": "vless",
        "tag": "4-ru-exit",
        "server": host,
        "server_port": int(_cfg_get(cfg, "RU_EXIT_PORT", 443) or 443),
        "uuid": uuid_value,
        "flow": _cfg_get(cfg, "RU_EXIT_FLOW", "xtls-rprx-vision"),
        "packet_encoding": "xudp",
        "tcp_keep_alive": "15s",
        "tcp_keep_alive_interval": "5s",
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": _cfg_get(cfg, "RU_EXIT_SNI", "ya.ru"),
            "utls": {"enabled": True, "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized")},
            "reality": {
                "enabled": True,
                "public_key": public_key,
                "short_id": str(_cfg_get(cfg, "RU_EXIT_SHORT_ID", "")).strip(),
            },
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


def _vless_ws_front(tag: str, cfg: Any, uuid: str | None = None) -> dict:
    """VLESS+WebSocket через веб-узел (156), а не через IP ноды.

    IP ноды 78.17.16.23 у части операторов закрыт целиком: не работает ни
    Reality на 444, ни XHTTP на 443, ни MRTT/WDTT по UDP. Домен подписки
    живёт на веб-узле, поэтому WS-вход через него остаётся единственной
    рабочей дверью: sing-box умеет `ws` из коробки, в отличие от Xray XHTTP.
    """
    host = str(_cfg_get(cfg, "VLESS_XHTTP_HOST") or _cfg_get(cfg, "VLESS_SERVER") or "").strip()
    return {
        "type": "vless",
        "tag": tag,
        "server": host,
        "server_port": int(_cfg_get(cfg, "VLESS_XHTTP_PORT", 443) or 443),
        "uuid": uuid or _cfg_get(cfg, "VLESS_UUID"),
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": host,
            "utls": {
                "enabled": True,
                "fingerprint": _cfg_get(cfg, "VLESS_FINGERPRINT", "randomized"),
            },
        },
        "transport": {
            "type": "ws",
            "path": _cfg_get(cfg, "VLESS_WS_PATH", "/ws"),
            "headers": {"Host": host},
            "max_early_data": 2048,
            "early_data_header_name": "Sec-WebSocket-Protocol",
        },
    }


def _vless_ws(tag: str, cfg: Any) -> dict | None:
    host = _cfg_get(cfg, "VLESS_HOST", "")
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


def _aivpn_mask_list(cfg: Any) -> list[str]:
    """Маски для outbound `aivpn`, отфильтрованные по списку клиента.

    `Aivpn.MASKS` в RawlineCore.aar — единственный источник истины:
    неизвестная маска делает профиль невалидным (`Aivpn.valid()`), поэтому
    мусор из env не попадает в подписку.
    """
    from app.services.aivpn import AIVPN_CLIENT_MASKS, AIVPN_DEFAULT_MASKS

    raw = _cfg_get(cfg, "AIVPN_MASKS", "")
    if isinstance(raw, (list, tuple)):
        values = [str(item).strip() for item in raw]
    else:
        values = [item.strip() for item in str(raw or "").split(",")]
    values = [item for item in values if item]
    if not values:
        values = list(AIVPN_DEFAULT_MASKS)
    allowed = set(AIVPN_CLIENT_MASKS)
    masks: list[str] = []
    for item in values:
        if item in allowed and item not in masks:
            masks.append(item)
    return masks or ["auto"]


def _aivpn_outbounds(cfg: Any, link: str) -> list[dict]:
    """AIVPN-ключ в том виде, в котором его ждёт `Aivpn.parseFromJson`.

    Один ключ, несколько профилей: `auto` отдаёт выбор серверу, а
    фиксированные маски (`webrtc_yandex_telemost_v1`, `telegram_calls_v1`)
    дают запасной путь, когда DPI прижал конкретный шаблон.
    """
    link = (link or "").strip()
    if not link:
        return []
    from app.services.aivpn import is_valid_aivpn_uri

    if not is_valid_aivpn_uri(link):
        return []
    outbounds: list[dict] = []
    for index, mask in enumerate(_aivpn_mask_list(cfg)):
        outbounds.append(
            {
                "type": "aivpn",
                "tag": "r-aivpn" if index == 0 else f"r-aivpn-{index + 1}",
                "key": link,
                "mask": mask,
                "name": "AIVPN" if mask == "auto" else f"AIVPN {mask}",
            }
        )
    return outbounds


def _port_or(value: str, fallback: int) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return port if 1 <= port <= 65535 else fallback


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


MRTT_MAX_WORKERS = 100


def mrtt_workers(cfg: Any) -> int:
    """Параллельные TURN-воркеры MRTT в подписке (Rawline: 1..100)."""
    try:
        value = int(_cfg_get(cfg, "MRTT_WORKERS", MRTT_MAX_WORKERS))
    except (TypeError, ValueError):
        value = MRTT_MAX_WORKERS
    return max(1, min(value, MRTT_MAX_WORKERS))


def _mrtt_outbound(cfg: Any) -> dict | None:
    """MRTT — туннель через TURN-серверы звонков VK и MAX (github.com/ttrroyy/MRTT).

    Нативный тип ``mrtt`` для RawlineCore (Android). Stock sing-box не знает
    такого типа, поэтому outbound вырезается только на этапе ``sing-box check``;
    клиентское приложение читает его как профиль MRTT.

    Ссылка ``mrtt://host:port:password`` — параметры подключения к серверу.
    Если MRTT_LINK_PREFIX задан, используется он вместо ``mrtt://``.

    Без серверного TURN-доступа профиль не отдаётся: клиент MRTT к аккаунту
    VK/MAX привязан не будет, а профиль без ``turn_account`` падает при старте
    (``MRTT stopped before becoming ready``). Доступ к TURN-серверу идёт через
    ``MRTT_SERVER_ACCESS`` — JSON вида ``{"pin":"sha256/…","dns":"…","dk":"…"}``,
    который выдаётся mrtt-server с ``-turn-bindings``.
    """
    if not _cfg_get(cfg, "MRTT_ENABLED", False):
        return None
    server_access = str(_cfg_get(cfg, "MRTT_SERVER_ACCESS", "")).strip()
    server_access_json = None
    if server_access:
        try:
            server_access_json = json.loads(server_access)
        except (TypeError, ValueError):
            server_access_json = None
        if not isinstance(server_access_json, dict):
            log.warning("mrtt: MRTT_SERVER_ACCESS не JSON-объект — профиль пропущен")
            return None
        if not str(server_access_json.get("pin", "")).startswith("sha256/"):
            log.warning("mrtt: в MRTT_SERVER_ACCESS нет отпечатка сервера — профиль пропущен")
            return None
        if bool(str(server_access_json.get("dns", "")).strip()) != bool(
            str(server_access_json.get("dk", "")).strip()
        ):
            log.warning("mrtt: в MRTT_SERVER_ACCESS dns и dk заданы не вместе — профиль пропущен")
            return None
    client_account = bool(_cfg_get(cfg, "MRTT_CLIENT_ACCOUNT", False))
    if server_access_json is None:
        # Без серверного доступа клиент потребует привязанный VK/MAX-аккаунт
        # на устройстве и обрушит туннель, если его нет. Отдаём такой профиль
        # только когда оператор явно включил режим собственного аккаунта.
        if not client_account:
            log.info("mrtt: MRTT_SERVER_ACCESS не задан — профиль не отдаётся")
            return None
        log.info("mrtt: профиль в режиме аккаунта устройства (MRTT_CLIENT_ACCOUNT)")
    listen = str(_cfg_get(cfg, "MRTT_LISTEN", "0.0.0.0:56000")).strip()
    _, _, port = listen.rpartition(":")
    try:
        port = int(port or 56000)
    except ValueError:
        port = 56000
    password = str(_cfg_get(cfg, "MRTT_PASSWORD", "")).strip()
    if not listen or port < 1 or port > 65535:
        return None
    prefix = str(_cfg_get(cfg, "MRTT_LINK_PREFIX", "mrtt://")).strip()
    public_host = str(_cfg_get(cfg, "MRTT_PUBLIC_HOST", "")).strip()
    server = public_host or listen.rsplit(":", 1)[0]
    # 0.0.0.0 не валиден для клиента — без публичного хоста MRTT не отдаётся.
    if not server or server == "0.0.0.0":
        return None
    link = f"{prefix}{server}:{port}" + (f":{password}" if password else "")
    outbound = {
        "type": "mrtt",
        "tag": "0-mrtt",
        "name": "MRTT (VK/MAX TURN)",
        "server": server,
        "server_port": port,
        "link": link,
        "password": password,
        "provider": str((server_access_json or {}).get("provider") or "vk"),
        "workers": mrtt_workers(cfg),
        "connect_timeout": "2s",
    }
    if server_access_json:
        outbound["server_access"] = json.dumps(
            server_access_json, ensure_ascii=False, separators=(",", ":")
        )
    return outbound


MIERU_TRANSPORTS = ("TCP", "UDP")
MIERU_MULTIPLEXING_VALUES = {
    "",
    "MULTIPLEXING_OFF",
    "MULTIPLEXING_LOW",
    "MULTIPLEXING_MIDDLE",
    "MULTIPLEXING_HIGH",
    "MULTIPLEXING_DEFAULT",
}


def _mieru_port_ranges(raw: str) -> list[str]:
    """Нормализовать порты Mieru в диапазоны ``N-M`` для ``server_ports`` Rawline.

    Клиент Rawline разбирает ``server_ports`` через Sscanf("%d-%d"): одиночный
    порт обязан быть записан как ``N-N``. Некорректные элементы пропускаются
    с предупреждением, чтобы не сломать импорт всего профиля.
    """
    ranges: list[str] = []
    for part in str(raw or "").replace(";", ",").split(","):
        item = part.strip()
        if not item:
            continue
        bits = item.split("-", 1)
        try:
            begin = int(bits[0].strip())
            end = int(bits[-1].strip()) if len(bits) > 1 else begin
        except ValueError:
            log.warning("mieru: некорректный порт/диапазон %r — пропущен", item)
            continue
        if begin < 1 or end > 65535 or begin > end:
            log.warning("mieru: порт/диапазон %r вне 1..65535 — пропущен", item)
            continue
        normalized = f"{begin}-{end}"
        if normalized not in ranges:
            ranges.append(normalized)
    return ranges


def _mieru_traffic_pattern(raw: str) -> str:
    """Привести ``traffic_pattern`` к padded standard base64 (как ждёт Rawline)."""
    value = str(raw or "").strip()
    if not value:
        return ""
    padded = value + "=" * (-len(value) % 4)
    try:
        base64.b64decode(padded, validate=True)
    except (ValueError, binascii.Error):
        log.warning("mieru: MIERU_TRAFFIC_PATTERN не является base64 — поле пропущено")
        return ""
    return padded


def _mieru_outbound(cfg: Any) -> dict | None:
    """Mieru — прокси через сервер mita (github.com/enfein/mieru).

    Нативный outbound ``mieru`` для RawlineCore (Android). Stock sing-box не
    знает этого типа, поэтому outbound вырезается только на этапе
    ``sing-box check``; клиент читает его как профиль Mieru.

    Поля соответствуют Mieru.kt: ``transport`` (TCP/UDP), ``username`` и
    ``password`` обязательны, ``server_ports`` — массив диапазонов ``N-M``,
    ``multiplexing`` и ``traffic_pattern`` (padded base64) необязательны.
    """
    if not _cfg_get(cfg, "MIERU_ENABLED", False):
        return None
    host = str(_cfg_get(cfg, "MIERU_PUBLIC_HOST", "") or "").strip()
    if not host or any(ch.isspace() for ch in host) or host in ("0.0.0.0", "::", "[::]"):
        log.info("mieru: MIERU_PUBLIC_HOST не задан или невалиден — профиль не отдаётся")
        return None
    try:
        port = int(_cfg_get(cfg, "MIERU_PORT", 29100))
    except (TypeError, ValueError):
        port = 0
    if port < 1 or port > 65535:
        log.warning("mieru: MIERU_PORT вне 1..65535 — профиль не отдаётся")
        return None
    username = str(_cfg_get(cfg, "MIERU_USERNAME", "") or "").strip()
    password = str(_cfg_get(cfg, "MIERU_PASSWORD", "") or "").strip()
    if not username or not password:
        log.info("mieru: MIERU_USERNAME/MIERU_PASSWORD не заданы — профиль не отдаётся")
        return None
    transport = str(_cfg_get(cfg, "MIERU_TRANSPORT", "TCP") or "TCP").strip().upper()
    if transport not in MIERU_TRANSPORTS:
        log.warning("mieru: MIERU_TRANSPORT=%r не TCP/UDP — профиль не отдаётся", transport)
        return None
    outbound: dict[str, Any] = {
        "type": "mieru",
        "tag": "0-mieru",
        "name": "Mieru",
        "server": host,
        "server_port": port,
        "transport": transport,
        "username": username,
        "password": password,
    }
    server_ports = _mieru_port_ranges(str(_cfg_get(cfg, "MIERU_PORTS", "") or ""))
    if server_ports:
        outbound["server_ports"] = server_ports
    multiplexing = str(_cfg_get(cfg, "MIERU_MULTIPLEXING", "") or "").strip().upper()
    if multiplexing not in MIERU_MULTIPLEXING_VALUES:
        log.warning("mieru: неизвестный MIERU_MULTIPLEXING=%r — поле пропущено", multiplexing)
        multiplexing = ""
    if multiplexing:
        outbound["multiplexing"] = multiplexing
    pattern = _mieru_traffic_pattern(str(_cfg_get(cfg, "MIERU_TRAFFIC_PATTERN", "") or ""))
    if pattern:
        outbound["traffic_pattern"] = pattern
    return outbound


def _call_bridge_ios_socks_outbound(cfg: Any) -> dict | None:
    """Локальный SOCKS5-прокси для iOS-клиента whitelist-bypass-proxy.ipa.

    Поднимается на iPhone без прав Network Extension и слушает
    127.0.0.1:1080. sing-box для iOS отправляет в него трафик через
    резервный outbound CallBridge_iOS_SOCKS.
    """
    if not _cfg_get(cfg, "WB_BRIDGE_ENABLED", True) and not _cfg_get(
        cfg, "TELEMOST_BRIDGE_ENABLED", True
    ):
        return None
    return {
        "type": "socks",
        "tag": "CallBridge_iOS_SOCKS",
        "server": "127.0.0.1",
        "server_port": 1080,
        "version": "5",
    }


def _call_bridge_socks_uri(cfg: Any) -> str | None:
    """Готовый socks:// URI для iOS-кнопки «Подключить через звонок».

    whitelist-bypass-proxy.ipa принимает эту ссылку и поднимает локальный
    прокси, через который sing-box ходит в интернет по вызову Телемост /
    WB Stream / VK Call.
    """
    if not _cfg_get(cfg, "WB_BRIDGE_ENABLED", True) and not _cfg_get(
        cfg, "TELEMOST_BRIDGE_ENABLED", True
    ):
        return None
    return "socks://127.0.0.1:1080#CallBridge_Telemost_WB"


def _cdn_outbound(cfg: Any) -> dict | None:
    """VLESS WS через российский CDN (EdgeCenter/Gcore).

    CDN-домен входит в белые списки операторов, поэтому маршрут идёт первым.
    TLS терминирует балансировщик CDN, до NL-ноды доходит чистый WS.
    `tls.fragment` выключен: балансировщик отклоняет фрагментированный
    ClientHello. Multiplex здесь не нужен — один WS-канал на соединение.
    """
    host = str(_cfg_get(cfg, "CDN_HOST", "")).strip()
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    host = host.rstrip("/")
    uuid_value = str(_cfg_get(cfg, "VLESS_UUID", "")).strip()
    if not host or not uuid_value:
        return None
    path = str(_cfg_get(cfg, "CDN_WS_PATH", "/cdn-stream-v1")).strip() or "/cdn-stream-v1"
    return {
        "type": "vless",
        "tag": "0-ru-cdn",
        "server": host,
        "server_port": 443,
        "uuid": uuid_value,
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": host,
            "utls": {"enabled": True, "fingerprint": "chrome"},
        },
        "transport": {
            "type": "ws",
            "path": path,
            "headers": {"Host": host},
            "max_early_data": 2048,
            "early_data_header_name": "Sec-WebSocket-Protocol",
        },
    }


def _cdn_xhttp_extra(cfg: Any, host: str, path: str) -> dict:
    """XHTTP extra shared by the client outbound and the node Xray inbound."""
    session_key = str(_cfg_get(cfg, "CDN_XHTTP_SESSION_KEY", "") or "sk").strip() or "sk"
    seq_key = str(_cfg_get(cfg, "CDN_XHTTP_SEQ_KEY", "") or "sq").strip() or "sq"
    pad_key = str(_cfg_get(cfg, "CDN_XHTTP_PAD_KEY", "") or "pk").strip() or "pk"
    pad_header = (
        str(_cfg_get(cfg, "CDN_XHTTP_PAD_HEADER", "") or "X-Client-Pad").strip()
        or "X-Client-Pad"
    )
    cookie = str(_cfg_get(cfg, "CDN_XHTTP_COOKIE", "") or "").strip()
    max_concurrency = (
        str(_cfg_get(cfg, "CDN_XHTTP_MAX_CONCURRENCY", "") or "8-16").strip() or "8-16"
    )
    headers = {
        "Origin": f"https://{host}",
        "Referer": f"https://{host}/",
        "User-Agent": "Mozilla/5.0",
    }
    if cookie:
        headers["Cookie"] = cookie
    return {
        "mode": "packet-up",
        "path": path,
        "xmux": {"maxConcurrency": max_concurrency, "maxConnections": 0},
        "seqKey": seq_key,
        "seqPlacement": "query",
        "sessionKey": session_key,
        "sessionPlacement": "query",
        "sessionIDKey": session_key,
        "sessionIDPlacement": "query",
        "sessionIDLength": "16-32",
        "sessionIDTable": "Base62",
        "xPaddingKey": pad_key,
        "xPaddingHeader": pad_header,
        "xPaddingMethod": "tokenish",
        "xPaddingPlacement": "header",
        "xPaddingBytes": "50-150",
        "xPaddingObfsMode": True,
        "uplinkHTTPMethod": "POST",
        "uplinkDataPlacement": "body",
        "downloadHTTPMethod": "GET",
        "noSSEHeader": True,
        "noGRPCHeader": True,
        "scMaxBufferedPosts": 100,
        "scMaxEachPostBytes": 3000000,
        "scMinPostsIntervalMs": "5-10",
        "serverMaxHeaderBytes": 32768,
        "headers": headers,
    }


def _cdn_xhttp_outbound(cfg: Any) -> dict | None:
    """VLESS + XHTTP (mode: packet-up) через российский CDN для Android.

    1-й приоритет при белых списках: CDN-домен в белом списке оператора,
    TLS терминируется балансировщиком, до NL-ноды доходит чистый XHTTP.
    Multiplex и tls.fragment отключены — балансировщик рвёт фрагментированный
    ClientHello и multiplex с HTTP/2 конфликтует.
    """
    if not _cfg_get(cfg, "CDN_XHTTP_ENABLED", False):
        return None
    host = (
        str(_cfg_get(cfg, "CDN_XHTTP_HOST", "") or "").strip()
        or str(_cfg_get(cfg, "CDN_HOST", "") or "").strip()
    )
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    host = host.rstrip("/")
    uuid_value = str(_cfg_get(cfg, "VLESS_UUID", "")).strip()
    if not host or not uuid_value:
        return None
    path = (
        str(_cfg_get(cfg, "CDN_XHTTP_PATH", "/cdn-xhttp-v1.json")).strip()
        or "/cdn-xhttp-v1.json"
    )
    xray_outbound = {
        "protocol": "vless",
        "settings": {
            "vnext": [
                {
                    "address": host,
                    "port": 443,
                    "users": [
                        {
                            "id": uuid_value,
                            "encryption": "none",
                            "flow": "",
                        }
                    ],
                }
            ]
        },
        "streamSettings": {
            "network": "xhttp",
            "security": "tls",
            "tlsSettings": {
                "serverName": host,
                "alpn": ["h2", "http/1.1"],
                "fingerprint": "chrome",
            },
            "xhttpSettings": {
                "path": path,
                "host": host,
                "mode": "packet-up",
                "extra": _cdn_xhttp_extra(cfg, host, path),
            },
        },
    }
    # Android-клиент хранит Xray-исходящие как custom/xrayoutbound: stock
    # sing-box не умеет XHTTP и extra, а Xray-ядро клиента поднимает outbound
    # как есть. Имя профиля совпадает с тегом в auto-select.
    return {
        "type": "custom",
        "tag": "0-ru-cdn-fast",
        "name": "0-ru-cdn-fast",
        "subtype": "xrayoutbound",
        "config": json.dumps(xray_outbound, ensure_ascii=False, separators=(",", ":")),
    }


def _yc_serverless_outbound(cfg: Any) -> dict | None:
    """VLESS XHTTP через Yandex Serverless Container (вход из белых списков).

    TLS заканчивается на балансировщике Яндекса, поэтому клиент идёт по TLS
    с SNI домена контейнера. Reality, fragment и multiplex здесь запрещены:
    фрагментация ломает HTTP/2 на балансировщике, а reality уже отработала
    на стороне NL-ноды. Транспорт — XHTTP packet-up, как у контейнера Xray.
    """
    host = str(_cfg_get(cfg, "YC_SERVERLESS_HOST", "")).strip()
    if host.startswith(("http://", "https://")):
        host = urlsplit(host).hostname or ""
    host = host.rstrip("/")
    uuid_value = str(_cfg_get(cfg, "YC_SERVERLESS_UUID", "")).strip()
    if not host or not uuid_value:
        return None
    path = str(_cfg_get(cfg, "YC_SERVERLESS_PATH", "/api/v1/stream")).strip() or "/api/v1/stream"
    return {
        "type": "vless",
        "tag": "0-yc-serverless",
        "server": host,
        "server_port": 443,
        "uuid": uuid_value,
        "connect_timeout": "2s",
        "tls": {
            "enabled": True,
            "server_name": host,
            "utls": {"enabled": True, "fingerprint": "chrome"},
        },
        "transport": {
            "type": "xhttp",
            "path": path,
            "mode": "packet-up",
        },
    }


S3_IOS_SOCKS_HOST = "127.0.0.1"
S3_IOS_SOCKS_PORT = 19002


def _s3_storage(cfg: Any) -> dict | None:
    """storage-блок fedarisha: общий для Android- и iOS-движков.

    Клиент пишет сессии в ``<prefix><user>/sessions/<id>/``. На приёмнике
    ``storage.prefix`` обязан совпадать с корнем ``S3_PREFIX``, а
    ``clients[].id`` — с ``S3_USER_ID``: в multi-user режиме fedarisha
    берёт первый сегмент пути как префикс пользователя.
    """
    if not _cfg_get(cfg, "S3_BYPASS_ENABLED", False):
        return None
    endpoint = str(_cfg_get(cfg, "S3_ENDPOINT", "") or "").strip().rstrip("/")
    if any(ch.isspace() for ch in endpoint):
        return None
    if endpoint and "://" not in endpoint:
        endpoint = f"https://{endpoint}"
    parsed = urlsplit(endpoint) if endpoint else None
    if parsed is None or parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if "." not in parsed.hostname and parsed.hostname != "localhost":
        return None
    bucket = str(_cfg_get(cfg, "S3_BUCKET", "") or "").strip()
    access_key = str(_cfg_get(cfg, "S3_ACCESS_KEY", "") or "").strip()
    secret_key = str(_cfg_get(cfg, "S3_SECRET_KEY", "") or "").strip()
    if not bucket or not access_key or not secret_key:
        return None
    region = str(_cfg_get(cfg, "S3_REGION", "ru-1") or "ru-1").strip() or "ru-1"
    # Пустой S3_PREFIX — законное значение (корень бакета), поэтому здесь
    # getattr, а не _cfg_get: тот подставляет default на пустую строку.
    root = str(getattr(cfg, "S3_PREFIX", "wdtt/") or "").strip().strip("/")
    user_id = str(getattr(cfg, "S3_USER_ID", "main") or "main").strip().strip("/")
    prefix = "/".join(part for part in (root, user_id) if part)
    sessions_dir = str(
        getattr(cfg, "S3_SESSIONS_DIR", "sessions") or "sessions"
    ).strip().strip("/") or "sessions"
    return {
        "type": "s3",
        "endpoint": endpoint,
        "region": region,
        "bucket": bucket,
        "prefix": f"{prefix}/" if prefix else "",
        "sessionsDir": sessions_dir,
        "accessKey": access_key,
        "secretKey": secret_key,
    }


def _s3_poll_ms(cfg: Any) -> int:
    try:
        value = int(_cfg_get(cfg, "S3_POLL_INTERVAL_MS", 150) or 150)
    except (TypeError, ValueError):
        value = 150
    return max(50, value)


def _s3_bypass_outbound(cfg: Any) -> dict | None:
    """Android: нативный outbound RawlineCore ``s3bypass``.

    Rawline разбирает его как обычный outbound профиля и передаёт storage в
    свой native carrier (``libs3bypass.so``). Ключи остаются в профиле, но
    никогда не логируются.
    """
    storage = _s3_storage(cfg)
    if not storage:
        return None
    return {
        "type": "s3bypass",
        "tag": "0-s3-bypass",
        "name": "S3 Bypass",
        "storage": storage,
        "tuning": {"pollIntervalMs": _s3_poll_ms(cfg)},
    }


def _s3_ios_socks_outbound(cfg: Any) -> dict | None:
    """iOS-слот: loopback SOCKS к Xray-движку в PacketTunnel.

    Libbox не знает ``s3bypass``, поэтому профиль указывает на локальный
    порт, который поднимает ``S3Engine`` по заголовку ``X-S3-Config``.
    """
    if not _s3_storage(cfg):
        return None
    host = str(
        _cfg_get(cfg, "S3_IOS_SOCKS_HOST", S3_IOS_SOCKS_HOST) or S3_IOS_SOCKS_HOST
    ).strip()
    port = int(_cfg_get(cfg, "S3_IOS_SOCKS_PORT", S3_IOS_SOCKS_PORT) or S3_IOS_SOCKS_PORT)
    return {
        "type": "socks",
        "tag": "0-s3-bypass",
        "server": host,
        "server_port": port,
        "version": "5",
    }


def build_s3_engine_config(cfg: Any = None) -> dict | None:
    """Xray-конфиг для iOS: socks-in на loopback + fedarisha-outbound.

    Отдаётся приложению заголовком ``X-S3-Config`` (base64url JSON) и
    запускается в PacketTunnel через LibXray. Маршрут всего трафика
    замыкается на ``s3-bypass`` — приложение выбирает этот профиль только
    когда sing-box отправил соединение в loopback SOCKS.
    """
    cfg = cfg or config
    storage = _s3_storage(cfg)
    if not storage:
        return None
    host = str(
        _cfg_get(cfg, "S3_IOS_SOCKS_HOST", S3_IOS_SOCKS_HOST) or S3_IOS_SOCKS_HOST
    ).strip()
    port = int(_cfg_get(cfg, "S3_IOS_SOCKS_PORT", S3_IOS_SOCKS_PORT) or S3_IOS_SOCKS_PORT)
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "tag": "s3-socks",
                "protocol": "socks",
                "listen": host,
                "port": port,
                "settings": {"auth": "noauth", "udp": True},
            }
        ],
        "outbounds": [
            {
                "tag": "s3-bypass",
                "protocol": "fedarisha",
                "settings": {
                    "storage": storage,
                    "tuning": {"pollIntervalMs": _s3_poll_ms(cfg)},
                },
            },
            {"tag": "direct", "protocol": "freedom"},
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            "domainStrategy": "AsIs",
            "rules": [
                {"type": "field", "network": "tcp,udp", "outboundTag": "s3-bypass"}
            ],
        },
    }


S3BOOST_HAPP_REMARK = "K.O. Gateway · Happ"


def _s3boost_config(cfg: Any = None) -> dict | None:
    """Полный клиентский Xray-конфиг s3-boost из S3BOOST_XRAY_JSON.

    Принимает обычный JSON или base64url/base64 без паддинга. Битое или
    пустое значение молча выключает слот: подписка не должна падать из-за .env.
    """
    cfg = cfg or config
    raw = str(_cfg_get(cfg, "S3BOOST_XRAY_JSON", "") or "").strip()
    if not raw:
        return None
    try:
        if raw.startswith("{"):
            data = json.loads(raw)
        else:
            compact = "".join(raw.split())
            padded = compact + "=" * (-len(compact) % 4)
            decoded = base64.b64decode(
                padded, altchars=b"-_", validate=True
            ).decode("utf-8")
            data = json.loads(decoded)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _s3boost_vless_outbound(cfg: Any = None) -> dict | None:
    """Достать VLESS+XDRIVE outbound из полного конфига s3-boost."""
    data = _s3boost_config(cfg)
    if not data:
        return None
    outbounds = data.get("outbounds")
    if not isinstance(outbounds, list):
        return None
    for item in outbounds:
        if not isinstance(item, dict):
            continue
        if str(item.get("protocol") or "").strip().lower() != "vless":
            continue
        stream = item.get("streamSettings")
        if not isinstance(stream, dict):
            continue
        if str(stream.get("network") or "").strip().lower() != "xdrive":
            continue
        xdrive = stream.get("xdriveSettings")
        if not isinstance(xdrive, dict) or not xdrive:
            continue
        settings = item.get("settings")
        vnext = settings.get("vnext") if isinstance(settings, dict) else None
        if not isinstance(vnext, list) or not vnext or not isinstance(vnext[0], dict):
            continue
        if not str(vnext[0].get("address") or "").strip():
            continue
        users = vnext[0].get("users")
        if not isinstance(users, list) or not users or not isinstance(users[0], dict):
            continue
        if not str(users[0].get("id") or "").strip():
            continue
        return item
    return None


def s3boost_cache_component(cfg: Any = None) -> str:
    """Отпечаток S3BOOST_XRAY_JSON для ключа кэша подписки.

    Смена XDRIVE-конфига (порт, ключи, папка) сразу даёт новый профиль,
    не дожидаясь TTL старой записи в Redis. Сам конфиг в ключ не попадает.
    """
    cfg = cfg or config
    raw = str(_cfg_get(cfg, "S3BOOST_XRAY_JSON", "") or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _s3boost_android_outbound(cfg: Any = None) -> dict | None:
    """Android: нативный outbound Rawline ``xrayvless`` (VLESS + XDRIVE + S3)."""
    source = _s3boost_vless_outbound(cfg)
    if not source:
        return None
    outbound = copy.deepcopy(source)
    outbound["type"] = "xrayvless"
    outbound["tag"] = "0-xdrive"
    outbound["name"] = "XDRIVE"
    return outbound


def build_happ_xdrive_config(cfg: Any = None) -> dict | None:
    """Полный Xray-конфиг s3-boost для Happ: JSON-массив с remarks."""
    data = _s3boost_config(cfg)
    if not data or not _s3boost_vless_outbound(cfg):
        return None
    payload = copy.deepcopy(data)
    payload["remarks"] = S3BOOST_HAPP_REMARK
    return payload


def _cloud_gateway_outbound(cfg: Any, host: str) -> dict | None:
    """VLESS+XHTTP через облачный шлюз из белых списков (Yandex/VK Cloud).

    TLS терминируется на балансировщике облачного шлюза, поэтому Reality,
    fragment и multiplex здесь запрещены — балансировщик рвёт
    фрагментированный ClientHello и multiplex с HTTP/2 конфликтует.
    """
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
        },
        "transport": {
            "type": "http",
            "path": _cfg_get(cfg, "VLESS_XHTTP_PATH", "/xhttp"),
            "host": [host],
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
    wdtt_link: str = "",
) -> str:
    """Собрать JSON sing-box с auto-select и reserve-manual.

    excluded — протоколы, помеченные health-checker'ом как down
    (3 сбоя подряд), они не попадают в выдачу.

    Приоритеты для Android (KOGateway / RawlineMobile):
      1) RU_CDN_Fast — VLESS + XHTTP (mode: packet-up) на CDN_HOST:443,
         без multiplex и tls.fragment.
      2) MRTT + AIVPN + Mieru — нативные ключи RawlineCore.aar.
      3) S3 Bypass — fedarisha native outbound (если ключ задан).

    Приоритеты для iOS (K.O. Gateway на движке WDTT):
      1) WDTT через loopback-сокет движка (tag 1-wdtt) — единственный
         канал в подписке; пользователь ничего не выбирает.
      2) Без VK-хешей — аварийный набор (CallBridge / YC / Reality),
         чтобы подписка не осталась пустой.
    """
    cfg = cfg or config
    excluded = excluded or set()
    android = platform == "android"
    windows = platform == "windows"
    outbounds: list[dict] = []
    personal_uuid = str((user or {}).get("vless_uuid") or "").strip()

    primary_tags: list[str] = []
    # iOS пока живёт только на WDTT: один канал в подписке, без ручного
    # выбора. Флаг включается лишь когда есть реальные VK-хеши; без них
    # оставляем аварийный набор, иначе подписка будет пустой.
    wdtt_only = False

    if android:
        # ---------- Android: WDTT держит первый слот ----------
        # Маска видеозвонка — самый устойчивый канал под БС, поэтому он
        # первым попадает в auto-select. Без VK-хешей outbound не создаётся.
        if wdtt_link and "wdtt" not in excluded:
            wdtt_out = _wdtt_outbound_from_link(wdtt_link)
            if wdtt_out:
                outbounds.append(wdtt_out)
                primary_tags.append(str(wdtt_out["tag"]))

        # ---------- Android: 1-й приоритет — CDN XHTTP (packet-up) ----------
        cdn_xhttp = _cdn_xhttp_outbound(cfg)
        if cdn_xhttp and not ({"cdn", "cdn_xhttp"} & excluded):
            outbounds.append(cdn_xhttp)
            primary_tags.append("0-ru-cdn-fast")

        # ---------- Android: 2-й приоритет — MRTT + Mieru + AIVPN ----------
        mrtt = _mrtt_outbound(cfg)
        if mrtt and "mrtt" not in excluded:
            outbounds.append(mrtt)
            primary_tags.append("0-mrtt")
        mieru = _mieru_outbound(cfg)
        if mieru and "mieru" not in excluded:
            outbounds.append(mieru)
            primary_tags.append("0-mieru")
        if "aivpn" not in excluded:
            for aivpn in _aivpn_outbounds(cfg, str((user or {}).get("aivpn_uri") or "")):
                outbounds.append(aivpn)
                primary_tags.append(str(aivpn["tag"]))

        # ---------- Android: 3-й приоритет — XDRIVE ----------
        if "xdrive" not in excluded:
            xdrive = _s3boost_android_outbound(cfg)
            if xdrive:
                outbounds.append(xdrive)
                primary_tags.append("0-xdrive")

        # BS Entry (мобильный белый список)
        bs_entry = _bs_entry_outbound(cfg, personal_uuid)
        if bs_entry and "bs_entry" not in excluded:
            outbounds.append(bs_entry)
            primary_tags.append("0-bs-entry")

    elif platform == "ios":
        # ---------- iOS: основной и единственный канал — WDTT ----------
        # Клиент на iPhone — K.O. Gateway на движке WDTT с маской видеозвонка.
        # Остальные транспорты не кладём: пользователь не должен ничего
        # выбирать, а лишние слоты только путают автовыбор.
        if wdtt_link and "wdtt" not in excluded and _wdtt_link_hashes(wdtt_link):
            socks = _wdtt_ios_socks()
            outbounds.append(socks)
            primary_tags.append(str(socks["tag"]))
            wdtt_only = True

        if not wdtt_only:
            # CallBridge_iOS_SOCKS — аварийный локальный шлюз для связки с ipa.
            if "call_bridge" not in excluded:
                cb_socks = _call_bridge_ios_socks_outbound(cfg)
                if cb_socks:
                    outbounds.append(cb_socks)
                    primary_tags.append("CallBridge_iOS_SOCKS")

            # Yandex Serverless — резерв для iOS
            yc_serverless = _yc_serverless_outbound(cfg)
            if yc_serverless and "yc_serverless" not in excluded:
                outbounds.append(yc_serverless)
                primary_tags.append("0-yc-serverless")

    # Geo-нода (ближайшая по GeoIP)
    if not wdtt_only and ranked_servers and "vless_reality" not in excluded:
        geo_outbound = _geo_node_outbound(ranked_servers[0], cfg)
        if geo_outbound:
            outbounds.append(geo_outbound)
            primary_tags.append(str(geo_outbound["tag"]))

    # Cloud Gateway (Yandex/VK Cloud)
    cloud_host = (cloud_host or _cfg_get(cfg, "CLOUD_GATEWAY_HOST", "")).strip()
    gateway = _cloud_gateway_outbound(cfg, cloud_host)
    if not wdtt_only and gateway and "cloud_gateway" not in excluded:
        outbounds.append(gateway)
        primary_tags.append("0-cloud-gateway")

    # VLESS Reality (основной NL)
    if not wdtt_only and "vless_reality" not in excluded:
        reality = _vless_reality("1-vless-reality", cfg)
        outbounds.append(reality)
        primary_tags.append("1-vless-reality")

    # Hysteria2
    hysteria2 = _hysteria2_outbound(cfg)
    if not wdtt_only and hysteria2 and "hysteria2" not in excluded:
        outbounds.append(hysteria2)
        primary_tags.append("2-hysteria2")

    # VLESS XHTTP (линейный). XHTTP понимает только Xray, а не stock sing-box,
    # поэтому в auto-select он попадает лишь по явному флагу: иначе urltest
    # тратит попытки на канал, который клиент не поднимет.
    xhttp_manual_tag: str | None = None
    if (
        not wdtt_only
        and _cfg_get(cfg, "VLESS_XHTTP_ENABLED", False)
        and _cfg_get(cfg, "VLESS_XHTTP_HOST", "")
        and "vless_xhttp" not in excluded
    ):
        xhttp_tag = "3-vless-xhttp-front" if android else "2-vless-xhttp-front"
        outbounds.append(_vless_xhttp(xhttp_tag, cfg, _cfg_get(cfg, "VLESS_XHTTP_OF_UUID", "") or None))
        if _cfg_get(cfg, "VLESS_XHTTP_IN_URTEST", False):
            primary_tags.append(xhttp_tag)
        else:
            xhttp_manual_tag = xhttp_tag

    # VLESS WebSocket через веб-узел: работает там, где IP ноды недоступен,
    # и его понимает stock sing-box (в отличие от Xray XHTTP).
    if (
        not wdtt_only
        and _cfg_get(cfg, "VLESS_WS_FRONT_ENABLED", True)
        and _cfg_get(cfg, "VLESS_XHTTP_ENABLED", False)
        and _cfg_get(cfg, "VLESS_XHTTP_HOST", "")
        and "vless_ws_front" not in excluded
    ):
        ws_front_tag = "3-vless-ws-front" if android else "2-vless-ws-front"
        outbounds.append(
            _vless_ws_front(
                ws_front_tag,
                cfg,
                _cfg_get(cfg, "VLESS_XHTTP_OF_UUID", "") or None,
            )
        )
        primary_tags.append(ws_front_tag)

    # RU Exit (только ручной выбор)
    ru_exit = None if wdtt_only else _ru_exit_outbound(cfg, personal_uuid)
    if ru_exit:
        outbounds.append(ru_exit)

    # ---------- reserve-manual ----------
    reserve_tags: list[str] = []
    if xhttp_manual_tag:
        reserve_tags.append(xhttp_manual_tag)
    if not wdtt_only:
        if ru_exit:
            reserve_tags.append("4-ru-exit")
        if android and "aivpn" not in excluded:
            # AIVPN уже добавлен выше в primary_tags, не дублируем в reserve
            pass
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
    ru_route = "direct"
    if android:
        if bs_entry:
            ru_route = "0-bs-entry"
        elif ru_exit:
            ru_route = str(_cfg_get(cfg, "RU_EXIT_ROUTE", "")).strip() or "4-ru-exit"
    route_rules: list[dict] = [
        {"ip_version": 6, "action": "reject"},
        {"protocol": "bittorrent", "action": "reject"},
    ]

    rule_sets: list[dict] = []
    active_domain = config.get_active_sub_domain() if hasattr(config, "get_active_sub_domain") else ""
    active_domain = (active_domain or "").rstrip("/")
    ruleset_base = str(_cfg_get(cfg, "SUB_RULESET_BASE", "") or "").strip().rstrip("/")
    if not ruleset_base and _cfg_get(cfg, "BS_ENTRY_ENABLED", False):
        ruleset_base = str(_cfg_get(cfg, "BS_ENTRY_SUB_URL", "") or "").strip().rstrip("/")
    if ruleset_base and not ruleset_base.startswith(("http://", "https://")):
        ruleset_base = "https://" + ruleset_base
    if ruleset_base:
        base = ruleset_base
    elif active_domain.startswith("http"):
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
        {"rule_set": "geosite-ru", "outbound": ru_route},
        {"rule_set": "geoip-ru", "outbound": ru_route},
        {
            "domain_suffix": RU_DOMAIN_SUFFIXES,
            "outbound": ru_route,
        },
    ])
    if custom:
        route_rules.append({"domain_suffix": custom, "outbound": "direct"})
    if android:
        # Банки/маркетплейсы/MAX не терпят VPN: их трафик вне туннеля.
        route_rules.append({"package_name": android_vpn_bypass_packages(cfg), "outbound": "direct"})
        route_rules.append({"package_name": ANDROID_RU_PACKAGES, "outbound": ru_route})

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

    if user and bool(user.get("low_data_mode")):
        route_rules.insert(0, {
            "domain_suffix": [
                "windowsupdate.com", "update.microsoft.com", "delivery.mp.microsoft.com",
                "swscan.apple.com", "swdist.apple.com", "mesu.apple.com", "gdmf.apple.com",
                "android.clients.google.com",
            ],
            "action": "reject",
        })

    route_rules.insert(0, {
        "domain_suffix": ["app-measurement.com", "googleapis.com", "icloud.com"],
        "action": "reject",
    })

    static_hosts = _static_hosts(cfg)
    dns_servers = [
        {"type": "hosts", "tag": "dns-hosts", "predefined": static_hosts},
        {"type": "local", "tag": "dns-direct"},
        {"type": "https", "tag": "dns-remote", "server": "1.1.1.1", "detour": "auto-select"},
    ]
    dns_rules = [
        {"rule_set": ["geosite-ads"], "action": "predefined", "rcode": "NXDOMAIN"},
        {"domain": list(static_hosts), "server": "dns-hosts"},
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

    # Зеркало .srs: свой домен, а до его выбора — jsDelivr (не GitHub raw).
    rule_sets: list[dict] = []
    active_domain = config.get_active_sub_domain() if hasattr(config, "get_active_sub_domain") else ""
    active_domain = (active_domain or "").rstrip("/")
    # Правила .srs должны грузиться с домена, который доступен клиенту.
    # Под БС это whitelisted-вход (RU-нода или Yandex Container), а не
    # основной NL-домен подписки.
    ruleset_base = str(_cfg_get(cfg, "SUB_RULESET_BASE", "") or "").strip().rstrip("/")
    if not ruleset_base and _cfg_get(cfg, "BS_ENTRY_ENABLED", False):
        ruleset_base = str(_cfg_get(cfg, "BS_ENTRY_SUB_URL", "") or "").strip().rstrip("/")
    if ruleset_base and not ruleset_base.startswith(("http://", "https://")):
        ruleset_base = "https://" + ruleset_base
    if ruleset_base:
        base = ruleset_base
    elif active_domain.startswith("http"):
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
        {"rule_set": "geosite-ru", "outbound": ru_route},
        {"rule_set": "geoip-ru", "outbound": ru_route},
        {
            "domain_suffix": RU_DOMAIN_SUFFIXES,
            "outbound": ru_route,
        },
    ])
    if custom:
        route_rules.append({"domain_suffix": custom, "outbound": "direct"})
    if android:
        # Банки/маркетплейсы/MAX не терпят VPN: их трафик вне туннеля.
        route_rules.append({"package_name": android_vpn_bypass_packages(cfg), "outbound": "direct"})
        route_rules.append({"package_name": ANDROID_RU_PACKAGES, "outbound": ru_route})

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


def _stock_outbound_text(text: str) -> str:
    """Drop app-only transports before `sing-box check`.

    The bot image ships stock sing-box, which rejects native transport types
    (`wdttplus`, `trusttunnel`, `s3bypass`, `aivpn`, ...). The rest of the
    profile is still checked for real; only unknown nodes are pruned and any
    group or route reference to them is redirected to a stock node.
    """
    try:
        profile = json.loads(text)
    except ValueError:
        return text
    if not isinstance(profile, dict):
        return text
    outbounds = profile.get("outbounds")
    if not isinstance(outbounds, list):
        return text
    dropped: set[str] = set()
    kept: list[Any] = []
    for outbound in outbounds:
        if not isinstance(outbound, dict):
            kept.append(outbound)
            continue
        otype = str(outbound.get("type") or "").strip()
        tag = str(outbound.get("tag") or "")
        if otype and otype not in STOCK_OUTBOUND_TYPES:
            if tag:
                dropped.add(tag)
            continue
        # Stock sing-box (включая 1.14) не знает XHTTP и S3-транспорты, хотя
        # Xray-клиенты (Happ, RawlineCore) их понимают. Для проверки
        # остального профиля вырезаем такой outbound, как и нативные типы.
        transport = outbound.get("transport")
        if isinstance(transport, dict):
            transport_type = str(transport.get("type") or "").strip()
            if transport_type and transport_type not in STOCK_TRANSPORT_TYPES:
                if tag:
                    dropped.add(tag)
                continue
        kept.append(outbound)
    if not dropped:
        return text
    for outbound in kept:
        if not isinstance(outbound, dict):
            continue
        if str(outbound.get("type") or "") in ("selector", "urltest") and isinstance(
            outbound.get("outbounds"), list
        ):
            members = [item for item in outbound["outbounds"] if item not in dropped]
            outbound["outbounds"] = members or ["direct"]
    has_auto = any(
        isinstance(item, dict) and item.get("tag") == "auto-select" for item in kept
    )
    route = profile.get("route")
    if isinstance(route, dict):
        for rule in route.get("rules") or []:
            if isinstance(rule, dict) and rule.get("outbound") in dropped:
                rule["outbound"] = "auto-select" if has_auto else "direct"
        if route.get("final") in dropped:
            route["final"] = "auto-select" if has_auto else "direct"
    profile["outbounds"] = kept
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
            handle.write(_stock_outbound_text(text))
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


_validate_state: dict[str, Any] = {"loop": None, "sem": None}


def _validate_gate() -> asyncio.Semaphore:
    """Bound concurrent `sing-box check` subprocesses on subscription refresh bursts."""
    loop = asyncio.get_running_loop()
    if _validate_state["loop"] is not loop or _validate_state["sem"] is None:
        _validate_state["loop"] = loop
        _validate_state["sem"] = asyncio.Semaphore(2)
    return _validate_state["sem"]


_generator_instance = None


def get_sub_generator(redis_client: redis.Redis) -> "SubGenerator":
    return SubGenerator(redis_client)


class SubGenerator:
    def __init__(self, redis_client: redis.Redis):
        self.redis = redis_client

    async def cdn_status(self) -> str:
        """Значение health:cdn:status из Redis ("" — проверка ещё не бегала)."""
        if self.redis is None:
            return ""
        try:
            raw = await self.redis.get("health:cdn:status")
        except Exception:
            return ""
        if raw is None:
            return ""
        return raw.decode() if isinstance(raw, bytes) else str(raw)

    async def mrtt_supervisor_unavailable(self) -> bool:
        """True, если MRTT включён, но живой супервайзер не подтверждён."""
        if not bool(getattr(config, "MRTT_ENABLED", False)):
            return False
        if self.redis is None:
            return True
        try:
            raw = await self.redis.get("health:mrtt:supervisor")
        except Exception:
            return True
        if not raw:
            return True
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        try:
            state = json.loads(raw)
        except (TypeError, ValueError):
            return True
        if not isinstance(state, dict):
            return True
        return not bool(state.get("running"))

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
        if (await self.cdn_status()).strip() == "0":
            names.add("cdn")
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

    async def resolve_wdtt_link(
        self,
        user: dict | None,
        platform: str,
        server: dict | None = None,
    ) -> str:
        """Panel `wdtt://` link for this customer, cached so one refresh burst stays cheap.

        The panel link carries the live VK hashes; without it the profile still gets a
        host/port/password fallback so WDTT stays present when the panel is slow.
        Android takes the Android panel link and returns ``qwdtt://``; iOS returns
        the colon form that vk-turn-proxy-ios parses; Windows returns the panel
        colon-form that PWDTT imports. The iOS network extension still gets
        base64-JSON through ``X-WDTT-Link`` (``wdtt_ios_engine_link``).
        """
        if platform not in ("android", "ios", "windows") or not user:
            return ""
        password = str(user.get("wdtt_password") or "").strip()
        server_id = user.get("server_id")
        if not password or not server_id:
            return ""
        cache_key = f"wdtt:link:{platform}:{password}"
        if self.redis is not None:
            try:
                cached = await self.redis.get(cache_key)
            except Exception:
                cached = None
            if cached:
                return cached.decode("utf-8") if isinstance(cached, bytes) else str(cached)
        link = ""
        try:
            from bot import get_client, links_json

            client = await get_client(int(server_id))
            links = await asyncio.wait_for(links_json(client, password), timeout=6)
            preferred = "android" if platform == "android" else platform
            link = str(
                (links or {}).get(preferred) or (links or {}).get("universal") or ""
            ).strip()
        except Exception as exc:
            log.debug("wdtt: panel link unavailable for tg %s: %s", user.get("telegram_id"), exc)
        ttl = 1800
        if not link.startswith("wdtt://"):
            host = ""
            raw = str((server or {}).get("base_url") or "").strip()
            if raw:
                host = urlsplit(raw if "://" in raw else f"//{raw}").hostname or ""
            if host:
                link = f"wdtt://{host}:56000:56001:9000:{quote(password, safe='')}"
                ttl = 300
        if link.startswith("wdtt://"):
            # Panel hash is created at purchase time; vk_issued keeps every piece
            # that a VK account already issued for this password. Панель отдаёт
            # ios-ссылку с одним хешем (её мобильный лимит), а журнал помнит все —
            # добираем недостающие, чтобы у всех клиентов был одинаковый запас.
            # Windows/PWDTT — исключение: его colon-парсер ждёт ровно один хеш,
            # список через запятую он считает битым («ссылка недействительна»),
            # поэтому отдаём панельную ссылку без добивки.
            current = _wdtt_link_hashes(link)
            target = max(1, int(getattr(config, "VK_HASHES_PER_USER", 4) or 4))
            if platform != "windows" and len(current) < target:
                try:
                    from app.db.database import vk_hashes_for_user

                    issued = await vk_hashes_for_user(password)
                    filler = [p for p in _wdtt_hash_pieces(",".join(issued)) if p not in current]
                    if filler:
                        link = _wdtt_link_with_hashes(link, (current + filler)[:target])
                except Exception as exc:
                    log.debug("wdtt: vk_issued fallback failed for tg %s: %s",
                              user.get("telegram_id"), exc)
            elif platform == "windows" and not current:
                # PWDTT ждёт ровно один хеш — список через запятую он считает
                # битым, поэтому подставляем только первый из журнала.
                try:
                    from app.db.database import vk_hashes_for_user

                    issued = await vk_hashes_for_user(password)
                    first = _wdtt_hash_pieces(",".join(issued))[:1]
                    if first:
                        link = _wdtt_link_with_hashes(link, first)
                except Exception as exc:
                    log.debug("wdtt: windows hash fallback failed for tg %s: %s",
                              user.get("telegram_id"), exc)
            if not _wdtt_link_hashes(link):
                # No hash yet: retry soon, the plugin may create one on first VLESS use.
                # Пустой пул VK-токенов — не ошибка генерации: wdttplus просто
                # не попадёт в профиль, трафик пойдёт через YC_SERVERLESS.
                try:
                    from app.services.wdtt_manager import WDTTTokenManager

                    if not await WDTTTokenManager(self.redis).has_available():
                        log.info(
                            "wdtt: нет свободных VK-токенов в пуле — wdttplus пропущен "
                            "(останутся резервные каналы) для tg %s",
                            user.get("telegram_id"),
                        )
                except Exception as exc:
                    log.debug("wdtt: проверка пула VK-токенов не удалась: %s", exc)
                ttl = 120
        if link.startswith("wdtt://"):
            # Платформенную форму делаем всегда, даже если VK-хеш ещё не выдан:
            # панель отдаёт local_port=0, а парсеры клиентов ждут рабочий порт.
            # Неготовую ссылку (плейсхолдер VK_HASH) наружу не отдаём — её
            # отфильтрует вызывающая сторона по wdtt_link_is_ready().
            if platform == "windows":
                link = _wdtt_windows_link(link)
            else:
                link = wdtt_link_for_platform(link, platform)
        if link and self.redis is not None:
            try:
                await self.redis.set(cache_key, link, ex=ttl)
            except Exception:
                pass
        return link

    async def generate(
        self,
        token: str,
        user_agent: str | None,
        user: dict | None,
        client_ip: str = "",
        platform_override: str | None = None,
        meta: dict | None = None,
    ) -> str:
        """Build the profile body.

        ``meta`` is an optional out-dict: callers that deliver the panel WDTT
        link out of band (the iOS network extension reads it from a response
        header) get ``meta["wdtt_link"]`` filled on both cache hit and miss.
        """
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
        # Lazy AIVPN provisioning changes the profile without touching
        # the token. Fold those fields into the key so a freshly issued key is
        # served on the next refresh instead of waiting out the 10-minute TTL.
        profile_parts = [
            str((user or {}).get(name) or "")
            for name in ("aivpn_uri",)
        ]
        s3boost_component = s3boost_cache_component()
        if s3boost_component:
            profile_parts.append(s3boost_component)
        variant = ""
        if any(profile_parts):
            variant = hashlib.sha256("|".join(profile_parts).encode("utf-8")).hexdigest()[:10]
        cache_key = f"sub:{token}:{platform}" + (f":{variant}" if variant else "")
        cache_key += f":{country}" if country else ""
        # Падение CDN не должно отдавать 10 минут старый профиль с мёртвым
        # первым маршрутом: статус входит в ключ, новый профиль придёт сразу.
        cdn_down = (await self.cdn_status()).strip() == "0"
        if cdn_down:
            cache_key += ":cdn-down"
        excluded = await self.disabled_protocols()
        # МРТТ сломан — не отдаём канал, который не подключится.
        # Супервайзер пишет статус в health:mrtt:supervisor и добавляет "mrtt"
        # в protocols:disabled после 3 неудач, но исключаем сразу, не дожидаясь
        # трёх циклов health-check (3 минуты). Нет статуса / битый JSON /
        # running=false — канал мёртв.
        if await self.mrtt_supervisor_unavailable():
            excluded.add("mrtt")
            log.debug("mrtt: исключён из подписки — супервайзер не подтвердил запуск")
        # Кэш не должен отдавать профиль с уже исключённым MRTT.
        if "mrtt" in excluded:
            cache_key += ":mrtt-off"
        # S3 Bypass из подписки убран: оставлен только XDRIVE (0-xdrive / /happ).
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
                if meta is not None:
                    # Link has its own Redis key, so a body hit costs one GET more.
                    link = await self.resolve_wdtt_link(user, platform)
                    # Display/copy link for iOS is the colon form; the engine
                    # header keeps the JSON form so obfs/workers survive.
                    meta["wdtt_link"] = (
                        wdtt_ios_engine_link(link) if platform == "ios" else link
                    )
                return cached.decode("utf-8") if isinstance(cached, bytes) else str(cached)
        cloud_host = await self.resolve_cloud_host(user)
        # AIVPN provisioning talks SSH to the node and must never sit in the
        # subscription path: with a hundred clients it turns refreshes into timeouts.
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
        wdtt_link = await self.resolve_wdtt_link(user, platform, server_row)
        if meta is not None:
            meta["wdtt_link"] = (
                wdtt_ios_engine_link(wdtt_link) if platform == "ios" else wdtt_link
            )
        body = build_smart_subscription(
            platform, config.BRAND_NAME, user=user, excluded=excluded,
            cloud_host=cloud_host, ranked_servers=ranked_servers, server=server_row,
            wdtt_link=wdtt_link,
        )
        async with _validate_gate():
            valid = await asyncio.to_thread(validate_config, body)
        if valid and self.redis is not None:
            await self.redis.set(cache_key, body, ex=SUB_CACHE_TTL)
        return body
