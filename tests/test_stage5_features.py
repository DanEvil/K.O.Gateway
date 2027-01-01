"""Этап 5: энергосбережение sing-box, обратная связь, миграция нод."""

import fnmatch
import json
import time

import httpx
import pytest

from app.core import config
from app.db import database as db
from app.main import app
from app.services import sub_generator as sg
from app.web.routes import api_admin
from app.web.routes.api_v1 import make_session

TEST_PUBLIC_KEY = "548I0GTHLzkd0NomvWWUKwIHTJPm3BIOi2gPjJRbS2A"

CFG = {
    "VLESS_ENABLED": True,
    "VLESS_SERVER": "vpn.example.test",
    "VLESS_PORT": 443,
    "VLESS_UUID": "00000000-0000-4000-8000-000000000001",
    "VLESS_SECURITY": "reality",
    "VLESS_SNI": "ya.ru",
    "VLESS_FINGERPRINT": "randomized",
    "VLESS_PUBLIC_KEY": TEST_PUBLIC_KEY,
    "VLESS_SHORT_ID": "deadbeef",
    "VLESS_FLOW": "xtls-rprx-vision",
    "VLESS_XHTTP_ENABLED": False,
    "CDN_HOST": "cdn.example.test",
    "EXTRA_SINGBOX_OUTBOUNDS": "",
    "SUB_URLTEST_URL": "",
    "HYSTERIA2_ENABLED": False,
    "CLOUD_GATEWAY_HOST": "",
}


class _Cfg:
    def __getattr__(self, name):
        return CFG.get(name, "")


@pytest.fixture(autouse=True)
def active_domain(monkeypatch):
    monkeypatch.setattr(config, "get_active_sub_domain", lambda: "sub.example.test")


def _profile(platform: str = "android", user: dict | None = None) -> dict:
    return json.loads(sg.build_smart_subscription(platform, "K.O.", cfg=_Cfg(), user=user))


# ---------------------------------------------------------------------------
# Энергосбережение и системная связность
# ---------------------------------------------------------------------------

def test_no_urltest_in_profile():
    """Подписка использует фиксированный основной канал без urltest."""
    profile = _profile()
    assert not any(o.get("tag") == "auto-select" for o in profile["outbounds"])
    assert not any(o.get("type") == "urltest" for o in profile["outbounds"])
    assert profile["route"]["final"] != "auto-select"


def test_os_connectivity_domains_direct_and_dns():
    """Проверки сети ОС идут напрямую и резолвятся локально."""
    profile = _profile()
    rules = profile["route"]["rules"]
    direct_suffixes = [
        suffix
        for rule in rules
        if rule.get("outbound") == "direct"
        for suffix in rule.get("domain_suffix", [])
    ]
    for domain in ("apple.com", "gstatic.com"):
        assert domain in direct_suffixes
    dns_direct = [
        suffix
        for rule in profile["dns"]["rules"]
        if rule.get("server") == "dns-direct"
        for suffix in rule.get("domain_suffix", [])
    ]
    assert "apple.com" in dns_direct and "gstatic.com" in dns_direct
    assert not hasattr(sg, "URLTEST_IDLE_TIMEOUT")
    assert "apple.com" in sg.OS_CONNECTIVITY_DOMAINS


# ---------------------------------------------------------------------------
# Фейковый Redis
# ---------------------------------------------------------------------------

class _FakePipeline:
    def __init__(self, redis_client: "_FakeRedis"):
        self.redis = redis_client
        self.ops: list[tuple] = []

    def lpush(self, key, value):
        self.ops.append(("lpush", key, value))
        return self

    def ltrim(self, key, start, end):
        self.ops.append(("ltrim", key, start, end))
        return self

    async def execute(self):
        for op in self.ops:
            if op[0] == "lpush":
                self.redis.lists.setdefault(op[1], []).insert(0, op[2])
            else:
                _, key, _start, end = op
                self.redis.lists[key] = self.redis.lists.get(key, [])[: end + 1]
        self.ops.clear()
        return []


