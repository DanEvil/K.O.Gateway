"""Единый публичный API экосистемы K.O. Gateway.

Один и тот же набор эндпоинтов монтируется и на сайте (web_app.py),
и в мини-аппе (webapp.py), и в будущих нативных приложениях:

  POST /api/v1/auth            {initData} -> {token}   (Telegram WebApp / Login Widget)
  GET  /api/v1/ecosystem       бренд + все точки входа (бот, сайт, мини-апп, приложения)
  GET  /api/v1/plans           тарифы + аддоны устройств + пробный период
  GET  /api/v1/me              Bearer-токен -> подписка, трафик, ссылки подключения
  POST /api/v1/create-payment  {plan_id} -> ссылка ЮKassa
  GET  /api/v1/check-payment   ?payment_id=... -> статус

Auth: сессионный токен (HMAC bot_token), живёт 7 дней. Для нативных
приложений — тот же механизм, что и у мини-аппа: initData от Telegram.
"""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import smtplib
import socket
import time
from collections import defaultdict, deque
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.parse import parse_qsl, unquote, urlparse

from aiohttp import web

import config

log = logging.getLogger("api")

SESSION_TTL = 86400 * 7  # 7 дней


def _json_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


# ---------- сессии и initData (общие для мини-аппа и приложений) ----------

