"""Сопряжение ТВ/ПК по QR: старт, ожидание, выдача подписки телефоном."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.web.routes import pairing, pages


@pytest.fixture()
def client(monkeypatch):
    app = FastAPI()
    app.state.redis = None
    app.include_router(pairing.router)
    app.include_router(pages.router)

    async def fake_customer_by_token(token: str):
        if token != "good-token":
            return None
        return {"sub_token": "good-token", "username": "tester"}

    monkeypatch.setattr(pairing.db, "get_customer_by_subscription_token", fake_customer_by_token)
    monkeypatch.setattr(pairing.config, "get_active_sub_domain", lambda: "sub.example.test")
    return TestClient(app)


def _start(client):
    response = client.post("/api/v1/pair/start")
    assert response.status_code == 200
    return response.json()


def test_start_returns_pairing_secret(client):
    body = _start(client)
    assert len(body["id"]) == 10
    assert body["expires_in"] == pairing.PAIR_TTL
    assert body["pair_url"].startswith("kogateway://pair?id=")
    assert "s=" in body["pair_url"]


def test_status_is_pending_before_the_phone_grants(client):
    body = _start(client)
    response = client.get("/api/v1/pair/status", params={"id": body["id"], "secret": body["secret"]})
    assert response.status_code == 200
    assert response.json() == {"status": "pending"}


def test_status_rejects_foreign_secret(client):
    body = _start(client)
    response = client.get("/api/v1/pair/status", params={"id": body["id"], "secret": "nope"})
    assert response.status_code == 403


def test_status_reports_expired_for_unknown_id(client):
    response = client.get("/api/v1/pair/status", params={"id": "missingidx", "secret": "x"})
    assert response.status_code == 200
    assert response.json() == {"status": "expired"}


def test_phone_grants_and_tv_receives_every_platform(client):
    body = _start(client)
    grant = client.post(
        "/api/v1/pair/grant",
        json={"id": body["id"], "secret": body["secret"], "token": "good-token"},
    )
    assert grant.status_code == 200
    assert grant.json()["label"] == "tester"

    status = client.get("/api/v1/pair/status", params={"id": body["id"], "secret": body["secret"]})
    assert status.status_code == 200
    payload = status.json()
    assert payload["status"] == "ready"
    assert payload["urls"]["android"] == "https://sub.example.test/s/good-token?platform=android"
    assert payload["urls"]["windows"].endswith("?platform=windows")
    assert payload["urls"]["ios"].endswith("?platform=ios")


def test_pairing_is_single_use(client):
    body = _start(client)
    client.post(
        "/api/v1/pair/grant",
        json={"id": body["id"], "secret": body["secret"], "token": "good-token"},
    )
    first = client.get("/api/v1/pair/status", params={"id": body["id"], "secret": body["secret"]})
    second = client.get("/api/v1/pair/status", params={"id": body["id"], "secret": body["secret"]})
    assert first.json()["status"] == "ready"
    assert second.json()["status"] == "expired"


def test_second_grant_is_rejected(client):
    body = _start(client)
    client.post(
        "/api/v1/pair/grant",
        json={"id": body["id"], "secret": body["secret"], "token": "good-token"},
    )
    again = client.post(
        "/api/v1/pair/grant",
        json={"id": body["id"], "secret": body["secret"], "token": "good-token"},
    )
    assert again.status_code == 409


def test_unknown_subscription_token_is_refused(client):
    body = _start(client)
    grant = client.post(
        "/api/v1/pair/grant",
        json={"id": body["id"], "secret": body["secret"], "token": "other-token"},
    )
    assert grant.status_code == 404


def test_expired_pairing_is_gone(client, monkeypatch):
    body = _start(client)
    entry = client.app.state.pair_memory[f"pair:{body['id']}"]
    stored = pairing.json.loads(entry)
    stored["expires_at"] = int(time.time()) - 5
    client.app.state.pair_memory[f"pair:{body['id']}"] = pairing.json.dumps(stored)

    status = client.get("/api/v1/pair/status", params={"id": body["id"], "secret": body["secret"]})
    assert status.json() == {"status": "expired"}


def test_pair_page_draws_the_code_and_polls(client):
    response = client.get("/pair")
    assert response.status_code == 200
    assert "data:image/png;base64," in response.text
    assert "/api/v1/pair/status" in response.text
    assert "Ждём телефон" in response.text
