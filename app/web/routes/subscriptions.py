import urllib.parse
"""Веб-сайт продажи подписок WDTT (доступ без VPN).

Работает параллельно с Telegram-ботом, использует ту же SQLite БД,
ту же логику оплаты через ЮКassa и тот же клиент панели WDTT (wdtt.py).

Маршруты:
  GET  /                      — главная: тарифы, вход/регистрация
  GET  /auth/telegram         — приём данных от Telegram Login Widget
  GET  /profile               — профиль: подписка, срок, трафик, ссылка wdtt://
  GET  /buy/<plan_id>         — создать платёж ЮKassa для тарифа
  GET  /pay/success           — возврат после успешной оплаты
  GET  /pay/cancel            — возврат после отмены
  POST /yookassa-webhook      — вебхук ЮKassa (мгновенное уведомление)
  GET  /instruction           — инструкция подключения (Android/iOS)
  GET  /admin/*               — админ-панель (только ADMIN_IDS)
  GET  /logout                — выход

Сессии: простые cookie-сессии (session_id в httpOnly cookie).
Аутентификация: Telegram Login Widget (проверка подписи через бота).
"""

import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone

import aiohttp
from aiohttp import web

from config import (
    ADMIN_IDS, TELEGRAM_TOKEN, RETURN_URL, DB_PATH,
    YOOKASSA_SHOP_ID, YOOKASSA_SECRET_KEY,
    WEBHOOK_SKIP_IP_CHECK, SITE_URL,
)
import config
from server_select import pick_least_loaded_server_id
from db import (
    conn as db_conn, init_db, get_customer, get_customer_by_subscription_token, upsert_customer,
    add_payment, get_payment, list_payments, get_plan, list_plans,
    claim_trial, release_trial, list_servers, stats, get_server, server_active_counts,
    get_referrals_count, get_site_user_by_email,
    get_site_user_by_id, get_site_user_by_telegram_id,
    generate_referral_code, add_site_referral, get_site_referrals_count,
    get_site_user_by_referral_code,
    create_login_request, confirm_login_request, get_login_request, mark_login_request_used,
    is_admin_cached, list_admins, list_admin_invites,
    add_admin, remove_admin, create_admin_invite, revoke_admin_invite,
    get_app_windows_url, set_setting,
    save_site_session, get_site_session, delete_site_session, prune_site_sessions,
)
from payments import create_payment, fetch_payment
from plans import PLANS, TRIAL, ALL_PLANS_BY_ID
from wdtt import WdttClient, WdttError

log = logging.getLogger("web")

# ---------- брендинг ----------
BRAND = os.getenv("BRAND_NAME", "K.O. Gateway").strip()
BOT_USERNAME = os.getenv("TELEGRAM_BOT_USERNAME", "").strip()
APP_ANDROID_URL = os.getenv(
    "APP_ANDROID_URL",
    "/download/apk",
).strip()
APP_WINDOWS_URL = os.getenv(
    "APP_WINDOWS_URL",
    "https://github.com/ildarmaga/wdtt/releases/download/v1.5.76/pwdtt-client-windows-amd64.exe",
).strip()


def _brand_html() -> str:
    """Бренд в шапке: первое слово обычное, остальное акцентным."""
    parts = BRAND.split(" ", 1)
    if len(parts) == 2:
        return f"{html.escape(parts[0])}<span> {html.escape(parts[1])}</span>"
    return html.escape(BRAND)


def _links_html(links: dict) -> str:
    """Ссылки подключения — так же, как в мини-приложении (по одной на платформу)."""
    labels = (
        ("unified", "🔗 Единая ссылка подписки"),
        ("ios", "🍏 iOS"),
        ("android", "🤖 Android"),
        ("windows", "🪟 Windows — PWDTT"),
        ("universal", "🔗 Универсальная ссылка"),
    )
    rows = []
    for key, label in labels:
        url = (links or {}).get(key)
        if not url:
            continue
        rows.append(
            f'<h4>{html.escape(label)}</h4>'
            f'<div class="mono"><code>{html.escape(str(url))}</code></div>'
        )
    if not rows:
        return '<p style="color:var(--muted);font-size:.85rem">Ссылка временно недоступна.</p>'
    return "".join(rows)


def _site_return_url() -> str:
    """URL возврата с сайта после оплаты.

    ЮKassa не принимает пустой payment_id в return_url, поэтому идентификатор
    платежа подставляется на странице успеха по последнему платежу пользователя.
    """
    base = SITE_URL or ""
    return f"{base}/pay/success" if base else RETURN_URL


def _sub_id(session: dict) -> int:
    """Идентификатор подписки для пользователя сайта.

    Если Telegram привязан — это его telegram_id, иначе — псевдо-id сайта
    (отрицательный site_user_id). Псевдо-id позволяет покупать подписку без
    привязки Telegram; при привязке запись переносится на реальный telegram_id.
    """
    tg = session.get("telegram_id")
    if tg:
        return int(tg)
    return -abs(int(session.get("site_user_id") or 0))


def _bot_link(start: str = "") -> str:
    """Ссылка на бота в Telegram, опционально с deep-link параметром start."""
    if not BOT_USERNAME:
        return ""
    suffix = f"?start={start}" if start else ""
    return f"https://t.me/{BOT_USERNAME}{suffix}"

# ---------- сессии сайта ----------
SESSION_TTL = int(os.getenv("WEB_SESSION_TTL", str(30 * 86400)))
SESSION_MAX = int(os.getenv("WEB_SESSION_MAX", "10000"))


async def _prune_sessions() -> None:
    await prune_site_sessions(SESSION_MAX)


async def _session_from_ksid(request: web.Request) -> dict | None:
    """Кабинет SPA ходит с HMAC-cookie ksid; старые страницы ждут session_id."""
    token = request.cookies.get("ksid")
    if not token:
        return None
    from app.core.security import verify_website_session
    from app.services.account_identity import resolve_canonical_uid

    uid = verify_website_session(token, config.TELEGRAM_TOKEN)
    if uid is None:
        return None
    uid = await resolve_canonical_uid(int(uid))
    if uid is None:
        return None
    customer = await get_customer(uid)
    if not customer:
        return None
    if uid < 0:
        site_user = await get_site_user_by_id(-uid)
        if not site_user:
            return None
        return {
            "site_user_id": int(site_user["id"]),
            "email": site_user.get("email"),
            "username": site_user.get("username") or customer.get("username"),
            "telegram_id": site_user.get("telegram_id"),
        }
    site_user = await get_site_user_by_telegram_id(uid)
    if not site_user:
        email = str(customer.get("email") or "").strip().lower()
        if not email:
            return None
        site_user = await _ensure_site_user_for_customer(customer, email, None)
    return {
        "site_user_id": int(site_user["id"]),
        "email": site_user.get("email") or customer.get("email"),
        "username": site_user.get("username") or customer.get("username"),
        "telegram_id": site_user.get("telegram_id") or uid,
    }


async def _get_session(request: web.Request) -> dict | None:
    sid = request.cookies.get("session_id")
    if sid:
        session = await get_site_session(sid)
        if session:
            return session
    return await _session_from_ksid(request)

# ---------- пароли (site_users) ----------

import re
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

def _is_valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email)) and len(email) <= 254

def _hash_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    pwd_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return salt + ":" + pwd_hash.hex()

def _check_password(password: str, stored: str) -> bool:
    try:
        salt, hex_hash = stored.split(":", 1)
        pwd_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
        return hmac.compare_digest(pwd_hash.hex(), hex_hash)
    except (ValueError, AttributeError):
        return False


async def _customer_by_email(email: str) -> dict | None:
    async with db_conn() as db:
        cur = await db.execute(
            "SELECT * FROM customers WHERE lower(email) = ?", (email,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def _customer_password_ok(email: str, password: str) -> dict | None:
    """Проверить пароль из канонической таблицы customers (Mini App / JSON-API)."""
    from app.core.security import verify_password as _verify_customer_password

    customer = await _customer_by_email(email)
    if not customer or not customer.get("password_hash"):
        return None
    return customer if _verify_customer_password(password, customer["password_hash"]) else None


async def _ensure_site_user_for_customer(
    customer: dict, email: str, password: str | None
) -> dict:
    """Завести (или обновить) запись site_users под пароль из customers.

    Старые страницы хранят пароль в своём формате, поэтому после успешного
    входа через кабинет он перезаписывается тем же значением — иначе один и
    тот же email принимал бы разные пароли на разных страницах.
    """
    from app.services.account_identity import canonical_customer_id, reconcile_legacy_customer

    tg = customer.get("telegram_id")
    tg_id = int(tg) if tg is not None else None
    new_hash = _hash_password(password) if password else None
    site_user = await get_site_user_by_email(email)
    if site_user:
        canonical = canonical_customer_id(site_user)
        if site_user.get("telegram_id") is None and tg_id is not None:
            if tg_id != canonical:
                await reconcile_legacy_customer(
                    site_user,
                    email=email,
                    password_hash=customer.get("password_hash"),
                    source_uid=tg_id,
                )
                site_user = await get_site_user_by_email(email) or site_user
        if new_hash:
            async with db_conn() as db:
                await db.execute(
                    "UPDATE site_users SET password_hash = ? WHERE id = ?",
                    (new_hash, int(site_user["id"])),
                )
        return dict(site_user)

    if tg_id is not None:
        async with db_conn() as db:
            cur = await db.execute(
                "SELECT * FROM site_users WHERE telegram_id = ?", (tg_id,)
            )
            row = await cur.fetchone()
        if row:
            site_user = dict(row)
            if new_hash:
                async with db_conn() as db:
                    await db.execute(
                        "UPDATE site_users SET email = ?, password_hash = ? WHERE id = ?",
                        (email, new_hash, int(site_user["id"])),
                    )
                site_user["email"] = email
            return site_user

    referral_code = generate_referral_code()
    username = (email.split("@")[0] or email)[:64]
    stored_hash = new_hash or _hash_password(secrets.token_urlsafe(32))
    async with db_conn() as db:
        cur = await db.execute(
            "INSERT INTO site_users (email, username, password_hash, telegram_id, "
            "referral_code, created_at) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (
                email, username, stored_hash, tg_id,
                referral_code, int(time.time()),
            ),
        )
        row = await cur.fetchone()
        site_user_id = int(row["id"] if row else cur.lastrowid)
    return {
        "id": site_user_id,
        "email": email,
        "username": username,
        "telegram_id": tg_id,
        "referral_code": referral_code,
    }

# ---------- сессия сайта ----------

_get_site_session = _get_session

async def set_site_session(response: web.Response, site_user: dict) -> None:
    sid = uuid.uuid4().hex
    created = int(time.time())
    sess = {
        "site_user_id": int(site_user["id"]),
        "email": site_user["email"],
        "username": site_user.get("username"),
        "telegram_id": site_user.get("telegram_id"),
        "created": created,
    }
    await save_site_session(sid, sess, created + SESSION_TTL, SESSION_MAX)
    response.set_cookie(
        "session_id", sid, max_age=SESSION_TTL, httponly=True,
        secure=config.WEB_COOKIE_SECURE, samesite="Lax", path="/",
    )

async def _require_site_session(request: web.Request) -> dict:
    s = await _get_site_session(request)
    if not s:
        raise web.HTTPFound("/login")
    return s

def _is_admin(telegram_id: int) -> bool:
    return telegram_id in ADMIN_IDS or is_admin_cached(telegram_id)

# ---------- вспомогательные HTML ----------

_FAVICON = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E"
    "%3Ccircle cx='50' cy='50' r='48' fill='%23e01e2b'/%3E"
    "%3Ctext x='50' y='66' font-size='40' font-family='Arial,Helvetica,sans-serif' "
    "font-weight='bold' fill='white' text-anchor='middle'%3EK.O.%3C/text%3E"
    "%3C/svg%3E"
)

def _site_nav_html(active: str, session: dict | None) -> str:
    """Вкладки сайта — по аналогии с навигацией Telegram Mini App.

    В Mini App экраны переключаются нижней панелью; на сайте те же разделы
    живут в шапке: Главная, Тарифы, Инструкция, Профиль (и Админ для админов).
    """
    items = [
        ("/", "🏠", "Главная"),
        ("/plans", "🛒", "Тарифы"),
        ("/instruction", "📖", "Инструкция"),
    ]
    if session:
        items.append(("/profile", "👤", "Профиль"))
    else:
        items.append(("/login", "🔐", "Вход"))
    tg_id = (session or {}).get("telegram_id")
    if tg_id and _is_admin(int(tg_id)):
        items.append(("/admin", "🛠", "Админ"))
    links = "".join(
        f'<a href="{href}" class="{"active" if label == active else ""}">'
        f'<span class="ico" aria-hidden="true">{ico}</span>{label}</a>'
        for href, ico, label in items
    )
    return f'<nav class="nav" aria-label="Разделы сайта">{links}</nav>'


def _page(title: str, body: str, session: dict | None = None, active: str = "", subtitle: str = "") -> str:
    # Шапка сайта: бренд, вкладки-разделы и кнопка «Бот в Telegram».
    # subtitle — как <small> под заголовком в Mini App (headHtml).
    tg_btn = (
        f"<a class='tg-btn' href='{_bot_link()}' target='_blank' rel='noopener'>"
        f"<svg class='tg-ico' viewBox='0 0 24 24' aria-hidden='true'><path fill='currentColor' d="
        f"\"M21.9 4.3 18.9 19c-.2 1-.8 1.2-1.6.8l-4.4-3.3-2.1 2c-.2.2-.4.4-.9.4l.3-4.5 8.2-7.4c.4-.3-.1-.5-.5-.2L7.9 13.3 3.5 11.8c-1-.3-1-1 .2-1.4l16.6-6.4c.8-.3 1.5.2 1.6 1.3z\"/></svg>"
        f"<span>Бот в Telegram</span></a>"
    ) if BOT_USERNAME else ""
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#090D16">
<meta name="description" content="{html.escape(BRAND)} — управление подпиской, подключение и оплата">
<meta property="og:title" content="{html.escape(title)} — {html.escape(BRAND)}">
<meta property="og:description" content="Подписка и подключение без VPN: Android, iOS, Windows">
<meta property="og:type" content="website">
<link rel="icon" href="{_FAVICON}">
<link rel="stylesheet" href="/static/site.css">
<link rel="stylesheet" href="/static/tv.css?v=20261213b">
<title>K.O.Gateway</title>
<script src="/static/tv.js?v=20261213b"></script>
</head>
<body>
<a class="skip-link" href="#main">Перейти к содержимому</a>
<header class="topbar">
  <div class="brand">{_brand_html()}</div>
  <div class="topbar-right">{tg_btn}</div>
