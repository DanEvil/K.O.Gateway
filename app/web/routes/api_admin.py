"""Админ-API Mini App: /api/v1/admin/*.

Авторизация: подпись Telegram WebApp initData (HMAC-SHA256 c TELEGRAM_BOT_TOKEN),
пользователь должен входить в ADMIN_IDS.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field

from app.core import config
from app.core.events import list_events, push_event
from app.db import database as db_repo
from app.db.database import conn
from app.workers.health_checker import PROTOCOLS
from app.services.device_limiter import DeviceLimiter
from app.services.node_provisioner import NodeProvisioner
from app.services.tg_notifier import TelegramNotifier

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

MAX_INIT_DATA_AGE_SECONDS = 7 * 24 * 60 * 60
APK_PATH = Path(__file__).resolve().parent.parent / "static" / "downloads" / "Rawline.apk"
MAX_APK_BYTES = 200 * 1024 * 1024


# ---------------------------------------------------------------------------
# Авторизация
# ---------------------------------------------------------------------------

def validate_init_data(init_data: str) -> dict | None:
    """Проверить подпись Telegram WebApp initData и вернуть данные пользователя."""
    if not init_data:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    except ValueError:
        return None
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        return None

    bot_token = config.settings.TELEGRAM_BOT_TOKEN.strip()
    if not bot_token:
        return None

    check_string = "\n".join(f"{key}={pairs[key]}" for key in sorted(pairs))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        return None

    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if auth_date and time.time() - auth_date > MAX_INIT_DATA_AGE_SECONDS:
        return None

    try:
        user = json.loads(pairs.get("user", "{}"))
    except (TypeError, ValueError):
        return None
    if not isinstance(user, dict) or "id" not in user:
        return None
    return user


async def require_admin(
    request: Request,
    x_telegram_init_data: str | None = Header(default=None, alias="X-Telegram-Init-Data"),
    x_telegram_user_id: str | None = Header(default=None, alias="X-Telegram-User-Id"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> int:
    """FastAPI-зависимость: вернуть tg_id админа или 401/403."""
    if authorization and authorization.lower().startswith("bearer "):
        from app.web.routes.api_v1 import verify_session

        session_uid = verify_session(authorization[7:].strip(), config.TELEGRAM_TOKEN)
        if session_uid:
            if session_uid not in config.ADMIN_IDS:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not an admin")
            return int(session_uid)

    init_data = x_telegram_init_data
    if not init_data:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("tma "):
            init_data = authorization[4:].strip()

    if init_data:
        user = validate_init_data(init_data)
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid initData")
        tg_id = int(user["id"])
    elif x_telegram_user_id and x_telegram_user_id.isdigit():
        # Упрощённый режим для локальной разработки / доверенного reverse-proxy.
        tg_id = int(x_telegram_user_id)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="initData required")

    if tg_id not in config.ADMIN_IDS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not an admin")
    return tg_id


def _redis(request: Request):
    client = getattr(request.app.state, "redis", None)
    if client is None:
        raise HTTPException(status_code=503, detail="Redis is not available")
    return client


def _limiter(request: Request) -> DeviceLimiter:
    limiter = getattr(request.app.state, "device_limiter", None)
    if limiter is not None:
        return limiter
    notifier = getattr(request.app.state, "tg_notifier", None) or TelegramNotifier()
    return DeviceLimiter(_redis(request), notifier)


# ---------------------------------------------------------------------------
# Схемы запросов
# ---------------------------------------------------------------------------

class ProtocolToggleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    enabled: bool = True


class ExtendRequest(BaseModel):
    days: int = Field(default=30, ge=1, le=3650)
    reset_devices: bool = True


class NodeProvisionRequest(BaseModel):
    host: str = Field(min_length=3, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="root", min_length=1, max_length=64)
    password: str | None = None
    private_key: str | None = None
    name: str | None = None
    base_url: str | None = None
    domain: str = "example.com"
    warp: bool = False
    cloud_gateway_host: str | None = None
    country_code: str | None = None


# ---------------------------------------------------------------------------
# Статистика
# ---------------------------------------------------------------------------

@router.get("/stats")
async def get_stats(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    now = int(time.time())
    async with conn() as db:
        revenue_row = await (await db.execute(
            "SELECT COALESCE(SUM(CAST(amount AS REAL)), 0) AS revenue FROM payments WHERE status = 'paid'"
        )).fetchone()
        payments_row = await (await db.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END), 0) AS paid "
            "FROM payments"
        )).fetchone()
        trial_row = await (await db.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN EXISTS ("
            "  SELECT 1 FROM payments p WHERE p.telegram_id = trials.telegram_id AND p.status = 'paid'"
            ") THEN 1 ELSE 0 END), 0) AS converted "
            "FROM trials"
        )).fetchone()
        active_row = await (await db.execute(
            "SELECT COUNT(*) AS active FROM customers WHERE expires_at > ?", (now,)
        )).fetchone()
        total_row = await (await db.execute("SELECT COUNT(*) AS total FROM customers")).fetchone()
        utm_rows = await (await db.execute(
            "SELECT COALESCE(NULLIF(utm_source, ''), 'direct') AS source, "
            "COUNT(*) AS users, "
            "COALESCE(SUM((SELECT SUM(CAST(p.amount AS REAL)) FROM payments p "
            "WHERE p.telegram_id = customers.telegram_id AND p.status = 'paid')), 0) AS revenue "
            "FROM customers GROUP BY source ORDER BY revenue DESC"
        )).fetchall()

    revenue = float(revenue_row["revenue"] or 0)
    total_payments = int(payments_row["total"] or 0)
    paid_payments = int(payments_row["paid"] or 0)
    trial_total = int(trial_row["total"] or 0)
    trial_converted = int(trial_row["converted"] or 0)

    redis_client = getattr(request.app.state, "redis", None)
    android = ios = 0
    if redis_client is not None:
        try:
            android_value, ios_value = await redis_client.mget("stats:platform:android", "stats:platform:ios")
            android = int(android_value or 0)
            ios = int(ios_value or 0)
        except Exception as exc:  # redis errors should not break stats
            log.warning("admin stats: redis counters unavailable: %s", exc)

    try:
        costs = json.loads(config.UTM_COSTS) if config.UTM_COSTS else {}
        if not isinstance(costs, dict):
            costs = {}
    except (TypeError, ValueError):
        costs = {}

    return {
        "revenue": round(revenue, 2),
        "currency": "RUB",
        "payments": {
            "total": total_payments,
            "paid": paid_payments,
            "conversion": round(paid_payments / total_payments, 4) if total_payments else 0.0,
        },
        "trials": {
            "total": trial_total,
            "converted": trial_converted,
            "conversion": round(trial_converted / trial_total, 4) if trial_total else 0.0,
        },
        "subscribers": {
            "active": int(active_row["active"] or 0),
            "total": int(total_row["total"] or 0),
        },
        "platforms": {
            "android": android,
            "ios": ios,
        },
        "utm": [
            _utm_row(row, costs)
            for row in utm_rows
        ],
    }


def _utm_row(row, costs: dict) -> dict:
    source = row["source"]
    revenue = round(float(row["revenue"] or 0), 2)
    users = int(row["users"] or 0)
    spend = float(costs.get(source, 0) or 0)
    return {
        "source": source,
        "users": users,
        "revenue": revenue,
        "arpu": round(revenue / users, 2) if users else 0.0,
        "spend": round(spend, 2),
        "roi": round((revenue - spend) / spend, 2) if spend else None,
    }


# ---------------------------------------------------------------------------
# Протоколы
# ---------------------------------------------------------------------------

@router.get("/protocols-health")
async def get_protocols_health(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    redis_client = _redis(request)
    protocols: list[dict] = []
    try:
        keys = await redis_client.keys("proto_health:*")
        for key in keys:
            raw = await redis_client.get(key)
            try:
                payload = json.loads(raw) if raw else {}
            except (TypeError, ValueError):
                payload = {}
            _, node_id, protocol = (key.split(":", 2) + ["", ""])[:3]
            protocols.append({
                "node_id": node_id,
                "protocol": protocol,
                "status": payload.get("status", "unknown"),
                "latency_ms": payload.get("latency"),
                "error": payload.get("error", ""),
                "checked_at": payload.get("checked_at"),
            })
        # Матрица всегда содержит все 10 протоколов, даже без данных.
        seen = {item["protocol"] for item in protocols}
        for protocol in PROTOCOLS:
            if protocol not in seen:
                protocols.append({
                    "node_id": "—", "protocol": protocol, "status": "unknown",
                    "latency_ms": None, "error": "нет данных", "checked_at": None,
                })
        disabled_health = {item.decode() if isinstance(item, bytes) else item
                          for item in await redis_client.smembers("protocols:disabled")}
        manual_off = {item.decode() if isinstance(item, bytes) else item
                      for item in await redis_client.smembers("protocols:manual_off")}
        disabled = sorted(disabled_health | manual_off)
        summary_raw = await redis_client.get("system:status")
        summary = json.loads(summary_raw) if summary_raw else {}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis error: {exc}") from exc

    return {
        "protocols": sorted(protocols, key=lambda item: (item["node_id"], item["protocol"])),
        "disabled": [item.decode() if isinstance(item, bytes) else item for item in disabled],
        "summary": summary,
    }


@router.post("/protocols/recheck")
async def recheck_protocols(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    checker = getattr(request.app.state, "health_checker", None)
    if checker is None:
        raise HTTPException(status_code=503, detail="Health checker is not running")
    return await checker.check_all_protocols()


@router.post("/protocols/toggle")
async def toggle_protocol(
    payload: ProtocolToggleRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    redis_client = _redis(request)
    try:
        if payload.enabled:
            await redis_client.srem("protocols:manual_off", payload.name)
            await redis_client.srem("protocols:disabled", payload.name)
        else:
            await redis_client.sadd("protocols:manual_off", payload.name)
        disabled_health = {item.decode() if isinstance(item, bytes) else item
                          for item in await redis_client.smembers("protocols:disabled")}
        manual_off = {item.decode() if isinstance(item, bytes) else item
                      for item in await redis_client.smembers("protocols:manual_off")}
        disabled = sorted(disabled_health | manual_off)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis error: {exc}") from exc
    disabled_names = [item.decode() if isinstance(item, bytes) else item for item in disabled]
    return {"name": payload.name, "enabled": payload.enabled, "disabled": disabled_names}


# ---------------------------------------------------------------------------
# Пользователи
# ---------------------------------------------------------------------------

async def _extend_user(user_id: int, days: int) -> dict:
    now = int(time.time())
    async with conn() as db:
        row = await (await db.execute(
            "SELECT telegram_id, expires_at FROM customers WHERE telegram_id = ?", (user_id,)
        )).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="User not found")
        current = int(row["expires_at"] or 0)
        base = max(current, now)
        new_expires = base + days * 24 * 60 * 60
        await db.execute(
            "UPDATE customers SET expires_at = ? WHERE telegram_id = ?", (new_expires, user_id)
        )
    return {"user_id": user_id, "expires_at": new_expires, "days": days}


@router.post("/users/{user_id}/extend")
async def extend_user(
    user_id: int,
    payload: ExtendRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    result = await _extend_user(user_id, payload.days)
    if payload.reset_devices:
        await _limiter(request).reset_devices(user_id)
        result["devices_reset"] = True
    return result


@router.post("/users/{user_id}/reset-devices")
async def reset_user_devices(
    user_id: int,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    await _limiter(request).reset_devices(user_id)
    return {"user_id": user_id, "devices_reset": True}


# ---------------------------------------------------------------------------
# APK
# ---------------------------------------------------------------------------

@router.post("/upload-apk")
async def upload_apk(
    file: UploadFile = File(...),
    admin_id: int = Depends(require_admin),
) -> dict:
    APK_PATH.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    temp_path = APK_PATH.with_suffix(".apk.part")
    try:
        with temp_path.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_APK_BYTES:
                    raise HTTPException(status_code=413, detail="APK is too large")
                handle.write(chunk)
        temp_path.replace(APK_PATH)
    finally:
        temp_path.unlink(missing_ok=True)
    log.info("admin %s uploaded APK (%s bytes)", admin_id, size)
    return {"ok": True, "path": str(APK_PATH), "size": size}


# ---------------------------------------------------------------------------
# Ноды
# ---------------------------------------------------------------------------

@router.post("/nodes/provision")
async def provision_node(
    payload: NodeProvisionRequest,
    admin_id: int = Depends(require_admin),
) -> dict:
    provisioner = NodeProvisioner()
    result = await provisioner.provision(
        payload.host,
        port=payload.port,
        username=payload.username,
        password=payload.password,
        private_key=payload.private_key,
        domain=payload.domain,
        warp=payload.warp,
    )
    if result.ok and payload.name:
        try:
            async with conn() as db:
                await db.execute(
                    "INSERT INTO servers (name, base_url, username, password, verify_ssl, created_at, cloud_gateway_host, country_code) "
                    "VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                    (
                        payload.name,
                        payload.base_url or f"https://{payload.host}:2860/wdtt",
                        payload.username,
                        "",
                        int(time.time()),
                        payload.cloud_gateway_host or "",
                        (payload.country_code or "").upper(),
                    ),
                )
        except Exception as exc:
            log.warning("provision: node installed but DB insert failed: %s", exc)
    return result.as_dict()


# ---------------------------------------------------------------------------
# Лента событий, промокоды, массовая компенсация
# ---------------------------------------------------------------------------

class PromoCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    discount_percent: int = Field(default=0, ge=0, le=100)
    bonus_days: int = Field(default=0, ge=0, le=3650)
    max_uses: int = Field(default=0, ge=0)
    expires_at: int = 0


class CompensateRequest(BaseModel):
    days: int = Field(default=1, ge=1, le=365)
    user_ids: list[int] = Field(default_factory=list)


class EmergencyPushRequest(BaseModel):
    domain: str | None = Field(default=None, max_length=255)
    key: str | None = Field(default=None, max_length=3000)
    message: str | None = Field(default=None, max_length=300)


@router.get("/events")
async def admin_events(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    events = await list_events(getattr(request.app.state, "redis", None), limit=50)
    return {"events": events}


@router.get("/promocodes")
async def admin_promocodes(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    return {"promocodes": await db_repo.list_promocodes(limit=200)}


@router.post("/promocodes")
async def admin_create_promocode(
    payload: PromoCreateRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    promo = await db_repo.create_promocode(
        payload.code,
        discount_percent=payload.discount_percent,
        bonus_days=payload.bonus_days,
        max_uses=payload.max_uses,
        expires_at=payload.expires_at,
    )
    await push_event(
        _redis(request),
        "info",
        f"Промокод {promo['code']} создан админом {admin_id}",
        discount=payload.discount_percent,
        bonus_days=payload.bonus_days,
    )
    return promo


@router.post("/users/compensate")
async def admin_compensate(
    payload: CompensateRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    now = int(time.time())
    seconds = payload.days * 24 * 60 * 60
    async with conn() as db:
        if payload.user_ids:
            ids = [int(item) for item in payload.user_ids[:1000]]
            placeholders = ",".join("?" for _ in ids)
            cursor = await db.execute(
                f"UPDATE customers SET expires_at = expires_at + ? "
                f"WHERE telegram_id IN ({placeholders})",
                (seconds, *ids),
            )
        else:
            cursor = await db.execute(
                "UPDATE customers SET expires_at = expires_at + ? WHERE expires_at > ?",
                (seconds, now),
            )
    affected = int(getattr(cursor, "rowcount", 0) or 0)
    await push_event(
        _redis(request),
        "warning",
        f"Массовая компенсация +{payload.days} дн. ({affected} аккаунтов)",
        admin_id=admin_id,
    )
    return {"ok": True, "days": payload.days, "affected": affected}


def _push_domain(value: str | None) -> str:
    domain = (value or "").strip()
    if not domain:
        return ""
    if not domain.startswith(("https://", "http://")):
        domain = "https://" + domain
    parsed = urlparse(domain)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="Некорректный домен")
    return f"{parsed.scheme}://{parsed.netloc}"


@router.post("/push-emergency-config")
async def admin_push_emergency_config(
    payload: EmergencyPushRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    """Массовая Web Push-рассылка резервного домена/конфига через FCM/APNs."""
    if not config.VAPID_PUBLIC_KEY.strip() or not config.VAPID_PRIVATE_KEY.strip():
        raise HTTPException(status_code=503, detail="VAPID-ключи не настроены")

    domain = _push_domain(payload.domain)
    key = (payload.key or "").strip()
    if not domain and not key:
        raise HTTPException(status_code=400, detail="Укажите domain или key")

    subscriptions = await db_repo.list_push_subscriptions()
    if not subscriptions:
        return {"ok": True, "sent": 0, "failed": 0, "removed": 0, "total": 0}

    try:
        from pywebpush import WebPushException, webpush
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="pywebpush не установлен") from exc

    base_url = domain or str(request.base_url).rstrip("/")
    body = payload.message or "🛡 Доступно экстренное обновление связи. Нажмите для применения"
    semaphore = asyncio.Semaphore(25)
    removed = 0
    lock = asyncio.Lock()

    async def send_one(row: dict) -> bool:
        nonlocal removed
        token = (row.get("sub_token") or "").strip()
        config_url = f"{base_url}/s/{token}" if token else ""
        apply_url = f"{base_url}/connect/{token}" if token else f"{base_url}/sos"
        data = {
            "type": "emergency",
            "title": "Rawline",
            "body": body,
            "config_url": config_url,
            "config": key,
            "domain": domain,
            "apply_url": apply_url,
            "ts": int(time.time()),
        }
        subscription_info = {
            "endpoint": row["endpoint"],
            "keys": {"p256dh": row["p256dh"], "auth": row["auth"]},
        }
        try:
            async with semaphore:
                await asyncio.to_thread(
                    webpush,
                    subscription_info=subscription_info,
                    data=json.dumps(data, ensure_ascii=False),
                    vapid_private_key=config.VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": config.VAPID_CLAIM_EMAIL or config.VAPID_SUBJECT},
                    ttl=86400,
                    timeout=10,
                )
            return True
        except WebPushException as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", 0)
            if status_code in (404, 410):
                await db_repo.delete_push_subscription(row["endpoint"])
                async with lock:
                    removed += 1
            log.warning("push failed for %s: %s", str(row.get("endpoint"))[:80], exc)
            return False
        except Exception as exc:
            log.warning("push error for %s: %s", str(row.get("endpoint"))[:80], exc)
            return False

    results = await asyncio.gather(*(send_one(row) for row in subscriptions))
    sent = sum(1 for item in results if item)
    await push_event(
        getattr(request.app.state, "redis", None),
        "warning",
        f"Экстренная push-рассылка: отправлено {sent}/{len(subscriptions)}",
        admin_id=admin_id,
        domain=domain,
    )
    return {
        "ok": True,
        "sent": sent,
        "failed": len(subscriptions) - sent,
        "removed": removed,
        "total": len(subscriptions),
    }
