"""Веб-авторизация по Email + Пароль (основное место работы пользователей).

Эндпоинты:
  POST /api/v1/auth/register      {email, password, ref_code?} -> сессионная cookie
  POST /api/v1/auth/login         {email, password}             -> сессионная cookie
  POST /api/v1/auth/logout                                 -> очистка cookie
  GET  /auth/tg-bridge?token=...   -> HTML страница: ставит веб-сессию,
                                     просит email если пустой, редирект в кабинет
"""

from __future__ import annotations

import html
import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field

from app.core import config
from app.core.security import (
    create_website_session,
    hash_password,
    verify_password,
    verify_website_session,
)
from app.db import database as db
from app.services.account_identity import (
    canonical_customer_id,
    reconcile_legacy_customer,
    resolve_canonical_uid,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=["site-auth"])

# ---------- helpers ----------

WEBSITE_SESSION_COOKIE = "ksid"  # K.O. Gateway Session ID
WEBSITE_SESSION_TTL_DAYS = 30

EMAIL_RE = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
PASSWORD_MIN_LEN = 6


def _redis(request: Request):
    return getattr(request.app.state, "redis", None)


# Перебор пароля к аккаунту: считаем неудачи по паре IP+email.
LOGIN_FAIL_LIMIT = 10
LOGIN_FAIL_WINDOW_SECONDS = 600


def _login_fail_key(request: Request, email: str) -> str:
    client = getattr(request, "client", None)
    ip = getattr(client, "host", None) or "unknown"
    return f"login_fail:{ip}:{email.strip().lower()}"


async def _counter_value(redis_client, key: str) -> int:
    try:
        raw = await redis_client.get(key)
    except Exception:  # noqa: BLE001 — Redis не должен ломать вход
        return 0
    if not raw:
        return 0
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


async def _bump_counter(redis_client, key: str, ttl: int) -> int:
    value = await _counter_value(redis_client, key) + 1
    try:
        await redis_client.set(key, str(value), ex=ttl)
    except Exception:  # noqa: BLE001
        return value
    return value


async def _clear_counter(redis_client, key: str) -> None:
    try:
        await redis_client.delete(key)
    except Exception:  # noqa: BLE001
        pass


def _set_session_cookie(response: JSONResponse, token: str) -> None:
    response.set_cookie(
        WEBSITE_SESSION_COOKIE,
        token,
        max_age=WEBSITE_SESSION_TTL_DAYS * 86400,
        httponly=True,
        secure=config.WEB_COOKIE_SECURE,
        samesite="lax",
        path="/",
    )


def _clear_session_cookie(response: JSONResponse) -> None:
    response.delete_cookie(WEBSITE_SESSION_COOKIE, path="/")