</header>
{_site_nav_html(active, session)}
<main id="main">
<h1 class="page-title">{html.escape(title)}</h1>
{"<p class='page-sub'>" + html.escape(subtitle) + "</p>" if subtitle else ""}
{body}
</main>
<script src="/static/site.js"></script>
</body>
</html>"""

def _csrf_check_telegram(data: dict) -> bool:
    """Проверка подписи Telegram Login Widget."""
    if not TELEGRAM_TOKEN:
        return False
    check_hash = data.pop("hash", None)
    if not check_hash:
        return False
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()) if v is not None)
    secret_key = hashlib.sha256(TELEGRAM_TOKEN.encode()).digest()
    calc_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(calc_hash, check_hash)

# ---------- маршруты ----------

STATIC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static"))


async def api_auth_site(request: web.Request) -> web.Response:
    """POST|GET /api/auth/site — авторизация SPA сайта по сессионной куке.

    Возвращает тот же контракт, что /api/auth в мини-аппе: {token, user, is_admin, ecosystem}.
    """
    from api import make_session, ecosystem_payload, app_windows_url_effective, is_admin_uid
    sess = await _get_session(request)
    if not sess:
        return web.json_response({"error": "login required"}, status=401)
    uid = _sub_id(sess)
    token = make_session(uid, TELEGRAM_TOKEN)
    return web.json_response({
        "token": token,
        "user": {
            "id": uid,
            "first_name": sess.get("username") or sess.get("email") or "",
            "username": sess.get("username") or "",
        },
        "is_admin": is_admin_uid(uid),
        "ecosystem": ecosystem_payload(await app_windows_url_effective()),
    })


def _plans_grid_html(plans: list[dict]) -> str:
    """Сетка тарифов (как на вкладке «Тарифы» в Mini App)."""
    out = '<div class="plans">'
    for p in plans:
        out += f"""
        <div class="plan">
          <h3>{html.escape(p['name'])}</h3>
          <p class="desc">{html.escape(p.get('description',''))}</p>
          <div class="price">{fmt_price(p['price'])} ₽</div>
          <p class="meta">{p['days']} дн. · {'безлимит' if not p.get('traffic_gb') else str(p['traffic_gb']) + ' ГБ'} · до {p.get('max_devices',1)} устр.</p>
          <a href="/buy/{p['id']}" class="btn">Купить</a>
        </div>"""
    out += "</div>"
    return out


def _apps_card_html(win_url: str) -> str:
    ios_kogateway = (config.APP_IOS_KOGATEWAY_URL or "").strip()
    ios_kogateway_html = (
        f"""<a class="app-link" href="{html.escape(ios_kogateway)}" target="_blank" rel="noopener">
          <span class="app-ico">🧩</span><span>iOS · WDTT<br><small>K.O. Gateway</small></span>
        </a>"""
        if ios_kogateway
        else ""
    )
    return f"""
    <div class="card apps-card">
      <h3>📱 Приложения для подключения</h3>
      <div class="apps">
        <a class="app-link" href="{APP_ANDROID_URL}" target="_blank" rel="noopener">
          <span class="app-ico">🤖</span><span>Android<br><small>K.O. Gateway (APK) + AIVPN</small></span>
        </a>
        {ios_kogateway_html}
        <a class="app-link" href="{win_url}" target="_blank" rel="noopener">
          <span class="app-ico">🪟</span><span>Windows<br><small>скачать PWDTT</small></span>
        </a>
      </div>
      <p style="color:var(--muted);font-size:.85rem;margin-bottom:0">
        Пошаговая инструкция со скриншотами — в <a href="/instruction">разделе «Инструкция»</a> и в нашем
        <a href="{_bot_link() or '#'}">боте Telegram</a>.
      </p>
    </div>
    """


async def handle_index(request: web.Request) -> web.Response:
    session = await _get_session(request)
    win_url = await get_app_windows_url()
    trial_html = ""
    login_cta = ""
    if session:
        if not await has_used_trial_web(_sub_id(session)):
            trial_html = f"""
                <div class="card trial-card">
                  <h3>🎁 Пробный период</h3>
                  <p>{TRIAL['days']} дн. · Трафик: {fmt_traffic(TRIAL['traffic_gb'])} · Устройств: {TRIAL['max_devices']}</p>
                  <a href="/buy/trial" class="btn secondary">Активировать пробный период</a>
                </div>
                """
    else:
        # для гостей — заметная кнопка входа через Telegram
        login_cta = """
    <div class="card tg-cta">
      <h3>🔐 Вход в аккаунт</h3>
      <p>Войдите удобным способом — подписка, ссылки для подключения
         и реферальная программа сразу появятся в профиле.</p>
      <a href="/login/telegram" class="btn">Войти через Telegram</a>
      <a href="/login/qr" class="btn secondary tv-only">📱 Войти по QR с телефона</a>
      <a href="/login" class="btn secondary">Войти по email</a>
    </div>
        """ if BOT_USERNAME else ""
    body = f"""
    {login_cta}
    {trial_html}
    <div class="card">
      <h3>🛒 Тарифы</h3>
      <p>Подписка на стабильный доступ без VPN — для Android, iOS и Windows.</p>
      <a href="/plans" class="btn">Выбрать тариф →</a>
    </div>
    {_apps_card_html(win_url)}
    """
    return web.Response(text=_page("Главная", body, session, active="Главная"), content_type="text/html")


async def handle_plans(request: web.Request) -> web.Response:
    """Страница «Тарифы» — отдельная, как вкладка в Mini App (не якорь на главной)."""
    from plans import DEVICE_ADDONS
    session = await _get_session(request)
    plans = await list_plans() or list(PLANS)
    win_url = await get_app_windows_url()
    addons_html = ""
    if DEVICE_ADDONS:
        addons_html = ('<h2 class="addons-title">Больше устройств</h2>'
                       + _plans_grid_html(DEVICE_ADDONS))
    body = f"""
    {_plans_grid_html(plans) or "<p>Тарифы не настроены.</p>"}
    {addons_html}
    {_apps_card_html(win_url)}
    <div class="card"><p class="note" style="margin:0">Оплата: ЮKassa (карта/СБП). После оплаты доступ выдаётся автоматически. Лимит трафика есть только у пробного периода.</p></div>
    """
    return web.Response(
        text=_page("Тарифы", body, session, active="Тарифы", subtitle="Выберите подходящий план"),
        content_type="text/html",
    )

# ---------- регистрация / вход на сайт ----------

_REGISTER_FORM_TG = """
<div class="card" style="max-width:400px;margin:2rem auto">
  <h3>Регистрация</h3>
  <form method="post" action="/register">
    <label>Email
      <input type="email" name="email" required placeholder="you@example.com">
    </label>
    <label>Пароль
      <input type="password" name="password" required minlength="6" placeholder="минимум 6 символов">
    </label>
    <label>Имя (необязательно)
      <input type="text" name="username" placeholder="отображается в профиле">
    </label>
    <button class="btn" type="submit" style="width:100%">Создать аккаунт</button>
  </form>
  {tg_block}
  <p style="text-align:center;margin-top:1rem;color:var(--muted);font-size:.9rem">
    Уже есть аккаунт? <a href="/login">Войти</a>
  </p>
</div>
"""

def _tg_login_block(request) -> str:
    """Кнопка входа через Telegram: открывает бота с одноразовым кодом.

    Login Widget требует привязки домена к боту в @BotFather, поэтому рабочий
    путь — deep-link в бота, где пользователь подтверждает вход.
    """
    if not BOT_USERNAME:
        return ""
    return """
  <div class="tg-auth">
    <div class="sep"><span>или войти через Telegram</span></div>
    <p style="text-align:center;margin:0">
      <a class="btn secondary" href="/login/telegram">🔐 Войти через Telegram</a>
    </p>
  </div>"""


def _login_form(request) -> str:
    return f"""
<div class="card" style="max-width:400px;margin:2rem auto">
  <h3>Вход</h3>
  <form method="post" action="/login">
    <label>Email
      <input type="email" name="email" required placeholder="you@example.com">
    </label>
    <label>Пароль
      <input type="password" name="password" required>
    </label>
    <button class="btn" type="submit" style="width:100%">Войти</button>
  </form>
  <div class="tv-only">
    <div class="sep"><span>или с телефона</span></div>
    <p style="text-align:center;margin:0">
      <a class="btn secondary" href="/login/qr">📱 Войти по QR с телефона</a>
    </p>
  </div>
  {_tg_login_block(request)}
  <p style="text-align:center;margin-top:1rem;color:var(--muted);font-size:.9rem">
    Нет аккаунта? <a href="/register">Зарегистрироваться</a>
  </p>
</div>
"""

_BIND_FORM = """
<div class="card" style="max-width:480px;margin:2rem auto">
  <h3>🔗 Привязка Telegram</h3>
  <p>Нажмите кнопку ниже — откроется наш бот в Telegram, и аккаунт на сайте
     привяжется к вашему профилю. После этого сайт и Mini App будут показывать одну подписку.
     Если у обоих аккаунтов уже есть отдельные подписки или пробные периоды, привязка будет остановлена.</p>
  <p style="text-align:center;margin:1.2rem 0">
    <a class="btn" href="{deep_link}" target="_blank" rel="noopener">🤖 Открыть бота и привязать Telegram</a>
  </p>
  <p style="color:var(--muted);font-size:.85rem">Или вручную: отправьте боту команду</p>
  <div class="mono"><code>/bind {code}</code></div>
  <p style="color:var(--muted);font-size:.85rem">После привязки статус подписки будет виден и на сайте, и в боте.</p>
  <a href="/profile" class="btn secondary">В профиль</a>
</div>
"""

async def handle_register_get(request: web.Request) -> web.Response:
    session = await _get_session(request)
    if session:
        raise web.HTTPFound("/profile")
    return web.Response(text=_page("Регистрация", _REGISTER_FORM_TG.replace("{tg_block}", _tg_login_block(request)), session), content_type="text/html")

async def handle_register_post(request: web.Request) -> web.Response:
    data = await request.post()
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    username = str(data.get("username") or "").strip() or email.split("@")[0]
    if not email or not password:
        return web.Response(text=_page("Ошибка", "<p class='err'>Укажите email и пароль.</p><a href='/register'>Назад</a>"), content_type="text/html")
    if not _is_valid_email(email):
        return web.Response(text=_page("Ошибка", "<p class='err'>Некорректный email.</p><a href='/register'>Назад</a>"), content_type="text/html")
    await init_db()
    existing = await get_site_user_by_email(email)
    if existing:
        return web.Response(text=_page("Ошибка", "<p class='err'>Пользователь с таким email уже существует.</p><a href='/login'>Войти</a>"), content_type="text/html")
    if await _customer_by_email(email):
        return web.Response(text=_page("Ошибка", "<p class='err'>Пользователь с таким email уже существует.</p><a href='/login'>Войти</a>"), content_type="text/html")
    referral_code = generate_referral_code()
    async with db_conn() as db:
        cur = await db.execute(
            "INSERT INTO site_users (email, username, password_hash, referral_code, created_at) "
            "VALUES (?, ?, ?, ?, ?) RETURNING id",
            (email, username, _hash_password(password), referral_code, int(time.time())),
        )
        row = await cur.fetchone()
        site_user_id = row["id"] if row else cur.lastrowid
    # учитываем реф-приглашение, если приходил по реферальной ссылке
    ref_code = request.cookies.get("ref_code")
    if ref_code:
        referrer = await get_site_user_by_referral_code(ref_code)
        if referrer and referrer["id"] != site_user_id:
            await add_site_referral(site_user_id, referrer["id"])
    site_user = {"id": site_user_id, "email": email, "username": username, "telegram_id": None, "referral_code": referral_code}
    response = web.HTTPFound("/profile")
    await set_site_session(response, site_user)
    response.del_cookie("ref_code", path="/")
    return response

async def handle_login_get(request: web.Request) -> web.Response:
    session = await _get_session(request)
    if session:
        raise web.HTTPFound("/profile")
    return web.Response(text=_page("Вход", _login_form(request), session), content_type="text/html")

async def handle_login_post(request: web.Request) -> web.Response:
    data = await request.post()
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    if not email or not password:
        return web.Response(text=_page("Ошибка", "<p class='err'>Укажите email и пароль.</p><a href='/login'>Назад</a>"), content_type="text/html")
    if not _is_valid_email(email):
        return web.Response(text=_page("Ошибка", "<p class='err'>Некорректный email.</p><a href='/login'>Назад</a>"), content_type="text/html")
    await init_db()
    site_user = await get_site_user_by_email(email)
    password_ok = bool(
        site_user
        and site_user.get("password_hash")
        and _check_password(password, site_user["password_hash"])
    )
    if not password_ok:
        customer = await _customer_password_ok(email, password)
        if not customer:
            return web.Response(text=_page("Ошибка", "<p class='err'>Неверный email или пароль.</p><a href='/login'>Попробовать снова</a>"), content_type="text/html")
        site_user = await _ensure_site_user_for_customer(customer, email, password)
    elif site_user:
        customer = await _customer_by_email(email)
        if (
            customer is not None
            and site_user.get("telegram_id") is None
            and int(customer.get("telegram_id") or 0)
            != -abs(int(site_user["id"]))
        ):
            from app.services.account_identity import reconcile_legacy_customer

            await reconcile_legacy_customer(
                site_user,
                email=email,
                password_hash=customer.get("password_hash"),
                source_uid=int(customer["telegram_id"]),
            )
            site_user = await get_site_user_by_email(email) or site_user
    response = web.HTTPFound("/profile")
    await set_site_session(response, site_user)
    return response

async def handle_bind_telegram(request: web.Request) -> web.Response:
    session = await _require_site_session(request)
    await init_db()
    # создаём код привязки, если ещё не создан
    async with db_conn() as db:
        cur = await db.execute("SELECT code FROM bind_codes WHERE site_user_id = ? AND used = 0", (session["site_user_id"],))
        row = await cur.fetchone()
        if not row:
            code = secrets.token_urlsafe(8)
            await db.execute(
                "INSERT INTO bind_codes (code, site_user_id, created_at, used) VALUES (?, ?, ?, 0)",
                (code, session["site_user_id"], int(time.time())),
            )
        else:
            code = row["code"]
    deep_link = _bot_link(f"bind_{code}")
    body = _BIND_FORM.format(code=code, deep_link=deep_link)
    return web.Response(text=_page("Привязка Telegram", body, session), content_type="text/html")

async def handle_login_telegram(request: web.Request) -> web.Response:
    """Начало входа через Telegram: создаём код и отправляем пользователя в бота."""
    if not BOT_USERNAME:
        raise web.HTTPNotFound()
    await init_db()
    code = secrets.token_urlsafe(24)
    await create_login_request(code)
    raise web.HTTPFound(f"https://t.me/{BOT_USERNAME}?start=web_login_{code}")


async def _login_session_from_code(code: str, max_age: int) -> dict | None:
    """Одноразовый код из login_requests -> поля cookie-сессии сайта.

    None, пока бот не подтвердил код, код уже использован или истёк срок.
    Общий путь для ссылки из бота, подтверждения и QR-входа на телевизоре.
    """
    await init_db()
    row = await get_login_request(code)
    if (not row or not row.get("telegram_id") or row.get("used")
            or int(row.get("created_at") or 0) < int(time.time()) - max_age):
        return None
    telegram_id = int(row["telegram_id"])
    username = row.get("username") or None

    async with db_conn() as db:
        cur = await db.execute("SELECT * FROM site_users WHERE telegram_id = ?", (telegram_id,))
        site_user = await cur.fetchone()
        if site_user:
            site_user_id = site_user["id"]
            user_name = site_user["username"]
        else:
            referral_code = generate_referral_code()
            cur = await db.execute(
                "INSERT INTO site_users (email, username, password_hash, telegram_id, referral_code, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (f"tg_{telegram_id}@wdtt.local", username or str(telegram_id), "",
                 telegram_id, referral_code, int(time.time())),
            )
            inserted = await cur.fetchone()
            site_user_id = inserted["id"] if inserted else cur.lastrowid
            user_name = username or str(telegram_id)
        await db.execute(
            "INSERT INTO customers (telegram_id, username, expires_at, plan_id, server_id, created_at, sub_token) "
            "VALUES (?, ?, 0, NULL, NULL, ?, ?) "
            "ON CONFLICT(telegram_id) DO UPDATE SET username=COALESCE(excluded.username, customers.username)",
            (telegram_id, username or "", int(time.time()), secrets.token_urlsafe(24)),
        )

    await mark_login_request_used(code)
    return {
        "id": site_user_id,
        "email": None,
        "username": user_name,
        "telegram_id": telegram_id,
    }


async def _telegram_login_by_code(code: str, max_age: int) -> web.Response:
    """Вход на сайт по одноразовому коду из login_requests (telegram_id уже записан).

    max_age — срок жизни ссылки в секундах (для автовхода из бота — 10 минут).
    """
    session = await _login_session_from_code(code, max_age)
    if session is None:
        return web.Response(
            text=_page("Ошибка", "<p class='err'>Ссылка входа недействительна или уже использована.</p>"
                              "<p><a href='/login'>Войти заново</a></p>"),
            status=400,
        )
    response = web.HTTPFound("/profile")
    await set_site_session(response, session)
    return response


async def handle_login_confirm(request: web.Request) -> web.Response:
    """Подтверждение входа: бот записал telegram_id — выдаём сессию сайта."""
    code = (request.query.get("code") or "").strip()
    return await _telegram_login_by_code(code, max_age=3600)


async def handle_login_auto(request: web.Request) -> web.Response:
    """Автовход на сайт по ссылке из бота (t.me/... -> сайт): сессия сразу, без кликов.

    Бот генерирует одноразовый код с уже записанным telegram_id —
    переход по ссылке «Сайт» в боте сразу открывает профиль на сайте.
    """
    code = (request.query.get("code") or "").strip()
    return await _telegram_login_by_code(code, max_age=600)


_QR_LOGIN_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#090D16">
<title>Вход по QR - K.O. Gateway</title>
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/tv.css?v=20261213b">
<script src="/static/tv.js?v=20261213b"></script>
<style>
.qr-wrap{display:grid;justify-items:center;gap:16px;margin:22px 0}
.qr-box{background:#fff;border-radius:18px;padding:14px;line-height:0}
.qr-box img{display:block;width:min(70vw,300px);height:auto}
.qr-state{margin:0;color:var(--muted);font-size:.95rem}
</style>
</head><body><main class="auth-wrap"><div class="card" style="text-align:center;max-width:560px">
<h2>Вход с телефона</h2>
<p class="note">Откройте Telegram на телефоне и отсканируйте код - телевизор войдёт в аккаунт сам.</p>
<div class="qr-wrap">__QR_BLOCK__
<p class="qr-state" id="qr-state">Ждём подтверждения…</p></div>
<p class="note">Если отсканировать не получается, войдите по email.</p>
<a class="btn secondary" href="/login">Войти по email</a>
</div></main>
<script>
(function () {
  var code = "__CODE__";
  var state = document.getElementById('qr-state');
  var timer = setInterval(function () {
    fetch('/login/qr/status?code=' + encodeURIComponent(code), { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          clearInterval(timer);
          state.textContent = 'Готово, входим…';
          location.replace(d.redirect || '/profile');
        } else if (d && d.expired) {
          clearInterval(timer);
          state.textContent = 'Код устарел - обновите страницу.';
        }
      })
      .catch(function () {});
  }, 2000);
})();
</script>
</body></html>"""


