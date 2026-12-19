"""Integration tests for Mini App startup on an old migrated bot.db."""
import hashlib
import hmac
import json
import os
import sqlite3
import time
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

from app.web.routes import subscriptions


def _init_data(uid: int) -> str:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": "miniapp-start",
        "user": json.dumps({"id": uid, "first_name": "Old", "username": "old_user"}),
        "signature": "telegram-ed25519-signature",
    }
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(token.encode(), b"WebAppData", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


async def _seed_old_customer(path: str, uid: int) -> None:
    """Create a pre-refactor schema and an old row with NULL in new fields."""
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE customers (
            telegram_id INTEGER PRIMARY KEY,
            username TEXT,
            wdtt_password TEXT,
            expires_at INTEGER NOT NULL DEFAULT 0,
            plan_id TEXT,
            server_id INTEGER,
            created_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE plans (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            days INTEGER NOT NULL,
            price INTEGER NOT NULL,
            traffic_gb INTEGER NOT NULL DEFAULT 0,
            max_devices INTEGER NOT NULL DEFAULT 1,
            description TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE servers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            username TEXT NOT NULL,
            password TEXT NOT NULL,
            verify_ssl INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL,
            username TEXT,
            payment_id TEXT NOT NULL,
            plan_id TEXT NOT NULL,
            amount TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL DEFAULT 0,
            paid_at INTEGER
        );
        INSERT INTO customers
            (telegram_id, username, wdtt_password, expires_at, plan_id, server_id, created_at)
        VALUES (?, 'old_user', 'old-password', 2000000000, 'month', 1, 1700000000);
        """.replace("?", str(uid), 1) + """
        INSERT INTO plans (id, name, days, price, max_devices)
        VALUES ('month', 'Month', 30, 100, 3);
        """
    )
    db.commit()
    db.close()


async def test_old_migrated_customer_auth_and_profile(monkeypatch, tmp_path):
    db_path = str(tmp_path / "old-bot.db")
    uid = 800001
    await _seed_old_customer(db_path, uid)
    import db
    monkeypatch.setattr(db, "DB_PATH", db_path)
    await db.init_db()

    app = subscriptions.make_app()
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/auth", json={"initData": _init_data(uid)})
        assert response.status == 200, await response.text()
        auth = await response.json()
        assert auth["token"]
        assert auth["user"]["id"] == uid

        response = await client.get("/api/me", headers={"Authorization": f"Bearer {auth['token']}"})
        assert response.status == 200, await response.text()
        profile = await response.json()
        assert profile["telegram_id"] == uid
        assert profile["has_subscription"] is True
        assert profile["device_count"] == 0
        assert profile["device_limit"] == 3


async def test_auth_rejects_non_object_user():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    fields = {"auth_date": str(int(time.time())), "user": json.dumps([1, 2, 3])}
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(token.encode(), b"WebAppData", hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()

    app = subscriptions.make_app()
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/auth", json={"initData": urlencode(fields)})
        assert response.status == 401, await response.text()
