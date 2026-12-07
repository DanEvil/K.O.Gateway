"""Telegram Mini App (WebApp): REST API + раздача статики.

Архитектура:
- Фронтенд (static/) открывается внутри Telegram через window.Telegram.WebApp.
- Auth: POST /api/auth с initData от Telegram -> HMAC-валидация подписи -> сессионный токен.
- Все /api/* требуют заголовок Authorization: Bearer <token>.
- Логика (выдача доступа, ссылки, оплата) переиспользует bot.py через lazy-импорт,
  чтобы не было циклического импорта.
"""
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
    customer = await get_customer(uid)
    result = {
        "telegram_id": uid,
        "has_subscription": bool(customer and customer.get("wdtt_password")),
        "trial_used": await has_used_trial(uid),
        "is_admin": is_admin_uid(uid),
        "bot_username": (getattr(config, "TELEGRAM_BOT_USERNAME", "") or "").strip(),
        "sub_url": "",
        "connect_url": "",
        "windows_ps_command": "",
        "openflux_uri": "",
        "aivpn_uri": (customer.get("aivpn_uri") or "") if customer else "",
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
        plan_max_devices = plan.get("max_devices", 1)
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
        result["bot_username"] = (getattr(config, "TELEGRAM_BOT_USERNAME", "") or "").strip()
        # Ссылки для блока «информация о подписке»: сайт (продление), мини-апп в TG
        site_url = (getattr(config, "SITE_URL", "") or "").strip()
        miniapp_url = (getattr(config, "MINIAPP_URL", "") or "").strip()
        result["site_url"] = site_url
        result["renew_url"] = f"{site_url}/plans" if site_url else ""
        result["miniapp_url"] = miniapp_url
        result["bot_url"] = f"https://t.me/{result["bot_username"]}" if result["bot_username"] else ""
        of = (customer.get("openflux_profile") or "").strip()
        if not of and config.OPENFLUX_BASE_LINK:
            try:
                from link_converter import personalize_link

                of = personalize_link(config.OPENFLUX_BASE_LINK, name=f"tg{uid}")
            except Exception:
                log.warning("openflux link personalization failed for tg %s", uid, exc_info=True)
        if of:
            result["openflux_uri"] = of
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
        except Exception as e:
            log.warning("api_me: панель недоступна для tg %s: %s", uid, e)
            result["links"] = None
            result["traffic"] = None
    return web.json_response(result)