def _sign(payload: dict, bot_token: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(bot_token.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + base64.urlsafe_b64encode(sig).decode().rstrip("=")


def make_session(user_id: int, bot_token: str) -> str:
    return _sign({"uid": user_id, "exp": int(time.time()) + SESSION_TTL}, bot_token)


def verify_session(token: str, bot_token: str) -> int | None:
    try:
        body, sig = token.split(".", 1)
        expect = base64.urlsafe_b64encode(
            hmac.new(bot_token.encode(), body.encode(), hashlib.sha256).digest()
        ).decode().rstrip("=")
        if not hmac.compare_digest(expect, sig):
            return None
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if payload.get("exp", 0) < time.time():
            return None
        return int(payload["uid"])
    except Exception:
        return None


def _init_data_variants(init_data: str) -> list[dict]:
    """Варианты разбора initData.

    Telegram отдаёт query-строку, но разные клиенты кодируют значения по-разному,
    поэтому перебираем все известные варианты декодирования:
    1. parse_qsl — стандартный разбор (+ превращается в пробел);
    2. unquote — ручной разбор без замены '+' на пробел;
    3. сырые значения — как есть в строке (percent-encoded);
    4. сырые значения с заменой '+' на пробел.
    """
    variants: list[dict] = []

    def _add(d: dict) -> None:
        if d and d not in variants:
            variants.append(d)

    try:
        _add(dict(parse_qsl(init_data, keep_blank_values=True)))
    except Exception:
        pass

    alt: dict[str, str] = {}
    raw: dict[str, str] = {}
    for part in init_data.split("&"):
        if not part:
            continue
        k, _, v = part.partition("=")
        alt[unquote(k)] = unquote(v)
        raw[k] = v
    _add(alt)
    _add(raw)
    _add({k: v.replace("+", " ") for k, v in raw.items()})
    return variants


def _init_data_secrets(bot_token: str) -> list[bytes]:
    """Варианты секретного ключа для подписи initData.

    Документация Telegram противоречива, поэтому пробуем все известные схемы:
    1. HMAC_SHA256(key=bot_token, msg="WebAppData") — актуальный Mini Apps (core.telegram.org)
    2. HMAC_SHA256(key="WebAppData", msg=bot_token) — вариант из docs.telegram-mini-apps.com
    3. SHA256(bot_token) — старая схема / Telegram Login Widget
    """
    t = bot_token.encode()
    return [
        hmac.new(t, b"WebAppData", hashlib.sha256).digest(),
        hmac.new(b"WebAppData", t, hashlib.sha256).digest(),
        hashlib.sha256(t).digest(),
    ]


def _check_strings(pairs: dict, bot_token: str) -> list[str]:
    """Варианты data-check-string.

    1. Просто пары, отсортированные по ключу (классика).
    2. С префиксом "<bot_id>:WebAppData\\n" — новый формат подписи initData
       в свежих клиентах Telegram (Bot API 9.x+).
    Пары могут включать поле signature: в свежих клиентах (меню-приложение)
    оно входит в data-check-string, в старых — нет, поэтому обе версии
    перебираются в validate_init_data.
    """
    base = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    bot_id = bot_token.split(":", 1)[0]
    return [base, f"{bot_id}:WebAppData\n{base}"]


def validate_init_data(init_data: str, bot_token: str) -> dict | None:
    """Валидирует initData от Telegram WebApp / Login Widget. Возвращает объект user или None."""
    if not init_data:
        return None
    received_hash = None
    calc = ""
    secrets = _init_data_secrets(bot_token)
    matched = False
    pairs: dict = {}
    for variant in _init_data_variants(init_data):
        received_hash = variant.pop("hash", None)
        if not received_hash:
            return None
        # Bot API 8.0+ добавил поле signature (Ed25519). В одних клиентах оно
        # входит в data-check-string, в других — нет; перебираем оба варианта.
        pairs_sets = [
            {k: v for k, v in variant.items() if k != "signature"},
            variant,
        ]
        for pairs in pairs_sets:
            for check_string in _check_strings(pairs, bot_token):
                for secret in secrets:
                    calc = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
                    if hmac.compare_digest(calc, received_hash):
                        matched = True
                        break
                if matched:
                    break
            if matched:
                break
        if matched:
            break
    if not matched:
        # ни один вариант не сошёлся — логируем причину без самих данных
        _log_init_failure(init_data, received_hash, calc)
        return None
    try:
        if abs(time.time() - int(pairs.get("auth_date", "0"))) > 86400:
            return None  # протухший initData
    except ValueError:
        return None
    try:
        return json.loads(pairs.get("user", "{}"))
    except ValueError:
        return None


def _log_init_failure(init_data: str, received_hash: str | None, calc: str) -> None:
    """Диагностика отказа валидации: только метаданные, без данных пользователя."""
    try:
        fields = [p.split("=", 1)[0] for p in init_data.split("&") if p]
    except Exception:
        fields = []
    log.warning(
        "initData: подпись не сошлась (len=%s, поля=%s, есть hash=%s, есть user=%s, "
        "есть signature=%s, расхождение=%s)",
        len(init_data), sorted(fields), bool(received_hash),
        "user" in fields, "signature" in fields,
        "совпало" if received_hash == calc else "не совпало",
    )
    # Временная отладка: включается флагом DEBUG_INIT_DATA=1 (для подбора схемы подписи).
    if os.getenv("DEBUG_INIT_DATA") == "1":
        log.warning("initData DEBUG (base64): %s",
                    base64.b64encode(init_data.encode("utf-8")).decode("ascii"))


def user_id_from_request(request: web.Request) -> int:
    """Bearer-токен -> telegram_id. Бросает 401."""
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    uid = verify_session(token, config.TELEGRAM_TOKEN)
    if uid is None:
        raise web.HTTPUnauthorized(text="bad session")
    return uid


# ---------- полезные нагрузки ----------

def bot_url(start: str = "") -> str:
    if not config.TELEGRAM_BOT_USERNAME:
        return ""
    return f"https://t.me/{config.TELEGRAM_BOT_USERNAME}" + (f"?start={start}" if start else "")


def ecosystem_payload(windows_url: str | None = None) -> dict:
    """Все точки входа экосистемы в одном ответе — для сайта, приложений, бота.

    windows_url — эффективная ссылка PWDTT из админ-панели (если None — из конфига).
    """
    return {
        "brand": config.BRAND_NAME,
        "bot": {
            "url": bot_url(),
            "bind_deep_link": bot_url("bind_<code>"),   # шаблон: код из /bind-telegram на сайте
            "ref_deep_link": bot_url("ref_<tg_id>"),
        },
        "site": {"url": config.SITE_URL},
        "miniapp": {"url": config.MINIAPP_URL},
        "apps": {
            "android": config.app_android_url(),
            "happ": "https://apps.apple.com/us/app/happ-proxy-utility/id6504287215",
            "ios_testflight": config.APP_IOS_TESTFLIGHT_URL,
            "ios_join": config.APP_IOS_JOIN_URL,
            "ios_kogateway": config.APP_IOS_KOGATEWAY_URL,
            "windows": windows_url or config.APP_WINDOWS_URL,
        },
        "api": {"version": "v1", "base": "/api/v1"},
    }


async def app_windows_url_effective() -> str:
    """Ссылка PWDTT (Windows) с учётом значения, заданного в админ-панели."""
    from db import get_app_windows_url
    return await get_app_windows_url()


def _plan_json(p: dict, addon: bool) -> dict:
    return {
        "id": p["id"], "name": p["name"], "days": p["days"],
        "price": float(p["price"]), "currency": "RUB",
        "traffic_gb": p.get("traffic_gb", 0),
        "max_devices": p.get("max_devices", 1),
        "description": p.get("description", ""),
        "addon": addon,
    }


async def plans_payload() -> dict:
    from plans import DEVICE_ADDONS, PLANS, TRIAL
    from db import list_plans
    plans = await list_plans() or PLANS
    return {
        "brand": config.BRAND_NAME,
        "plans": [_plan_json(p, False) for p in plans],
        "addons": [_plan_json(p, True) for p in DEVICE_ADDONS],
        "trial": _plan_json(TRIAL, False) | {"price": 0, "free": True},
    }


def windows_ps_command(sub_url: str) -> str:
    """Персональная PowerShell-команда для запуска клиента без установки."""
    if not sub_url:
        return ""
    getter = getattr(config, "get_active_sub_domain", None)
    base = str(getter() or "") if callable(getter) else ""
    base = (base or config.SUB_DOMAIN or config.SITE_URL or "").strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = "https://" + base
    if not base:
        base = sub_url.split("/s/", 1)[0]
    return (
        f'& ([scriptblock]::Create((irm "{base}/static/downloads/connect.ps1")))'
        f' -SubUrl "{sub_url}"'
    )


async def status_payload(uid: int, platform: str | None = None) -> dict:
    """Статус подписки пользователя: план, срок, трафик из панели, ссылки.

    `aivpn_uri` отдаётся только нативным клиентам с движком AIVPN
    (Android/Windows). iOS и веб-кабинет получают пустую строку.
    """
    from db import get_customer, get_plan, has_used_trial
    from plans import ALL_PLANS_BY_ID
    from app.services.aivpn import is_valid_aivpn_uri, schedule_aivpn_provisioning
    from app.services.sub_generator import detect_platform
    now = int(time.time())
    platform = platform or detect_platform("")
    customer = await get_customer(uid)
    stored_aivpn = str((customer or {}).get("aivpn_uri") or "").strip()
    schedule_aivpn_provisioning(customer)
    result = {
        "telegram_id": uid,
        "has_subscription": bool(customer and customer.get("wdtt_password")),
        "trial_used": await has_used_trial(uid),
        "brand": config.BRAND_NAME,
        "is_admin": is_admin_uid(uid),
        "windows_ps_command": "",
        "vapid_public_key": (getattr(config, "VAPID_PUBLIC_KEY", "") or "").strip(),
        "aivpn_uri": (
            stored_aivpn
            if platform in ("android", "windows") and is_valid_aivpn_uri(stored_aivpn)
            else ""
        ),
        "wdtt_uri": "",
        "openflux_uri": "",
    }
    if customer and customer.get("wdtt_password"):
        exp = int(customer.get("expires_at") or 0)
        plan = await get_plan(str(customer.get("plan_id") or "")) or ALL_PLANS_BY_ID.get(str(customer.get("plan_id") or "")) or {}
        result.update({
            "active": exp > now,
            "expires_at": exp,
            "plan": plan,
            "is_trial": customer.get("plan_id") == "trial",
            "server_id": customer.get("server_id"),
            "sub_id": customer.get("sub_id"),
            "is_vip": bool(customer.get("is_vip")),
            "is_paused": bool(customer.get("is_paused")),
            "paused_at": int(customer.get("paused_at") or 0),
            "low_data_mode": bool(customer.get("low_data_mode")),
            "custom_direct_domains": _json_list(customer.get("custom_direct_domains")),
            "max_devices": int(plan.get("max_devices") or 1),
        })
        # Шаг 4: данные для страницы /connect и автоимпорта в приложениях
        token = (customer.get("sub_token") or customer.get("sub_id") or "").strip()
        base = (config.SUB_DOMAIN or config.SITE_URL or "").strip().rstrip("/")
        if base and not base.startswith(("http://", "https://")):
            base = "https://" + base
        if token and base:
            result["sub_url"] = f"{base}/s/{token}"
            result["connect_url"] = f"{base}/connect/{token}"
            result["windows_ps_command"] = windows_ps_command(result["sub_url"])
            mobile_base = (
                config.get_mobile_sub_base()
                if hasattr(config, "get_mobile_sub_base")
                else ""
            )
            if mobile_base:
                result["sub_url_mobile"] = f"{mobile_base}/s/{token}"
        result["bot_username"] = (config.TELEGRAM_BOT_USERNAME or "").strip()
        # Ссылки для блока «информация о подписке»: сайт (продление), мини-апп в TG
        site_url = (getattr(config, "SITE_URL", "") or "").strip()
        miniapp_url = (getattr(config, "MINIAPP_URL", "") or "").strip()
        result["site_url"] = site_url
        result["renew_url"] = f"{site_url}/plans" if site_url else ""
        result["miniapp_url"] = miniapp_url
        result["bot_url"] = f"https://t.me/{result['bot_username']}" if result["bot_username"] else ""
        of = (customer.get("openflux_profile") or "").strip()
        if not of and config.OPENFLUX_BASE_LINK:
            try:
                from link_converter import personalize_link

                of = personalize_link(config.OPENFLUX_BASE_LINK, name=f"tg{uid}")
            except Exception:
                log.warning("openflux link personalization failed for tg %s", uid, exc_info=True)
        if of:
            result["openflux_uri"] = of
        try:
            import bot as b  # lazy: избегаем циклического импорта
            client = await b.get_client(customer.get("server_id"))
            info = await client.get_user_info(customer["wdtt_password"]) or {}
            used = int(info.get("up_bytes") or 0) + int(info.get("down_bytes") or 0)
            limit_gb = int(plan.get("traffic_gb") or 0)
            result["traffic"] = {
                "used_bytes": used,
                "limit_bytes": int(limit_gb * 1024**3) if limit_gb else 0,
                "unlimited": limit_gb == 0,
            }
            result["max_devices"] = int(info.get("max_devices") or plan.get("max_devices") or 1)
            result["devices_online"] = int(info.get("devices_online") or 0)
            links = await b.links_json(
                client,
                customer["wdtt_password"],
                customer.get("sub_token") or customer.get("sub_id"),
            )
            result["links"] = links
            # One link per platform: the iOS extension takes the "iOS — VK Turn
            # Proxy" entry, the Android app takes the full multi-hash one.
            preferred = "ios" if platform == "ios" else "android"
            wdtt = str((links or {}).get(preferred) or (links or {}).get("universal") or "").strip()
            if wdtt.startswith("wdtt://"):
                result["wdtt_uri"] = wdtt
        except Exception as e:
            log.warning("api v1 me: панель недоступна для tg %s: %s", uid, e)
            result["links"] = None
            result["traffic"] = None
    return result


# ---------- обработчики ----------

async def h_auth(request: web.Request) -> web.Response:
    """POST {initData} -> {token, user, ecosystem}."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    user = validate_init_data(str(body.get("initData") or ""), config.TELEGRAM_TOKEN)
    if not user or not user.get("id"):
        return web.json_response(
            {"error": "Откройте приложение внутри Telegram (через кнопку в боте) — "
                      "в браузере Telegram не передаёт данные аккаунта."},
            status=401,
        )
    uid = int(user["id"])
    # F01: регистрируем идентичность telegram -> uid (UNIQUE(provider, subject))
    try:
        from db import add_identity, init_db
        await init_db()
        await add_identity("telegram", str(uid), uid)
    except Exception:
        log.exception("auth: не удалось записать identity telegram для %s", uid)
    return web.json_response({
        "token": make_session(uid, config.TELEGRAM_TOKEN),
        "user": {"id": uid, "first_name": user.get("first_name", ""), "username": user.get("username", "")},
        "is_admin": is_admin_uid(uid),
        "ecosystem": ecosystem_payload(await app_windows_url_effective()),
    })

# ---------- коды подтверждения email (в памяти, живут 15 минут) ----------

_email_codes: dict[str, dict] = {}  # email -> {code, expires_at, attempts}

# Rate-limit отправки кодов: email -> очередь времён отправки (max 5 в час)
_email_send_times: dict[str, deque] = defaultdict(deque)
# Rate-limit попыток подбора кода: email -> очередь времён (max 10 в час)
_email_verify_times: dict[str, deque] = defaultdict(deque)

EMAIL_CODE_TTL = 900  # 15 минут
EMAIL_SEND_MAX_PER_HOUR = 5
EMAIL_VERIFY_MAX_PER_HOUR = 10

# Диапазон uid для email-аккаунтов: 10^9..2*10^9.
# Настоящие telegram_id меньше 10^9, поэтому пересечения с ними нет.
EMAIL_UID_BASE = 10 ** 9

def email_uid(email: str) -> int:
    """Стабильный числовой id пользователя по email.

    Использует sha256, а не hash(): встроенный hash() для строк
    рандомизируется при каждом запуске интерпретатора (PYTHONHASHSEED),
    из-за чего после рестарта сервера тот же email получал бы другой id
    и терял подписку, пробный период и привязки.
    """
    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
    return EMAIL_UID_BASE + (int(digest[:12], 16) % (10 ** 9))

def _generate_email_code() -> str:
    import random
    return f"{random.randint(100000, 999999):06d}"

def _send_email_code(to_email: str, code: str) -> bool:
    """Отправляет код подтверждения на email.
    Если SMTP не настроен — пишет код в лог (для разработки)."""
    smtp_host = os.getenv("SMTP_HOST", "")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_pass = os.getenv("SMTP_PASS", "")
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "no-reply@ko-gateway.ru")

    body = f"""\
Код подтверждения для входа в K.O. Gateway: <b>{code}</b>
Код действителен 15 минут.
Если вы не запрашивали этот код — проигнорируйте это письмо."""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = "Код подтверждения входа — K.O. Gateway"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.attach(MIMEText(body, "html"))

    if smtp_host and smtp_user and smtp_pass:
        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as s:
                s.starttls()
                s.login(smtp_user, smtp_pass)
                s.send_message(msg)
            return True
        except Exception:
            log.exception("SMTP send failed")
    # fallback: код в лог — ТОЛЬКО в явном debug-режиме, иначе OTP в логах
    if os.getenv("DEBUG_EMAIL_CODE") == "1":
        log.info(f"EMAIL CODE for {to_email}: {code}")
    else:
        log.info(f"EMAIL CODE отправлен на {to_email}")
    return True

async def h_email_send_code(request: web.Request) -> web.Response:
    """POST /api/v1/auth/email/send-code — отправить код подтверждения на email."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    email = str(body.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return web.json_response({"error": "Укажите email"}, status=400)
    # rate-limit: не более EMAIL_SEND_MAX_PER_HOUR отправок кода на один email в час
    now = time.time()
    sends = _email_send_times[email]
    while sends and now - sends[0] > 3600:
        sends.popleft()
    if len(sends) >= EMAIL_SEND_MAX_PER_HOUR:
        return web.json_response({"error": "Слишком много запросов кода. Подождите час."}, status=429)
    sends.append(now)
    code = _generate_email_code()
    _email_codes[email] = {
        "code": code,
        "expires_at": now + EMAIL_CODE_TTL,
        "attempts": 0,
    }
    if _send_email_code(email, code):
        return web.json_response({"ok": True, "email": email})
    return web.json_response({"error": "Не удалось отправить письмо"}, status=500)

async def h_email_verify(request: web.Request) -> web.Response:
    """POST /api/v1/auth/email/verify — проверить код и выдать токен."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    email = str(body.get("email") or "").strip().lower()
    code = str(body.get("code") or "").strip()
    if not email or not code:
        return web.json_response({"error": "Укажите email и код"}, status=400)
    # rate-limit: не более EMAIL_VERIFY_MAX_PER_HOUR попыток подбора в час
    now = time.time()
    attempts_log = _email_verify_times[email]
    while attempts_log and now - attempts_log[0] > 3600:
        attempts_log.popleft()
    if len(attempts_log) >= EMAIL_VERIFY_MAX_PER_HOUR:
        _email_codes.pop(email, None)
        return web.json_response({"error": "Слишком много попыток. Запросите новый код."}, status=429)
    attempts_log.append(now)
    record = _email_codes.get(email)
    if not record:
        return web.json_response({"error": "Код не найден. Запросите код повторно."}, status=400)
    if time.time() > record["expires_at"]:
        del _email_codes[email]
        return web.json_response({"error": "Код истёк. Запросите новый."}, status=400)
    record["attempts"] = int(record.get("attempts") or 0) + 1
    if record["code"] != code:
        if record["attempts"] >= 5:
            del _email_codes[email]  # код скомпрометирован/брутфорс — удаляем
            return web.json_response({"error": "Слишком много неверных попыток. Запросите новый код."}, status=429)
        return web.json_response({"error": "Неверный код."}, status=400)
    # код верный — создаём пользователя/сессию
    # F01: сначала смотрим в identities — email мог быть привязан к другому uid;
    # если нет — вычисляем uid как раньше, но проверяем, что этот uid не занят
    # другим email (иначе это хеш-коллизия — аккаунты НЕ склеиваем автоматически)
    from db import add_identity, get_identity, init_db, set_customer_email
    await init_db()
    ident = await get_identity("email", email)
    if ident:
        uid = int(ident["user_id"])
    else:
        uid = email_uid(email)
        if not await set_customer_email(uid, email):
            log.warning("F01: коллизия — uid %s (email %s) уже привязан к другому email; "
                        "склейка отклонена, нужен ручной разбор", uid, email)
            del _email_codes[email]
            return web.json_response(
                {"error": "Конфликт аккаунтов: этот адрес привязан к другому профилю. "
                          "Обратитесь к администратору."}, status=409)
        await add_identity("email", email, uid)
    del _email_codes[email]
    return web.json_response({
        "token": make_session(uid, config.TELEGRAM_TOKEN),
        "user": {"id": uid, "email": email, "first_name": email.split("@")[0]},
        "is_admin": is_admin_uid(uid),
        "ecosystem": ecosystem_payload(await app_windows_url_effective()),
    })


async def h_auth_bind_telegram(request: web.Request) -> web.Response:
    """POST /api/v1/auth/bind-telegram {code} — вход в нативном приложении по коду привязки.

    Код создаётся на сайте (раздел «Привязка Telegram») для аккаунта сайта.
    Приложение отправляет код — получает сессию этого аккаунта: под telegram_id,
    если он уже привязан, иначе под site-uid (-abs(id)), как и при оплате с сайта.
    Код одноразовым не делаем: он также используется для привязки через бота.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    code = str(body.get("code") or "").strip()
    if not code:
        return web.json_response({"error": "missing code"}, status=400)
    from db import get_bind_code, get_site_user_by_id, init_db
    await init_db()
    bind_row = await get_bind_code(code)
    if not bind_row:
        return web.json_response({"error": "Код не найден или уже использован"}, status=400)
    site_user = await get_site_user_by_id(bind_row["site_user_id"])
    if not site_user:
        return web.json_response({"error": "Аккаунт не найден"}, status=400)
    tg = site_user.get("telegram_id")
    uid = int(tg) if tg else -abs(int(site_user["id"]))
    # F01: регистрируем идентичности аккаунта (конфликт — не склеиваем, логируем)
    try:
        from db import add_identity
        if tg and not await add_identity("telegram", str(int(tg)), uid):
            log.warning("F01: telegram %s уже привязан к другому аккаунту (bind code)", tg)
        su_email = (site_user.get("email") or "").strip().lower()
        if su_email and not await add_identity("email", su_email, uid):
            log.warning("F01: email %s уже привязан к другому аккаунту (bind code)", su_email)
    except Exception:
        log.exception("bind-telegram: не удалось записать identities для uid %s", uid)
    return web.json_response({
        "ok": True,
        "token": make_session(uid, config.TELEGRAM_TOKEN),
        "user": {"id": uid, "email": site_user.get("email", "")},
        "is_admin": is_admin_uid(uid),
        "ecosystem": ecosystem_payload(await app_windows_url_effective()),
    })


async def h_auth_login_request(request: web.Request) -> web.Response:
    """POST /api/v1/auth/login-request -> {code, deep_link}.

    F04: одноразовый код входа для нативного приложения. Приложение открывает
    deep_link в Telegram (бот подтверждает код), затем опрашивает poll —
    и получает сессионный токен. Долгоживущие токены в URL не используются.
    """
    import secrets
    from db import create_login_request, init_db
    await init_db()
    code = secrets.token_urlsafe(12)
    await create_login_request(code)
    return web.json_response({
        "ok": True,
        "code": code,
        "deep_link": bot_url(f"web_login_{code}"),
        "ttl": 300,
    })


# rate-limit poll'а кодов входа: code -> очередь времён (max 60 за 5 минут)
_login_poll_times: dict[str, deque] = defaultdict(deque)


async def h_auth_login_request_poll(request: web.Request) -> web.Response:
    """POST /api/v1/auth/login-request/poll {code} -> {pending: true} | {token, user, ...}.

    Одноразовый обмен: как только бот подтвердил код, выдаём токен и помечаем
    код использованным — повторный poll тем же кодом вернёт ошибку.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    code = str(body.get("code") or "").strip()
    if not code:
        return web.json_response({"error": "missing code"}, status=400)
    now = time.time()
    polls = _login_poll_times[code]
    while polls and now - polls[0] > 300:
        polls.popleft()
    if len(polls) >= 60:
        return web.json_response({"error": "too many polls"}, status=429)
    polls.append(now)
    from db import add_identity, get_login_request, init_db, mark_login_request_used
    await init_db()
    row = await get_login_request(code)
    if not row or row.get("used"):
        return web.json_response({"error": "Код не найден или уже использован"}, status=400)
    if not row.get("telegram_id"):
        return web.json_response({"pending": True})
    await mark_login_request_used(code)
    uid = int(row["telegram_id"])
    await add_identity("telegram", str(uid), uid)
    return web.json_response({
        "ok": True,
        "token": make_session(uid, config.TELEGRAM_TOKEN),
        "user": {"id": uid, "username": row.get("username") or ""},
        "is_admin": is_admin_uid(uid),
        "ecosystem": ecosystem_payload(await app_windows_url_effective()),
    })


async def h_claim_trial(request: web.Request) -> web.Response:
    """POST /api/v1/claim-trial — активировать пробный период на 3 дня."""
    uid = user_id_from_request(request)
    from db import claim_trial, has_used_trial, mark_trial_used, release_trial, init_db
    from plans import TRIAL
    await init_db()
    if await has_used_trial(uid):
        return web.json_response({"error": "Пробный период уже использован"}, status=409)
    if not await claim_trial(uid):
        return web.json_response({"error": "Пробный период уже использован"}, status=409)
    try:
        import bot as b  # lazy: избегаем циклического импорта
        client, pwd, expires = await b.grant_access(uid, None, TRIAL)
        await mark_trial_used(uid)
        customer = await __import__("db").get_customer(uid)
        links = await b.links_json(
            client, pwd, (customer or {}).get("sub_token") or (customer or {}).get("sub_id")
        )
        return web.json_response({"ok": True, "expires_at": expires, "plan": TRIAL, "links": links})
    except Exception as e:
        await release_trial(uid)
        log.exception("api claim-trial: uid %s", uid)
        return web.json_response({"error": str(e)}, status=500)


async def h_connections(request: web.Request) -> web.Response:
    """GET /api/v1/connections — ссылки подключения по аккаунту пользователя.

    `?platform=ios` скрывает AIVPN: у iOS нет нативного движка, ключ там
    бесполезен. Для Android/Windows ключ выдаётся из кэша и при отсутствии
    ставится в фоновую очередь на провижининг.
    """
    uid = user_id_from_request(request)
    platform = (request.query.get("platform") or "").strip().lower()
    from db import get_customer, get_user_connections, init_db
    await init_db()
    customer = await get_customer(uid)
    prefs = await get_user_connections(uid)
    out: dict = {}

    # WDTT: настоящая ссылка из панели (с паролем и vk_hash)
    if customer and customer.get("wdtt_password"):
        try:
            import bot as b  # lazy: избегаем циклического импорта
            client = await b.get_client(customer.get("server_id"))
            links = await b.links_json(
                client,
                customer["wdtt_password"],
                customer.get("sub_token") or customer.get("sub_id"),
            )
            if links:
                out["wdtt"] = links.get("windows") or links.get("universal") or links.get("android")
        except Exception as e:
            log.warning("h_connections: панель недоступна для uid %s: %s", uid, e)

    # AIVPN: отдаём только настоящий ключ с s/k; старые VLESS-подобные
    # значения не показываем, чтобы телефон не получил мёртвую ссылку.
    from app.services.aivpn import is_valid_aivpn_uri, schedule_aivpn_provisioning

    schedule_aivpn_provisioning(customer)
    stored_aivpn = str((customer or {}).get("aivpn_uri") or "").strip()
    out["aivpn"] = (
        stored_aivpn
        if platform != "ios" and is_valid_aivpn_uri(stored_aivpn)
        else ""
    )

    # OpenFlux: отдаём только некритичные параметры транспорта.
    # URL документа-транспорта и секрет шифрования пользователям НЕ выдаются
    # (раньше уходили в ответе всем и попадали в настройки клиентов);
    # задаются на стороне сервера через env OPENFLUX_URL/OPENFLUX_SECRET
    # или в локальном конфиге клиента.
    out["openflux"] = {
        "transport": prefs.get("of_transport") or "yandex",
        "inbound": prefs.get("of_inbound") or "socks5",
        "codec": prefs.get("of_codec") or "batched",
    }

    # Персональная openflux:// ссылка клиента: клонируем базовую ссылку exit-ноды
    # (link_converter.personalize_link) — у каждого своя (name=tg<id>, свой doc URL
    # если задан в настройках). Secret общий с exit-нодой и не меняется.
    # Из этой же ссылки собираем vless:// на xray той же ноды (для Happ/v2rayNG).
    of_url = (prefs.get("of_url") or "").strip()
    of_link = ""
    if config.OPENFLUX_BASE_LINK:
        try:
            import link_converter
            doc = of_url if of_url.startswith(("https://", "http://")) else None
            of_link = link_converter.personalize_link(
                config.OPENFLUX_BASE_LINK, name=f"tg{uid}", doc_url=doc)
            out["openflux"]["link"] = of_link
        except Exception as e:
            log.warning("h_connections: персонализация openflux-ссылки не удалась: %s", e)
    if not of_link and of_url.startswith("openflux://"):
        of_link = of_url
    if of_link:
        try:
            import link_converter
            uuid = ((customer or {}).get("vless_uuid") or config.VLESS_UUID or "").strip()
            if uuid and config.VLESS_SERVER:
                out["vless_from_openflux"] = link_converter.openflux_to_vless(
                    of_link,
                    vless_server=config.VLESS_SERVER,
                    vless_port=config.VLESS_PORT,
                    uuid=uuid,
                    pbk=config.VLESS_PUBLIC_KEY,
                    sid=config.VLESS_SHORT_ID,
                    sni=config.VLESS_SNI,
                    fp=config.VLESS_FINGERPRINT,
                    flow=config.VLESS_FLOW,
                    security=config.VLESS_SECURITY,
                    remark=config.VLESS_REMARK,
                )
        except Exception as e:
            log.warning("h_connections: конвертация openflux->vless не удалась: %s", e)
    return web.json_response(out)


async def h_connections_save(request: web.Request) -> web.Response:
    """POST /api/v1/connections/save — сохранить настройки подключения пользователя."""
    uid = user_id_from_request(request)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    from db import init_db, set_user_connections
    await init_db()
    saved = await set_user_connections(
        uid,
        aivpn_server=body.get("aivpn_server", ""),
        of_transport=body.get("of_transport", "yandex"),
        of_url=body.get("of_url", ""),
        of_secret=body.get("of_secret", ""),
        of_inbound=body.get("of_inbound", "socks5"),
        of_codec=body.get("of_codec", "batched"),
    )
    return web.json_response({"ok": True, "connections": saved})


async def h_block_methods(request: web.Request) -> web.Response:
    """GET /api/v1/block-methods — репозиторий запрета: каталог техник блокировки."""
    try:
        import block_methods as bm
    except ImportError:
        return web.json_response({"error": "catalog unavailable"}, status=503)
    return web.json_response({
        "brand": config.BRAND_NAME,
        "methods": bm.get_catalog(),
    })


# Rate-limit диагностики: uid -> очередь времён (max 10 запросов в минуту)
_diagnose_times: dict[int, deque] = defaultdict(deque)


def _url_host_is_public(url: str) -> tuple[bool, str]:
    """True, если host из url резолвится только в публичные IP (anti-SSRF)."""
    try:
        p = urlparse(url)
    except Exception:
        return False, "bad url"
    if p.scheme not in ("http", "https"):
        return False, "scheme must be http/https"
    host = (p.hostname or "").strip().lower()
    if not host:
        return False, "missing host"
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False, "local host not allowed"
    try:
        ipaddress.ip_address(host)
        addrs = [host]  # literal IP
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        except OSError as e:
            return False, f"dns: {e}"
        addrs = sorted({i[4][0] for i in infos})
    for a in addrs:
        ip = ipaddress.ip_address(a)
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return False, f"target resolves to non-public IP ({a})"
    return True, host


async def h_block_diagnose(request: web.Request) -> web.Response:
    """POST /api/v1/block-diagnose — определить технику блокировки для сайта.

    Требует авторизации (Bearer). Цель должна резолвиться в публичный IP —
    защита от SSRF (нельзя дёргать внутренние адреса/метаданные облаков).
    """
    uid = user_id_from_request(request)  # 401 без валидного токена
    # rate-limit на пользователя
    now = time.time()
    times = _diagnose_times[uid]
    while times and now - times[0] > 60:
        times.popleft()
    if len(times) >= 10:
        return web.json_response({"error": "too many requests"}, status=429)
    times.append(now)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    url = str(body.get("url") or "").strip()
    if not url:
        return web.json_response({"error": "missing url"}, status=400)
    if "://" not in url:
        url = "https://" + url
    ok, host = _url_host_is_public(url)
    if not ok:
        log.warning("block-diagnose: отклонён URL от uid %s: %s (%s)", uid, url, host)
        return web.json_response({"error": f"target not allowed: {host}"}, status=400)
    try:
        import block_methods as bm
    except ImportError:
        return web.json_response({"error": "catalog unavailable"}, status=503)
    threshold = int(body.get("threshold_ms") or 3000)
    try:
        diag = await asyncio.to_thread(bm.diagnose, url, threshold, 8.0)
    except Exception as e:
        log.exception("block-diagnose")
        return web.json_response({"error": str(e)}, status=500)
    return web.json_response(diag)


async def h_ecosystem(request: web.Request) -> web.Response:
    return web.json_response(ecosystem_payload(await app_windows_url_effective()))


async def h_plans(request: web.Request) -> web.Response:
    return web.json_response(await plans_payload())


async def h_me(request: web.Request) -> web.Response:
    from app.services.sub_generator import detect_platform
    platform = detect_platform(request.headers.get("user-agent"))
    return web.json_response(
        await status_payload(user_id_from_request(request), platform=platform)
    )


async def h_vless_links(request: web.Request) -> web.Response:
    """GET /api/v1/vless-links — VLESS ссылка для подключения.

    Требует авторизации: в per-user режиме ссылка персональная, её выдаём
    только владельцу сессии (и заводим ему UUID, если его ещё нет).
    """
    uid = user_id_from_request(request)  # 401 без валидного Bearer-токена
    import bot as b  # lazy: избегаем циклического импорта
    if b.vless_server.enabled():
        uuid_value = await b._ensure_vless_user(uid)
        url = b._build_vless_url(vless_uuid=uuid_value) if uuid_value else None
        out = {"vless": url}
        xhttp_url = b._build_vless_xhttp_url(vless_uuid=uuid_value) if uuid_value else None
        if xhttp_url:
            out["vless_xhttp"] = xhttp_url
        return web.json_response(out)
    links = b.get_vless_only_links()
    return web.json_response({"vless": links.get("vless")})


async def h_create_payment(request: web.Request) -> web.Response:
    """POST Bearer + {plan_id} -> {payment_id, url, amount, currency}."""
    uid = user_id_from_request(request)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    plan_id = str(body.get("plan_id") or "")
    from db import add_payment, get_plan, init_db
    from plans import ALL_PLANS_BY_ID
    from payments import create_payment
    await init_db()
    plan = await get_plan(plan_id) or ALL_PLANS_BY_ID.get(plan_id)
    if not plan or plan_id == "trial":
        return web.json_response({"error": "plan not found"}, status=404)
    try:
        payment = await create_payment(plan, uid)
    except Exception as e:
        log.exception("api v1 create-payment")
        return web.json_response({"error": str(e)}, status=500)
    if not payment.get("url"):
        return web.json_response({"error": "no payment url"}, status=500)
    await add_payment(telegram_id=uid, username=str(body.get("username") or ""),
                      payment_id=payment["id"], plan_id=str(plan["id"]),
                      amount=f"{float(plan['price']):.2f}")
    return web.json_response({
        "payment_id": payment["id"], "url": payment["url"],
        "amount": float(plan["price"]), "currency": "RUB", "plan": plan["name"],
    })


async def h_check_payment(request: web.Request) -> web.Response:
    """GET /api/v1/check-payment?payment_id=... -> статус платежа (только свой)."""
    uid = user_id_from_request(request)
    from db import get_payment, init_db
    from payments import fetch_payment
    payment_id = request.query.get("payment_id")
    if not payment_id:
        return web.json_response({"error": "missing payment_id"}, status=400)
    await init_db()
    row = await get_payment(payment_id)
    if not row:
        return web.json_response({"error": "not found"}, status=404)
    # платёж должен принадлежать запрашивающему — иначе можно узнать статус чужих платежей
    if int(row.get("telegram_id") or 0) != uid:
        return web.json_response({"error": "not found"}, status=404)
    try:
        yk = await fetch_payment(payment_id)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=502)
    status = (yk or {}).get("status") or row.get("status") or "pending"
    return web.json_response({"payment_id": payment_id, "status": status})


# ---------- настройки автопродления ----------

NOTIFY_HOURS_OPTIONS = [0, 1, 3, 6, 12, 24, 48]  # 0 = не уведомлять


async def h_settings_get(request: web.Request) -> web.Response:
    """GET /api/v1/settings — текущие настройки автопродления + цена месяца."""
    from db import get_auto_renew_settings, get_plan
    from plans import ALL_PLANS_BY_ID
    from payments import recurring_supported
    uid = user_id_from_request(request)
    settings = await get_auto_renew_settings(uid)
    month = await get_plan("month") or ALL_PLANS_BY_ID.get("month") or {}
    settings.update({
        "renew_days": 30,  # автопродление всегда только на 1 месяц
        "renew_price": float(month.get("price") or 0),
        "renew_plan": month.get("name", "Month"),
        "notify_hours_options": NOTIFY_HOURS_OPTIONS,
        "brand": config.BRAND_NAME,
        # False — магазин не поддерживает рекурренты, карта не сохранится
        # и автопродление технически невозможно (None — ещё не проверяли)
        "recurring_supported": recurring_supported(),
    })
    return web.json_response(settings)


async def h_settings_post(request: web.Request) -> web.Response:
    """POST /api/v1/settings {auto_renew: bool, notify_hours: int} — галочки автопродления и уведомления."""
    from db import set_auto_renew, get_auto_renew_settings
    uid = user_id_from_request(request)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    auto_renew = bool(body.get("auto_renew"))
    try:
        notify_hours = int(body.get("notify_hours") or 0)
    except (TypeError, ValueError):
        notify_hours = 0
    if notify_hours < 0:
        notify_hours = 0
    await set_auto_renew(uid, auto_renew, notify_hours)
    return web.json_response(await get_auto_renew_settings(uid) | {
        "renew_days": 30, "brand": config.BRAND_NAME,
    })


async def h_instructions(request: web.Request) -> web.Response:
    """Пошаговые инструкции по подключению со скриншотами (единый источник — instructions.py)."""
    import instructions as instr

    plats = instr.platforms_with_windows_app(await app_windows_url_effective())
    platforms = []
    for key, p in plats.items():
        platforms.append({
            "key": key,
            "title": p["title"],
            "intro": p["intro"],
            "app_url": p.get("app_url"),
            "app_label": p.get("app_label"),
            "links": [{"url": u, "label": l} for u, l in p.get("links", [])],
            "steps": [{"img": instr.step_img(img) if img else None, "caption": cap} for img, cap in p["steps"]],
        })
    return web.json_response({
        "intro": instr.INTRO,
        "intro_plain": instr.INTRO_PLAIN,
        "platforms": platforms,
    })


# ---------- админ-панель (общая для сайта и мини-аппа) ----------

def is_admin_uid(uid: int) -> bool:
    """Админ = в конфиге ADMIN_IDS или назначен через админ-панель (БД)."""
    from db import is_admin_cached
    return uid in config.ADMIN_IDS or is_admin_cached(uid)


def _admin_only(uid: int) -> web.Response | None:
    """None, если uid — админ; иначе 403-ответ."""
    if not is_admin_uid(uid):
        return web.json_response({"error": "forbidden"}, status=403)
    return None


async def h_admin_overview(request: web.Request) -> web.Response:
    """GET /api/v1/admin — статистика, серверы с нагрузкой, последние установки. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    from db import init_db, list_servers, server_active_counts, stats
    import admin_ops
    await init_db()
    s = await stats()
    counts = await server_active_counts()
    servers = []
    for srv in await list_servers():
        servers.append({
            "id": srv["id"],
            "name": srv["name"],
            "base_url": srv["base_url"],
            "ssh_host": srv.get("ssh_host"),
            "ssh_port": srv.get("ssh_port"),
            "ssh_user": srv.get("ssh_user"),
            "active_users": counts.get(srv["id"], 0),
        })
    return web.json_response({
        "stats": s,
        "server_max_users": config.SERVER_MAX_USERS,
        "servers": servers,
        "installs": [admin_ops.public_install(i) for i in admin_ops.list_installs()],
        "install_running": admin_ops.any_install_running(),
    })


async def h_admin_add_server(request: web.Request) -> web.Response:
    """POST /api/v1/admin/servers {name, host, ssh_port, ssh_user, ssh_password} — автоустановка панели по SSH. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    name = str(body.get("name") or "").strip()
    host = str(body.get("host") or "").strip()
    ssh_user = str(body.get("ssh_user") or "").strip()
    ssh_password = str(body.get("ssh_password") or "")
    try:
        ssh_port = int(body.get("ssh_port") or 22)
    except (TypeError, ValueError):
        ssh_port = 0
    if not name or not host or not ssh_user or not ssh_password or not (1 <= ssh_port <= 65535):
        return web.json_response(
            {"error": "Заполните все поля: имя, IP, порт SSH (1–65535), логин и пароль."},
            status=400,
        )
    import admin_ops
    rec = admin_ops.start_install(name, host, ssh_port, ssh_user, ssh_password)
    log.info("api-admin tg=%s запустил автоустановку сервера «%s» (%s:%s, user=%s)", uid, name, host, ssh_port, ssh_user)
    return web.json_response({"ok": True, "install": admin_ops.public_install(rec)}, status=202)


async def h_admin_installs(request: web.Request) -> web.Response:
    """GET /api/v1/admin/installs — статусы установок серверов. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    import admin_ops
    return web.json_response({
        "installs": [admin_ops.public_install(i) for i in admin_ops.list_installs()],
        "install_running": admin_ops.any_install_running(),
    })


# ---------- VK-хеши (звонки) клиентов ----------

async def h_admin_backfill_vk(request: web.Request) -> web.Response:
    """POST /api/v1/admin/backfill-vk — добить VK-хеши до VK_HASHES_PER_USER (4) всем
    активным клиентам, у кого их меньше. Долгая операция — выполняется фоном, ответ 202.
    Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny

    import bot as b  # lazy: избегаем циклического импорта

    async def _bg() -> None:
        try:
            result = await b.backfill_vk_hashes()
            log.info("api-admin tg=%s: backfill VK-хешей завершён: %s", uid, result)
        except Exception:
            log.exception("api-admin tg=%s: backfill VK-хешей упал", uid)

    asyncio.create_task(_bg())
    log.info("api-admin tg=%s запустил backfill VK-хешей до %s", uid, config.VK_HASHES_PER_USER)
    return web.json_response(
        {"ok": True, "started": True, "target": config.VK_HASHES_PER_USER}, status=202
    )


# ---------- пул VK-токенов (админка) ----------

VK_TOKEN_ADD_LIMIT = 100


def _vk_token_public(token: dict) -> dict:
    """Публичное представление токена: секрет не уходит в браузер."""
    from app.db.database import VK_REAUTH_MARKER

    secret = str(token.get("access_token") or "")
    preview = (secret[:6] + "…") if len(secret) > 6 else ("•" * len(secret))
    last_error = str(token.get("last_error") or "")
    return {
        "id": int(token["id"]),
        "label": token.get("label") or "",
        "auth_kind": token.get("auth_kind") or "cookies",
        "assigned_users": int(token.get("assigned_users") or 0),
        "max_users": int(token.get("max_users") or 0),
        "error_count": int(token.get("error_count") or 0),
        "cooldown_until": str(token.get("cooldown_until") or "") or None,
        "is_active": bool(token.get("is_active")),
        "last_used_at": str(token.get("last_used_at") or "") or None,
        "last_error": last_error,
        "needs_refresh": last_error.startswith(VK_REAUTH_MARKER),
        "secret_preview": preview,
    }


def _vk_detect_auth_kind(secret: str) -> str:
    """Прямой бессрочный токен VK (Kate Mobile / Android, scope=offline)."""
    value = str(secret or "").strip()
    return "token" if value.startswith(("vk1.a.", "vk1.")) else "cookies"


def _parse_vk_token_lines(
    raw_lines: list[str] | str, default_max_users: int
) -> list[dict]:
    """Строки ``label|cookies|max_users`` или прямой токен ``vk1.a....`` -> пул.

    Строка без разделителя, начинающаяся с ``vk1.``, принимается как готовый
    access_token и получает метку из хвоста токена — обмен cookies через
    веб-сессию для неё не нужен.
    """
    if isinstance(raw_lines, str):
        raw_lines = raw_lines.splitlines()
    items: list[dict] = []
    seen: set[str] = set()
    for line in raw_lines[:VK_TOKEN_ADD_LIMIT]:
        text = str(line or "").strip()
        if not text or text.startswith("#"):
            continue
        parts = [part.strip() for part in text.split("|")]
        if len(parts) < 2:
            if _vk_detect_auth_kind(text) == "token":
                label = f"vk-{text[-8:]}"
                secret = text
                max_users = default_max_users
            else:
                continue
        else:
            label = parts[0]
            if len(parts) > 2 and parts[-1].isdigit():
                secret = "|".join(parts[1:-1])
                max_users = max(1, int(parts[-1]))
            else:
                secret = "|".join(parts[1:])
                max_users = default_max_users
        if not label or not secret or label in seen:
            continue
        seen.add(label)
        items.append({
            "label": label,
            "access_token": secret,
            "auth_kind": _vk_detect_auth_kind(secret),
            "max_users": max_users,
        })
    return items


async def h_admin_vk_tokens(request: web.Request) -> web.Response:
    """GET /api/v1/admin/vk-tokens — пул аккаунтов, нагрузка, карантин. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    from app.services.wdtt_manager import WDTTTokenManager

    manager = WDTTTokenManager()
    tokens = await manager.list_tokens()
    return web.json_response({
        "tokens": [_vk_token_public(token) for token in tokens],
        "pool": await manager.capacity(),
    })


async def h_admin_vk_tokens_add(request: web.Request) -> web.Response:
    """POST /api/v1/admin/vk-tokens — массово добавить аккаунты.

    Тело: ``{"tokens": ["label|cookies", ...]}`` или ``{"text": "label|cookies\\n…"}``
    и необязательный ``default_max_users``. Только админ.
    """
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    try:
        default_max_users = int(body.get("default_max_users") or config.VK_TOKEN_MAX_USERS)
    except (TypeError, ValueError):
        default_max_users = config.VK_TOKEN_MAX_USERS
    default_max_users = max(1, min(default_max_users, 10_000))
    raw = body.get("tokens") or body.get("lines") or body.get("text") or ""
    items = _parse_vk_token_lines(raw, default_max_users)
    if not items:
        return web.json_response(
            {"error": "Добавьте строки вида «метка|cookies» или прямой токен vk1.a...."},
            status=400,
        )
    from app.services.wdtt_manager import WDTTTokenManager

    saved = await WDTTTokenManager().add_tokens(items, default_max_users=default_max_users)
    log.info("api-admin tg=%s добавил VK-токенов в пул: %s", uid, len(saved))
    return web.json_response({
        "ok": True,
        "added": len(saved),
        "tokens": [_vk_token_public(token) for token in saved],
    })


async def _vk_token_id_from_body(request: web.Request) -> tuple[int | None, web.Response | None]:
    try:
        body = await request.json()
        token_id = int(body.get("id"))
    except Exception:
        return None, web.json_response({"error": "bad json или id"}, status=400)
    if token_id <= 0:
        return None, web.json_response({"error": "bad id"}, status=400)
    return token_id, None


async def h_admin_vk_tokens_reset(request: web.Request) -> web.Response:
    """POST /api/v1/admin/vk-tokens/reset {id} — снять карантин и обнулить ошибки."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    token_id, error = await _vk_token_id_from_body(request)
    if error:
        return error
    from app.services.wdtt_manager import WDTTTokenManager

    await WDTTTokenManager().reset(token_id)
    log.info("api-admin tg=%s сбросил карантин VK-токена #%s", uid, token_id)
    return web.json_response({"ok": True, "id": token_id})


async def h_admin_vk_tokens_remove(request: web.Request) -> web.Response:
    """POST /api/v1/admin/vk-tokens/remove {id} — убрать аккаунт из выдачи."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    token_id, error = await _vk_token_id_from_body(request)
    if error:
        return error
    from app.services.wdtt_manager import WDTTTokenManager

    await WDTTTokenManager().remove(token_id)
    log.info("api-admin tg=%s снял VK-токен #%s с выдачи", uid, token_id)
    return web.json_response({"ok": True, "id": token_id})


# ---------- управление администраторами (через админ-панель) ----------

async def h_admin_admins(request: web.Request) -> web.Response:
    """GET /api/v1/admin/admins — список админов (конфиг + назначенные) и инвайт-ссылки. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    from db import list_admin_invites, list_admins
    db_admins = await list_admins()
    have = {a["telegram_id"] for a in db_admins}
    admins = [
        {
            "telegram_id": a["telegram_id"],
            "source": a["source"],
            "added_by": a.get("added_by"),
            "created_at": a["created_at"],
        }
        for a in db_admins
    ]
    for env_id in sorted(set(config.ADMIN_IDS) - have):
        admins.append({"telegram_id": env_id, "source": "env", "added_by": None, "created_at": 0})
    admins.sort(key=lambda a: a["telegram_id"])
    invites = [
        {
            "code": i["code"],
            "url": bot_url(f"admin_{i['code']}"),
            "used": bool(i["used"]),
            "used_by": i.get("used_by"),
            "created_at": i["created_at"],
        }
        for i in await list_admin_invites()
    ]
    return web.json_response({"admins": admins, "invites": invites})


def _tg_id_from(body: dict) -> int | None:
    raw = body.get("telegram_id")
    if raw is None:
        return None
    try:
        tg = int(raw)
    except (TypeError, ValueError):
        return None
    return tg if tg > 0 else None


async def h_admin_add_admin(request: web.Request) -> web.Response:
    """POST /api/v1/admin/admins {telegram_id} — назначить админа по Telegram ID. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    tg = _tg_id_from(body)
    if tg is None:
        return web.json_response({"error": "Нужен положительный telegram_id."}, status=400)
    from db import add_admin
    await add_admin(tg, added_by=uid, source="manual")
    log.info("api-admin tg=%s назначил администратора tg=%s", uid, tg)
    return web.json_response({"ok": True, "telegram_id": tg, "is_admin": True})


async def h_admin_remove_admin(request: web.Request) -> web.Response:
    """POST /api/v1/admin/admins/remove {telegram_id} — снять админа, назначенного через панель. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    tg = _tg_id_from(body)
    if tg is None:
        return web.json_response({"error": "Нужен положительный telegram_id."}, status=400)
    if tg in config.ADMIN_IDS:
        return web.json_response(
            {"error": "Этот админ задан в конфиге (ADMIN_IDS) — удалите его там."}, status=400
        )
    if tg == uid:
        return web.json_response({"error": "Нельзя снять самого себя."}, status=400)
    from db import remove_admin
    if not await remove_admin(tg):
        return web.json_response({"error": "Админ не найден."}, status=404)
    log.info("api-admin tg=%s снял администратора tg=%s", uid, tg)
    return web.json_response({"ok": True, "telegram_id": tg})


async def h_admin_create_invite(request: web.Request) -> web.Response:
    """POST /api/v1/admin/invites — создать одноразовую ссылку-приглашение в админы. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    from db import create_admin_invite
    inv = await create_admin_invite(created_by=uid)
    url = bot_url(f"admin_{inv['code']}")
    log.info("api-admin tg=%s создал инвайт-ссылку в админы %s", uid, inv["code"])
    return web.json_response({"ok": True, "code": inv["code"], "url": url}, status=201)


async def h_admin_revoke_invite(request: web.Request) -> web.Response:
    """POST /api/v1/admin/invites/revoke {code} — отозвать неиспользованное приглашение. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    code = str(body.get("code") or "").strip()
    if not code:
        return web.json_response({"error": "Нужен code."}, status=400)
    from db import revoke_admin_invite
    if not await revoke_admin_invite(code):
        return web.json_response({"error": "Приглашение не найдено или уже использовано."}, status=404)
    log.info("api-admin tg=%s отозвал инвайт %s", uid, code)
    return web.json_response({"ok": True, "code": code})


# ---------- настройки экосистемы (ссылка PWDTT для Windows и др.) ----------

def _valid_http_url(url: str) -> bool:
    return (
        0 < len(url) <= 2048
        and (url.startswith("https://") or url.startswith("http://"))
        and " " not in url
    )


async def h_admin_settings_get(request: web.Request) -> web.Response:
    """GET /api/v1/admin/settings — текущие настройки (ссылка PWDTT Windows). Только админ.

    OpenFlux URL/секрет сюда не входят: они не должны покидать сервер.
    """
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    from db import get_setting
    return web.json_response({
        "app_windows_url": await app_windows_url_effective(),
        "app_windows_url_custom": (await get_setting("app_windows_url")) or "",
    })


async def h_admin_settings_post(request: web.Request) -> web.Response:
    """POST /api/v1/admin/settings {app_windows_url} — задать ссылку PWDTT (Windows) в подписке/инструкциях. Только админ."""
    uid = user_id_from_request(request)
    deny = _admin_only(uid)
    if deny:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    url = str(body.get("app_windows_url") or "").strip()
    from db import conn, set_setting
    if not url:
        # пустое значение — сброс на дефолт из конфига
        async with conn() as db:
            await db.execute("DELETE FROM settings WHERE key = 'app_windows_url'")
            await db.commit()
        log.info("api-admin tg=%s сбросил ссылку PWDTT на дефолт", uid)
        return web.json_response({"ok": True, "app_windows_url": await app_windows_url_effective(), "reset": True})
    if not _valid_http_url(url):
        return web.json_response({"error": "Ссылка должна начинаться с https:// или http:// (без пробелов)."}, status=400)
    await set_setting("app_windows_url", url)
    log.info("api-admin tg=%s задал ссылку PWDTT: %s", uid, url)
    return web.json_response({"ok": True, "app_windows_url": url})


def register_v1_routes(app: web.Application, prefix: str = "/api/v1") -> None:
    """Монтирует единый API экосистемы в aiohttp-приложение (сайт или мини-апп)."""
    app.router.add_post(f"{prefix}/auth", h_auth)
    app.router.add_post(f"{prefix}/auth/bind-telegram", h_auth_bind_telegram)
    app.router.add_post(f"{prefix}/auth/login-request", h_auth_login_request)
    app.router.add_post(f"{prefix}/auth/login-request/poll", h_auth_login_request_poll)
    app.router.add_post(f"{prefix}/auth/email/send-code", h_email_send_code)
    app.router.add_post(f"{prefix}/auth/email/verify", h_email_verify)
    app.router.add_post(f"{prefix}/claim-trial", h_claim_trial)
    app.router.add_get(f"{prefix}/connections", h_connections)
    app.router.add_get(f"{prefix}/block-methods", h_block_methods)
    app.router.add_post(f"{prefix}/block-diagnose", h_block_diagnose)
    app.router.add_post(f"{prefix}/connections/save", h_connections_save)
    app.router.add_get(f"{prefix}/ecosystem", h_ecosystem)
    app.router.add_get(f"{prefix}/plans", h_plans)
    app.router.add_get(f"{prefix}/me", h_me)
    # Версия Android-клиента для автообновления (публично, без авторизации).
    from app.web.routes.api_miniapp import h_client_version

    app.router.add_get(f"{prefix}/client/version", h_client_version)
    app.router.add_get(f"{prefix}/vless-links", h_vless_links)
    app.router.add_post(f"{prefix}/create-payment", h_create_payment)
    app.router.add_get(f"{prefix}/check-payment", h_check_payment)
    app.router.add_get(f"{prefix}/settings", h_settings_get)
    app.router.add_post(f"{prefix}/settings", h_settings_post)
    app.router.add_get(f"{prefix}/instructions", h_instructions)
    app.router.add_get(f"{prefix}/admin", h_admin_overview)
    app.router.add_post(f"{prefix}/admin/servers", h_admin_add_server)
    app.router.add_get(f"{prefix}/admin/installs", h_admin_installs)
    app.router.add_post(f"{prefix}/admin/backfill-vk", h_admin_backfill_vk)
    app.router.add_get(f"{prefix}/admin/vk-tokens", h_admin_vk_tokens)
    app.router.add_post(f"{prefix}/admin/vk-tokens", h_admin_vk_tokens_add)
    app.router.add_post(f"{prefix}/admin/vk-tokens/reset", h_admin_vk_tokens_reset)
    app.router.add_post(f"{prefix}/admin/vk-tokens/remove", h_admin_vk_tokens_remove)
    app.router.add_get(f"{prefix}/admin/admins", h_admin_admins)
    app.router.add_post(f"{prefix}/admin/admins", h_admin_add_admin)
    app.router.add_post(f"{prefix}/admin/admins/remove", h_admin_remove_admin)
    app.router.add_post(f"{prefix}/admin/invites", h_admin_create_invite)
    app.router.add_post(f"{prefix}/admin/invites/revoke", h_admin_revoke_invite)
    app.router.add_get(f"{prefix}/admin/settings", h_admin_settings_get)
    app.router.add_post(f"{prefix}/admin/settings", h_admin_settings_post)
