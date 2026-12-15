"""Тесты веб-авторизации по Email + Пароль и handoff из Telegram Mini App.

Проверяет:
- регистрацию нового пользователя по Email + Пароль и вход по ним;
- защиту от входа с неверным паролем и дублирующим Email;
- бесшовный переход старого пользователя из Telegram Mini App
  (handoff -> tg-bridge) с сохранением его expires_at и последующей
  привязкой Email + Пароль;
- доступ к оплате, скачиванию и подпискам через сессию сайта.
"""
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from aiohttp import web

from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse

from app.core import config
from app.web.routes import api_site
from app.db import database as db


def _make_init_data(user: dict, token: str) -> str:
    """Собирает initData так, как это делает Telegram Mini Apps."""
    fields = {
        "auth_date": str(int(time.time())),
        "user": json.dumps(user, separators=(",", ":")),
    }
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(token.encode(), b"WebAppData", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class _Redis:
    """Простая заглушка Redis с get/set/delete/incr (async)."""
    def __init__(self):
        self._data = {}

    async def get(self, key):
        val = self._data.get(key)
        if val is None:
            return None
        return val.encode() if isinstance(val, str) else val

    async def set(self, key, val, ex=None):
        self._data[key] = val

    async def setex(self, key, ttl, val):
        self._data[key] = val

    async def delete(self, key):
        self._data.pop(key, None)

    async def incr(self, key):
        value = int(self._data.get(key) or 0) + 1
        self._data[key] = str(value)
        return value

    async def expire(self, key, ttl):
        return bool(key in self._data)


class _Req:
    """Мини-запрос, имитирующий aiohttp Request с app.state.redis."""
    def __init__(self, body: dict | None = None, cookies: dict | None = None, redis=None):
        self._body = body or {}
        self.cookies = cookies or {}
        self.query = {}
        self.method = "POST"
        self.path = "/"
        self.headers = {}
        self.url = type("URL", (), {"scheme": "https", "host": "example.com"})()
        class _State:
            def __init__(self, redis):
                self.redis = redis
        class _App:
            def __init__(self, redis):
                self.state = _State(redis)
        self.app = _App(redis)

    async def json(self):
        return self._body


async def _call_route(func, *args, **kwargs):
    """Вызывает эндпоинт FastAPI напрямую, перехватывая HTTPException.

    При прямом вызове (не через FastAPI) HTTPException пробрасывается
    вместо того чтобы стать ответом — перехватываем и возвращаем
    JSONResponse с соответствующим status_code.
    """
    try:
        return await func(*args, **kwargs)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


TG_USER = 900900900


async def _insert_customer(telegram_id: int, username: str = "test_user",
                           expires_at: int | None = None, plan_id: str = "month"):
    """Создаёт пользователя в БД напрямую."""
    now = int(time.time())
    async with db.conn() as c:
        await c.execute(
            """
            INSERT INTO customers (telegram_id, username, expires_at, plan_id, created_at, sub_token)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username=excluded.username,
                expires_at=excluded.expires_at,
                plan_id=excluded.plan_id,
                sub_token=excluded.sub_token
            """,
            (telegram_id, username, expires_at or now + 86400 * 30, plan_id, now, "sub_test_" + str(telegram_id)),
        )


async def _get_customer_by_email(email: str) -> dict | None:
    async with db.conn() as c:
        cur = await c.execute("SELECT * FROM customers WHERE email = ?", (email,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def test_register_and_login():
    """Регистрация нового пользователя по Email + Пароль и вход по ним."""
    email = f"test_user_{int(time.time())}@example.com"
    password = "testpass123"

    payload = api_site.RegisterRequest(email=email, password=password)
    req = _Req(None)
    resp = await _call_route(api_site.auth_register, payload, req)
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert data["email"] == email
    assert "user_id" in data

    user = await _get_customer_by_email(email)
    assert user is not None
    assert user["email"] == email
    assert user["password_hash"] is not None

    payload = api_site.LoginRequest(email=email, password=password)
    req = _Req(None)
    resp = await _call_route(api_site.auth_login, payload, req)
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert data["email"] == email
    assert "user_id" in data


async def test_register_duplicate_email():
    """Регистрация с существующим email -> 409."""
    email = f"dup_user_{int(time.time())}@example.com"
    password = "testpass123"

    payload = api_site.RegisterRequest(email=email, password=password)
    req = _Req(None)
    resp = await _call_route(api_site.auth_register, payload, req)
    assert resp.status_code == 200

    resp = await _call_route(api_site.auth_register, payload, req)
    assert resp.status_code == 409, resp.body


async def test_login_wrong_password():
    """Вход с неверным паролем -> 401."""
    email = f"wrong_pw_{int(time.time())}@example.com"
    password = "correctpass123"

    payload = api_site.RegisterRequest(email=email, password=password)
    req = _Req(None)
    resp = await _call_route(api_site.auth_register, payload, req)
    assert resp.status_code == 200

    payload = api_site.LoginRequest(email=email, password="wrongpass123")
    req = _Req(None)
    resp = await _call_route(api_site.auth_login, payload, req)
    assert resp.status_code == 401, resp.body


async def test_login_locks_after_repeated_failures():
    """Перебор пароля упирается в 429 после LOGIN_FAIL_LIMIT неудач."""
    redis = _Redis()
    email = f"lock_user_{int(time.time())}_{id(redis)}@example.com"
    password = "lockpass123"
    req = _Req(None, redis=redis)

    reg = api_site.RegisterRequest(email=email, password=password)
    assert (await _call_route(api_site.auth_register, reg, req)).status_code == 200

    wrong = api_site.LoginRequest(email=email, password="wrongpass123")
    for _ in range(api_site.LOGIN_FAIL_LIMIT):
        resp = await _call_route(api_site.auth_login, wrong, req)
        assert resp.status_code == 401, resp.body

    blocked = await _call_route(api_site.auth_login, wrong, req)
    assert blocked.status_code == 429, blocked.body
    # Даже верный пароль не проходит, пока окно не истечёт.
    right = api_site.LoginRequest(email=email, password=password)
    assert (await _call_route(api_site.auth_login, right, req)).status_code == 429


async def test_login_success_resets_failure_counter():
    """Успешный вход обнуляет счётчик неудач."""
    redis = _Redis()
    email = f"reset_user_{int(time.time())}_{id(redis)}@example.com"
    password = "resetpass123"
    req = _Req(None, redis=redis)

    reg = api_site.RegisterRequest(email=email, password=password)
    assert (await _call_route(api_site.auth_register, reg, req)).status_code == 200

    wrong = api_site.LoginRequest(email=email, password="wrongpass123")
    for _ in range(api_site.LOGIN_FAIL_LIMIT - 1):
        assert (await _call_route(api_site.auth_login, wrong, req)).status_code == 401

    right = api_site.LoginRequest(email=email, password=password)
    assert (await _call_route(api_site.auth_login, right, req)).status_code == 200

    # После успеха счётчик пуст — ещё одна неудача не блокирует.
    assert (await _call_route(api_site.auth_login, wrong, req)).status_code == 401


async def test_handoff_then_set_credentials():
    """Бесшовный переход из Telegram Mini App: handoff -> tg-bridge -> email+пароль."""
    redis = _Redis()
    telegram_id = 900900900 + int(time.time()) % 1000000
    await _insert_customer(telegram_id, "tg_user",
                           expires_at=int(time.time()) + 86400 * 30)

    init_data = _make_init_data({"id": telegram_id, "first_name": "Тест", "username": "tguser"},
                                config.TELEGRAM_TOKEN or "test-token")

    # Шаг 1: handoff из Mini App
    req = _Req({"initData": init_data}, redis=redis)
    resp = await _call_route(api_site.miniapp_handoff, req, None)
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert "bridge_url" in data
    assert "user_id" in data
    assert data["user_id"] == telegram_id

    # Извлекаем token из bridge_url
    bridge_url = data["bridge_url"]
    assert "tg-bridge?token=" in bridge_url
    token = bridge_url.split("token=")[1]

    # Шаг 2: завершаем handoff - задаём email + пароль
    new_email = f"handoff_user_{int(time.time())}@example.com"
    req = _Req({
        "token": token,
        "email": new_email,
        "password": "handoffpass123",
    }, redis=redis)
    resp = await _call_route(api_site.tg_bridge_complete, req, None)
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert "user_id" in data
    assert data["email"] == new_email

    # Проверяем, что в БД теперь есть email и password_hash
    user = await _get_customer_by_email(new_email)
    assert user is not None
    assert user["telegram_id"] == telegram_id
    assert user["password_hash"] is not None
    assert user["is_email_verified"] == 1

    # Теперь можно войти по email + паролю
    payload = api_site.LoginRequest(email=new_email, password="handoffpass123")
    req = _Req(None)
    resp = await _call_route(api_site.auth_login, payload, req)
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["ok"] is True
    assert data["email"] == new_email


async def test_auth_me_after_login():
    """Доступ к /api/v1/auth/me после входа по email+пароль."""
    email = f"me_user_{int(time.time())}@example.com"
    password = "mepass123"

    payload = api_site.RegisterRequest(email=email, password=password)
    req = _Req(None)
    resp = await _call_route(api_site.auth_register, payload, req)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    user_id = data["user_id"]

    from app.core.security import create_website_session
    ws_token = create_website_session(user_id, config.TELEGRAM_TOKEN)

    # auth_me принимает cookie или Bearer; в тесте — Bearer
    resp = await _call_route(api_site.auth_me, _Req(None), authorization=f"Bearer {ws_token}")
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["user_id"] == user_id
    assert data["email"] == email


async def test_handoff_preserves_expiration():
    """Handoff сохраняет expires_at пользователя из Telegram."""
    redis = _Redis()
    telegram_id = 900900901 + int(time.time()) % 1000000
    future_expires = int(time.time()) + 86400 * 60  # 60 дней
    await _insert_customer(telegram_id, "tg_user_expiry",
                           expires_at=future_expires, plan_id="year")

    init_data = _make_init_data({"id": telegram_id, "first_name": "Тест", "username": "tguser"},
                                config.TELEGRAM_TOKEN or "test-token")

    req = _Req({"initData": init_data}, redis=redis)
    resp = await _call_route(api_site.miniapp_handoff, req, None)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    assert data["ok"] is True
    token = data["bridge_url"].split("token=")[1]

    new_email = f"handoff_exp_{int(time.time())}@example.com"
    req = _Req({"token": token, "email": new_email, "password": "handoffpass123"}, redis=redis)
    resp = await _call_route(api_site.tg_bridge_complete, req, None)
    assert resp.status_code == 200

    user = await _get_customer_by_email(new_email)
    assert user is not None
    assert user["telegram_id"] == telegram_id
    assert user["expires_at"] == future_expires


async def test_auth_me_via_cookie_and_set_credentials_via_cookie():
    """Cookie-сессия работает без Bearer: /auth/me и set-credentials."""
    from app.core.security import create_website_session, hash_password  # noqa: F401

    email = f"cookie_user_{int(time.time())}@example.com"
    payload = api_site.RegisterRequest(email=email, password="cookiepass123")
    resp = await _call_route(api_site.auth_register, payload, _Req(None))
    assert resp.status_code == 200
    user_id = json.loads(resp.body)["user_id"]

    cookie_token = create_website_session(user_id, config.TELEGRAM_TOKEN)
    cookie_req = _Req(None, cookies={"ksid": cookie_token})
    resp = await _call_route(api_site.auth_me, cookie_req, None)
    assert resp.status_code == 200, resp.body
    data = json.loads(resp.body)
    assert data["user_id"] == user_id
    assert data["email"] == email

    # Telegram-пользователь без email привязывает email через cookie-сессию.
    telegram_id = 900900905 + int(time.time()) % 1000000
    await _insert_customer(telegram_id, "cookie_tg_user")
    tg_cookie = create_website_session(telegram_id, config.TELEGRAM_TOKEN)
    new_email = f"cookie_tg_{int(time.time())}@example.com"
    req = _Req(
        {"email": new_email, "password": "cookiepass123"},
        cookies={"ksid": tg_cookie},
    )
    resp = await _call_route(api_site.auth_set_credentials, req, None)
    assert resp.status_code == 200, resp.body
    user = await _get_customer_by_email(new_email)
    assert user is not None
    assert user["telegram_id"] == telegram_id


async def test_tg_bridge_html_renders_without_format_crash():
    """Страница моста рендерится (CSS-фигурные скобки не ломают str.format)."""
    html = api_site._TG_BRIDGE_HTML.format(
        form_html='<form id="form"></form>',
        api_base="https://auth.example.com",
        site_url="https://auth.example.com",
    )
    assert ":root{color-scheme:dark}" in html
    assert "/api/v1/auth/tg-bridge/complete" in html
    assert "{api_base}" not in html
    assert "{site_url}" not in html


async def test_tg_bridge_page_keeps_token_alive_for_complete():
    """GET /auth/tg-bridge не сжигает handoff-токен, пока форма не отправлена."""
    redis = _Redis()
    telegram_id = 900900903 + int(time.time()) % 1000000
    await _insert_customer(telegram_id, "tg_page_user",
                           expires_at=int(time.time()) + 86400 * 30)

    token = "handoff_test_" + str(int(time.time()))
    await redis.set(f"handoff:{token}", str(telegram_id), ex=300)

    req = _Req(redis=redis)
    resp = await _call_route(api_site.tg_bridge_page, req, token)
    assert resp.status_code == 200, resp.body
    body = resp.body.decode() if isinstance(resp.body, (bytes, bytearray)) else str(resp.body)
    assert "tg-bridge/complete" in body
    assert "color-scheme" in body
    # Токен должен остаться живым — иначе complete ниже не сможет его обменять.
    assert await redis.get(f"handoff:{token}") is not None

    new_email = f"tg_page_{int(time.time())}@example.com"
    req2 = _Req({"token": token, "email": new_email, "password": "pagepass123"}, redis=redis)
    resp2 = await _call_route(api_site.tg_bridge_complete, req2, None)
    assert resp2.status_code == 200, resp2.body

    user = await _get_customer_by_email(new_email)
    assert user is not None
    assert user["telegram_id"] == telegram_id
    # После успешного обмена токен одноразовый.
    assert await redis.get(f"handoff:{token}") is None


async def test_tg_bridge_page_redirects_when_email_exists():
    """Пользователь с email сразу получает сессию и редирект в кабинет."""
    redis = _Redis()
    telegram_id = 900900904 + int(time.time()) % 1000000
    await _insert_customer(telegram_id, "tg_email_user",
                           expires_at=int(time.time()) + 86400 * 30)
    email = f"tg_redirect_{int(time.time())}@example.com"
    from app.core.security import hash_password

    async with db.conn() as c:
        await c.execute(
            "UPDATE customers SET email = ?, password_hash = ? WHERE telegram_id = ?",
            (email, hash_password("redirectpass123"), telegram_id),
        )

    token = "handoff_redirect_" + str(int(time.time()))
    await redis.set(f"handoff:{token}", str(telegram_id), ex=300)

    req = _Req(redis=redis)
    resp = await _call_route(api_site.tg_bridge_page, req, token)
    assert resp.status_code == 302, resp.body
    assert "ksid" in (resp.headers.get("set-cookie") or "").lower()


async def test_register_then_tg_bridge_links_accounts():
    """Пользователь сначала зарегистрировался на сайте, затем привязал Telegram."""
    redis = _Redis()
    email = f"site_first_{int(time.time())}@example.com"
    password = "sitepass123"

    payload = api_site.RegisterRequest(email=email, password=password)
    req = _Req(None)
    resp = await _call_route(api_site.auth_register, payload, req)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    site_user_id = data["user_id"]

    telegram_id = 900900902 + int(time.time()) % 1000000
    init_data = _make_init_data({"id": telegram_id, "first_name": "Тест", "username": "tguser"},
                                config.TELEGRAM_TOKEN or "test-token")

    req = _Req({"initData": init_data}, redis=redis)
    resp = await _call_route(api_site.miniapp_handoff, req, None)
    assert resp.status_code == 200
    data = json.loads(resp.body)
    assert data["ok"] is True
    token = data["bridge_url"].split("token=")[1]

    req = _Req({"token": token, "email": email, "password": password}, redis=redis)
    resp = await _call_route(api_site.tg_bridge_complete, req, None)
    assert resp.status_code == 200, resp.body

    user = await _get_customer_by_email(email)
    assert user is not None
    assert user["telegram_id"] == telegram_id
    assert user["password_hash"] is not None

async def test_api_v1_status_accepts_ksid_cookie():
    """Сайт после моста ходит за подпиской с cookie ksid, без Bearer."""
    from app.core.security import create_website_session
    from app.web.routes import api_client

    telegram_id = 900900906 + int(time.time()) % 1000000
    await _insert_customer(telegram_id, "cookie_status_user")
    token = create_website_session(telegram_id, config.TELEGRAM_TOKEN)
    req = _Req(None, cookies={"ksid": token})
    uid = await api_client.current_user(req, authorization=None)
    assert uid == telegram_id

    # Просроченная/битая cookie — 401.
    req_bad = _Req(None, cookies={"ksid": "broken.value"})
    try:
        await api_client.current_user(req_bad, authorization=None)
        assert False, "ожидали HTTPException"
    except HTTPException as exc:
        assert exc.status_code == 401