async def handle_login_qr(request: web.Request) -> web.Response:
    """GET /login/qr — вход на телевизоре: QR для телефона и ожидание подтверждения."""
    if not BOT_USERNAME:
        raise web.HTTPNotFound()
    session = await _get_session(request)
    if session:
        raise web.HTTPFound("/profile")
    await init_db()
    code = secrets.token_urlsafe(24)
    await create_login_request(code)
    deep_link = _bot_link(f"web_login_{code}")
    try:
        import qrcode

        buffer = io.BytesIO()
        qrcode.make(deep_link, box_size=8, border=3).save(buffer, format="PNG")
        qr = base64.b64encode(buffer.getvalue()).decode("ascii")
        qr_block = f'<div class="qr-box"><img src="data:image/png;base64,{qr}" alt="QR-код для входа"></div>'
    except Exception as exc:  # QR не должен ломать сам вход
        log.warning("login qr: QR не нарисован: %s", exc)
        qr_block = f'<p><a class="btn" href="{html.escape(deep_link)}">Открыть Telegram</a></p>'
    page = _QR_LOGIN_PAGE.replace("__QR_BLOCK__", qr_block).replace("__CODE__", code)
    return web.Response(
        text=page,
        content_type="text/html",
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"},
    )


# rate-limit опроса QR: code -> времена запросов (не больше 150 за 5 минут)
_QR_POLL_TIMES: dict[str, deque] = defaultdict(deque)


async def handle_login_qr_status(request: web.Request) -> web.Response:
    """GET /login/qr/status?code= — телевизор ждёт, пока бот подтвердит вход с телефона."""
    code = (request.query.get("code") or "").strip()
    if not code:
        return web.json_response({"expired": True})
    now = time.time()
    polls = _QR_POLL_TIMES[code]
    while polls and now - polls[0] > 300:
        polls.popleft()
    if len(polls) >= 150:
        return web.json_response({"error": "too many polls"}, status=429)
    polls.append(now)

    session = await _login_session_from_code(code, max_age=600)
    if session is None:
        row = await get_login_request(code)
        if (not row or row.get("used")
                or int(row.get("created_at") or 0) < int(now) - 600):
            return web.json_response({"expired": True})
        return web.json_response({"pending": True})
    response = web.json_response({"ok": True, "redirect": "/profile"})
    await set_site_session(response, session)
    return response


async def _telegram_user_site_login(telegram_id: int, username: str | None, first_name: str) -> dict:
    """Находит или создаёт site_user по telegram_id + запись в customers.

    Возвращает поля для set_site_session. Общее для Login Widget и автовхода из мини-аппа.
    """
    await init_db()
    async with db_conn() as db:
        await db.execute(
            "INSERT INTO customers (telegram_id, username, expires_at, plan_id, server_id, created_at, sub_token) "
            "VALUES (?, ?, 0, NULL, NULL, ?, ?) "
            "ON CONFLICT(telegram_id) DO UPDATE SET username=COALESCE(excluded.username, customers.username)",
            (telegram_id, username or first_name or "", int(time.time()), secrets.token_urlsafe(24)),
        )
        cur = await db.execute("SELECT * FROM site_users WHERE telegram_id = ?", (telegram_id,))
        site_user = await cur.fetchone()
        if not site_user:
            # создаём site_user без пароля — пользователь сможет задать пароль позже
            referral_code = generate_referral_code()
            cur = await db.execute(
                "INSERT INTO site_users (email, username, password_hash, telegram_id, referral_code, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (f"tg_{telegram_id}@wdtt.local", username or first_name or str(telegram_id), "",
                 telegram_id, referral_code, int(time.time())),
            )
            inserted = await cur.fetchone()
            site_user_id = inserted["id"] if inserted else cur.lastrowid
        else:
            site_user_id = site_user["id"]
    return {
        "id": site_user_id,
        "email": None,
        "username": username or first_name or str(telegram_id),
        "telegram_id": telegram_id,
    }


