"""Пул VK-аккаунтов: прямой токен vk1.a.... и разлогин по error_code 7."""

import asyncio

import pytest

from app.db import database as db
from app.services.wdtt_manager import WDTTTokenManager
from app.web.routes import api_v1

DIRECT_TOKEN = "vk1.a.abcdefghijklmnopqrstuvwxyz0123456789"
COOKIES = "remixsid=secret; remixlang=0"


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        return True


class FakeNotifier:
    def __init__(self):
        self.messages = []

    async def send_message(self, text, **kwargs):
        self.messages.append(text)
        return True


@pytest.fixture
async def pool(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "vk-pool.db"))
    await db.init_db()
    return db


def test_parse_direct_token_without_label():
    items = api_v1._parse_vk_token_lines(DIRECT_TOKEN, 12)
    assert len(items) == 1
    assert items[0]["auth_kind"] == "token"
    assert items[0]["access_token"] == DIRECT_TOKEN
    assert items[0]["label"].startswith("vk-")


def test_parse_named_direct_token_and_cookies():
    raw = f"main|{DIRECT_TOKEN}\nold|{COOKIES}"
    items = api_v1._parse_vk_token_lines(raw, 12)
    assert [item["label"] for item in items] == ["main", "old"]
    assert items[0]["auth_kind"] == "token"
    assert items[1]["auth_kind"] == "cookies"


async def test_direct_token_is_saved_as_token(pool):
    items = api_v1._parse_vk_token_lines(f"main|{DIRECT_TOKEN}", 12)
    saved = await pool.add_vk_tokens(items)
    assert len(saved) == 1
    assert saved[0]["auth_kind"] == "token"
    assert saved[0]["access_token"] == DIRECT_TOKEN
    assert saved[0]["needs_refresh"] is False

    public = api_v1._vk_token_public(saved[0])
    assert public["auth_kind"] == "token"
    assert public["needs_refresh"] is False
    assert DIRECT_TOKEN not in str(public)


async def test_error_code_7_quarantines_token_alerts_once_and_switches(pool):
    first, second = await pool.add_vk_tokens([
        {"label": "alpha", "access_token": COOKIES, "auth_kind": "cookies"},
        {"label": "beta", "access_token": COOKIES, "auth_kind": "cookies"},
    ])
    redis = FakeRedis()
    notifier = FakeNotifier()
    manager = WDTTTokenManager(redis, notifier=notifier, cooldown_seconds=60)

    held = await manager.acquire()
    assert held["id"] == first["id"]

    await manager.report_error(
        first["id"],
        'VK API error: {"error_code": 7, "error_msg": "User authorization failed"}',
    )

    fresh = await pool.get_vk_token(first["id"])
    assert fresh["is_active"] is False
    assert fresh["needs_refresh"] is True
    assert "error_code: 7" in fresh["last_error"]
    assert len(notifier.messages) == 1
    assert "«alpha»" in notifier.messages[0]
    assert "error_code: 7" in notifier.messages[0]
    assert "VK Creator" in notifier.messages[0]

    next_token = await manager.acquire()
    assert next_token["id"] == second["id"], "клиенты должны уйти на здоровый аккаунт"

    await manager.report_error(first["id"], '{"error_code": 7}')
    assert len(notifier.messages) == 1, "алерт должен быть одноразовым"


async def test_error_code_5_is_also_reauth(pool):
    token = (await pool.add_vk_tokens([
        {"label": "gamma", "access_token": COOKIES, "auth_kind": "cookies"},
    ]))[0]
    notifier = FakeNotifier()
    manager = WDTTTokenManager(FakeRedis(), notifier=notifier, cooldown_seconds=60)

    await manager.report_error(token["id"], "VK: error_code=5; User authorization failed")

    fresh = await pool.get_vk_token(token["id"])
    assert fresh["needs_refresh"] is True
    assert fresh["is_active"] is False
    assert "error_code: 5" in notifier.messages[0]


async def test_new_token_gets_slot_limit_for_twelve_clients(pool):
    token = (await pool.add_vk_tokens([
        {"label": "fresh", "access_token": COOKIES, "auth_kind": "cookies"},
    ]))[0]
    assert token["max_users"] == db.VK_TOKEN_MAX_USERS
    assert token["max_users"] >= 12 * 4


async def test_cookie_refresh_does_not_cut_slot_limit(pool):
    first = (await pool.add_vk_tokens([
        {"label": "main", "access_token": COOKIES, "auth_kind": "cookies",
         "max_users": 120},
    ]))[0]
    again = (await pool.add_vk_tokens([
        {"label": "main", "access_token": COOKIES, "auth_kind": "cookies",
         "max_users": 12},
    ]))[0]
    assert again["id"] == first["id"]
    assert again["max_users"] == 120