class _FakeRedis:
    def __init__(self):
        self.kv: dict[str, str] = {}
        self.lists: dict[str, list] = {}
        self.deleted: list[str] = []

    async def get(self, key):
        return self.kv.get(key)

    async def set(self, key, value, ex=None):
        self.kv[key] = value
        return True

    def pipeline(self):
        return _FakePipeline(self)

    async def scan_iter(self, match=None):
        for key in list(self.kv):
            if match is None or fnmatch.fnmatch(key, match):
                yield key

    async def keys(self, pattern):
        return [key for key in self.kv if fnmatch.fnmatch(key, pattern)]

    async def delete(self, *keys):
        self.deleted.extend(keys)
        for key in keys:
            self.kv.pop(key, None)
        return len(keys)

    async def smembers(self, key):
        return set()


class _FakeNotifier:
    def __init__(self):
        self.cards: list[str] = []

    async def send_message(self, text, chat_id=None):
        self.cards.append(text)
        return True


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def _auth(uid: int) -> dict:
    token = make_session(uid, config.TELEGRAM_TOKEN or "test-token")
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Обратная связь
# ---------------------------------------------------------------------------

async def test_feedback_low_rating_sends_diagnostic_card():
    await db.init_db()
    fake = _FakeRedis()
    notifier = _FakeNotifier()
    uid = 970101
    fake.kv[f"sub:last:{uid}"] = json.dumps(
        {"ts": int(time.time()) - 60, "platform": "android", "token": "tok-fb"}
    )
    app.state.redis = fake
    app.state.tg_notifier = notifier
    try:
        async with _client() as c:
            resp = await c.post(
                "/api/v1/feedback",
                json={"rating": 2, "comment": "Подвисает при переключении"},
                headers={**_auth(uid), "User-Agent": "Rawline Android 1.0"},
            )
    finally:
        app.state.redis = None
        app.state.tg_notifier = None

    assert resp.status_code == 200, resp.text
    assert resp.json()["rating"] == 2
    assert len(notifier.cards) == 1
    card = notifier.cards[0]
    assert "2/5" in card and str(uid) in card
    assert "Подвисает при переключении" in card
    assert "android" in card
    stored = json.loads(fake.lists["feedback:recent"][0])
    assert stored["rating"] == 2 and stored["telegram_id"] == uid


async def test_feedback_high_rating_does_not_ping_admins():
    await db.init_db()
    fake = _FakeRedis()
    notifier = _FakeNotifier()
    app.state.redis = fake
    app.state.tg_notifier = notifier
    try:
        async with _client() as c:
            resp = await c.post(
                "/api/v1/feedback",
                json={"rating": 5},
                headers=_auth(970102),
            )
    finally:
        app.state.redis = None
        app.state.tg_notifier = None

    assert resp.status_code == 200
    assert notifier.cards == []
    assert json.loads(fake.lists["feedback:recent"][0])["rating"] == 5


async def test_feedback_requires_auth_and_valid_rating():
    async with _client() as c:
        unauth = await c.post("/api/v1/feedback", json={"rating": 3})
        token = _auth(970103)
        too_low = await c.post("/api/v1/feedback", json={"rating": 0}, headers=token)
        too_high = await c.post("/api/v1/feedback", json={"rating": 6}, headers=token)
    assert unauth.status_code == 401
    assert too_low.status_code == 422
    assert too_high.status_code == 422


async def test_feedback_escapes_html_in_card():
    await db.init_db()
    fake = _FakeRedis()
    notifier = _FakeNotifier()
    app.state.redis = fake
    app.state.tg_notifier = notifier
    try:
        async with _client() as c:
            resp = await c.post(
                "/api/v1/feedback",
                json={"rating": 1, "comment": "<script>alert(1)</script>"},
                headers=_auth(970104),
            )
    finally:
        app.state.redis = None
        app.state.tg_notifier = None

    assert resp.status_code == 200
    assert "<script>" not in notifier.cards[0]
    assert "&lt;script&gt;" in notifier.cards[0]


# ---------------------------------------------------------------------------
# Миграция нод
# ---------------------------------------------------------------------------