_TG_LOGIN_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход через Telegram</title>
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/tv.css?v=20261213b">
<script src="/static/tv.js?v=20261213b"></script>
</head><body><main class="auth-wrap"><div class="card" style="text-align:center">
<h2>Вход через Telegram</h2>
<p class="note" id="msg">Проверяем данные…</p>
<p><a href="/login">Войти другим способом</a></p>
</div></main>
<script>
(async () => {
  const msg = document.getElementById('msg');
  try {
    // initData передаём в фрагменте URL (#init=...) — она не попадает в логи сервера
    const m = location.hash.replace(/^#/, '').match(/(?:^|&)init=([^&]+)/);
    const init = m ? decodeURIComponent(m[1]) : '';
    if (!init) { msg.textContent = 'Нет данных Telegram — откройте сайт из приложения.'; return; }
    const r = await fetch('/tg-login/do', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({initData: init})
    });
    const d = await r.json().catch(() => ({}));
    if (r.ok && d.ok) { location.replace(d.redirect || '/profile'); }
    else { msg.textContent = d.error || 'Не удалось войти — откройте сайт заново из приложения.'; }
  } catch (e) {
    msg.textContent = 'Ошибка сети. Попробуйте ещё раз.';
  }
})();
</script></body></html>
"""


async def handle_tg_login_page(request: web.Request) -> web.Response:
    """GET /tg-login — автовход на сайт из мини-аппа (ссылка вида /tg-login#init=<initData>)."""
    if await _get_site_session(request):
        raise web.HTTPFound("/profile")
    return web.Response(text=_TG_LOGIN_PAGE, content_type="text/html")


async def handle_tg_login_do(request: web.Request) -> web.Response:
    """POST /tg-login/do {initData} — валидация initData токеном бота и выдача cookie-сессии сайта."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    init_data = str(body.get("initData") or "")
    from api import validate_init_data
    user = validate_init_data(init_data, TELEGRAM_TOKEN)
    if not user or not user.get("id"):
        log.info("tg-login: initData не прошёл валидацию")
        return web.json_response({"error": "Недействительные данные Telegram."}, status=403)
    telegram_id = int(user["id"])
    sess = await _telegram_user_site_login(telegram_id, user.get("username"), user.get("first_name") or "")
    log.info("tg-login: автовход tg=%s (site_user #%s)", telegram_id, sess["id"])
    resp = web.json_response({"ok": True, "redirect": "/profile"})
    await set_site_session(resp, sess)
    return resp


async def handle_auth_telegram(request: web.Request) -> web.Response:
    """Приём данных от Telegram Login Widget."""
    data = dict(request.query)
    if not _csrf_check_telegram(data):
        return web.Response(text=_page("Ошибка", "<p class='err'>Не удалось подтвердить данные от Telegram.</p>"), status=403)

    telegram_id = int(data["id"])
    username = data.get("username")
    first_name = data.get("first_name", "")

    sess = await _telegram_user_site_login(telegram_id, username, first_name)
    response = web.HTTPFound("/profile")
    await set_site_session(response, sess)
    return response

async def _ensure_bind_code(site_user_id: int) -> str:
    """Возвращает неиспользованный код привязки, создавая его при необходимости."""
    async with db_conn() as db:
        cur = await db.execute(
            "SELECT code FROM bind_codes WHERE site_user_id = ? AND used = 0 ORDER BY created_at DESC LIMIT 1",
            (site_user_id,),
        )
        row = await cur.fetchone()
        if row:
            return row["code"]
        code = secrets.token_urlsafe(8)
        await db.execute(
            "INSERT INTO bind_codes (code, site_user_id, created_at, used) VALUES (?, ?, ?, 0)",
            (code, site_user_id, int(time.time())),
        )
        return code


async def handle_profile(request: web.Request) -> web.Response:
    session = await _require_site_session(request)
    site_user_id = session["site_user_id"]
    tg_id = session.get("telegram_id")
    await init_db()

    # загружаем site_user для referral_code
    async with db_conn() as db:
        cur = await db.execute("SELECT * FROM site_users WHERE id = ?", (site_user_id,))
        row = await cur.fetchone()
        site_user = dict(row) if row else {}

    customer = await get_customer(_sub_id(session))
    now = int(time.time())

    # ----- реферальные ссылки -----
    bot_username = (os.getenv("TELEGRAM_BOT_USERNAME") or "").strip()
    tg_ref_link = f"https://t.me/{bot_username}?start=ref_{tg_id}" if (bot_username and tg_id) else "—"
    site_ref_link = f"{SITE_URL}/r/{site_user['referral_code']}" if (site_user.get("referral_code") and SITE_URL) else "—"
    tg_ref_count = await get_referrals_count(tg_id) if tg_id else 0
    site_ref_count = await get_site_referrals_count(site_user_id)

    # ----- подписка -----
    body = ""
    if not customer or not customer.get("wdtt_password"):
        body += """
        <div class="card">
          <h3>У вас нет активной подписки</h3>
          <p>Перейдите на <a href="/">Главную</a>, чтобы выбрать тариф и оплатить.</p>
        </div>
        """
    else:
        expires_at = int(customer["expires_at"] or 0)
        active = expires_at > now
        plan = await get_plan(customer["plan_id"]) or ALL_PLANS_BY_ID.get(customer["plan_id"])
        plan_name = plan["name"] if plan else (customer["plan_id"] or "—")
        diff = expires_at - now
        days, hours = diff // 86400, (diff % 86400) // 3600

        # ссылки подключения и трафик из панели (как в мини-приложении)
        links: dict = {}
        used_bytes = 0
        devices_bound = 0
        panel_max_devices = 0
        unlimited_devices = bool(customer.get("unlimited_devices"))
        total_gb = int(plan.get("traffic_gb") or 0) if plan else 0
        client = None
        try:
            sid = customer["server_id"] or await pick_least_loaded_server_id()
            if sid:
                server = await get_server(sid)
                client = WdttClient(server["base_url"], server["username"], server["password"], verify_ssl=bool(server["verify_ssl"]))
                await client.login()
                import bot as _bot  # lazy: bot импортирует web_app
                links = await _bot.links_json(
                    client,
                    customer["wdtt_password"],
                    customer.get("sub_token") or customer.get("sub_id"),
                )
                info = await client.get_user_info(customer["wdtt_password"]) or {}
                used_bytes = int(info.get("up_bytes") or 0) + int(info.get("down_bytes") or 0)
                if not unlimited_devices:
                    from app.services.panel_devices import bound_device_count

                    devices_bound = bound_device_count(info)
                    panel_max_devices = int(info.get("max_devices") or 0)
        except Exception as e:
            log.warning("не удалось получить ссылки подключения: %s", e)
        finally:
            if client is not None:
                try:
                    await client.close()
                except Exception:
                    pass
        links_html = _links_html(links)
        win_url = await get_app_windows_url()

        # прогресс-бар трафика
        traffic_html = ""
        if plan:
            if total_gb:
                pct = min(100, used_bytes / (total_gb * 1024**3) * 100) if total_gb else 0
                traffic_html = f"""
          <p>📶 Трафик: <b>{fmt_bytes(used_bytes)}</b> из {fmt_traffic(total_gb)}</p>
          <div class="progress"><div style="width:{pct:.1f}%"></div></div>"""
            else:
                traffic_html = f"""
          <p>📶 Трафик: <b>{fmt_bytes(used_bytes)}</b> (безлимит)</p>"""
            if not unlimited_devices:
                traffic_html += f"""
          <p>Устройства: {f'{devices_bound} из {panel_max_devices or plan.get("max_devices", 1)}' if active else f'до {panel_max_devices or plan.get("max_devices", 1)}'}</p>"""

        badge = "ok" if active else "err"
        status_text = "Активна" if active else "Истекла"
        body += f"""
        <div class="card">
          <h3>📊 Ваша подписка</h3>
          <p>Тариф: <b>{html.escape(str(plan_name))}</b></p>
          <p>Действует до: <b>{fmt_date(expires_at)}</b> (осталось {days} дн. {hours} ч)</p>
          <p>Статус: <span class="badge {badge}">{status_text}</span></p>
          {traffic_html}
          <h4>🔗 Ссылка для подключения:</h4>
          {links_html}
          <p style="color:var(--muted);font-size:.85rem">Скопируйте ссылку в приложение WDTT (Android / iOS / Windows).</p>
          <a href="{win_url}" class="btn secondary" target="_blank" rel="noopener">🪟 Подключить на Windows — скачать PWDTT</a>
          <a href="/buy/{customer['plan_id']}" class="btn secondary">Продлить подписку</a>
        </div>
        """

    # ----- ссылка на админ-панель (только администраторам) -----
    if tg_id and _is_admin(tg_id):
        body += """
        <div class="card">
          <h3>🛠 Администрирование</h3>
          <p><a class="btn secondary" href="/admin">🛠 Админ-панель: статистика, серверы, автоустановка панелей</a></p>
        </div>
        """

    # ----- привязка Telegram -----
    if not tg_id:
        bind_link = _bot_link(f"bind_{await _ensure_bind_code(site_user_id)}")
        body += f"""
    <div class="card">
      <h3>🔗 Привязка Telegram</h3>
      <p>Привяжите Telegram, чтобы сайт и Mini App использовали одну подписку. Email/пароль и вход через Telegram остаются доступными независимо друг от друга.</p>
      {f'<p style="color:var(--muted);font-size:.85rem">Нажмите кнопку — откроется Telegram, и аккаунт привяжется автоматически.</p><a href="{bind_link}" class="btn btn-tg" target="_blank" rel="noopener">Перейти в Telegram и привязать</a>' if bind_link else '<a href="/bind-telegram" class="btn">Получить код привязки</a>'}
    </div>
        """

    # ----- рефералы -----
    tg_ref_hint = (
        ""
        if tg_id
        else '<p style="color:var(--muted);font-size:.85rem">Для начала необходимо подключить Telegram-аккаунт</p>'
    )
    body += f"""
    <div class="card">
      <h3>👥 Реферальная программа</h3>
      <p><b>Ссылка в Telegram:</b></p>
      <div class="mono"><code>{html.escape(tg_ref_link)}</code></div>
      {tg_ref_hint}
      <p style="color:var(--muted);font-size:.85rem">Приглашено через TG: <b>{tg_ref_count}</b></p>
      <p><b>Ссылка на сайт:</b></p>
      <div class="mono"><code>{html.escape(site_ref_link)}</code></div>
      <p style="color:var(--muted);font-size:.85rem">Приглашено через сайт: <b>{site_ref_count}</b></p>
      <p style="color:var(--muted);font-size:.85rem">После первой оплаты приглашённого вы получаете бонусные дни к подписке.</p>
    </div>
    """

    # ----- история платежей -----
    # Убрано по требованию: в профиле на сайте платёжная история не показывается.

    return web.Response(text=_page("Профиль", body, session), content_type="text/html")

async def handle_buy(request: web.Request) -> web.Response:
    session = await _require_site_session(request)
    sub_id = _sub_id(session)
    plan_id = request.match_info.get("plan_id")
    await init_db()
    plan = await get_plan(plan_id) or ALL_PLANS_BY_ID.get(plan_id)
    if not plan:
        return web.Response(text=_page("Ошибка", "<p class='err'>Тариф не найден.</p>"), status=404)

    if plan_id == "trial":
        if not await claim_trial(sub_id):
            return web.Response(text=_page("Ошибка", "<p class='err'>Вы уже использовали пробный период.</p>"))
        # пробный период — выдаём сразу без оплаты, на наименее загруженный сервер
        try:
            sid = await pick_least_loaded_server_id()
            if not sid:
                await release_trial(sub_id)
                return web.Response(text=_page("Ошибка", "<p class='err'>Нет свободных серверов WDTT (все заполнены до лимита). Обратитесь к администратору.</p>"))
            server = await get_server(sid)
            client = WdttClient(server["base_url"], server["username"], server["password"], verify_ssl=bool(server["verify_ssl"]))
            await client.login()
            now = int(time.time())
            expires = now + int(plan["days"]) * 86400
            pwd = await client.add_user(
                comment=f"web:{sub_id}",
                expires_at=expires,
                total_gb=int(plan.get("traffic_gb") or 0),
                max_devices=int(plan.get("max_devices") or 1),
                vk_hash="",
            )
            import bot as b  # lazy: избегаем циклического импорта
            # те же 4 VK-вызова с ротацией аккаунтов, что и в боте (bot._ensure_vk_hash)
            await b._ensure_vk_hash(client, pwd, server_id=sid)
            await upsert_customer(sub_id, pwd, expires, plan["id"], sid,
                                  username=session.get("username"))
            link = await client.find_link(pwd)
            await client.close()
            return web.Response(text=_page("Пробный период", f"""
            <div class="card ok">
              <h3>🎁 Пробный период активирован!</h3>
              <p>Срок: {plan['days']} дн. · Трафик: {fmt_traffic(plan.get('traffic_gb'))} · Устройств: {plan.get('max_devices')}</p>
              <h4>🔗 Ссылка:</h4><div class="mono">{html.escape(str(link))}</div>
              <p>Инструкция: <a href="/instruction">здесь</a>.</p>
            </div>
            <a href="/profile">В профиль</a>
            """, session), content_type="text/html")
        except Exception as e:
            await release_trial(sub_id)
            log.exception("ошибка выдачи пробного периода через веб")
            return web.Response(text=_page("Ошибка", f"<p class='err'>Не удалось создать пробный период: {html.escape(str(e))}</p>"))

    # платный тариф — создаём платёж ЮKassa и сразу отправляем на страницу оплаты
    try:
        payment = await create_payment(plan, sub_id, return_url=_site_return_url())
    except Exception as e:
        log.exception("ошибка создания платежа")
        return web.Response(text=_page("Ошибка", f"<p class='err'>Не удалось создать платёж: {html.escape(str(e))}</p>"))

    if not payment.get("url"):
        return web.Response(text=_page("Ошибка", "<p class='err'>ЮKassa не вернула ссылку на оплату.</p>"))

    await add_payment(
        telegram_id=sub_id,
        username=session.get("username"),
        payment_id=payment["id"],
        plan_id=str(plan["id"]),
        amount=f"{float(plan['price']):.2f}",
    )
    raise web.HTTPFound(payment["url"])

async def handle_pay_success(request: web.Request) -> web.Response:
    session = await _get_session(request)
    payment_id = request.query.get("payment_id")
    body = "<h2>Оплата</h2>"
    if session and not payment_id:
        # ЮKassa не возвращает payment_id — берём последний платёж пользователя
        try:
            rows = await list_payments(_sub_id(session), limit=1)
            if rows:
                payment_id = rows[0].get("payment_id")
        except Exception:
            log.warning("не удалось получить последний платёж пользователя", exc_info=True)
    if payment_id and session:
        await init_db()
        row = await get_payment(payment_id)
        # платёж должен принадлежать текущему пользователю (иначе можно
        # «сжечь» чужой платёж, не выдав по нему доступ)
        if row and int(row.get("telegram_id") or 0) == _sub_id(session):
            try:
                # ВАЖНО: не помечаем платёж fulfilled вручную — статус
                # выставляет fulfill_payment после фактической выдачи доступа
                from bot import fulfill_payment
                await fulfill_payment(payment_id)
                row = await get_payment(payment_id) or row
                if row.get("status") == "fulfilled":
                    body += "<p class='ok'>Оплата подтверждена. Подписка активирована (или продлена).</p>"
                else:
                    body += "<p>Оплата ещё не поступила. Проверьте статус через минуту.</p>"
            except Exception as e:
                body += f"<p class='err'>Не удалось проверить платёж: {html.escape(str(e))}</p>"
    body += "<a href='/profile'>В профиль</a> | <a href='/'>На главную</a>"
    return web.Response(text=_page("Оплата", body, session), content_type="text/html")

async def handle_pay_cancel(request: web.Request) -> web.Response:
    session = await _get_session(request)
    body = "<h2>Оплата отменена</h2><p>Вы можете попробовать ещё раз на <a href='/'>главной странице</a>.</p>"
    return web.Response(text=_page("Отмена", body, session), content_type="text/html")


# ---------- вебхук ЮKassa: защита ----------
# id платежа ЮKassa: uuid-подобная строка
_YOOKASSA_PAYMENT_ID_RE = re.compile(r"^[0-9a-f][0-9a-f-]{15,63}$", re.IGNORECASE)
_site_webhook_seen: deque[str] = deque(maxlen=256)          # дедупликация платежей
_site_webhook_tasks: set[asyncio.Task] = set()               # ссылки на задачи (иначе GC)
_site_webhook_hits: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=30))
_SITE_WEBHOOK_WINDOW = 60.0
_SITE_WEBHOOK_MAX = 30


def _site_webhook_rate_ok(peer: str) -> bool:
    """Грубый rate-limit на один IP для вебхука."""
    now = time.monotonic()
    hits = _site_webhook_hits[peer]
    while hits and now - hits[0] > _SITE_WEBHOOK_WINDOW:
        hits.popleft()
    if len(hits) >= _SITE_WEBHOOK_MAX:
        return False
    hits.append(now)
    return True


async def _run_site_fulfillment(payment_id: str) -> None:
    try:
        from bot import fulfill_payment

        await fulfill_payment(payment_id)
    except Exception:
        # Ошибка выдачи не должна блокировать повторный вебхук.
        try:
            _site_webhook_seen.remove(payment_id)
        except ValueError:
            pass
        log.exception("site webhook: fulfillment платежа %s упал", payment_id)


async def handle_yookassa_webhook(request: web.Request) -> web.Response:
    """Вебхук ЮKassa — триггер для fulfillment (проверяем через API).

    Защита: IP-белый список ЮKassa, rate-limit на IP, валидация формата
    payment_id и дедупликация — те же правила, что в webhooks.py.
    """
    peer = request.remote or "?"
    if not WEBHOOK_SKIP_IP_CHECK:
        from app.web.routes.webhooks import is_yookassa_ip
        if not is_yookassa_ip(peer):
            log.warning("site webhook: отклонён запрос с не-ЮKassa IP %s", peer)
            return web.Response(status=403, text="forbidden")
    if not _site_webhook_rate_ok(peer):
        log.warning("site webhook: превышен частотный лимит с %s", peer)
        return web.Response(status=429, text="too many requests")
    try:
        data = await request.json()
    except Exception:
        return web.Response(status=400, text="bad json")
    if not isinstance(data, dict):
        return web.Response(status=400, text="bad payload")
    if data.get("type") != "notification" or data.get("event") != "payment.succeeded":
        return web.Response(text="ok")
    obj = data.get("object") or {}
    payment_id = obj.get("id")
    if not isinstance(payment_id, str) or not _YOOKASSA_PAYMENT_ID_RE.match(payment_id):
        log.warning("site webhook: некорректный payment_id с %s", peer)
        return web.Response(text="ok")
    if payment_id in _site_webhook_seen:
        return web.Response(text="ok")  # дубль
    _site_webhook_seen.append(payment_id)
    # перепроверяем через API и выполняем fulfillment
    try:
        task = asyncio.create_task(_run_site_fulfillment(str(payment_id)))
        _site_webhook_tasks.add(task)
        task.add_done_callback(_site_webhook_tasks.discard)
    except Exception as e:
        try:
            _site_webhook_seen.remove(payment_id)
        except ValueError:
            pass
        log.exception("webhook: не удалось запустить fulfilment: %s", e)
    return web.Response(text="ok")

def _instruction_platforms(win_url: str) -> dict:
    """Платформы из единого источника instructions.py (с актуальной ссылкой на Windows)."""
    import instructions as instr
    return instr.platforms_with_windows_app(win_url)


def _platform_cards_html(plats: dict) -> str:
    """Карточки выбора устройства — в точности как на экране «Инструкция» в Mini App."""
    cards = []
    for key in ("android", "ios", "windows"):
        p = plats.get(key)
        if not p:
            continue
        sub = p.get("app_label") or "Пошаговая инструкция"
        cards.append(
            f"<a class='card dev-card' href='/instruction/{key}'>"
            f"<h3>{html.escape(p['title'])}</h3>"
            f"<p class='note'>{html.escape(sub)}</p>"
            f"<span class='btn secondary small'>Открыть инструкцию →</span>"
            f"</a>"
        )
    return "".join(cards)


async def handle_instruction(request: web.Request) -> web.Response:
    """Экран «Инструкция» — в точности как в Mini App: выбор устройства, без доп. карточек."""
    import instructions as instr
    win_url = await get_app_windows_url()
    plats = _instruction_platforms(win_url)

    body = f"""
    <div class="card">
      <p class="note" style="margin:0">Выберите устройство — откроется отдельная вкладка с пошаговой
        инструкцией для него. Если выбрали не то устройство — нажмите «Назад» и выберите другое.</p>
    </div>
    <div class="dev-grid">{_platform_cards_html(plats)}</div>
    """
    return web.Response(
        text=_page("Инструкция", body, await _get_session(request), active="Инструкция",
                   subtitle="Выберите ваше устройство"),
        content_type="text/html",
    )


async def handle_instruction_device(request: web.Request) -> web.Response:
    """Страница инструкции для конкретного устройства (Android / iOS / Windows)."""
    import instructions as instr

    key = (request.match_info.get("device") or "").strip().lower()
    win_url = await get_app_windows_url()
    plats = _instruction_platforms(win_url)
    p = plats.get(key)
    if not p:
        raise web.HTTPFound("/instruction")

    links = ""
    if p.get("app_url"):
        links += (f"<p><a class='btn secondary' href='{html.escape(p['app_url'], quote=True)}' target='_blank' rel='noopener'>"
                  f"{html.escape(p['app_label'])}</a></p>")
    for url, label in p.get("links", []):
        links += (f"<p><a href='{html.escape(url, quote=True)}' target='_blank' rel='noopener'>"
                  f"{html.escape(label)}</a></p>")
    steps = "".join(
        (f"<figure class='instr-step'><img src='{instr.step_img(img)}' alt='{html.escape(cap)}' loading='lazy'>"
         f"<figcaption><b>{i}.</b> {html.escape(cap)}</figcaption></figure>" if img
         else f"<p class='instr-text'><b>{i}.</b> {html.escape(cap)}</p>")
        for i, (img, cap) in enumerate(p["steps"], 1)
    )
    body = f"""
    <p><a class='btn secondary' href='/instruction'>← Назад к выбору устройства</a></p>
    <div class="card">
      <h3>{html.escape(p['title'])}</h3>
      <p>{p['intro']}</p>
      {links}
      {steps}
    </div>
    """
    return web.Response(
        text=_page(p["title"], body, await _get_session(request), active="Инструкция",
                   subtitle=instr.INTRO_PLAIN),
        content_type="text/html",
    )

# ---------- админ ----------

# Пароль оператора: MAIN_PASSWORD из окружения. Панель живёт на том же сайте,
# поэтому вход не должен зависеть от Telegram-сессии — иначе при потере
# Telegram-логина управление сервером остаётся только через SSH.
_ADMIN_LOGIN_ATTEMPTS: dict[str, deque] = defaultdict(deque)
_ADMIN_LOGIN_WINDOW = 600
_ADMIN_LOGIN_MAX = 8

_ADMIN_LOGIN_FORM = """
<div class="card" style="max-width:420px;margin:2rem auto">
  <h3>🛠 Админ-панель</h3>
  <p class="note">Вход по паролю оператора. Пароль задаётся в окружении сервера (MAIN_PASSWORD).</p>
  <form method="post" action="/admin/login">
    <label>Пароль
      <input type="password" name="password" required autocomplete="current-password" autofocus>
    </label>
    <button class="btn" type="submit" style="width:100%">Войти</button>
  </form>
  <div class="err">{err}</div>
</div>
"""


def _admin_password() -> str:
    return (os.getenv("MAIN_PASSWORD", "") or "").strip()


def _admin_login_target_id() -> int:
    raw = (os.getenv("MAIN_ADMIN_TELEGRAM_ID", "") or "").strip()
    if raw.isdigit():
        return int(raw)
    return sorted(ADMIN_IDS)[0] if ADMIN_IDS else 0


def _admin_login_rate_ok(ip: str) -> bool:
    now = time.time()
    bucket = _ADMIN_LOGIN_ATTEMPTS[ip]
    while bucket and now - bucket[0] > _ADMIN_LOGIN_WINDOW:
        bucket.popleft()
    return len(bucket) < _ADMIN_LOGIN_MAX


def _admin_login_note(ip: str) -> None:
    _ADMIN_LOGIN_ATTEMPTS[ip].append(time.time())


def _admin_request_ip(request: web.Request) -> str:
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    peer = getattr(request, "remote", None)
    return str(peer or "unknown")


async def handle_admin_login(request: web.Request) -> web.Response:
    """POST /admin/login — вход в панель по паролю оператора."""
    expected = _admin_password()
    if not expected:
        return web.Response(
            text=_page("Админ-панель", "<p class='err'>Пароль оператора не задан (MAIN_PASSWORD).</p>"),
            status=503,
            content_type="text/html",
        )
    admin_id = _admin_login_target_id()
    if not admin_id:
        return web.Response(
            text=_page("Админ-панель", "<p class='err'>ADMIN_IDS пуст — назначьте Telegram ID оператора.</p>"),
            status=503,
            content_type="text/html",
        )
    ip = _admin_request_ip(request)
    if not _admin_login_rate_ok(ip):
        return web.Response(
            text=_page(
                "Админ-панель",
                _ADMIN_LOGIN_FORM.replace(
                    "{err}", "Слишком много попыток. Повторите через 10 минут."
                ),
            ),
            status=429,
            content_type="text/html",
        )
    form = await request.post()
    supplied = str(form.get("password") or "")
    if not hmac.compare_digest(expected, supplied):
        _admin_login_note(ip)
        return web.Response(
            text=_page("Админ-панель", _ADMIN_LOGIN_FORM.replace("{err}", "Неверный пароль.")),
            status=403,
            content_type="text/html",
        )
    _ADMIN_LOGIN_ATTEMPTS.pop(ip, None)
    response = web.HTTPFound("/admin")
    await set_site_session(
        response,
        {
            "id": 0,
            "email": f"admin-{admin_id}@ko-gateway.local",
            "username": "admin",
            "telegram_id": admin_id,
        },
    )
    log.info("admin: вход по паролю оператора с %s", ip)
    raise response


async def handle_admin(request: web.Request) -> web.Response:
    session = await _get_session(request)
    tg_id = (session or {}).get("telegram_id")
    if not tg_id or not _is_admin(int(tg_id)):
        return web.Response(
            text=_page(
                "Админ-панель",
                _ADMIN_LOGIN_FORM.replace("{err}", ""),
                session,
                active="/admin",
                subtitle="Вход по паролю оператора",
            ),
            content_type="text/html",
        )
    await init_db()
    s = await stats()
    servers = await list_servers()
    counts = await server_active_counts()
    try:
        users = await admin_ops.list_customers_admin()
    except Exception:
        log.warning("admin: не удалось получить список пользователей", exc_info=True)
        users = []
    users_rows = "".join(
        f"<tr><td>{u['telegram_id']}</td>"
        f"<td>{html.escape(str(u.get('plan_id') or '—'))}</td>"
        f"<td>{datetime.fromtimestamp(int(u.get('expires_at') or 0)).strftime('%Y-%m-%d %H:%M') if int(u.get('expires_at') or 0) else '—'}</td>"
        f"<td>{'⏸ пауза' if u.get('is_paused') else ('✅ активна' if u.get('active') else '— истекла')}</td>"
        f"<td>{'✅' if u.get('has_wdtt') else '—'}</td></tr>"
        for u in users
    ) or "<tr><td colspan='5'>—</td></tr>"
    plan_options = "".join(
        f"<option value='{html.escape(str(p.get('id')))}'>{html.escape(str(p.get('name') or p.get('id')))}</option>"
        for p in PLANS
    )
    installs_rows = "".join(
        f"<tr><td>#{i['id']}</td><td>{html.escape(i['name'])}</td><td>{html.escape(i['host'])}</td>"
        f"<td>{'⏳ выполняется' if i['status'] == 'running' else ('✅ готово' if i['status'] == 'done' else '⚠️ ошибка')}</td>"
        f"<td>{html.escape(i.get('detail') or '')}</td></tr>"
        for i in admin_ops.list_installs()
    ) or "<tr><td colspan='5'>—</td></tr>"
    running = admin_ops.any_install_running()
    win_url = await get_app_windows_url()
    db_admins = await list_admins()
    have = {a["telegram_id"] for a in db_admins}
    admins_list = [
        (a["telegram_id"], a["source"], a.get("added_by"), a["created_at"]) for a in db_admins
    ]
    for env_id in sorted(set(ADMIN_IDS) - have):
        admins_list.append((env_id, "env", None, 0))
    admins_list.sort(key=lambda r: r[0])
    src_label = {"env": "конфиг", "manual": "по ID", "invite": "по ссылке"}
    admins_rows = "".join(
        f"<tr><td>{tg}</td><td>{src_label.get(src, src)}</td>"
        f"<td>{'—' if not added_by else added_by}</td>"
        + (
            f"<td><form method='post' action='/admin/admins/remove' style='display:inline'>"
            f"<input type='hidden' name='telegram_id' value='{tg}'>"
            f"<button class='btn small' type='submit'>снять</button></form></td>"
            if src != "env" and tg != tg_id else "<td>—</td>"
        )
        + "</tr>"
        for tg, src, added_by, _ts in admins_list
    ) or "<tr><td colspan='4'>—</td></tr>"
    invites = await list_admin_invites()
    invites_rows = "".join(
        f"<tr><td><code>{html.escape(_bot_link(f'admin_{i['code']}'))}</code></td>"
        f"<td>{'✅ использовано' + (f' (tg {i['used_by']})' if i.get('used_by') else '') if i['used'] else '⏳ активно'}</td>"
        + (
            ""
            if i["used"]
            else f"<td><form method='post' action='/admin/invites/revoke' style='display:inline'>"
            f"<input type='hidden' name='code' value='{html.escape(i['code'])}'>"
            f"<button class='btn small' type='submit'>отозвать</button></form></td>"
        )
        + "</tr>"
        for i in invites
    ) or "<tr><td colspan='3'>—</td></tr>"
    body = f"""
    <h2>🛠 Админ-панель</h2>
    <p>Всего клиентов: <b>{s['customers']}</b> | Активных: <b>{s['active']}</b></p>
    <p>Оплаченных платежей: <b>{s['paid']}</b> | Выручка: <b>{fmt_price(s['revenue'])} ₽</b></p>

    <h3 id="users">👥 Пользователи и подписки</h3>
    <table>
      <tr><th>Telegram ID</th><th>Тариф</th><th>До</th><th>Статус</th><th>WDTT</th></tr>
      {users_rows}
    </table>
    <form method="post" action="/admin/users/extend" class="card">
      <p><b>Продлить подписку</b></p>
      <p><input name="user_id" inputmode="numeric" placeholder="Telegram ID" required>
         <input name="days" type="number" min="1" value="30" required> дней</p>
      <p><button class="btn" type="submit">➕ Продлить</button></p>
    </form>
    <form method="post" action="/admin/users/issue" class="card">
      <p><b>Выдать подписку</b></p>
      <p><input name="user_id" inputmode="numeric" placeholder="Telegram ID" required>
         <select name="plan_id">{plan_options}</select>
         <input name="days" type="number" min="1" placeholder="дней (по тарифу)"></p>
      <p><button class="btn" type="submit">🎁 Выдать</button></p>
    </form>
    <form method="post" action="/admin/users/sell" class="card">
      <p><b>Оформить продажу подписки</b></p>
      <p><input name="user_id" inputmode="numeric" placeholder="Telegram ID" required>
         <select name="plan_id">{plan_options}</select></p>
      <p><button class="btn" type="submit">💳 Продать</button></p>
    </form>

    <h3>Серверы:</h3>
    <table>
      <tr><th>ID</th><th>Имя</th><th>URL</th><th>Активных клиентов</th><th>Лимит</th></tr>
      {''.join(f"<tr><td>{srv['id']}</td><td>{html.escape(srv['name'])}</td><td>{html.escape(srv['base_url'])}</td><td>{counts.get(srv['id'], 0)}</td><td>{config.SERVER_MAX_USERS}</td></tr>" for srv in servers)}
    </table>
    <p class="note">Новые клиенты автоматически распределяются на наименее загруженный сервер (лимит {config.SERVER_MAX_USERS} пользователей на панель).</p>

    <h3 id="install">➕ Добавить сервер (автоустановка панели по SSH)</h3>
    <form method="post" action="/admin/server/install" class="card">
      <p><input name="name" placeholder="Имя сервера (например, de2)" required style="width:100%"></p>
      <p><input name="host" placeholder="IP-адрес сервера" required style="width:100%"></p>
      <p><input name="ssh_port" placeholder="Порт SSH" value="22" required style="width:100%"></p>
      <p><input name="ssh_user" placeholder="Логин SSH (обычно root)" required style="width:100%"></p>
      <p><input name="ssh_password" type="password" placeholder="Пароль SSH" required style="width:100%" autocomplete="off"></p>
      <p><button class="btn" type="submit">🚀 Установить панель на сервер</button></p>
      <p class="note">Панель WDTT установится автоматически (2–10 минут): скачается инсталлятор,
        поднимется панель, сменятся дефолтные логин/пароль, выставится лимит пользователей.
        Логин и пароль панели покажутся в списке установок ниже и в логах бота.</p>
    </form>

    <h3 id="installs">Установки серверов:</h3>
    <table>
      <tr><th>ID</th><th>Имя</th><th>Хост</th><th>Статус</th><th>Детали</th></tr>
      {installs_rows}
    </table>

    <h3 id="admins">👮 Администраторы</h3>
    <table>
      <tr><th>Telegram ID</th><th>Источник</th><th>Кем добавлен</th><th></th></tr>
      {admins_rows}
    </table>
    <form method="post" action="/admin/admins/add" class="card">
      <p><input name="telegram_id" inputmode="numeric" placeholder="Telegram ID нового админа" required style="width:100%"></p>
      <p><button class="btn" type="submit">➕ Назначить администратора по ID</button></p>
    </form>
    <form method="post" action="/admin/invites/create" class="card">
      <p><button class="btn" type="submit">🔗 Создать одноразовую ссылку-приглашение</button></p>
      <p class="note">Отправьте ссылку человеку — открыв её в боте (t.me/бот?start=admin_…), он станет администратором. Ссылка сработает один раз.</p>
    </form>
    <h4>Ссылки-приглашения:</h4>
    <table>
      <tr><th>Ссылка</th><th>Статус</th><th></th></tr>
      {invites_rows}
    </table>

    <h3 id="settings">⚙️ Настройки</h3>
    <form method="post" action="/admin/settings/windows" class="card">
      <p>🪟 Ссылка на приложение <b>PWDTT</b> (Windows) — попадает в подписку, инструкции и приложения на сайте и в мини-аппе:</p>
      <p><input name="app_windows_url" value="{html.escape(win_url)}" style="width:100%" placeholder="https://…/pwdtt-client-windows-amd64.exe"></p>
      <p><button class="btn" type="submit">💾 Сохранить ссылку PWDTT</button>
         <span class="note">Оставьте пустым, чтобы вернуть ссылку из конфига по умолчанию.</span></p>
    </form>
    <p><a href='/'>На главную</a></p>
    """
    page = _page("Админ-панель", body, session)
    if running:
        # пока идёт установка — обновляем страницу, чтобы видеть статус
        page = page.replace("</head>", '<meta http-equiv="refresh" content="15"></head>', 1)
    return web.Response(text=page, content_type="text/html")


# ---------- админ: автоустановка сервера по SSH (фоном) ----------
# Логика и состояние установок — в общем модуле admin_ops (общее для сайта и мини-аппа).
import admin_ops

_installs = admin_ops._installs  # обратная совместимость: тот же словарь, что и в admin_ops


def _field(data, key: str) -> str:
    """Значение формы как строка (aiohttp может вернуть FileField для file-полей)."""
    v = data.get(key)
    return v if isinstance(v, str) else ""


async def handle_admin_install_server(request: web.Request) -> web.Response:
    """POST /admin/server/install — запускает автоустановку панели на новом сервере."""
    session = await _require_site_session(request)
    tg_id = session.get("telegram_id")
    if not tg_id or not _is_admin(tg_id):
        return web.Response(text=_page("Ошибка", "<p class='err'>Доступ только для администратора.</p>"), status=403)
    data = await request.post()
    name = _field(data, "name").strip()
    host = _field(data, "host").strip()
    ssh_user = _field(data, "ssh_user").strip()
    ssh_password = _field(data, "ssh_password")
    try:
        ssh_port = int(_field(data, "ssh_port").strip() or "22")
    except ValueError:
        ssh_port = 0
    if not name or not host or not ssh_user or not ssh_password or not (1 <= ssh_port <= 65535):
        return web.Response(
            text=_page("Ошибка", "<p class='err'>Заполните все поля: имя, IP, порт SSH (1–65535), логин и пароль.</p>"),
            status=400,
        )
    admin_ops.start_install(name, host, ssh_port, ssh_user, ssh_password)
    log.info("site-admin tg=%s запустил автоустановку сервера «%s» (%s:%s, user=%s)", tg_id, name, host, ssh_port, ssh_user)
    raise web.HTTPFound("/admin#installs")


async def _admin_guard(request: web.Request):
    """(session, tg_id) если это админ, иначе None."""
    session = await _require_site_session(request)
    tg_id = session.get("telegram_id")
    if not tg_id or not _is_admin(tg_id):
        return None
    return session, tg_id


async def _admin_forbidden() -> web.Response:
    return web.Response(text=_page("Ошибка", "<p class='err'>Доступ только для администратора.</p>"), status=403)


async def handle_admin_add_admin(request: web.Request) -> web.Response:
    """POST /admin/admins/add — назначить админа по Telegram ID."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    try:
        new_admin = int(_field(data, "telegram_id").strip())
    except ValueError:
        new_admin = 0
    if new_admin <= 0:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нужен положительный Telegram ID.</p>"), status=400)
    await add_admin(new_admin, added_by=tg_id, source="manual")
    log.info("site-admin tg=%s назначил администратора tg=%s", tg_id, new_admin)
    raise web.HTTPFound("/admin#admins")


async def handle_admin_remove_admin(request: web.Request) -> web.Response:
    """POST /admin/admins/remove — снять админа, назначенного через панель."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    try:
        target = int(_field(data, "telegram_id").strip())
    except ValueError:
        target = 0
    if target <= 0:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нужен положительный Telegram ID.</p>"), status=400)
    if target in ADMIN_IDS:
        return web.Response(text=_page("Ошибка", "<p class='err'>Этот админ задан в конфиге (ADMIN_IDS) — удалите его там.</p>"), status=400)
    if target == tg_id:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нельзя снять самого себя.</p>"), status=400)
    if not await remove_admin(target):
        return web.Response(text=_page("Ошибка", "<p class='err'>Админ не найден.</p>"), status=404)
    log.info("site-admin tg=%s снял администратора tg=%s", tg_id, target)
    raise web.HTTPFound("/admin#admins")


async def handle_admin_create_invite(request: web.Request) -> web.Response:
    """POST /admin/invites/create — создать одноразовую ссылку-приглашение в админы."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    inv = await create_admin_invite(created_by=tg_id)
    log.info("site-admin tg=%s создал инвайт-ссылку в админы %s (%s)", tg_id, inv["code"], _bot_link(f"admin_{inv['code']}"))
    raise web.HTTPFound("/admin#admins")


async def handle_admin_revoke_invite(request: web.Request) -> web.Response:
    """POST /admin/invites/revoke — отозвать неиспользованное приглашение."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    code = _field(data, "code").strip()
    if not code:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нужен код приглашения.</p>"), status=400)
    if not await revoke_admin_invite(code):
        return web.Response(text=_page("Ошибка", "<p class='err'>Приглашение не найдено или уже использовано.</p>"), status=404)
    log.info("site-admin tg=%s отозвал инвайт %s", tg_id, code)
    raise web.HTTPFound("/admin#admins")


async def handle_admin_settings_windows(request: web.Request) -> web.Response:
    """POST /admin/settings/windows — задать ссылку PWDTT (Windows) из админ-панели сайта."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    url = _field(data, "app_windows_url").strip()
    from api import _valid_http_url
    if url and not _valid_http_url(url):
        return web.Response(
            text=_page("Ошибка", "<p class='err'>Ссылка должна начинаться с https:// или http:// (без пробелов).</p>"),
            status=400,
        )
    if url:
        await set_setting("app_windows_url", url)
        log.info("site-admin tg=%s задал ссылку PWDTT: %s", tg_id, url)
    else:
        async with db_conn() as db:
            await db.execute("DELETE FROM settings WHERE key = 'app_windows_url'")
            await db.commit()
        log.info("site-admin tg=%s сбросил ссылку PWDTT на дефолт", tg_id)
    raise web.HTTPFound("/admin#settings")

async def handle_admin_extend_subscription(request: web.Request) -> web.Response:
    """POST /admin/users/extend — продлить подписку пользователю + синхронизировать WDTT."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    try:
        user_id = int(_field(data, "user_id").strip())
        days = int(_field(data, "days").strip())
    except ValueError:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нужны числовой Telegram ID и число дней.</p>"), status=400)
    if user_id == 0 or days < 1 or days > 3650:
        return web.Response(text=_page("Ошибка", "<p class='err'>Проверьте ID и срок (1–3650 дней).</p>"), status=400)
    try:
        result = await admin_ops.extend_subscription(user_id, days)
    except ValueError as exc:
        return web.Response(text=_page("Ошибка", f"<p class='err'>{html.escape(str(exc))}</p>"), status=404)
    except Exception as exc:
        log.exception("site-admin: продление tg %s не удалось", user_id)
        return web.Response(text=_page("Ошибка", f"<p class='err'>{html.escape(str(exc))}</p>"), status=502)
    log.info("site-admin tg=%s продлил подписку tg=%s на %s дн. (до %s)", tg_id, user_id, days, result.get("expires_at"))
    raise web.HTTPFound("/admin#users")


async def handle_admin_issue_subscription(request: web.Request) -> web.Response:
    """POST /admin/users/issue — выдать подписку (создать клиента и ключ WDTT)."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    try:
        user_id = int(_field(data, "user_id").strip())
    except ValueError:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нужен числовой Telegram ID.</p>"), status=400)
    plan_id = _field(data, "plan_id").strip() or "month"
    raw_days = _field(data, "days").strip()
    days: int | None = None
    if raw_days:
        try:
            days = int(raw_days)
        except ValueError:
            return web.Response(text=_page("Ошибка", "<p class='err'>Число дней должно быть целым.</p>"), status=400)
        if days < 1 or days > 3650:
            return web.Response(text=_page("Ошибка", "<p class='err'>Срок должен быть 1–3650 дней.</p>"), status=400)
    try:
        result = await admin_ops.issue_subscription(user_id, plan_id, days)
    except ValueError as exc:
        return web.Response(text=_page("Ошибка", f"<p class='err'>{html.escape(str(exc))}</p>"), status=400)
    except Exception as exc:
        log.exception("site-admin: выдача подписки tg %s не удалась", user_id)
        return web.Response(text=_page("Ошибка", f"<p class='err'>{html.escape(str(exc))}</p>"), status=502)
    log.info("site-admin tg=%s выдал подписку tg=%s (%s, %s дн.)", tg_id, user_id, result.get("plan_id"), result.get("days"))
    raise web.HTTPFound("/admin#users")


async def handle_admin_sell_subscription(request: web.Request) -> web.Response:
    """POST /admin/users/sell — оформить продажу подписки с записью платежа."""
    guard = await _admin_guard(request)
    if not guard:
        return await _admin_forbidden()
    _, tg_id = guard
    data = await request.post()
    try:
        user_id = int(_field(data, "user_id").strip())
    except ValueError:
        return web.Response(text=_page("Ошибка", "<p class='err'>Нужен числовой Telegram ID.</p>"), status=400)
    plan_id = _field(data, "plan_id").strip() or "month"
    try:
        result = await admin_ops.sell_subscription(user_id, plan_id)
    except ValueError as exc:
        return web.Response(text=_page("Ошибка", f"<p class='err'>{html.escape(str(exc))}</p>"), status=400)
    except Exception as exc:
        log.exception("site-admin: продажа подписки tg %s не удалась", user_id)
        return web.Response(text=_page("Ошибка", f"<p class='err'>{html.escape(str(exc))}</p>"), status=502)
    log.info("site-admin tg=%s оформил продажу tg=%s (%s, %s ₽, платёж %s)",
             tg_id, user_id, result.get("plan_id"), result.get("amount"), result.get("payment_id"))
    raise web.HTTPFound("/admin#users")


async def handle_logout(request: web.Request) -> web.Response:
    sid = request.cookies.get("session_id")
    if sid:
        await delete_site_session(sid)
    response = web.HTTPFound("/")
    response.del_cookie("session_id", path="/", secure=config.WEB_COOKIE_SECURE)
    response.del_cookie("ksid", path="/", secure=config.WEB_COOKIE_SECURE)
    return response

# ---------- вспомогательные ----------

def fmt_price(price) -> str:
    try:
        f = float(price)
    except (TypeError, ValueError):
        return str(price)
    return f"{int(f)}" if f == int(f) else f"{f:.2f}"

def fmt_traffic(gb) -> str:
    if not gb:
        return "безлимит"
    rounded = float(gb)
    return f"{rounded:g} ГБ"

def fmt_bytes(n) -> str:
    n = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024 or unit == "ТБ":
            return f"{n:.1f} {unit}" if unit != "Б" else f"{int(n)} {unit}"
        n /= 1024
    return f"{n:.1f} ТБ"

def fmt_date(ts) -> str:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone().strftime("%d.%m.%Y %H:%M")

async def has_used_trial_web(telegram_id: int) -> bool:
    async with db_conn() as db:
        cur = await db.execute("SELECT 1 FROM trials WHERE telegram_id = ?", (telegram_id,))
        return await cur.fetchone() is not None

# ---------- API для мобильного приложения ----------

async def api_plans(request: web.Request) -> web.Response:
    """GET /api/plans — список тарифов (JSON) для Android-приложения."""
    plans = []
    for p in await list_plans() or list(PLANS):
        plans.append({
            "id": p["id"],
            "name": p["name"],
            "price": float(p["price"]),
            "currency": "RUB",
            "days": p["days"],
            "traffic_gb": p.get("traffic_gb", 0),
            "max_devices": p.get("max_devices", 1),
            "description": p.get("description", ""),
            "addon": False,
        })
    from plans import DEVICE_ADDONS, TRIAL
    addons = [{
        "id": p["id"], "name": p["name"], "price": float(p["price"]), "currency": "RUB",
        "days": p["days"], "traffic_gb": p.get("traffic_gb", 0),
        "max_devices": p.get("max_devices", 1), "description": p.get("description", ""),
        "addon": True,
    } for p in DEVICE_ADDONS]
    trial = dict(TRIAL) | {"price": 0, "free": True}
    return web.json_response({"plans": plans, "addons": addons, "trial": trial})


async def api_create_payment(request: web.Request) -> web.Response:
    """POST /api/create-payment — создать платёж ЮKassa.

    Тело JSON: {"telegram_id": int, "plan_id": str, "username": str?}
    Ответ: {"payment_id", "url", "amount", "currency"}
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)

    tg_id = data.get("telegram_id")
    plan_id = data.get("plan_id")
    if not tg_id or not plan_id:
        return web.json_response({"error": "missing fields"}, status=400)

    await init_db()
    plan = await get_plan(str(plan_id)) or (ALL_PLANS_BY_ID.get(str(plan_id)) if isinstance(ALL_PLANS_BY_ID, dict) else None)
    if not plan:
        return web.json_response({"error": "plan not found"}, status=404)

    try:
        payment = await create_payment(plan, int(tg_id))
    except Exception as e:
        log.exception("api create payment failed")
        return web.json_response({"error": str(e)}, status=500)

    if not payment.get("url"):
        return web.json_response({"error": "no payment url"}, status=500)

    await add_payment(
        telegram_id=int(tg_id),
        username=data.get("username", ""),
        payment_id=payment["id"],
        plan_id=str(plan["id"]),
        amount=f"{float(plan['price']):.2f}",
    )

    return web.json_response({
        "payment_id": payment["id"],
        "url": payment["url"],
        "amount": float(plan["price"]),
        "currency": "RUB",
    })


async def api_check_payment(request: web.Request) -> web.Response:
    """GET /api/check-payment?payment_id=... — статус платежа.

    Ответ: {"status": "pending" | "succeeded", "payment_id": "..."}
    """
    payment_id = request.query.get("payment_id")
    if not payment_id:
        return web.json_response({"error": "missing payment_id"}, status=400)

    await init_db()
    row = await get_payment(payment_id)
    if not row:
        return web.json_response({"error": "not found"}, status=404)

    try:
        yk = await fetch_payment(payment_id)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=502)

    status = yk.get("status", "pending") if isinstance(yk, dict) else "pending"
    granted = (row.get("status") or "") == "fulfilled"
    if status == "succeeded" and not granted:
        # Выдаём доступ через общий fulfillment (он сам проверит платёж и
        # запишет fulfilled). Раньше здесь статус ставился вручную, из-за чего
        # платёж «сгорал» без выдачи подписки.
        try:
            from bot import fulfill_payment
            await fulfill_payment(payment_id)
            fresh = await get_payment(payment_id) or row
            granted = (fresh.get("status") or "") == "fulfilled"
        except Exception:
            log.exception("api_check_payment: fulfillment %s", payment_id)

    return web.json_response({
        "status": status,
        "payment_id": payment_id,
        "granted": granted,
    })

# ---------- реферальная ссылка сайта ----------

async def handle_referral_link(request: web.Request) -> web.Response:
    """Переход по реферальной ссылке сайта /r/<code> — запоминаем реф-код в куке."""
    code = request.match_info.get("code")
    await init_db()
    site_user = await get_site_user_by_referral_code(code)
    if not site_user:
        return web.Response(text=_page("Ошибка", "<p class='err'>Реферальная ссылка не найдена.</p><a href='/register'>Регистрация</a>"), content_type="text/html")
    response = web.HTTPFound("/register")
    response.set_cookie("ref_code", code, max_age=86400 * 30, httponly=True, samesite="Lax", path="/")
    return response


# ---------- 404 ----------

def _public_base() -> str:
    """Публичный базовый URL подписок: SUB_DOMAIN (может быть с https://) или SITE_URL."""
    base = (config.SUB_DOMAIN or SITE_URL or "").strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = "https://" + base
    return base


def _sub_url_for(token: str) -> str:
    base = _public_base()
    return f"{base}/s/{token}" if base else f"/s/{token}"


def _connect_url_for(token: str) -> str:
    base = _public_base()
    return f"{base}/connect/{token}" if base else f"/connect/{token}"


def _addsub_payload(sub_url: str, name: str) -> str:
    """Пейлоад для ``rawline://addsub/<...>`` (K.O. Gateway / Rawline).

    Клиент декодирует base64 и режет по первому ``#``: слева URL подписки,
    справа имя профиля. Алфавит стандартный, но результат процент-кодируется,
    чтобы ``/``, ``+`` и ``=`` не ломали разбор URI на стороне приложения.
    """
    raw = f"{sub_url}#{name}".encode("utf-8")
    return urllib.parse.quote(base64.b64encode(raw).decode("ascii"), safe="")


# Happ iOS понимает только happ://crypt4|5 и happ://routing/* — на любое
# другое действие (в том числе addsub) отвечает «Неизвестное действие
# DeepLink». Официальный способ получить crypt5 — их API шифрования.
HAPP_CRYPT_API = "https://crypto.happ.su/api-v2.php"
HAPP_CRYPT_TTL = 6 * 3600
HAPP_CRYPT_FAIL_TTL = 300
_happ_crypt_cache: dict[str, tuple[float, str]] = {}


def _is_ios_ua(user_agent: str) -> bool:
    """iOS/iPadOS/Happ-совместимые клиенты по User-Agent.

    iPadOS в режиме «как на компьютере» представляется как Macintosh,
    поэтому отдельно ловим iOS-маркеры приложений и telegram-web-view.
    """
    return bool(
        re.search(
            r"iPhone|iPad|iPod|Darwin|Happ|sing-box|Streisand|RawlineIOS|\biOS\b",
            user_agent or "",
            re.I,
        )
    )


async def _happ_crypt_link(sub_url: str, timeout: float = 3.5) -> str:
    """``happ://crypt5/<...>`` для подписки — единственный рабочий deep link Happ.

    Шифрование делает сам Happ (ключ встроен в приложение), поэтому зовём их
    API; результат кешируем в процессе, чтобы не дёргать внешний сервис на
    каждый рендер. Ошибка тоже кешируется (короткий TTL), иначе лежащий API
    добавлял бы таймаут в каждую загрузку страницы. Пустая строка = у клиента
    остаётся копирование ссылки, страница не ломается.

    Имя профиля внутрь не кладём: API отвечает 500 на ``#`` в URL, а имя
    клиент и так берёт из заголовка ``profile-title`` подписки.
    """
    key = sub_url
    now = time.time()
    cached = _happ_crypt_cache.get(key)
    if cached and cached[0] > now:
        return cached[1]

    def _remember(value: str, ttl: float) -> str:
        if len(_happ_crypt_cache) > 1024:
            _happ_crypt_cache.clear()
        _happ_crypt_cache[key] = (now + ttl, value)
        return value

    payload = json.dumps({"url": key}, ensure_ascii=False).encode("utf-8")
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session:
            async with session.post(
                HAPP_CRYPT_API,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "Mozilla/5.0",
                },
            ) as resp:
                if resp.status != 200:
                    log.debug("happ crypt: http %s", resp.status)
                    return _remember("", HAPP_CRYPT_FAIL_TTL)
                body = await resp.json(content_type=None)
    except Exception as exc:
        log.debug("happ crypt: %s", exc)
        return _remember("", HAPP_CRYPT_FAIL_TTL)
    link = str((body or {}).get("encrypted_link") or "").strip()
    if not link.startswith("happ://"):
        return _remember("", HAPP_CRYPT_FAIL_TTL)
    return _remember(link, HAPP_CRYPT_TTL)


async def handle_connect(request: web.Request) -> web.Response:
    """GET /connect/{token} — умная страница автоимпорта подписки.

    Определяет устройство по User-Agent на клиенте и делает авторедирект
    в deep-link, который добавляет подписку одним тапом:
    Android -> rawline://addsub/<base64(url#name)> (K.O. Gateway),
    iPhone/iPad -> WDTT (K.O. Gateway / VK Turn Proxy),
    Happ (happ://crypt5) доступен для Android, Windows и iOS.
    Все значения экранируются (html.escape / urllib.parse.quote) — XSS-защита.
    """
    from urllib.parse import quote
    token = (request.match_info.get("token") or "").strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9_\-]+", token):
        return web.Response(status=404, text="Подписка не найдена")
    token_q = quote(token, safe="")
    base = _public_base()
    if not base:
        # Без SUB_DOMAIN/SITE_URL берём хост запроса: ссылка в deep-link
        # обязана быть абсолютной, иначе приложение её не импортирует.
        base = f"{request.url.scheme}://{request.url.host}"
        if request.url.port and request.url.port not in (80, 443):
            base = f"{base}:{request.url.port}"
    sub_url = f"{base}/s/{token_q}"
    happ_url = f"{base}/happ/{token_q}"
    connect_url = f"{base}/connect/{token_q}"
    brand = html.escape(BRAND or "K.O. Gateway")
    sub_esc = html.escape(sub_url)
    profile_name = f"K.O. Gateway {token[:6]}"
    addsub = _addsub_payload(sub_url, profile_name)
    app_deep = f"rawline://addsub/{addsub}"
    # Happ не знает addsub — только crypt5. При ошибке API строка пустая,
    # и на странице остаётся кнопка копирования ссылки подписки.
    # Ссылку считаем всегда (ответ кешируется на 6 ч), а показываем на iOS
    # в JS: так iPadOS с десктопным UA тоже получает кнопку Happ.
    happ_deep = await _happ_crypt_link(happ_url)
    # iOS: основной клиент — VK Turn Proxy из TestFlight (схема wdtt://).
    # K.O. Gateway на iPhone — сборка по приглашению, ссылка из env.
    ios_app_url = (config.APP_IOS_KOGATEWAY_URL or "").strip()
    page = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Подключение — {brand}</title>
