"""Health-эндпоинт для docker HEALTHCHECK и update.sh."""

import json

import httpx
import pytest

from app.main import app


@pytest.fixture
def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_health_ok(client):
    response = await client.get("/health")
    assert response.status_code == 200
    payload = json.loads(response.text)
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"
    assert payload["brand"]


@pytest.mark.asyncio
async def test_health_reports_db_failure(client, monkeypatch):
    from app.web.routes import monitoring as monitoring_module

    class _Broken:
        async def __aenter__(self):
            raise RuntimeError("db down")

        async def __aexit__(self, *exc_info):
            return False

    monkeypatch.setattr(monitoring_module, "db_conn", lambda: _Broken())
    response = await client.get("/health")
    assert response.status_code == 503
    assert json.loads(response.text)["database"] == "error"
    assert json.loads(response.text)["status"] == "degraded"
