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
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field

from app.core import config
from app.core.events import list_events, push_event
from app.db import database as db_repo
from app.db.database import conn, list_server_rents, set_server_rent
from app.workers.health_checker import PROTOCOLS
from app.services.device_limiter import DeviceLimiter
from app.services.node_provisioner import NodeProvisioner
from app.services.tg_notifier import TelegramNotifier

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

MAX_INIT_DATA_AGE_SECONDS = 7 * 24 * 60 * 60
DOWNLOADS_DIR = Path(__file__).resolve().parent.parent / "static" / "downloads"
APK_PATH = DOWNLOADS_DIR / "Rawline.apk"
KOGATEWAY_APK_PATH = DOWNLOADS_DIR / "KOGateway-arm64-v8a.apk"
MAX_APK_BYTES = 200 * 1024 * 1024

# Куда кладём файлы клиентов: target -> (путь, ожидаемое расширение, лимит).
UPLOAD_TARGETS: dict[str, tuple[Path, str, int]] = {
    "android": (APK_PATH, ".apk", MAX_APK_BYTES),
    "kogateway": (KOGATEWAY_APK_PATH, ".apk", MAX_APK_BYTES),
    "windows": (DOWNLOADS_DIR / "Hiddify-Windows-Setup.exe", ".exe", 250 * 1024 * 1024),
    "aivpn": (DOWNLOADS_DIR / "KOGateway-Windows.zip", ".zip", 250 * 1024 * 1024),
    "singbox": (DOWNLOADS_DIR / "sing-box-windows.zip", ".zip", 250 * 1024 * 1024),
}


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
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> int:
    """FastAPI-зависимость: вернуть tg_id админа или 401/403."""
    if authorization and authorization.lower().startswith("bearer "):
        from app.web.routes.api_v1 import verify_session

        session_uid = verify_session(authorization[7:].strip(), config.TELEGRAM_TOKEN)
        if session_uid:
            from app.db.database import is_admin_cached

            if session_uid not in config.ADMIN_IDS and not is_admin_cached(session_uid):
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
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="initData required")

    from app.db.database import is_admin_cached

    if tg_id not in config.ADMIN_IDS and not is_admin_cached(tg_id):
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


class IssueRequest(BaseModel):
    plan_id: str = Field(default="month", min_length=1, max_length=64)
    days: int | None = Field(default=None, ge=1, le=3650)


class SellRequest(BaseModel):
    plan_id: str = Field(default="month", min_length=1, max_length=64)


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
    async_mode: bool = False


class ServerRentRequest(BaseModel):
    """Аренда VPS: дата оплаты (YYYY-MM-DD / ISO-8601) и стоимость в рублях."""

    paid_until: str | None = Field(default=None, max_length=64)
    monthly_cost_rub: float = Field(default=0.0, ge=0, le=1_000_000)


# Фолбэк, если Redis недоступен: прогресс живёт в памяти процесса.
PROVISION_MEMORY: dict[str, dict] = {}
PROVISION_TTL = 60 * 60


def _provision_key(task_id: str) -> str:
    return f"node:provision:{task_id}"


async def _store_provision(request: Request, task_id: str, data: dict) -> None:
    PROVISION_MEMORY[task_id] = data
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is None:
        return
    try:
        await redis_client.setex(_provision_key(task_id), PROVISION_TTL, json.dumps(data, ensure_ascii=False))
    except Exception as exc:
        log.warning("provision status: redis write failed: %s", exc)


async def _read_provision(request: Request, task_id: str) -> dict | None:
    redis_client = getattr(request.app.state, "redis", None)
    if redis_client is not None:
        try:
            raw = await redis_client.get(_provision_key(task_id))
            if raw:
                return json.loads(raw)
        except Exception as exc:
            log.warning("provision status: redis read failed: %s", exc)
    return PROVISION_MEMORY.get(task_id)