<style>
:root{{color-scheme:dark}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:radial-gradient(700px 340px at 50% -12%,rgba(224,30,43,.17),transparent 62%),#090D16;
color:#f5f5f7;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
padding:20px;-webkit-font-smoothing:antialiased}}
.card{{max-width:420px;width:100%;background:linear-gradient(180deg,#182136,#131a2a);
border:1px solid rgba(255,255,255,.07);border-radius:20px;padding:24px;
box-shadow:0 24px 60px -30px rgba(0,0,0,.95)}}
h1{{font-size:20px;letter-spacing:-.02em;margin:0 0 8px}}
p.sub{{color:#8b8b95;font-size:12px;line-height:1.5;margin:0 0 18px;word-break:break-all;
font-family:ui-monospace,"SF Mono",Consolas,monospace}}
.btn{{display:block;width:100%;margin-top:10px;padding:14px;border-radius:14px;border:1px solid transparent;
cursor:pointer;font-size:14.5px;font-weight:650;text-decoration:none;text-align:center;box-sizing:border-box}}
.btn.primary{{background:linear-gradient(180deg,#ef2434,#c2141f);color:#fff;
box-shadow:0 12px 26px -16px rgba(224,30,43,.9)}}
.btn.secondary{{background:rgba(255,255,255,.055);color:#f5f5f7;border-color:rgba(255,255,255,.12);font-weight:600}}
.note{{font-size:11.5px;line-height:1.5;color:#8b8b95;margin-top:18px;text-align:center}}
.mono{{margin:10px 0 0;padding:12px;border-radius:12px;background:rgba(0,0,0,.32);
border:1px solid rgba(255,255,255,.07);word-break:break-all;font-size:11.5px;line-height:1.45;
color:#ff7a84;font-family:ui-monospace,"SF Mono",Consolas,monospace}}
details.key{{margin-top:14px}}
details.key summary{{cursor:pointer;font-size:12.5px;color:#ff7a84;font-weight:600;
list-style:none;padding:6px 0}}
details.key summary::-webkit-details-marker{{display:none}}
</style></head><body>
<div class="card">
<h1>⚡ Подключение в 1 клик</h1>
<p class="sub" id="suburl">{sub_esc}</p>
<div id="btns"></div>
<p class="note">⚠️ Вход в VK обязателен до подключения: VK отключил анонимный вход в звонки. На iOS — <b>Settings → VK Account Auth → «Use VK account (cookie) auth» → «Log in to VK…»</b> (Session должна стать Active), на Android — <b>«Лаборатория аккаунтов» → «Привязать аккаунт VK»</b>, в K.O. Gateway на Windows — кнопка VK в левом меню («Режим: cookies»). Без этого WDTT покажет «anonymous calls are disabled» или «ссылка недействительна». После входа импортируйте ключ заново.</p>
<p class="note">Открываем приложение автоматически и сразу добавляем подписку. Если браузер спросит разрешение — подтвердите. Все оплаченные дни сохраняются; ниже есть запасные кнопки.</p>
</div>
<script>
(function() {{
  var subUrl = {json.dumps(sub_url)};
  var connectUrl = {json.dumps(connect_url)};
  var token = {json.dumps(token)};
  var apkUrl = {json.dumps(APP_ANDROID_URL)};
  var ua = navigator.userAgent || '';
  var isIOS = /iPhone|iPad|iPod|Darwin/i.test(ua) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1) ||
    (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.platform === 'ios');
  var isAndroid = /Android|Rawline|KOGateway/i.test(ua);
  var isWindows = /Windows NT|Win64|WOW64|v2rayN|Nekoray|Clash|Hiddify/i.test(ua);
  var winExe = '/download/windows/exe';
  var appDeep = {json.dumps(app_deep)};
  var happDeep = {json.dumps(happ_deep)};
  var iosApp = {json.dumps(ios_app_url)};
  // iOS: клиент по умолчанию — WDTT (VK Turn Proxy). Ссылку ждём из /links:
  // панель отдаёт готовый payload, и только он добавляет сервер одним тапом.
  var deep = (isWindows || isIOS) ? '' : appDeep;
  var hasHapp = happDeep.indexOf('happ://') === 0;
  var btns = [];
  if (isAndroid) {{
    btns.push(['Подключить на Android (K.O. Gateway)', appDeep, 'primary']);
    if (hasHapp) btns.push(['⚡ Добавить подписку в Happ', happDeep, 'secondary']);
    btns.push(['📥 Скачать K.O. Gateway (.apk)', apkUrl, 'secondary']);
  }} else if (isIOS) {{
    if (hasHapp) btns.push(['⚡ Добавить подписку в Happ', happDeep, 'secondary']);
    if (iosApp) btns.push(['📲 K.O. Gateway для iOS', iosApp, 'secondary']);
    btns.push(['📋 Скопировать ссылку подписки', 'copy:' + subUrl, 'secondary']);
    btns.push(['Подключение идёт через WDTT: кнопка ниже добавляет сервер в приложение одним тапом.', '', 'note']);
  }} else if (isWindows) {{
    btns.push(['🪟 Скачать K.O. Gateway для Windows (.exe)', winExe, 'primary']);
    if (hasHapp) btns.push(['⚡ Добавить подписку в Happ', happDeep, 'secondary']);
    btns.push(['📋 Скопировать ссылку подписки', 'copy:' + subUrl, 'secondary']);
  }} else {{
    btns.push(['Подключить на Android (K.O. Gateway)', appDeep, 'primary']);
  }}
  function copyText(text) {{
    if (navigator.clipboard && window.isSecureContext) {{
      navigator.clipboard.writeText(text);
      return;
    }}
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {{ document.execCommand('copy'); }} catch (e) {{}}
    document.body.removeChild(ta);
  }}
  function renderBtns(list) {{
    var html = '';
    list.forEach(function(b) {{
      if (b[2] === 'note') {{
        html += '<p style="font-size:11.5px;color:#8b8b95;margin:12px 0 0;text-align:center">' + b[0] + '</p>';
      }} else if (b[1].indexOf('copy:') === 0) {{
        html += '<button class="btn ' + b[2] + '" data-copy="' + b[1].slice(5).replace(/"/g,'&quot;') + '">' + b[0] + '</button>';
      }} else {{
        var dl = /\\.apk($|\\?)/i.test(b[1]) ? ' download' : '';
        html += '<a class="btn ' + b[2] + '" href="' + b[1].replace(/"/g,'&quot;') + '"' + dl + '>' + b[0] + '</a>';
      }}
    }});
    document.getElementById('btns').innerHTML = html;
  }}
  renderBtns(btns);
  // Платформенные ссылки WDTT подтягиваем после отрисовки: панель
  // может отвечать пару секунд, а страница уже должна быть кликабельной.
  fetch('/connect/' + encodeURIComponent(token) + '/links' + (isIOS ? '?platform=ios' : ''), {{ headers: {{ 'Accept': 'application/json' }} }})
    .then(function(r) {{ return r.ok ? r.json() : null; }})
    .then(function(d) {{
      if (!d) return;
      var extra = [];
      if (isIOS) {{
        // vkturnproxy://import?data=… — сервер добавляется в приложение
        // одним тапом, ключ вручную не копируют.
        if (d.wdtt_ios_deep) extra.push(['📲 Подключить на iPhone (WDTT)', d.wdtt_ios_deep, 'primary']);
        else extra.push(['Сервер ещё готовится: обновите страницу через минуту.', '', 'note']);
        if (d.addsub_happ && !hasHapp) extra.push(['⚡ Добавить подписку в Happ', d.addsub_happ, 'secondary']);
        if (d.ios_kogateway) extra.push(['📲 K.O. Gateway для iOS', d.ios_kogateway, 'secondary']);
      }}
      if (extra.length) renderBtns(isIOS ? extra.concat(btns) : btns.concat(extra));
    }})
    .catch(function() {{}});
  // Безопасно: html строится только из server-side значений — token валидирован
  // регуляркой [A-Za-z0-9_-]+, subUrl/apkLink пропущены через quote()/json.dumps.
  document.addEventListener('click', function(e) {{
    var el = e.target.closest('[data-copy]');
    if (el && navigator.clipboard) navigator.clipboard.writeText(el.getAttribute('data-copy'));
  }});
  // Если схему wdtt:// некому обработать, iOS молча ничего не делает —
  // со стороны это выглядит как «кнопка не работает». Ловим переход по
  // ссылке и, если страница через 1.6 с так и не ушла в фон, говорим прямо.
  function showIosHint() {{
    if (document.getElementById('ios-hint')) return;
    var box = document.createElement('p');
    box.id = 'ios-hint';
    box.style.cssText = 'font-size:12px;color:#ffb4b9;margin:14px 0 0;text-align:center;line-height:1.5';
    box.textContent = 'WDTT не открылся. Обновите страницу и нажмите кнопку ещё раз.';
    var host = document.getElementById('btns');
    if (host && host.parentNode) host.parentNode.insertBefore(box, host.nextSibling);
  }}
  document.addEventListener('click', function(e) {{
    var a = e.target.closest ? e.target.closest('a[href^="wdtt://"],a[href^="vkturnproxy://"]') : null;
    if (!a || !isIOS) return;
    var left = false;
    function gone() {{ left = true; }}
    window.addEventListener('blur', gone);
    document.addEventListener('visibilitychange', gone);
    setTimeout(function() {{
      window.removeEventListener('blur', gone);
      document.removeEventListener('visibilitychange', gone);
      if (left || document.hidden) return;
      showIosHint();
    }}, 1600);
  }});
  // Открываем клиент сразу: на Android это K.O. Gateway (rawline://addsub),
  // на iOS — K.O. Gateway (rawline://addsub). Обе схемы добавляют подписку одним тапом.
  // Если система заблокирует переход без жеста — ниже остаются кнопки.
  // Android: rawline://addsub открывает только установленный клиент.
  // Если после нажатия приложение не вышло на экран — показываем запасной
  // путь: скопировать ссылку, повторить переход, скачать APK.
  function showAndroidHint() {{
    if (document.getElementById('android-hint')) return;
    var box = document.createElement('div');
    box.id = 'android-hint';
    box.style.cssText = 'margin-top:14px';
    box.innerHTML =
      '<p style="font-size:12px;color:#ffb4b9;margin:0 0 8px;text-align:center;line-height:1.5">' +
      'Приложение не добавило подписку. Скопируйте ссылку и вставьте её в K.O. Gateway → «Добавить подписку», ' +
      'либо скачайте свежий APK и нажмите кнопку ещё раз.</p>' +
      '<button class="btn secondary" id="hint-copy" type="button">📋 Скопировать ссылку подписки</button>' +
      '<a class="btn secondary" href="' + apkUrl + '" download>📥 Скачать K.O. Gateway (.apk)</a>' +
      '<button class="btn secondary" id="hint-retry" type="button">↻ Открыть приложение снова</button>';
    var host = document.getElementById('btns');
    if (host && host.parentNode) host.parentNode.insertBefore(box, host.nextSibling);
    var copy = document.getElementById('hint-copy');
    if (copy) copy.addEventListener('click', function() {{
      copyText(subUrl);
      copy.textContent = '✓ Ссылка скопирована';
    }});
    var retry = document.getElementById('hint-retry');
    if (retry) retry.addEventListener('click', function() {{
      try {{ window.location.href = appDeep; }} catch (e) {{}}
    }});
  }}
  document.addEventListener('click', function(e) {{
    var a = e.target.closest ? e.target.closest('a[href^="rawline://"]') : null;
    if (!a || !isAndroid) return;
    var left = false;
    function gone() {{ left = true; }}
    window.addEventListener('blur', gone);
    document.addEventListener('visibilitychange', gone);
    setTimeout(function() {{
      window.removeEventListener('blur', gone);
      document.removeEventListener('visibilitychange', gone);
      if (left || document.hidden) return;
      showAndroidHint();
    }}, 2500);
  }});
  // Автооткрытие без жеста: Android молча игнорирует rawline://, если клиент
  // не установлен. Подсказка появляется, только пока страница на экране.
  setTimeout(function() {{
    if (!isAndroid || document.hidden) return;
    showAndroidHint();
  }}, 3500);
  setTimeout(function() {{ try {{ if (deep) window.location.href = deep; }} catch (e) {{}} }}, 400);
}})();
</script>
</body></html>"""
    return web.Response(text=page, content_type="text/html")


async def handle_connect_links(request: web.Request) -> web.Response:
    """GET /connect/{token}/links — платформенные ссылки для страницы автоимпорта."""
    token = (request.match_info.get("token") or "").strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9_\-]+", token):
        return web.json_response({"error": "not found"}, status=404)
    base = _public_base()
    if not base:
        base = f"{request.url.scheme}://{request.url.host}"
        if request.url.port and request.url.port not in (80, 443):
            base = f"{base}:{request.url.port}"
    return web.json_response(
        await build_connect_payload(token, base, include_happ=True)
    )


_CONNECT_VK_RETRY_TTL = 60.0
_connect_vk_attempts: dict[str, float] = {}


async def _ensure_connect_vk_hash(customer: dict | None) -> bool:
    """Довыпускает один VK-хеш, если его нет ни в панели, ни в журнале.

    Без настоящего VK-хеша кнопка WDTT на сайте не может открыть приложение:
    vkturnproxy://import не собирается, и кабинет молча открывал /s/ в
    браузере. Для deep-link достаточно одного хеша: не ждём выпуск полного
    запаса (4 звонка VK по ~6 секунд). Повторные попытки — не чаще раза в
    минуту, чтобы недоступный VK не тормозил каждую загрузку кабинета.
    """
    if not isinstance(customer, dict) or not customer.get("wdtt_password"):
        return False
    if getattr(config, "WDTT_VK_HASH", ""):
        return False
    sid = customer.get("server_id")
    if not sid:
        return False
    pwd = str(customer.get("wdtt_password") or "").strip()
    if not pwd:
        return False
    now = time.monotonic()
    if now - _connect_vk_attempts.get(pwd, 0.0) < _CONNECT_VK_RETRY_TTL:
        return False
    _connect_vk_attempts[pwd] = now
    client = None
    try:
        import bot as b

        client = await b.get_client(int(sid))
        await asyncio.wait_for(
            b._ensure_vk_hash(client, pwd, server_id=int(sid), target=1),
            timeout=15,
        )
        redis = getattr(b, "redis_client", None)
        if redis is not None:
            try:
                await redis.delete(
                    *(f"wdtt:link:{platform}:{pwd}" for platform in ("ios", "android", "windows"))
                )
            except Exception:
                pass
        return True
    except Exception as exc:
        log.warning("connect links: не удалось подготовить VK-хеш: %s", exc)
        return False
    finally:
        close = getattr(client, "close", None)
        if close:
            try:
                await close()
            except Exception:
                pass


async def _resolve_connect_forms(customer: dict) -> tuple[str, str, str]:
    import bot as b
    from app.services import sub_generator as sg_mod

    generator = sg_mod.SubGenerator(getattr(b, "redis_client", None))
    forms = await asyncio.gather(
        generator.resolve_wdtt_link(customer, "ios"),
        generator.resolve_wdtt_link(customer, "android"),
        generator.resolve_wdtt_link(customer, "windows"),
    )
    return tuple(forms)  # type: ignore[return-value]


def _drop_unready_wdtt(payload: dict) -> None:
    try:
        from app.services.sub_generator import wdtt_link_is_ready
    except Exception:
        return
    for _key in ("wdtt_ios", "wdtt_android", "wdtt_windows"):
        # Плейсхолдер панели (VK_HASH) — не ключ: клиент ответит «ссылка
        # недействительна». Пусть страница лучше покажет «ключ готовится».
        if payload[_key] and not wdtt_link_is_ready(payload[_key]):
            payload[_key] = ""


async def build_connect_payload(token: str, base: str, include_happ: bool = True) -> dict:
    """Ссылки автоимпорта подписки — общий источник для /connect и кабинета.

    Android — rawline://addsub/<base64(url#name)>, iOS — vkturnproxy://import,
    Windows — kogateway://addsub. Happ (happ://crypt5) включается при
    include_happ=True (по умолчанию) и доступен на всех трёх платформах,
    когда API шифрования отвечает.
    """
    customer = await get_customer_by_subscription_token(token)
    sub_url = f"{base}/s/{token}"
    profile_name = f"K.O. Gateway {token[:6]}"
    addsub = _addsub_payload(sub_url, profile_name)
    from urllib.parse import quote as _quote

    # Happ добавляет подписку только по crypt5-ссылке; fallback на копирование
    # уже обрабатывает клиент, когда строка пустая.
    happ_url = f"{base}/happ/{token}"
    addsub_happ = (
        await _happ_crypt_link(happ_url)
        if include_happ and base.startswith(("http://", "https://"))
        else ""
    )

    payload = {
        "wdtt_ios": "",
        "wdtt_ios_deep": "",
        "wdtt_android": "",
        "wdtt_windows": "",
        # Windows-клиент регистрирует схему сам: подписка уходит в профиль.
        "wdtt_windows_deep": f"kogateway://addsub?url={_quote(sub_url, safe='')}",
        "apk": APP_ANDROID_URL,
        "addsub": f"rawline://addsub/{addsub}",
        "addsub_happ": addsub_happ,
        "sub_url": sub_url,
        "ios_kogateway": (config.APP_IOS_KOGATEWAY_URL or "").strip(),
    }
    if not customer:
        return payload
    if customer.get("wdtt_password"):
        # resolve_wdtt_link сам подставляет VK-хеши из vk_issued и кеширует,
        # поэтому пользователь копирует готовый ключ, а не заглушку VK_HASH.
        # Три формы параллельно: iOS — JSON, Android — qwdtt, Windows — colon.
        try:
            (
                payload["wdtt_ios"],
                payload["wdtt_android"],
                payload["wdtt_windows"],
            ) = await _resolve_connect_forms(customer)
        except Exception as exc:
            log.debug("connect links: panel unavailable for %s: %s", token[:8], exc)
        _drop_unready_wdtt(payload)
        if not any(payload[k] for k in ("wdtt_ios", "wdtt_android", "wdtt_windows")):
            # Хеша нет вообще (панель отдала VK_HASH): выпускаем один и
            # пересобираем формы. Если хеш уже есть — лишнего вызова нет.
            if await _ensure_connect_vk_hash(customer):
                try:
                    (
                        payload["wdtt_ios"],
                        payload["wdtt_android"],
                        payload["wdtt_windows"],
                    ) = await _resolve_connect_forms(customer)
                except Exception as exc:
                    log.debug("connect links retry failed for %s: %s", token[:8], exc)
                _drop_unready_wdtt(payload)
    if payload["wdtt_ios"]:
        # Кнопка «Подключить на iPhone (WDTT)»: wdtt:// с именем сервера во
        # фрагменте. vk-turn-proxy-ios добавляет его как новый сервер и делает
        # активным (BackupManager.parseWdttLink + ConnectionLinkPrompt.apply).
        # Без настоящего VK-хеша кнопку не рисуем — приложение ответит
        # «Connection Link Invalid».
        try:
            from app.services.sub_generator import (
                wdtt_link_is_ready,
                wdtt_vkturnproxy_link,
                wdtt_link_with_name,
            )

            if wdtt_link_is_ready(payload["wdtt_ios"]):
                name = BRAND
                # Safari не пускает по colon-форме (порт «56000:56001:…» —
                # нечисловой), поэтому тап отдаём нативной ссылкой приложения.
                payload["wdtt_ios_deep"] = wdtt_vkturnproxy_link(
                    payload["wdtt_ios"], name
                ) or wdtt_link_with_name(payload["wdtt_ios"], name)
        except Exception as exc:
            log.debug("connect links: ios deep link failed for %s: %s", token[:8], exc)
    if payload["apk"].startswith("/"):
        payload["apk"] = f"{base}{payload['apk']}"
    return payload


async def handle_404(request: web.Request) -> web.Response:
    body = """
    <div class="card" style="text-align:center">
      <h3>404 — страница не найдена</h3>
      <p>Вернитесь на <a href="/">главную</a>.</p>
    </div>
    """
    return web.Response(text=_page("404", body, await _get_session(request)), status=404, content_type="text/html")


# ---------- приложение ----------

@web.middleware
async def no_cache_mw(request: web.Request, handler):
    """Браузер/клиент не должен кэшировать страницы и статику сайта надолго:
    без Cache-Control после деплоя пользователи видят старую версию."""
    resp = await handler(request)
    resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


async def api_referrals_stub(request: web.Request) -> web.Response:
    """Заглушка до Этапа 4: реферальный API живёт в /api/v1."""
    return web.json_response(
        {"ok": False, "error": "referrals_available_in_v1"}, status=501
    )


def make_app() -> web.Application:
    app = web.Application(middlewares=[no_cache_mw])
    # статика сайта (CSS/JS)
    app.router.add_static("/static/", path=STATIC_DIR, name="static")
    app.router.add_get("/", handle_index)
    app.router.add_get("/plans", handle_plans)
    app.router.add_get("/register", handle_register_get)
    app.router.add_post("/register", handle_register_post)
    app.router.add_get("/login", handle_login_get)
    app.router.add_post("/login", handle_login_post)
    app.router.add_get("/login/telegram", handle_login_telegram)
    app.router.add_get("/login/auto", handle_login_auto)
    app.router.add_get("/login/qr", handle_login_qr)
    app.router.add_get("/login/qr/status", handle_login_qr_status)
    app.router.add_get("/tg-login", handle_tg_login_page)
    app.router.add_post("/tg-login/do", handle_tg_login_do)
    app.router.add_get("/auth/telegram/confirm", handle_login_confirm)
    app.router.add_get("/auth/telegram", handle_auth_telegram)
    app.router.add_get("/bind-telegram", handle_bind_telegram)
    app.router.add_get("/r/{code}", handle_referral_link)
    app.router.add_get("/profile", handle_profile)
    app.router.add_get("/buy/{plan_id}", handle_buy)
    app.router.add_get("/pay/success", handle_pay_success)
    app.router.add_get("/pay/cancel", handle_pay_cancel)
    app.router.add_post("/yookassa-webhook", handle_yookassa_webhook)
    app.router.add_get("/instruction", handle_instruction)
    app.router.add_get("/instruction/{device}", handle_instruction_device)
    app.router.add_get("/admin", handle_admin)
    app.router.add_post("/admin/login", handle_admin_login)
    app.router.add_post("/admin/server/install", handle_admin_install_server)
    app.router.add_post("/admin/admins/add", handle_admin_add_admin)
    app.router.add_post("/admin/admins/remove", handle_admin_remove_admin)
    app.router.add_post("/admin/invites/create", handle_admin_create_invite)
    app.router.add_post("/admin/invites/revoke", handle_admin_revoke_invite)
    app.router.add_post("/admin/settings/windows", handle_admin_settings_windows)
    app.router.add_post("/admin/users/extend", handle_admin_extend_subscription)
    app.router.add_post("/admin/users/issue", handle_admin_issue_subscription)
    app.router.add_post("/admin/users/sell", handle_admin_sell_subscription)
    app.router.add_get("/logout", handle_logout)
    app.router.add_get("/connect/{token}/links", handle_connect_links)
    app.router.add_get("/connect/{token}", handle_connect)

    # API для мобильного приложения (покупка подписки из приложения)
    app.router.add_get("/api/plans", api_plans)
    app.router.add_post("/api/create-payment", api_create_payment)
    app.router.add_get("/api/check-payment", api_check_payment)

    # Тот же /api/* контракт, что у Mini App (static/app.js) — чтобы сайт-SPA
    # работал в браузере так же, как приложение в Telegram
    from webapp import api_auth as webapp_api_auth, api_me
    from app.web.routes.api_v1 import h_claim_trial, h_create_payment, h_check_payment

    app.router.add_post("/api/auth", webapp_api_auth)
    app.router.add_get("/api/me", api_me)
    app.router.add_post("/api/trial", h_claim_trial)
    app.router.add_post("/api/pay/yookassa", h_create_payment)
    app.router.add_post("/api/check_payment", h_check_payment)
    app.router.add_get("/api/auth/site", api_auth_site)
    app.router.add_post("/api/auth/site", api_auth_site)
    app.router.add_get("/api/referrals", api_referrals_stub)
    app.router.add_post("/api/referrals", api_referrals_stub)

    # Единый API экосистемы (тот же, что у мини-аппа и будущих приложений)
    from api import register_v1_routes
    register_v1_routes(app)
    # 404-заглушка сайта строго после всех маршрутов
    app.router.add_get("/{tail:.*}", handle_404)
    return app


