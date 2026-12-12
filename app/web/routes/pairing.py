"""Сопряжение устройств по QR: ТВ и Windows подключаются сканом с телефона.

Телевизор или ПК показывает QR со ссылкой kogateway://pair?id=..&s=..
Телефон сканирует, подтверждает — и отдаёт свою подписку этому устройству.
Сам QR — единственный секрет привязки: у кого он на экране, тот и разрешает.

  POST /api/v1/pair/start   -> {id, secret, expires_in, pair_url}
  GET  /api/v1/pair/status  ?id=..&secret=..  -> pending | ready + urls
  POST /api/v1/pair/grant   {id, secret, token}  (телефон отдаёт свою подписку)
"""

from __future__ import annotations

import json
import logging
import secrets
import string
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.core import config
from app.db import database as db

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["pair"])

PAIR_TTL = 600
ALPHABET = string.ascii_lowercase + string.digits


def _new_id() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(10))


def _new_secret() -> str:
    return secrets.token_urlsafe(24)


def _store(request: Request) -> Any:
    """Redis, а без него — словарь процесса: сопряжение живёт минуты, не сутки."""
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        return redis_client
    memory = getattr(request.app.state, "pair_memory", None)
    if memory is None:
        memory = {}
        request.app.state.pair_memory = memory
    return memory


def _sweep(memory: dict) -> None:
    now = time.time()
    for key in [k for k, v in memory.items() if float(v.get("expires_at") or 0) < now]:
        memory.pop(key, None)


async def _load(store: Any, pair_id: str) -> dict | None:
    key = f"pair:{pair_id}"
    if isinstance(store, dict):
        raw = store.get(key)
    else:
        raw = await store.get(key)
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


async def _save(store: Any, pair_id: str, payload: dict, ttl: int) -> None:
    key = f"pair:{pair_id}"
    blob = json.dumps(payload, ensure_ascii=False)
    if isinstance(store, dict):
        store[key] = blob
        return
    await store.set(key, blob, ex=ttl)


async def _drop(store: Any, pair_id: str) -> None:
    key = f"pair:{pair_id}"
    if isinstance(store, dict):
        store.pop(key, None)
        return
    try:
        await store.delete(key)
    except Exception:
        pass


def _base_url(request: Request) -> str:
    base = config.get_active_sub_domain() or config.SUB_DOMAIN or ""
    if not base:
        return str(request.base_url).rstrip("/")
    return base if base.startswith("http") else f"https://{base}"


def _android_base(payload: dict) -> str:
    """База для API обновлений: тот же домен, что и у подписки."""
    return (payload.get("base") or "").rstrip("/")


class PairGrant(BaseModel):
    id: str
    secret: str
    token: str


@router.post("/pair/start")
async def pair_start(request: Request) -> dict:
    return await create_pair(request)


async def create_pair(request: Request) -> dict:
    """Одна привязка: телевизор, ПК или страница показывают код, телефон его сканирует."""
    store = _store(request)
    if isinstance(store, dict):
        _sweep(store)
    pair_id = _new_id()
    secret = _new_secret()
    now = int(time.time())
    await _save(
        store,
        pair_id,
        {"status": "pending", "secret": secret, "created": now, "expires_at": now + PAIR_TTL},
        PAIR_TTL,
    )
    api = _base_url(request)
    log.info("pair: старт %s", pair_id)
    return {
        "id": pair_id,
        "secret": secret,
        "expires_in": PAIR_TTL,
        "api": api,
        "pair_url": f"kogateway://pair?id={pair_id}&s={secret}&api={quote(api, safe='')}",
    }


@router.get("/pair/status")
async def pair_status(request: Request, id: str = "", secret: str = "") -> dict:
    if not id or not secret:
        raise HTTPException(status_code=400, detail="id and secret required")
    store = _store(request)
    entry = await _load(store, id)
    if not entry:
        return {"status": "expired"}
    if not secrets.compare_digest(str(entry.get("secret") or ""), secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if float(entry.get("expires_at") or 0) < time.time():
        await _drop(store, id)
        return {"status": "expired"}
    if entry.get("status") != "ready":
        return {"status": "pending"}
    urls = entry.get("urls") or {}
    label = entry.get("label") or ""
    # Одноразово: телефон уже отдал подписку, второй раз её не забирают.
    await _drop(store, id)
    log.info("pair: выдан %s", id)
    return {"status": "ready", "urls": urls, "label": label}


@router.post("/pair/grant")
async def pair_grant(request: Request, body: PairGrant) -> dict:
    store = _store(request)
    entry = await _load(store, body.id)
    if not entry:
        raise HTTPException(status_code=404, detail="Pairing not found")
    if not secrets.compare_digest(str(entry.get("secret") or ""), body.secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if float(entry.get("expires_at") or 0) < time.time():
        await _drop(store, body.id)
        raise HTTPException(status_code=410, detail="Pairing expired")
    if entry.get("status") == "ready":
        raise HTTPException(status_code=409, detail="Already paired")

    token = (body.token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="token required")
    customer = await db.get_customer_by_subscription_token(token)
    if not customer:
        raise HTTPException(status_code=404, detail="Subscription not found")
    token = customer.get("sub_token") or token
    base = _base_url(request)
    urls = {
        "android": f"{base}/s/{token}?platform=android",
        "ios": f"{base}/s/{token}?platform=ios",
        "windows": f"{base}/s/{token}?platform=windows",
    }
    label = str(customer.get("username") or "")
    now = int(time.time())
    entry["status"] = "ready"
    entry["urls"] = urls
    entry["label"] = label
    entry["paired_at"] = now
    await _save(store, body.id, entry, max(60, int(float(entry.get("expires_at") or now) - now)))
    log.info("pair: телефон привязал %s", body.id)
    return {"status": "ok", "label": label}