async def test_migrate_node_moves_active_subs_and_flushes_cache(monkeypatch):
    fake = _FakeRedis()
    fake.kv["sub:tok-a:android"] = "{}"
    fake.kv["sub:tok-a:ios"] = "{}"
    fake.kv["sub:tok-b:android"] = "{}"

    async def fake_server(server_id):
        return {"id": server_id, "name": f"node-{server_id}"}

    async def fake_migrate(source_id, target_id):
        return [
            {"telegram_id": 1, "sub_token": "tok-a", "sub_id": None},
            {"telegram_id": 2, "sub_token": None, "sub_id": "tok-b"},
            {"telegram_id": 3, "sub_token": None, "sub_id": None},
        ]

    monkeypatch.setattr(api_admin.db_repo, "get_server", fake_server)
    monkeypatch.setattr(api_admin.db_repo, "migrate_customers_server", fake_migrate)
    app.state.redis = fake
    app.dependency_overrides[api_admin.require_admin] = lambda: 1
    try:
        async with _client() as c:
            resp = await c.post("/api/v1/admin/nodes/1/migrate/2")
    finally:
        app.dependency_overrides.pop(api_admin.require_admin, None)
        app.state.redis = None

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["migrated"] == 3
    assert body["invalidated"] == 2
    assert set(fake.deleted) == {
        "sub:tok-a:android", "sub:tok-a:ios", "sub:tok-b:android",
    }
    events = [json.loads(item) for item in fake.lists.get("system:events", [])]
    assert events and "Миграция нод" in events[0]["text"]
    assert events[0]["migrated"] == 3


async def test_migrate_node_rejects_same_and_missing(monkeypatch):
    async def fake_server(server_id):
        return {"id": server_id, "name": f"node-{server_id}"} if server_id == 1 else None

    monkeypatch.setattr(api_admin.db_repo, "get_server", fake_server)
    app.dependency_overrides[api_admin.require_admin] = lambda: 1
    try:
        async with _client() as c:
            same = await c.post("/api/v1/admin/nodes/1/migrate/1")
            missing = await c.post("/api/v1/admin/nodes/1/migrate/9")
    finally:
        app.dependency_overrides.pop(api_admin.require_admin, None)

    assert same.status_code == 400
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# Оферта, режим эксперта, апгрейд устройств
# ---------------------------------------------------------------------------

async def _make_customer(uid: int, *, plan_id: str = "month", devices: int = 3) -> None:
    await db.init_db()
    async with db.conn() as c:
        await c.execute(
            "INSERT OR REPLACE INTO customers (telegram_id, username, wdtt_password, expires_at, "
            "plan_id, server_id, sub_token, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (uid, "@u", "pwd", int(time.time()) + 86400 * 10, plan_id, 1, f"tok-{uid}", int(time.time())),
        )


async def test_terms_accept_sets_timestamp():
    uid = 970201
    await _make_customer(uid)
    async with _client() as c:
        resp = await c.post("/api/v1/terms/accept", headers=_auth(uid))
    assert resp.status_code == 200, resp.text
    stamp = resp.json()["agreed_to_terms_at"]
    assert stamp > 0
    customer = await db.get_customer(uid)
    assert int(customer["agreed_to_terms_at"]) == stamp


async def test_expert_mode_toggle_persists():
    uid = 970202
    await _make_customer(uid)
    async with _client() as c:
        on = await c.post("/api/v1/settings/expert", json={"enabled": True}, headers=_auth(uid))
        customer = await db.get_customer(uid)
        off = await c.post("/api/v1/settings/expert", json={"enabled": False}, headers=_auth(uid))
    assert on.status_code == 200 and on.json()["expert_mode"] is True
    assert int(customer["expert_mode"]) == 1
    assert off.json()["expert_mode"] is False