async def _get_user_by_email(email: str) -> dict | None:
    async with db.conn() as conn:
        cur = await conn.execute(
            "SELECT * FROM customers WHERE email = ?", (email,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def _get_user_by_telegram_id(telegram_id: int) -> dict | None:
    async with db.conn() as conn:
        cur = await conn.execute(
            "SELECT * FROM customers WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def _get_user_by_id(user_id: int) -> dict | None:
    async with db.conn() as conn:
        cur = await conn.execute(
            "SELECT * FROM customers WHERE telegram_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def _update_user_email_and_password(
    telegram_id: int, email: str, password_hash: str
) -> None:
    async with db.conn() as conn:
        await conn.execute(
            "UPDATE customers SET email = ?, password_hash = ?, "
            "is_email_verified = 1 WHERE telegram_id = ?",
            (email, password_hash, telegram_id),
        )


# ---------- совместимость со старым входом (/login, таблица site_users) ----------

_SITE_LEGACY_ITERATIONS = 100_000


def _check_legacy_password(password: str, stored: str) -> bool:
    """Проверить пароль в формате старых страниц: ``<salt_hex>:<hash_hex>``."""
    import hashlib
    import hmac

    try:
        salt, hex_hash = str(stored or "").split(":", 1)
    except (ValueError, AttributeError):
        return False
    if not salt or not hex_hash:
        return False
    calc = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"),
        _SITE_LEGACY_ITERATIONS,
    )
    return hmac.compare_digest(calc.hex(), hex_hash)


async def _legacy_site_user(email: str) -> dict | None:
    async with db.conn() as conn:
        cur = await conn.execute(
            "SELECT * FROM site_users WHERE lower(email) = ?", (email,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def _adopt_legacy_site_user(email: str, password: str) -> dict | None:
    """Впустить в кабинет паролем, который был задан на старой странице /login.

    Аккаунты сайта исторически жили в двух таблицах: ``site_users`` (страницы
    на aiohttp) и ``customers`` (Mini App и JSON-API). Один и тот же email мог
    получить два разных пароля. Здесь пароль из ``site_users`` принимается и
    переносится в ``customers``, чтобы дальше обе точки входа совпадали.
    Возвращает строку ``customers`` либо ``None``.
    """
    site_user = await _legacy_site_user(email)
    if not site_user or not _check_legacy_password(
        password, site_user.get("password_hash") or ""
    ):
        return None

    canonical = await reconcile_legacy_customer(
        site_user, email=email, password_hash=hash_password(password)
    )
    return await _get_user_by_id(canonical)


async def _account_has_history(user_id: int) -> bool:
    """Есть ли у аккаунта оплаты, триалы или оплаченный срок.

    Нужно, чтобы отличить «пустой» сайтовый аккаунт (его можно слить
    с Telegram) от аккаунта, у которого есть история и который терять нельзя.
    """
    async with db.conn() as conn:
        cur = await conn.execute(
            "SELECT expires_at FROM customers WHERE telegram_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        if row and int(row["expires_at"] or 0) > 0:
            return True
        for table in ("payments", "trials"):
            cur = await conn.execute(
                f"SELECT 1 FROM {table} WHERE telegram_id = ? LIMIT 1",
                (user_id,),
            )
            if await cur.fetchone():
                return True
    return False


async def _merge_site_account_into_telegram(
    site_row: dict,
    telegram_id: int,
    email: str,
    password_hash: str,
) -> None:
    """Перенести Email + Пароль с сайтового аккаунта на Telegram-аккаунт.

    Telegram-аккаунт остаётся каноническим: на него ссылаются платежи,
    подписки и выдачи. Сайтовая запись освобождает email, чтобы не нарушить
    уникальный индекс. Срок подписки берётся максимальный из двух.
    """
    site_id = int(site_row["telegram_id"])
    telegram_row = await _get_user_by_id(telegram_id) or {}
    site_expires = int(site_row.get("expires_at") or 0)
    tg_expires = int(telegram_row.get("expires_at") or 0)
    merged_expires = max(site_expires, tg_expires)
    merged_plan = (
        site_row.get("plan_id")
        if site_expires > tg_expires
        else telegram_row.get("plan_id")
    )
    now = int(time.time())
    async with db.conn() as conn:
        await conn.execute(
            "UPDATE customers SET email = NULL, password_hash = NULL, "
            "is_email_verified = 0 WHERE telegram_id = ?",
            (site_id,),
        )
        await conn.execute(
            "UPDATE customers SET email = ?, password_hash = ?, "
            "is_email_verified = 1, expires_at = ?, plan_id = ? "
            "WHERE telegram_id = ?",
            (email, password_hash, merged_expires, merged_plan, telegram_id),
        )
        for provider, subject in (("email", email), ("telegram", str(telegram_id))):
            await conn.execute(
                "INSERT INTO identities (provider, subject, user_id, created_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(provider, subject) DO UPDATE SET user_id = excluded.user_id",
                (provider, subject, telegram_id, now),
            )


async def _set_telegram_id_for_user(
    user_id: int, telegram_id: int
) -> None:
    async with db.conn() as conn:
        await conn.execute(
            "UPDATE customers SET telegram_id = ? WHERE telegram_id = ?",
            (telegram_id, user_id),
        )


# ---------- схемы запросов ----------

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=PASSWORD_MIN_LEN)
    ref_code: str | None = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


# ---------- регистрация ----------

@router.post("/api/v1/auth/register")
async def auth_register(
    payload: RegisterRequest, request: Request
) -> JSONResponse:
    """Регистрация нового пользователя по email + пароль."""
    email = payload.email.strip().lower()
    password = payload.password

    if len(password) < PASSWORD_MIN_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Пароль должен быть не менее {PASSWORD_MIN_LEN} символов",
        )

    existing = await _get_user_by_email(email)
    if existing:
        raise HTTPException(
            status_code=409, detail="Пользователь с таким email уже существует"
        )

    if await _legacy_site_user(email):
        raise HTTPException(
            status_code=409,
            detail="Этот email уже зарегистрирован на сайте — войдите с паролем, "
                   "который вы задавали раньше.",
        )

    password_hash = hash_password(password)

    now = int(time.time())
    async with db.conn() as conn:
        max_row = await (
            await conn.execute(
                "SELECT COALESCE(MAX(telegram_id), 0) AS max_id FROM customers"
            )
        ).fetchone()
        max_id = max(int(max_row["max_id"] or 0), 0) if max_row else 0
        new_id = max_id + 1
        await conn.execute(
            """
            INSERT INTO customers
                (telegram_id, email, password_hash, is_email_verified,
                 expires_at, plan_id, created_at, sub_token)
            VALUES (?, ?, ?, 1, 0, NULL, ?, ?)
            """,
            (
                new_id,
                email,
                password_hash,
                now,
                secrets.token_urlsafe(24),
            ),
        )

    # Реферальный бонус
    if payload.ref_code:
        try:
            from app.db.database import add_site_referral

            await add_site_referral(int(new_id), int(payload.ref_code))
        except Exception:
            log.exception("auth: не удалось применить реферальный код %s", payload.ref_code)

    token = create_website_session(int(new_id), config.TELEGRAM_TOKEN)
    response = JSONResponse({"ok": True, "user_id": int(new_id), "email": email})
    _set_session_cookie(response, token)
    return response


# ---------- вход ----------

@router.post("/api/v1/auth/login")
async def auth_login(
    payload: LoginRequest, request: Request
) -> JSONResponse:
    """Вход по email + пароль."""
    email = payload.email.strip().lower()
    password = payload.password

    redis_client = _redis(request)
    fail_key = _login_fail_key(request, email)
    if redis_client is not None and await _counter_value(redis_client, fail_key) >= LOGIN_FAIL_LIMIT:
        raise HTTPException(
            status_code=429,
            detail="Слишком много попыток входа. Повторите через 10 минут.",
        )

    user = await _get_user_by_email(email)
    ok = bool(
        user
        and user.get("password_hash")
        and verify_password(password, user["password_hash"])
    )
    if not ok:
        user = await _adopt_legacy_site_user(email, password)
    if not user:
        if redis_client is not None:
            await _bump_counter(redis_client, fail_key, LOGIN_FAIL_WINDOW_SECONDS)
        raise HTTPException(
            status_code=401, detail="Неверный email или пароль"
        )

    site_user = await _legacy_site_user(email)
    if site_user is not None:
        canonical = canonical_customer_id(site_user)
        current_uid = user.get("telegram_id")
        current_uid = int(current_uid) if current_uid is not None else None
        if current_uid != canonical:
            canonical = await reconcile_legacy_customer(
                site_user,
                email=email,
                password_hash=user.get("password_hash"),
                source_uid=current_uid,
            )
            user = await _get_user_by_id(canonical)
            if not user:
                raise HTTPException(status_code=401, detail="Invalid session")

    if redis_client is not None:
        await _clear_counter(redis_client, fail_key)
    token = create_website_session(int(user["telegram_id"]), config.TELEGRAM_TOKEN)
    response = JSONResponse(
        {"ok": True, "user_id": int(user["telegram_id"]), "email": email}
    )
    _set_session_cookie(response, token)
    return response


# ---------- выход ----------

@router.post("/api/v1/auth/logout")
async def auth_logout() -> JSONResponse:
    """Выход: очистить сессионную cookie."""
    response = JSONResponse({"ok": True})
    _clear_session_cookie(response)
    return response


# ---------- текущий пользователь (для сайта) ----------

@router.get("/api/v1/auth/me")
async def auth_me(
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """Вернуть данные текущего веб-пользователя по сессионной cookie."""
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token and request is not None:
        token = request.cookies.get(WEBSITE_SESSION_COOKIE) or ""
    if not token:
        raise HTTPException(status_code=401, detail="Authorization required")
    uid = verify_website_session(token, config.TELEGRAM_TOKEN)
    if uid is None:
        raise HTTPException(status_code=401, detail="Invalid session")
    uid = await resolve_canonical_uid(uid)
    if uid is None:
        raise HTTPException(status_code=401, detail="Invalid session")
    user = await _get_user_by_id(uid)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return JSONResponse(
        {
            "user_id": int(user["telegram_id"]),
            "email": user.get("email"),
            "is_email_verified": bool(user.get("is_email_verified")),
            "expires_at": int(user.get("expires_at") or 0),
            "plan_id": user.get("plan_id"),
        }
    )


# ---------- handoff из Mini App ----------

@router.post("/api/v1/miniapp/handoff")
async def miniapp_handoff(
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """Принять валидный initData из Telegram Mini App.

    Находит или создаёт пользователя по telegram_id, генерирует одноразовый
    handoff-токен в Redis (живёт 5 минут) и возвращает ссылку
    https://{SITE_URL}/auth/tg-bridge?token={token}.

    При открытии этой ссылки на сайте пользователь попадает в свой кабинет
    со своим оплаченным сроком. Если email пустой — предлагается указать
    Email и пароль для будущего входа без Telegram.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "bad json"}, status_code=400)

    init_data = str(body.get("initData") or "")
    if not init_data:
        return JSONResponse(
            {"error": "initData required"}, status_code=400
        )

    from app.web.routes.api_v1 import validate_init_data

    user_data = validate_init_data(init_data, config.TELEGRAM_TOKEN)
    if not user_data or not user_data.get("id"):
        return JSONResponse(
            {"error": "Невалидные данные Telegram"}, status_code=403
        )

    telegram_id = int(user_data["id"])
    username = user_data.get("username") or ""
    first_name = user_data.get("first_name") or ""

    async with db.conn() as conn:
        # Ищем пользователя по telegram_id
        cur = await conn.execute(
            "SELECT * FROM customers WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cur.fetchone()
        if row:
            user_row = dict(row)
            user_id = int(user_row["telegram_id"])
        else:
            # Создаём нового пользователя из Telegram
            now = int(time.time())
            cur = await conn.execute(
                """
                INSERT INTO customers
                    (telegram_id, username, expires_at, plan_id, created_at, sub_token)
                VALUES (?, ?, 0, NULL, ?, ?)
                """,
                (
                    telegram_id,
                    username or first_name or str(telegram_id),
                    now,
                    secrets.token_urlsafe(24),
                ),
            )
            user_id = telegram_id

    # Генерируем handoff-токен и храним в Redis 5 минут
    handoff_token = secrets.token_urlsafe(32)
    redis_client = _redis(request)
    if redis_client is not None:
        try:
            await redis_client.set(
                f"handoff:{handoff_token}",
                str(user_id),
                ex=5 * 60,  # 5 минут
            )
        except Exception:
            log.exception("handoff: не удалось записать токен в Redis")

    site_url = (config.SITE_URL or "").strip().rstrip("/")
    if not site_url and request is not None:
        host = (request.headers.get("Host") or "").strip()
        if host:
            site_url = f"{request.url.scheme}://{host}"
    if not site_url:
        site_url = "http://localhost:8080"

    bridge_url = f"{site_url}/auth/tg-bridge?token={handoff_token}"
    return JSONResponse({"ok": True, "bridge_url": bridge_url, "user_id": user_id})


# ---------- tg-bridge HTML страница ----------

_TG_BRIDGE_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход через Telegram — K.O. Gateway</title>
<style>
:root{{color-scheme:dark}}
body{{margin:0;background:#090D16;color:#e8eaf0;font-family:-apple-system,Segoe UI,Roboto,sans-serif;padding:24px;box-sizing:border-box}}
.card{{max-width:520px;margin:0 auto;background:rgba(23,26,33,.72);backdrop-filter:blur(20px);border:1px solid rgba(255,255,255,.08);border-radius:20px;padding:24px}}
h1{{font-size:22px;margin:0 0 8px}}p{{color:#9aa3b2;font-size:14px;line-height:1.5;margin:12px 0}}
button.btn{{display:block;width:100%;padding:13px;border:0;border-radius:12px;background:#3b82f6;color:#fff;font:inherit;font-weight:600;margin-top:10px;cursor:pointer}}
form{{display:none;flex-direction:column;gap:10px;margin-top:16px}}
input{{padding:12px;border-radius:8px;border:1px solid rgba(255,255,255,.12);background:rgba(0,0,0,.3);color:#e8eaf0;font-size:14px}}
.err{{color:#ef4444;font-size:13px;margin-top:8px}}
.note{{color:#8b8b95;font-size:12.5px;margin-top:12px}}
</style></head><body>
<div class="card">
<h1>Вход через Telegram</h1>
<p id="msg">Осталось задать Email и пароль — и кабинет ваш.</p>
{form_html}
<p class="note" id="note">Email и пароль нужны, чтобы входить на сайт без Telegram. Ваш оплаченный срок сохраняется.</p>
</div>
<script>
const token = (new URLSearchParams(location.search).get("token") || "");
const msg = document.getElementById("msg");
const form = document.getElementById("form");
const err = document.getElementById("err");
if (!token) {{
  msg.textContent = "Ошибка: не указан токен перехода.";
}} else if (!form) {{
  msg.textContent = "Ошибка: форма недоступна, обновите страницу.";
}} else {{
  form.style.display = "flex";
  form.onsubmit = async (e) => {{
    e.preventDefault();
    err.textContent = "";
    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;
    try {{
      const resp = await fetch("{api_base}/api/v1/auth/tg-bridge/complete", {{
        method: "POST",
        headers: {{"Content-Type": "application/json"}},
        credentials: "include",
        body: JSON.stringify({{token, email, password}})
      }});
      const data = await resp.json().catch(() => ({{}}));
      if (resp.ok) {{
        msg.textContent = "Готово! Вы вошли в кабинет.";
        setTimeout(() => location.href = "{site_url}/", 900);
      }} else {{
        err.textContent = data.detail || data.error || "Ошибка привязки аккаунта.";
      }}
    }} catch (_e) {{
      err.textContent = "Сеть недоступна, попробуйте ещё раз.";
    }}
  }};
}}
</script>
</body></html>"""


@router.get("/auth/tg-bridge", response_model=None)
async def tg_bridge_page(
    request: Request, token: str | None = None
) -> HTMLResponse | RedirectResponse:
    """HTML страница моста из Telegram Mini App в веб-кабинет.

    Проверяет handoff-токен в Redis, ставит веб-сессию, редиректит на кабинет.
    Если у пользователя нет email — показывает форму ввода email + пароль.
    """
    if not token:
        return HTMLResponse("<p>Ошибка: не указан токен.</p>", status_code=400)

    redis_client = _redis(request)
    user_id_str = None
    if redis_client is not None:
        try:
            raw = await redis_client.get(f"handoff:{token}")
            if raw:
                user_id_str = raw.decode() if isinstance(raw, bytes) else str(raw)
        except Exception:
            log.exception("tg-bridge: не удалось прочитать токен из Redis")

    if not user_id_str:
        return HTMLResponse(
            "<p>Ошибка: токен недействителен или истёк (5 мин).</p>",
            status_code=400,
        )

    try:
        user_id = int(user_id_str)
    except ValueError:
        return HTMLResponse(
            "<p>Ошибка: неверный формат токена.</p>", status_code=400
        )

    user = await _get_user_by_id(user_id)
    if not user:
        return HTMLResponse(
            "<p>Ошибка: пользователь не найден.</p>", status_code=404
        )

    # Если email уже есть — сразу ставим сессию и редиректим
    if user.get("email"):
        token_ws = create_website_session(user_id, config.TELEGRAM_TOKEN)
        site_url = (config.SITE_URL or "").strip().rstrip("/")
        if not site_url and request is not None:
            host = (request.headers.get("Host") or "").strip()
            if host:
                site_url = f"{request.url.scheme}://{host}"
        if not site_url:
            site_url = "http://localhost:8080"

        if redis_client is not None:
            try:
                await redis_client.delete(f"handoff:{token}")
            except Exception:
                log.exception("tg-bridge: не удалось удалить использованный токен")

        response = RedirectResponse(f"{site_url}/", status_code=302)
        _set_session_cookie(response, token_ws)
        return response

    # Email пуст — показываем HTML форму
    api_base = (config.SITE_URL or "").strip().rstrip("/")
    if not api_base and request is not None:
        host = (request.headers.get("Host") or "").strip()
        if host:
            api_base = f"{request.url.scheme}://{host}"
    if not api_base:
        api_base = "http://localhost:8080"

    site_url = api_base

    form_html = """
<form id="form" style="display:none">
  <input type="email" id="email" placeholder="Ваш email" required>
  <input type="password" id="password" placeholder="Пароль (минимум 6 символов)" required>
  <button type="submit" class="btn">Создать аккаунт и войти</button>
  <div class="err" id="err"></div>
</form>
"""

    html_page = _TG_BRIDGE_HTML.format(
        form_html=form_html,
        api_base=api_base,
        site_url=site_url,
    )
    return HTMLResponse(html_page)


# ---------- completar handoff (API, вызывается из JS на странице tg-bridge) ----------

# ---------- привязка email + пароль для пользователя из Telegram ----------

@router.post("/api/v1/auth/set-credentials")
async def auth_set_credentials(
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """Привязать Email + Пароль к уже авторизованному веб-пользователю.

    Используется тем, кто перешёл из Telegram Mini App по tg-bridge и ещё
    не задал Email + Пароль для прямого входа на сайт.
    Требует активной веб-сессии (HttpOnly cookie ksid).
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "bad json"}, status_code=400)

    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    if not token and request is not None:
        token = request.cookies.get(WEBSITE_SESSION_COOKIE) or ""
    if not token:
        raise HTTPException(status_code=401, detail="Authorization required")

    user_id = verify_website_session(token, config.TELEGRAM_TOKEN)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid session")

    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")

    if not email or not EMAIL_RE.match(email):
        return JSONResponse(
            {"error": "Некорректный email"}, status_code=400
        )
    if len(password) < PASSWORD_MIN_LEN:
        return JSONResponse(
            {"error": f"Пароль должен быть не менее {PASSWORD_MIN_LEN} символов"},
            status_code=400,
        )

    # Проверяем, что email ещё не занят другим пользователем
    existing = await _get_user_by_email(email)
    if existing and int(existing["telegram_id"]) != user_id:
        return JSONResponse(
            {"error": "Этот email уже используется другим аккаунтом"},
            status_code=409,
        )

    # Убеждаемся, что у пользователя есть telegram_id (он есть у всех, кто пришёл из Telegram)
    user = await _get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    password_hash = hash_password(password)
    await _update_user_email_and_password(user_id, email, password_hash)

    return JSONResponse({"ok": True, "user_id": user_id, "email": email})


# ---------- completar handoff (API, вызывается из JS на странице tg-bridge) ----------

@router.post("/api/v1/auth/tg-bridge/complete")
async def tg_bridge_complete(
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """Завершить handoff: присвоить пользователю email + пароль из запроса.

    Вызывается из JS на странице /auth/tg-bridge после ввода email.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "bad json"}, status_code=400)

    token = str(body.get("token") or "")
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")

    if not token:
        return JSONResponse({"error": "token required"}, status_code=400)
    if not email or not EMAIL_RE.match(email):
        return JSONResponse(
            {"error": "Некорректный email"}, status_code=400
        )
    if len(password) < PASSWORD_MIN_LEN:
        return JSONResponse(
            {"error": f"Пароль должен быть не менее {PASSWORD_MIN_LEN} символов"},
            status_code=400,
        )

    redis_client = _redis(request)
    user_id_str = None
    if redis_client is not None:
        try:
            raw = await redis_client.get(f"handoff:{token}")
            if raw:
                user_id_str = raw.decode() if isinstance(raw, bytes) else str(raw)
        except Exception:
            log.exception("tg-bridge complete: не удалось прочитать токен")

    if not user_id_str:
        return JSONResponse(
            {"error": "Токен недействителен или истёк"}, status_code=400
        )

    try:
        user_id = int(user_id_str)
    except ValueError:
        return JSONResponse(
            {"error": "Неверный формат токена"}, status_code=400
        )

    # Проверяем, что email ещё не занят
    existing = await _get_user_by_email(email)
    merge_site_account = False
    if existing:
        existing_uid = existing.get("telegram_id")
        existing_uid = int(existing_uid) if existing_uid is not None else None
        if existing_uid != user_id:
            if existing_uid is not None and await _account_has_history(existing_uid):
                return JSONResponse(
                    {"error": "Этот email уже используется другим аккаунтом"},
                    status_code=409,
                )
            # Это сайтовый аккаунт без истории — переносим его на Telegram.
            merge_site_account = True

    password_hash = hash_password(password)
    if merge_site_account:
        await _merge_site_account_into_telegram(
            existing, user_id, email, password_hash
        )
    else:
        await _update_user_email_and_password(user_id, email, password_hash)

    # Токен одноразовый: сжигаем его только после успешной привязки.
    if redis_client is not None:
        try:
            await redis_client.delete(f"handoff:{token}")
        except Exception:
            log.exception("tg-bridge complete: не удалось удалить использованный токен")

    token_ws = create_website_session(user_id, config.TELEGRAM_TOKEN)
    response = JSONResponse({"ok": True, "user_id": user_id, "email": email})
    _set_session_cookie(response, token_ws)
    return response
