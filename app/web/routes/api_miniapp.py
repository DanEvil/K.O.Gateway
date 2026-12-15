"""Telegram Mini App (WebApp): REST API + раздача статики.

Архитектура:
- Фронтенд (static/) открывается внутри Telegram через window.Telegram.WebApp.
- Auth: POST /api/auth с initData от Telegram -> HMAC-валидация подписи -> сессионный токен.
- Все /api/* требуют заголовок Authorization: Bearer <token>.
- Логика (выдача доступа, ссылки, оплата) переиспользует bot.py через lazy-импорт,
  чтобы не было циклического импорта.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from urllib.parse import parse_qsl

from aiohttp import web

import config
from app.services.call_bridge_manager import get_bridge_manager
from app.web import delta as delta_mod
from api import (  # единый API экосистемы: сессии, initData, /api/v1/*
    SESSION_TTL,
    is_admin_uid,
    make_session,
    register_v1_routes,
    validate_init_data,
    verify_session,
)
from db import (
    add_payment,
    claim_trial,
    get_customer,
    get_payment,
    get_plan,
    get_referrals_count,
    has_used_trial,
    list_plans,
    mark_trial_used,
    release_trial,
)

log = logging.getLogger("webapp")


def _json_list(value) -> list:
    """custom_direct_domains в SQLite хранится строкой JSON."""
    if isinstance(value, list):
        return value
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []

STATIC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static"))

# ---------- client update (Android) ----------
def _env_int(name: str, default: int) -> int:
    try:
        return int((os.getenv(name, "") or "").strip() or default)
    except (TypeError, ValueError):
        return default


CLIENT_APK_NAME = "KOGateway-arm64-v8a.apk"
CLIENT_APK_PATH = os.path.join(STATIC_DIR, "downloads", CLIENT_APK_NAME)
CLIENT_VERSION_PATH = os.path.join(STATIC_DIR, "downloads", "version.json")
# Телевизор и приставка — 32 бита: arm64-APK там не разбирается, и автообновление
# падает на «Загруженное не является допустимым APK». Сборки раскладываются по ABI.
CLIENT_APK_BY_ABI = {
    "arm64-v8a": "KOGateway-arm64-v8a.apk",
    "armeabi-v7a": "KOGateway-armeabi-v7a.apk",
    "x86_64": "KOGateway-x86_64.apk",
    "universal": "KOGateway-universal.apk",
}


def _resolve_apk(abi: str) -> tuple[str, str]:
    """ABI и путь APK; пустой или незнакомый ABI — прежняя arm64-сборка."""
    key = (abi or "").strip().lower()
    if key not in CLIENT_APK_BY_ABI or key == "universal":
        key = "arm64-v8a"
    if key == "arm64-v8a":
        return key, CLIENT_APK_PATH
    return key, os.path.join(os.path.dirname(CLIENT_APK_PATH), CLIENT_APK_BY_ABI[key])
CLIENT_APP_VERSION = (os.getenv("KOGATEWAY_APP_VERSION", "1.0.0") or "1.0.0").strip()
CLIENT_APP_BUILD = _env_int("KOGATEWAY_APP_BUILD", 1999)
CLIENT_MIN_SUPPORTED_BUILD = _env_int("KOGATEWAY_MIN_SUPPORTED_BUILD", 1)
CLIENT_RELEASE_NOTES = {
    "title": f"K.O. Gateway {CLIENT_APP_VERSION}",
    "summary": "Приложение обновляется само: скачивает новую версию и открывает установку — браузер больше не нужен.",
    "changes": [
        "Название приложения и все надписи в интерфейсе — K.O. Gateway.",
        "Автообновление внутри приложения: новая версия скачивается сама, остаётся подтвердить установку в системном окне.",
        "Проверка обновлений работает даже без импортированной подписки: адрес обновлений встроен в сборку.",
        "Проверка обновлений идёт напрямую и не зависит от того, включён ли VPN: нерабочий узел больше не скрывает новую версию.",
        "Обновление качается напрямую или через туннель — что первое ответит; частичная загрузка не выдаётся за готовую.",
        "Импорт подписки при включённом, но нерабочем VPN: если туннель не отвечает, запрос подписки повторяется напрямую.",
        "Автоматический прорыв «белых списков»: WDTT Plus и XHTTP сами переключаются на резервный канал.",
        "AIVPN: высокоскоростной режим с маскировкой под звонки и защитой от потери пакетов.",
        "Split Tunneling: банки, Госуслуги, Ozon, Wildberries и Яндекс работают напрямую.",
        "Подключение в 1 клик: импорт подписки из Telegram Mini App и браузера.",
        "Экономия заряда и трафика: оптимизировано ядро K.O. Gateway, блокировка рекламы.",
    ],
}

_apk_meta_cache: dict[tuple[str, int, int], dict] = {}
_apk_meta_lock = asyncio.Lock()
_version_cache: dict = {}


def _positive_int(value, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _version_manifest() -> dict:
    """downloads/version.json, который CI кладёт рядом с APK; читается без перезапуска бэкенда."""
    try:
        stat = os.stat(CLIENT_VERSION_PATH)
    except OSError:
        return {}
    key = (stat.st_mtime_ns, stat.st_size)
    if _version_cache.get("key") == key:
        return _version_cache.get("data") or {}
    try:
        with open(CLIENT_VERSION_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    _version_cache["key"] = key
    _version_cache["data"] = data
    return data


def _absolute_base(request: web.Request | None = None) -> str:
    """Публичный адрес сайта без завершающего слэша (SUB_DOMAIN, затем SITE_URL)."""
    getter = getattr(config, "get_active_sub_domain", None)
    base = ""
    if callable(getter):
        try:
            base = (getter() or "").strip()
        except Exception:
            base = ""
    base = base or (getattr(config, "SUB_DOMAIN", "") or "").strip()
    base = base or (getattr(config, "SITE_URL", "") or "").strip()
    base = base.rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = "https://" + base
    if not base and request is not None:
        host = (request.headers.get("Host") or "").strip()
        if host:
            base = f"{request.scheme}://{host}"
    return base


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def _apk_meta(path: str) -> dict:
    """Размер и SHA-256 APK; хэш считается один раз на (путь, mtime, размер)."""
    try:
        stat = os.stat(path)
    except OSError:
        return {"sha256": "", "size_bytes": 0}
    key = (path, stat.st_mtime_ns, stat.st_size)
    cached = _apk_meta_cache.get(key)
    if cached is not None:
        return cached
    async with _apk_meta_lock:
        cached = _apk_meta_cache.get(key)
        if cached is not None:
            return cached
        digest = await asyncio.get_running_loop().run_in_executor(None, _sha256_file, path)
        meta = {"sha256": digest, "size_bytes": stat.st_size}
        # Держим только актуальный файл: старые mtime больше не нужны.
        _apk_meta_cache.clear()
        _apk_meta_cache[key] = meta
        return meta


async def h_client_version(request: web.Request) -> web.Response:
    """GET /api/v1/client/version — данные автообновления Android-клиента."""
    platform = (request.query.get("platform") or "android").strip().lower()
    abi, apk_path = _resolve_apk(request.query.get("abi") or "")
    apk_name = os.path.basename(apk_path)
    try:
        build = int(request.query.get("build", "0"))
    except (TypeError, ValueError):
        build = 0
    meta = await _apk_meta(apk_path)
    manifest = _version_manifest()
    size_bytes = int(meta["size_bytes"])
    apk_ready = size_bytes > 0 and bool(meta["sha256"])
    latest_version = str(manifest.get("latest_version") or CLIENT_APP_VERSION).strip() or CLIENT_APP_VERSION
    latest_build = _positive_int(manifest.get("latest_build"), CLIENT_APP_BUILD)
    apk_build = _positive_int(manifest.get("apk_version_code"), CLIENT_APP_BUILD)
    if latest_build != apk_build:
        # Клиент ставит только архив, чей versionCode равен apk_version_code.
        # Расхождение с latest_build означает, что манифест писал человек,
        # а не сборка: обновление будет скачано и отбито проверкой версии.
        log.warning(
            "client/version: latest_build=%s не совпадает с apk_version_code=%s",
            latest_build,
            apk_build,
        )
    update_available = platform == "android" and apk_ready and build < apk_build
    force_update = update_available and build < CLIENT_MIN_SUPPORTED_BUILD
    base = _absolute_base(request)
    prefix = base or ""
    notes = {
        "title": f"K.O. Gateway {latest_version}",
        "summary": CLIENT_RELEASE_NOTES["summary"],
        "changes": list(CLIENT_RELEASE_NOTES["changes"]),
    }
    return web.json_response(
        {
            "latest_version": latest_version,
            "latest_build": latest_build,
            "apk_version_code": apk_build,
            "min_supported_build": CLIENT_MIN_SUPPORTED_BUILD,
            "update_available": update_available,
            "force_update": force_update,
            "abi": abi,
            "download_url": f"{prefix}/static/downloads/{apk_name}",
            "fallback_page_url": f"{prefix}/download",
            "file_size_mb": round(size_bytes / (1024 * 1024), 1) if size_bytes else 0.0,
            "file_size_bytes": size_bytes,
            "sha256": meta["sha256"],
            "delta_url": f"{prefix}/api/v1/client/delta?abi={abi}" if apk_ready else "",
            "delta_range_url": f"{prefix}/api/v1/client/apk?abi={abi}" if apk_ready else "",
            "release_notes": notes,
        },
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


WINDOWS_SETUP_NAME = "KOGateway-Setup.exe"
WINDOWS_SETUP_PATH = os.path.join(STATIC_DIR, "downloads", WINDOWS_SETUP_NAME)
WINDOWS_VERSION_PATH = os.path.join(STATIC_DIR, "downloads", "windows.json")
_windows_manifest_cache: dict = {}
_windows_setup_cache: dict = {}


def _windows_manifest() -> dict:
    """downloads/windows.json — версия установщика, которую положил деплой.

    Читается по mtime: новый файл подхватывается без перезапуска бэкенда,
    как и манифест Android.
    """
    try:
        stat = os.stat(WINDOWS_VERSION_PATH)
    except OSError:
        return {}
    key = (stat.st_mtime_ns, stat.st_size)
    if _windows_manifest_cache.get("key") == key:
        return _windows_manifest_cache.get("data") or {}
    try:
        with open(WINDOWS_VERSION_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    _windows_manifest_cache["key"] = key
    _windows_manifest_cache["data"] = data
    return data


def _setup_meta_sync(path: str) -> dict:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"size_bytes": os.path.getsize(path), "sha256": digest.hexdigest()}


async def _setup_meta() -> dict:
    """Размер и sha256 установщика; хэш считается в пуле и кэшируется по mtime."""
    try:
        stat = os.stat(WINDOWS_SETUP_PATH)
    except OSError:
        return {"size_bytes": 0, "sha256": ""}
    key = (stat.st_mtime_ns, stat.st_size)
    if _windows_setup_cache.get("key") == key:
        return _windows_setup_cache.get("data") or {"size_bytes": 0, "sha256": ""}
    loop = asyncio.get_running_loop()
    try:
        meta = await loop.run_in_executor(None, _setup_meta_sync, WINDOWS_SETUP_PATH)
    except OSError:
        return {"size_bytes": 0, "sha256": ""}
    _windows_setup_cache["key"] = key
    _windows_setup_cache["data"] = meta
    return meta


async def h_windows_version(request: web.Request) -> web.Response:
    """GET /api/v1/windows/version — данные автообновления Windows-клиента.

    Клиент присылает свой build; ответ говорит, есть ли свежее и куда качать.
    Пока установщик не опубликован, endpoints отвечает 200 с готовым ответом
    «обновлений нет», чтобы клиент не считал это ошибкой сети.
    """
    try:
        build = int(request.query.get("build", "0"))
    except (TypeError, ValueError):
        build = 0
    manifest = _windows_manifest()
    meta = await _setup_meta()
    latest_version = str(manifest.get("latest_version") or "").strip()
    latest_build = _positive_int(manifest.get("latest_build"), 0)
    ready = bool(meta["size_bytes"]) and bool(meta["sha256"]) and bool(latest_version)
    base = _absolute_base(request) or ""
    return web.json_response(
        {
            "latest_version": latest_version,
            "latest_build": latest_build,
            "update_available": ready and 0 < build < latest_build,
            "download_url": f"{base}/download/windows/exe" if ready else "",
            "file_size_bytes": int(meta["size_bytes"]),
            "sha256": meta["sha256"],
            "notes_url": f"{base}/download#windows" if ready else "",
        },
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


DELTA_MAX_RANGE_BYTES = 8 * 1024 * 1024


async def h_client_delta(request: web.Request) -> web.Response:
    """GET /api/v1/client/delta — список кусков опубликованного APK для дельта-обновления."""
    _, apk_path = _resolve_apk(request.query.get("abi") or "")
    meta = await _apk_meta(apk_path)
    if not meta["size_bytes"] or not meta["sha256"]:
        raise web.HTTPNotFound(text="APK is not published")
    etag = '"%s"' % meta["sha256"][:40]
    if (request.headers.get("If-None-Match") or "").strip() == etag:
        return web.Response(status=304, headers={"ETag": etag})
    try:
        blob = await asyncio.get_running_loop().run_in_executor(
            None,
            delta_mod.ensure_control,
            apk_path,
            int(meta["size_bytes"]),
            str(meta["sha256"]),
        )
    except (OSError, ValueError) as exc:
        log.warning("client delta control: %s", exc)
        raise web.HTTPServiceUnavailable(text="Delta control is unavailable") from exc
    return web.Response(
        body=blob,
        content_type="application/octet-stream",
        headers={
            "ETag": etag,
            "Cache-Control": "public, max-age=600",
            "Content-Length": str(len(blob)),
        },
    )


async def h_client_apk_range(request: web.Request) -> web.Response:
    """GET /api/v1/client/apk?start=&end= — байты опубликованного APK (end не включён)."""
    _, apk_path = _resolve_apk(request.query.get("abi") or "")
    try:
        start = int(request.query.get("start", ""))
        end = int(request.query.get("end", ""))
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="start/end must be integers")
    meta = await _apk_meta(apk_path)
    size = int(meta["size_bytes"])
    if not size:
        raise web.HTTPNotFound(text="APK is not published")
    if start < 0 or end <= start or end > size or end - start > DELTA_MAX_RANGE_BYTES:
        raise web.HTTPRequestRangeNotSatisfiable(text="bad range")
    try:
        body = await asyncio.get_running_loop().run_in_executor(
            None, delta_mod.read_range, apk_path, start, end
        )
    except (OSError, ValueError) as exc:
        log.warning("client apk range: %s", exc)
        raise web.HTTPInternalServerError(text="Range is unavailable") from exc
    return web.Response(
        body=body,
        content_type="application/octet-stream",
        headers={"Cache-Control": "no-store", "Content-Length": str(len(body))},
    )



# ---------- auth ----------
# make_session / verify_session / validate_init_data / SESSION_TTL — из api.py (общий модуль экосистемы)

# ---------- helpers ----------

def _user_id(request: web.Request) -> int:
    """Достаёт и проверяет сессию из заголовка Authorization. Бросает 401."""
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    uid = verify_session(token, config.TELEGRAM_TOKEN)
    if uid is None:
        raise web.HTTPUnauthorized(text="bad session")
    return uid


async def _json_body(request: web.Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _device_limiter():
    """Limiter живёт в FastAPI app.state; legacy aiohttp-адаптер его не видит."""
    try:
        from app.main import app as unified_app

        return getattr(unified_app.state, "device_limiter", None)
    except Exception:
        return None


# ---------- API handlers ----------

async def api_auth(request: web.Request) -> web.Response:
    body = await _json_body(request)
    init_data = str(body.get("initData") or "")
    user = validate_init_data(init_data, config.TELEGRAM_TOKEN)
    if not user or not user.get("id"):
        return web.json_response(
            {"error": "Откройте приложение внутри Telegram (через кнопку в боте) — "
                      "в браузере Telegram не передаёт данные аккаунта."},
            status=401,
        )
    uid = int(user["id"])
    token = make_session(uid, config.TELEGRAM_TOKEN)
    return web.json_response({
        "token": token,
        "user": {
            "id": uid,
            "first_name": user.get("first_name", ""),
            "username": user.get("username", ""),
        },
        "minapp_url": config.MINIAPP_URL,
    })


async def api_me(request: web.Request) -> web.Response:
    """Профиль: подписка, трафик из панели, ссылки подключения."""
    uid = _user_id(request)
    import bot as b  # lazy: избегаем циклического импорта
    now = int(time.time())
    platform = (request.query.get("platform") or "android").strip().lower()
    if platform not in ("android", "ios", "windows"):
        platform = "android"
    customer = await get_customer(uid)
    from app.services.aivpn import is_valid_aivpn_uri, schedule_aivpn_provisioning

    stored_aivpn = str((customer or {}).get("aivpn_uri") or "").strip()
    schedule_aivpn_provisioning(customer)
    result = {
        "telegram_id": uid,
        "has_subscription": bool(customer and customer.get("wdtt_password")),
        "trial_used": await has_used_trial(uid),
        "is_admin": is_admin_uid(uid),
        "bot_username": (getattr(config, "TELEGRAM_BOT_USERNAME", "") or "").strip(),
        "sub_url": "",
        "connect_url": "",
        "windows_ps_command": "",
        "wdtt_uri": "",
        "aivpn_uri": (
            stored_aivpn
            if platform in ("android", "windows") and is_valid_aivpn_uri(stored_aivpn)
            else ""
        ),
        "vapid_public_key": (getattr(config, "VAPID_PUBLIC_KEY", "") or "").strip(),
        "is_vip": bool(customer.get("is_vip")) if customer else False,
        "is_paused": bool(customer.get("is_paused")) if customer else False,
        "paused_at": int(customer.get("paused_at") or 0) if customer else 0,
        "low_data_mode": bool(customer.get("low_data_mode")) if customer else False,
        "expert_mode": bool(customer.get("expert_mode")) if customer else False,
        "agreed_to_terms_at": int(customer.get("agreed_to_terms_at") or 0) if customer else 0,
        "custom_direct_domains": _json_list(customer.get("custom_direct_domains")) if customer else [],
        "push_enabled": bool(
            (getattr(config, "VAPID_PUBLIC_KEY", "") or "").strip()
            and (getattr(config, "VAPID_PRIVATE_KEY", "") or "").strip()
        ),
        # Call bridges: активные ссылки на комнаты звонков для обхода белых списков
        "call_bridges": {},
        "whitelist_bypass_proxy_ipa": "",
    }
    if customer and customer.get("wdtt_password"):
        exp = int(customer.get("expires_at") or 0)
        plan = await get_plan(customer.get("plan_id")) or {}
        if not plan:
            from plans import ALL_PLANS_BY_ID
            plan = ALL_PLANS_BY_ID.get(customer.get("plan_id") or "") or {}
        result.update({
            "active": exp > now,

            "expires_at": exp,

            "plan": plan,

            "is_trial": (customer.get("plan_id") == "trial"),

            "server_id": customer.get("server_id"),

            "sub_id": customer.get("sub_id"),

        })
        # Device info (limiter живёт в app.state; без Redis считаем 0)
        device_count = 0
        limiter = _device_limiter()
        if limiter is not None:
            try:
                device_count = await limiter.get_device_count(uid)
            except Exception:
                device_count = 0
        plan_max_devices = plan.get("max_devices", 3)
        result.update({
            "device_count": device_count,
            "device_limit": plan_max_devices,
        })
        # Шаг 4: данные для страницы /connect и автоимпорта в приложениях
        token = (customer.get("sub_token") or customer.get("sub_id") or "").strip()
        base = (config.SUB_DOMAIN or config.SITE_URL or "").strip().rstrip("/")
        if base and not base.startswith(("http://", "https://")):
            base = "https://" + base
        if token and base:
            result["sub_url"] = f"{base}/s/{token}"
            result["connect_url"] = f"{base}/connect/{token}"
            from app.web.routes.api_v1 import windows_ps_command

            result["windows_ps_command"] = windows_ps_command(result["sub_url"])
            mobile_base = (
                config.get_mobile_sub_base()
                if hasattr(config, "get_mobile_sub_base")
                else ""
            )
            if mobile_base:
                result["sub_url_mobile"] = f"{mobile_base}/s/{token}"
        result["bot_username"] = (getattr(config, "TELEGRAM_BOT_USERNAME", "") or "").strip()
        # Ссылки для блока «информация о подписке»: сайт (продление), мини-апп в TG
        site_url = (getattr(config, "SITE_URL", "") or "").strip()
        miniapp_url = (getattr(config, "MINIAPP_URL", "") or "").strip()
        result["site_url"] = site_url
        result["renew_url"] = f"{site_url}/plans" if site_url else ""
        result["miniapp_url"] = miniapp_url
        result["bot_url"] = f"https://t.me/{result['bot_username']}" if result["bot_username"] else ""

        # Call bridges: актуальные ссылки на комнаты звонков
        bridge_manager = get_bridge_manager(getattr(b, "redis_client", None))
        bridges = await bridge_manager.get_all_bridge_links()
        result["call_bridges"] = bridges

        # Ссылка на скачивание whitelist-bypass-proxy.ipa (iOS) и .apk (Android)
        base = _absolute_base(request)
        result["whitelist_bypass_proxy_ipa"] = (
            f"{base}/static/downloads/whitelist-bypass-proxy.ipa" if base else ""
        )
        result["whitelist_bypass_proxy_apk"] = (
            f"{base}/static/downloads/whitelist-bypass.apk" if base else ""
        )
        # трафик и ссылки из панели
        try:
            client = await b.get_client(customer.get("server_id"))
            info = await client.get_user_info(customer["wdtt_password"]) or {}
            used = int(info.get("up_bytes") or 0) + int(info.get("down_bytes") or 0)
            limit_gb = int(plan.get("traffic_gb") or 0)
            result["traffic"] = {
                "used_bytes": used,
                "limit_bytes": int(limit_gb * 1024**3) if limit_gb else 0,
                "unlimited": limit_gb == 0,
            }
            links = await b.links_json(
                client,
                customer["wdtt_password"],
                customer.get("sub_token") or customer.get("sub_id"),
            )
            result["links"] = links
            preferred = "ios" if platform == "ios" else "android"
            wdtt = str((links or {}).get(preferred) or (links or {}).get("universal") or "").strip()
            if wdtt.startswith("wdtt://"):
                result["wdtt_uri"] = wdtt
        except Exception as e:
            log.warning("api_me: панель недоступна для tg %s: %s", uid, e)
            result["links"] = None
            result["traffic"] = None
    return web.json_response(result)