async def test_upgrade_devices_creates_addon_payment(monkeypatch):
    from app.services import yookassa_service

    captured: dict = {}

    async def fake_create_payment(plan, telegram_id, **kwargs):
        captured["plan"] = plan
        captured["uid"] = telegram_id
        return {"id": "pay_up1", "status": "pending", "url": "https://pay.test/up1"}

    monkeypatch.setattr(yookassa_service, "create_payment", fake_create_payment)
    uid = 970203
    await _make_customer(uid)
    async with _client() as c:
        resp = await c.post(
            "/api/v1/subscription/upgrade-devices",
            json={"devices": 5, "method": "yookassa"},
            headers=_auth(uid),
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["url"] == "https://pay.test/up1"
    assert captured["plan"]["id"] == "devices5"
    assert captured["plan"]["days"] == 0
    assert captured["plan"]["max_devices"] == 5
    assert captured["uid"] == uid


async def test_upgrade_devices_rejects_downgrade():
    uid = 970204
    await _make_customer(uid)
    async with _client() as c:
        resp = await c.post(
            "/api/v1/subscription/upgrade-devices",
            json={"devices": 2, "method": "yookassa"},
            headers=_auth(uid),
        )
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# Авто-деплой ноды: прогресс и статус
# ---------------------------------------------------------------------------

async def test_provision_status_reads_task_state(monkeypatch):
    fake = _FakeRedis()
    app.state.redis = fake
    app.dependency_overrides[api_admin.require_admin] = lambda: 1
    try:
        from types import SimpleNamespace

        from fastapi import Request

        scope = {"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"}
        request = Request(scope)
        await api_admin._store_provision(request, "task-1", {"task_id": "task-1", "percent": 42})
        async with _client() as c:
            resp = await c.get("/api/v1/admin/nodes/provision-status/task-1")
            missing = await c.get("/api/v1/admin/nodes/provision-status/nope")
    finally:
        app.dependency_overrides.pop(api_admin.require_admin, None)
        app.state.redis = None
        api_admin.PROVISION_MEMORY.clear()

    assert resp.status_code == 200
    assert resp.json()["percent"] == 42
    assert missing.status_code == 404


async def test_provision_async_mode_reports_progress(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    class FakeProvisioner:
        def __init__(self, *args, **kwargs):
            pass

        async def provision(self, host, *, progress=None, **kwargs):
            if progress:
                await progress(50, "xray")
            return SimpleNamespace(ok=True, as_dict=lambda: {"host": host, "ok": True, "steps": []})

    monkeypatch.setattr(api_admin, "NodeProvisioner", FakeProvisioner)
    fake = _FakeRedis()
    app.state.redis = fake
    app.dependency_overrides[api_admin.require_admin] = lambda: 1
    try:
        async with _client() as c:
            resp = await c.post(
                "/api/v1/admin/nodes/provision",
                json={"host": "10.0.0.9", "async_mode": True},
            )
            task_id = resp.json()["task_id"]
            for _ in range(50):
                await asyncio.sleep(0.01)
                status = await c.get(f"/api/v1/admin/nodes/provision-status/{task_id}")
                if status.json().get("status") in ("done", "failed"):
                    break
    finally:
        app.dependency_overrides.pop(api_admin.require_admin, None)
        app.state.redis = None
        api_admin.PROVISION_MEMORY.clear()

    assert resp.status_code == 200, resp.text
    payload = status.json()
    assert payload["status"] == "done"
    assert payload["percent"] == 100
    assert payload["result"]["ok"] is True


# ---------------------------------------------------------------------------
# Публичные страницы и PowerShell-клиент
# ---------------------------------------------------------------------------

async def test_terms_and_privacy_pages_render():
    async with _client() as c:
        terms = await c.get("/terms")
        privacy = await c.get("/privacy")
    assert terms.status_code == 200 and "Пользовательское соглашение" in terms.text
    assert privacy.status_code == 200 and "Политика конфиденциальности" in privacy.text
    for page in (terms, privacy):
        assert "#090D16" in page.text
        assert "cdn" not in page.text.lower()


async def test_connect_ps_restores_proxy_on_exit():
    from pathlib import Path

    script = Path("app/web/static/downloads/connect.ps1").read_text(encoding="utf-8")
    assert "127.0.0.1:2080" in script
    assert "Restore-Proxy" in script
    assert "finally" in script
    assert "InternetSetOption" in script
    assert "__PS_BASE__" in script
