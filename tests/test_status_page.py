"""Публичная страница /status и сторожевой скрипт с алертом в Telegram."""

from pathlib import Path

import httpx
import pytest

from app.main import app
from app.web.routes import monitoring

ROOT = Path(__file__).resolve().parent.parent


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_status_page_renders():
    async with _client() as c:
        resp = await c.get("/status")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.text
    assert "K.O. Gateway — статус" in body
    assert "База данных" in body
    assert "Аптайм процесса" in body


async def test_status_page_survives_broken_database(monkeypatch):
    import contextlib

    class Broken:
        async def execute(self, *a, **kw):
            raise RuntimeError("db down")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def broken_conn():
        return Broken()

    monkeypatch.setattr(monitoring, "db_conn", broken_conn)
    async with _client() as c:
        resp = await c.get("/status")
    assert resp.status_code == 200
    assert "недоступна" in resp.text


def test_watchdog_script_contract():
    script = (ROOT / "deploy" / "watchdog.sh").read_text(encoding="utf-8")
    assert script.startswith("#!/bin/sh")
    assert "docker ps" in script
    assert "curl -fsS --max-time 8" in script
    assert "openssl s_client" in script
    assert "api.telegram.org" in script
    # алерт только после двух провалов подряд
    assert "[ \"$fails\" -ge 2 ]" in script
    assert "снова в норме" in script