def _parse_rent_date(value: object) -> datetime | None:
    """Разобрать дату аренды: YYYY-MM-DD, ISO-8601, dd.mm.yyyy или datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        if not text:
            return None
        parsed = None
        for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


async def _install_node_row(payload: NodeProvisionRequest) -> None:
    if not payload.name:
        return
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


async def _run_provision_task(request: Request, task_id: str, payload: NodeProvisionRequest) -> None:
    state: dict = {
        "task_id": task_id,
        "status": "running",
        "percent": 0,
        "stage": "queued",
        "host": payload.host,
        "started_at": int(time.time()),
    }
    await _store_provision(request, task_id, state)

    async def progress(percent: int, stage: str) -> None:
        state.update(percent=percent, stage=stage, updated_at=int(time.time()))
        await _store_provision(request, task_id, state)

    try:
        result = await NodeProvisioner().provision(
            payload.host,
            port=payload.port,
            username=payload.username,
            password=payload.password,
            private_key=payload.private_key,
            domain=payload.domain,
            warp=payload.warp,
            progress=progress,
        )
        if result.ok:
            await _install_node_row(payload)
        state.update(
            status="done" if result.ok else "failed",
            percent=100,
            stage="done" if result.ok else "failed",
            finished_at=int(time.time()),
            result=result.as_dict(),
        )
    except Exception as exc:  # задача не должна умирать молча
        log.exception("provision task %s crashed", task_id)
        state.update(
            status="failed",
            percent=100,
            stage="failed",
            finished_at=int(time.time()),
            error=str(exc),
        )
    await _store_provision(request, task_id, state)


# ---------------------------------------------------------------------------
# Статистика
# ---------------------------------------------------------------------------

@router.get("/stats")
async def get_stats(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    now = int(time.time())
    async with conn() as db:
        revenue_row = await (await db.execute(
            "SELECT COALESCE(SUM(CAST(amount AS REAL)), 0) AS revenue FROM payments "
            "WHERE status IN ('paid', 'fulfilled')"
        )).fetchone()
        payments_row = await (await db.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN status IN ('paid', 'fulfilled') THEN 1 ELSE 0 END), 0) AS paid "
            "FROM payments"
        )).fetchone()
        trial_row = await (await db.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN EXISTS ("
            "  SELECT 1 FROM payments p WHERE p.telegram_id = trials.telegram_id "
            "  AND p.status IN ('paid', 'fulfilled')"
            ") THEN 1 ELSE 0 END), 0) AS converted "
            "FROM trials"
        )).fetchone()
        active_row = await (await db.execute(
            "SELECT COUNT(*) AS active FROM customers "
            "WHERE expires_at > ? AND COALESCE(is_paused, 0) = 0",
            (now,),
        )).fetchone()
        total_row = await (await db.execute("SELECT COUNT(*) AS total FROM customers")).fetchone()
        utm_rows = await (await db.execute(
            "SELECT COALESCE(NULLIF(utm_source, ''), 'direct') AS source, "
            "COUNT(*) AS users, "
            "COALESCE(SUM((SELECT SUM(CAST(p.amount AS REAL)) FROM payments p "
            "WHERE p.telegram_id = customers.telegram_id "
            "AND p.status IN ('paid', 'fulfilled'))), 0) AS revenue "
            "FROM customers GROUP BY source ORDER BY revenue DESC"
        )).fetchall()
        expenses_row = await (await db.execute(
            "SELECT COALESCE(SUM(CAST(monthly_cost_rub AS REAL)), 0) AS monthly FROM servers"
        )).fetchone()
        revenue30_row = await (await db.execute(
            "SELECT COALESCE(SUM(CAST(amount AS REAL)), 0) AS revenue FROM payments "
            "WHERE status IN ('paid', 'fulfilled') AND COALESCE(paid_at, created_at) >= ?",
            (now - 30 * 24 * 60 * 60,),
        )).fetchone()

    revenue = float(revenue_row["revenue"] or 0)
    server_expenses_monthly = round(float(expenses_row["monthly"] or 0), 2)
    revenue_30d = round(float(revenue30_row["revenue"] or 0), 2)
    net_profit_30d = round(revenue_30d - server_expenses_monthly, 2)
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
        "revenue_30d": revenue_30d,
        "server_expenses_monthly": server_expenses_monthly,
        "net_profit_30d": net_profit_30d,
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
    import admin_ops

    return await admin_ops.extend_subscription(user_id, days)


@router.get("/users")
async def list_users(admin_id: int = Depends(require_admin)) -> dict:
    import admin_ops

    users = await admin_ops.list_customers_admin()
    return {"users": users, "total": len(users)}


@router.post("/users/{user_id}/extend")
async def extend_user(
    user_id: int,
    payload: ExtendRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    try:
        result = await _extend_user(user_id, payload.days)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if payload.reset_devices:
        await _limiter(request).reset_devices(user_id)
        from app.services.panel_devices import clear_panel_devices

        await clear_panel_devices(await db_repo.get_customer(user_id))
        result["devices_reset"] = True
    return result


@router.post("/users/{user_id}/issue")
async def issue_user(
    user_id: int,
    payload: IssueRequest,
    admin_id: int = Depends(require_admin),
) -> dict:
    import admin_ops

    try:
        result = await admin_ops.issue_subscription(user_id, payload.plan_id, payload.days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    result.pop("wdtt_password", None)
    return result


@router.post("/users/{user_id}/sell")
async def sell_user(
    user_id: int,
    payload: SellRequest,
    admin_id: int = Depends(require_admin),
) -> dict:
    import admin_ops

    try:
        result = await admin_ops.sell_subscription(user_id, payload.plan_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    result.pop("wdtt_password", None)
    return result


@router.post("/users/{user_id}/reset-devices")
async def reset_user_devices(
    user_id: int,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    await _limiter(request).reset_devices(user_id)
    from app.services.panel_devices import clear_panel_devices

    await clear_panel_devices(await db_repo.get_customer(user_id))
    return {"user_id": user_id, "devices_reset": True}


# ---------------------------------------------------------------------------
# APK
# ---------------------------------------------------------------------------

@router.post("/upload-apk")
async def upload_apk(
    file: UploadFile = File(...),
    target: str = Form("android"),
    admin_id: int = Depends(require_admin),
) -> dict:
    """Загрузить клиент: kogateway (KOGateway-arm64-v8a.apk), android (Rawline.apk),
    windows (Hiddify), aivpn (zip) или singbox (zip)."""
    key = (target or "android").strip().lower()
    if key not in UPLOAD_TARGETS:
        raise HTTPException(
            status_code=400,
            detail=f"target must be one of: {', '.join(sorted(UPLOAD_TARGETS))}",
        )
    dest, suffix, max_bytes = UPLOAD_TARGETS[key]
    if key == "android":
        dest = APK_PATH  # читаем модульную константу: тесты подменяют путь
    filename = (file.filename or "").lower()
    if not filename.endswith(suffix):
        raise HTTPException(status_code=400, detail=f"expected {suffix} file")
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    temp_path = dest.with_name(dest.name + ".part")
    try:
        with temp_path.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(status_code=413, detail="File is too large")
                handle.write(chunk)
        temp_path.replace(dest)
    finally:
        temp_path.unlink(missing_ok=True)
    log.info("admin %s uploaded %s (%s bytes)", admin_id, key, size)
    return {"ok": True, "target": key, "path": str(dest), "size": size}


# ---------------------------------------------------------------------------
# Ноды
# ---------------------------------------------------------------------------

@router.post("/nodes/provision")
async def provision_node(
    payload: NodeProvisionRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    if payload.async_mode:
        task_id = secrets.token_urlsafe(16)
        asyncio.create_task(_run_provision_task(request, task_id, payload))
        return {
            "task_id": task_id,
            "status": "running",
            "percent": 0,
            "stage": "queued",
            "poll_url": f"/api/v1/admin/nodes/provision-status/{task_id}",
        }
    result = await NodeProvisioner().provision(
        payload.host,
        port=payload.port,
        username=payload.username,
        password=payload.password,
        private_key=payload.private_key,
        domain=payload.domain,
        warp=payload.warp,
    )
    if result.ok:
        await _install_node_row(payload)
    return result.as_dict()


@router.get("/nodes/provision-status/{task_id}")
async def provision_status(
    task_id: str,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    """Прогресс авто-деплоя ноды для админского прогресс-бара."""
    state = await _read_provision(request, task_id)
    if state is None:
        raise HTTPException(status_code=404, detail="task not found")
    return state


@router.get("/nodes/rent")
async def list_node_rent(admin_id: int = Depends(require_admin)) -> dict:
    """Сроки оплаты VPS и месячные расходы по всем нодам."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    servers: list[dict] = []
    total = 0.0
    for row in await list_server_rents():
        paid_until = _parse_rent_date(row.get("paid_until"))
        days_left = None
        if paid_until is not None:
            days_left = round((paid_until - now).total_seconds() / 86400, 1)
        cost = round(float(row.get("monthly_cost_rub") or 0), 2)
        total += cost
        servers.append(
            {
                "id": int(row["id"]),
                "name": row.get("name") or f"#{row['id']}",
                "base_url": row.get("base_url"),
                "paid_until": paid_until.date().isoformat() if paid_until else None,
                "days_left": days_left,
                "monthly_cost_rub": cost,
                "rent_notified_5d": bool(row.get("rent_notified_5d")),
                "rent_notified_1d": bool(row.get("rent_notified_1d")),
            }
        )
    return {"servers": servers, "server_expenses_monthly": round(total, 2)}


@router.post("/nodes/{server_id}/rent")
async def update_node_rent(
    server_id: int,
    payload: ServerRentRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    """Записать дату оплаты VPS и стоимость; сбрасывает флаги напоминаний."""
    paid_until = None
    if payload.paid_until:
        parsed = _parse_rent_date(payload.paid_until)
        if parsed is None:
            raise HTTPException(
                status_code=422,
                detail="paid_until: ожидается YYYY-MM-DD или ISO-8601",
            )
        paid_until = parsed.isoformat(sep=" ")
    updated = await set_server_rent(server_id, paid_until, payload.monthly_cost_rub)
    if not updated:
        raise HTTPException(status_code=404, detail="server not found")
    await push_event(
        getattr(request.app.state, "redis", None),
        "info",
        f"Аренда ноды #{server_id}: оплачено до {paid_until or '—'}, "
        f"{payload.monthly_cost_rub:.0f} ₽/мес",
        server_id=server_id,
        admin_id=admin_id,
    )
    return {
        "ok": True,
        "server_id": server_id,
        "paid_until": paid_until,
        "monthly_cost_rub": round(float(payload.monthly_cost_rub), 2),
    }


@router.post("/nodes/{source_id}/migrate/{target_id}")
async def migrate_node_subscriptions(
    source_id: int,
    target_id: int,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    """Бесшовно перенести активные подписки с ноды source_id на target_id.

    Меняется только привязка customers.server_id; пароли, сроки и рефералы
    остаются прежними. Кэш подписок в Redis сбрасывается, клиенты получают
    новый конфиг при следующем запросе /s/{token}.
    """
    if source_id == target_id:
        raise HTTPException(status_code=400, detail="source and target must differ")
    source = await db_repo.get_server(source_id)
    target = await db_repo.get_server(target_id)
    if source is None or target is None:
        raise HTTPException(status_code=404, detail="node not found")

    rows = await db_repo.migrate_customers_server(source_id, target_id)
    redis_client = _redis(request)
    invalidated = 0
    if redis_client is not None and rows:
        from app.services.sub_generator import SubGenerator

        generator = SubGenerator(redis_client)
        for row in rows:
            token = str(row.get("sub_token") or row.get("sub_id") or "")
            if not token:
                continue
            await generator.invalidate(token)
            invalidated += 1

    await push_event(
        redis_client,
        "info",
        f"Миграция нод {source.get('name') or source_id} → {target.get('name') or target_id}: "
        f"перенесено подписок {len(rows)}",
        source_id=source_id,
        target_id=target_id,
        migrated=len(rows),
        admin_id=admin_id,
    )
    log.info(
        "admin %s: миграция нод %s → %s, подписок %s, кэшей сброшено %s",
        admin_id, source_id, target_id, len(rows), invalidated,
    )
    return {
        "ok": True,
        "source_id": source_id,
        "target_id": target_id,
        "migrated": len(rows),
        "invalidated": invalidated,
    }


# ---------------------------------------------------------------------------
# Лента событий, промокоды, массовая компенсация
# ---------------------------------------------------------------------------

class PromoCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    discount_percent: int = Field(default=0, ge=0, le=100)
    bonus_days: int = Field(default=0, ge=0, le=3650)
    max_uses: int = Field(default=0, ge=0)
    expires_at: int = 0


class VKTokenAddRequest(BaseModel):
    """Аккаунты VK: строки cookies (remixsid) или прямой токен vk1.a...."""

    tokens: list[str] = Field(default_factory=list)
    text: str | None = Field(default=None, max_length=200_000)
    default_max_users: int = Field(default=config.VK_TOKEN_MAX_USERS, ge=1, le=10_000)


class VKTokenIdRequest(BaseModel):
    id: int = Field(gt=0)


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


@router.get("/vk-tokens")
async def admin_vk_tokens(request: Request, admin_id: int = Depends(require_admin)) -> dict:
    """Пул VK Creator: аккаунты, нагрузка, карантин, флаг «нужно обновить»."""
    from app.services.wdtt_manager import WDTTTokenManager
    from app.web.routes.api_v1 import _vk_token_public

    manager = WDTTTokenManager()
    return {
        "tokens": [_vk_token_public(token) for token in await manager.list_tokens()],
        "pool": await manager.capacity(),
    }


@router.post("/vk-tokens")
async def admin_vk_tokens_add(
    payload: VKTokenAddRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    """Сохранить cookies или прямой бессрочный токен vk1.a.... (панель VK Creator)."""
    from app.services.wdtt_manager import WDTTTokenManager
    from app.web.routes.api_v1 import _parse_vk_token_lines, _vk_token_public

    raw = payload.text or "\n".join(payload.tokens)
    items = _parse_vk_token_lines(raw, payload.default_max_users)
    if not items:
        raise HTTPException(
            status_code=400,
            detail="Добавьте строку «метка|cookies» или прямой токен vk1.a....",
        )
    saved = await WDTTTokenManager().add_tokens(
        items, default_max_users=payload.default_max_users
    )
    log.info("api-admin tg=%s сохранил VK-аккаунтов: %s", admin_id, len(saved))
    return {
        "ok": True,
        "added": len(saved),
        "tokens": [_vk_token_public(token) for token in saved],
    }


@router.post("/vk-tokens/reset")
async def admin_vk_tokens_reset(
    payload: VKTokenIdRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    from app.services.wdtt_manager import WDTTTokenManager

    await WDTTTokenManager().reset(payload.id)
    return {"ok": True}


@router.post("/vk-tokens/remove")
async def admin_vk_tokens_remove(
    payload: VKTokenIdRequest,
    request: Request,
    admin_id: int = Depends(require_admin),
) -> dict:
    from app.services.wdtt_manager import WDTTTokenManager

    await WDTTTokenManager().remove(payload.id)
    return {"ok": True}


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
