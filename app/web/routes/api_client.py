"""Клиентское API Mini App/PWA: статус, режимы, семейные ссылки, OTP."""

from __future__ import annotations

import html
import json
import logging
import re
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.core import config
from app.core.events import push_event
from app.db import database as db
from app.services import subscription as sub
from app.services.sub_generator import SUB_CACHE_TTL, detect_platform
from app.web.routes.api_v1 import make_session, verify_session

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["client"])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,}$")


async def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> int:
    """Bearer из Mini App/приложений либо HttpOnly cookie ksid с сайта."""
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        token = request.cookies.get("ksid") or ""
    if not token:
        raise HTTPException(status_code=401, detail="Authorization required")
    uid = verify_session(token, config.TELEGRAM_TOKEN)
    if uid is None:
        raise HTTPException(status_code=401, detail="Invalid session")
    from app.services.account_identity import resolve_canonical_uid

    resolved = await resolve_canonical_uid(uid)
    if resolved is None:
        raise HTTPException(status_code=401, detail="Invalid session")
    return resolved


def _redis(request: Request):
    return getattr(request.app.state, "redis", None)


async def _invalidate_sub(redis_client, token: str) -> None:
    if redis_client is None or not token:
        return
    pattern = f"sub:{token}:*"
    keys: list = []
    try:
        scan = getattr(redis_client, "scan_iter", None)
        if scan is not None:
            async for key in scan(match=pattern):
                keys.append(key)
        if not keys:
            keys = list(await redis_client.keys(pattern))
    except Exception:
        keys = []
    if keys:
        try:
            await redis_client.delete(*keys)
        except Exception:
            pass


def _base_url(request: Request) -> str:
    base = config.get_active_sub_domain() or config.SUB_DOMAIN or ""
    if not base:
        return str(request.base_url).rstrip("/")
    return base if base.startswith("http") else f"https://{base}"


async def _customer_or_404(uid: int) -> dict:
    customer = await db.get_customer(uid)
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    return customer


async def _plan_for(customer: dict) -> dict:
    from plans import ALL_PLANS_BY_ID

    plan_id = str(customer.get("plan_id") or "")
    return await db.get_plan(plan_id) or ALL_PLANS_BY_ID.get(plan_id) or {}


class LowDataRequest(BaseModel):
    enabled: bool = True


class CustomDirectRequest(BaseModel):
    domains: list[str] = Field(default_factory=list)


class EmailLinkRequest(BaseModel):
    email: str


class FamilyCreateRequest(BaseModel):
    label: str = ""


class PromoRequest(BaseModel):
    code: str


class PublicExtendRequest(BaseModel):
    token: str
    days: int = Field(default=30, ge=1, le=365)
    payment_id: str | None = None


class OtpSendRequest(BaseModel):
    email: str


class OtpVerifyRequest(BaseModel):
    email: str
    code: str


# ---------------------------------------------------------------------------
# Статус
# ---------------------------------------------------------------------------

@router.get("/status")
async def status(request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    now = int(time.time())
    expires_at = int(customer.get("expires_at") or 0)
    paused = bool(customer.get("is_paused"))
    active = expires_at > now and not paused
    plan = await _plan_for(customer)
    from app.services.panel_devices import (
        bound_device_count,
        has_unlimited_devices,
        panel_user_info,
    )

    unlimited_devices = has_unlimited_devices(customer)
    max_devices = 0 if unlimited_devices else int(plan.get("max_devices") or 1)
    info = {} if unlimited_devices else await panel_user_info(customer)
    devices = 0 if unlimited_devices else bound_device_count(info)
    base = _base_url(request)
    token = customer.get("sub_token") or customer.get("sub_id") or ""
    system_status: dict[str, Any] = {}
    redis_client = _redis(request)
    if redis_client is not None:
        try:
            import json

            raw = await redis_client.get("system:status")
            system_status = json.loads(raw) if raw else {}
        except Exception:
            system_status = {}
    traffic_gb = int(plan.get("traffic_gb") or 0)
    return {
        "id": uid,
        "active": active,
        "has_subscription": bool(expires_at),
        "expires_at": expires_at,
        "days_left": max(0, (expires_at - now + 86399) // 86400) if active else 0,
        "is_vip": bool(customer.get("is_vip")),
        "is_paused": paused,
        "paused_at": int(customer.get("paused_at") or 0),
        "low_data_mode": bool(customer.get("low_data_mode")),
        "expert_mode": bool(customer.get("expert_mode")),
        "agreed_to_terms_at": int(customer.get("agreed_to_terms_at") or 0),
        "custom_direct_domains": customer.get("custom_direct_domains") or [],
        "plan": {"id": plan.get("id"), "name": plan.get("name"), "days": plan.get("days", 0),
                 "max_devices": max_devices, "price": plan.get("price", 0)},
        "devices_online": devices,
        "max_devices": max_devices,
        "unlimited_devices": unlimited_devices,
        "traffic": {
            "unlimited": traffic_gb == 0,
            "used_bytes": 0,
            "limit_bytes": traffic_gb * 1024 ** 3,
        },
        "sub_url": f"{base}/s/{token}" if token else "",
        "connect_url": f"{base}/connect/{token}" if token else "",
        "bot_username": config.TELEGRAM_BOT_USERNAME,
        "site_url": config.SITE_URL or base,
        "apps": _app_links(request),
        "platform": detect_platform(request.headers.get("user-agent")),
        "network": system_status,
    }


@router.get("/deeplinks")
async def deeplinks(request: Request, uid: int = Depends(current_user)) -> dict:
    """Ссылки автоимпорта для кнопки «Подключение в 1 клик» в кабинете.

    Кабинет не должен открывать отдельную страницу подключения: кнопка сразу
    отдаёт deep-link приложения (Android — rawline://addsub, iOS — vkturnproxy://),
    и подписка добавляется в профиль одним тапом.
    """
    customer = await _customer_or_404(uid)
    token = str(customer.get("sub_token") or customer.get("sub_id") or "")
    out = {
        "android": "",
        "ios": "",
        "happ": "",
        "windows": "",
        "sub_url": "",
        "apk": _app_links(request).get("android", ""),
        "exe": _app_links(request).get("windows", ""),
    }
    if not token:
        return out
    try:
        from app.web.routes.subscriptions import build_connect_payload

        # Happ-ссылка не зависит от User-Agent: на iPadOS десктопный UA
        # (Macintosh), вебвью и Telegram могут не содержать «iPhone», а
        # ответ кешируется на 6 часов, так что лишнего внешнего вызова нет.
        payload = await build_connect_payload(
            token, _base_url(request), include_happ=True
        )
    except Exception:
        return out
    out.update(
        {
            "android": payload.get("addsub") or "",
            "ios": payload.get("wdtt_ios_deep") or "",
            "happ": payload.get("addsub_happ") or "",
            "windows": payload.get("wdtt_windows_deep") or "",
            "sub_url": payload.get("sub_url") or "",
            "apk": payload.get("apk") or out["apk"],
        }
    )
    return out


def _app_links(request: Request) -> dict:
    """Ссылки на клиенты для экрана «Скачать».

    APK и Windows-архив отдаём через /download/*: там Content-Disposition
    attachment и правильный MIME, иначе вебвью Telegram сохраняет HTML.
    iOS: VK Turn Proxy из TestFlight (основной клиент) + K.O. Gateway, если
    задан адрес сборки.
    """
    site = (config.SITE_URL or str(request.base_url)).rstrip("/")
    return {
        "android": f"{site}/download/apk",
        "windows": f"{site}/download/windows/exe",
        "ios_vkturn": config.APP_IOS_VKTURN_URL,
        "ios_testflight": config.APP_IOS_TESTFLIGHT_URL,
        "ios_kogateway": config.APP_IOS_KOGATEWAY_URL,
    }


# ---------------------------------------------------------------------------
# Режимы подписки
# ---------------------------------------------------------------------------

@router.post("/pause")
async def pause(request: Request, uid: int = Depends(current_user)) -> dict:
    try:
        result = await sub.pause_subscription(_redis(request), uid)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await push_event(_redis(request), "info", f"Пауза подписки tg {uid}")
    return result


@router.post("/resume")
async def resume(request: Request, uid: int = Depends(current_user)) -> dict:
    try:
        result = await sub.resume_subscription(_redis(request), uid)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await push_event(_redis(request), "info", f"Снятие паузы tg {uid}")
    return result


@router.post("/promise")
async def promise(request: Request, uid: int = Depends(current_user)) -> dict:
    try:
        result = await sub.grant_promise_payment(_redis(request), uid)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await push_event(_redis(request), "info", f"Обещанный платёж tg {uid}")
    return result


async def _rotate_devices(request: Request, uid: int) -> str:
    customer = await _customer_or_404(uid)
    old_token = customer.get("sub_token") or ""
    token = secrets.token_urlsafe(24)
    await db.update_customer_fields(uid, sub_token=token)
    limiter = getattr(request.app.state, "device_limiter", None)
    if limiter is not None:
        try:
            await limiter.reset_devices(uid)
        except Exception:
            pass
    from app.services.panel_devices import clear_panel_devices

    await clear_panel_devices(customer)
    redis_client = _redis(request)
    await _invalidate_sub(redis_client, old_token)
    await _invalidate_sub(redis_client, token)
    return token


@router.post("/devices/reset")
async def reset_devices(request: Request, uid: int = Depends(current_user)) -> dict:
    token = await _rotate_devices(request, uid)
    return {"ok": True, "sub_token": token}


@router.post("/repair")
async def repair(request: Request, uid: int = Depends(current_user)) -> dict:
    token = await _rotate_devices(request, uid)
    await push_event(_redis(request), "warning", f"Ремонт связи tg {uid}: выпущен новый sub_token")
    return {"ok": True, "sub_token": token, "message": "Ссылка перевыпущена, устройства сброшены"}


# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------

@router.post("/settings/low-data")
async def low_data(payload: LowDataRequest, request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    await db.update_customer_fields(uid, low_data_mode=payload.enabled)
    await _invalidate_sub(_redis(request), customer.get("sub_token") or customer.get("sub_id") or "")
    return {"ok": True, "low_data_mode": payload.enabled}


@router.post("/settings/custom-direct")
async def custom_direct(payload: CustomDirectRequest, request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    domains: list[str] = []
    for item in payload.domains:
        item = (item or "").strip().lower().lstrip(".")
        if not item:
            continue
        if not DOMAIN_RE.match(item):
            raise HTTPException(status_code=422, detail=f"Некорректный домен: {item}")
        if item not in domains:
            domains.append(item)
    if len(domains) > 20:
        raise HTTPException(status_code=422, detail="Максимум 20 доменов")
    await db.update_customer_fields(uid, custom_direct_domains=domains)
    await _invalidate_sub(_redis(request), customer.get("sub_token") or customer.get("sub_id") or "")
    return {"ok": True, "domains": domains}


class ExpertModeRequest(BaseModel):
    enabled: bool = True


@router.post("/settings/expert")
async def expert_mode(payload: ExpertModeRequest, request: Request, uid: int = Depends(current_user)) -> dict:
    """Режим эксперта: расширенные поля конфига и ручные параметры."""
    await _customer_or_404(uid)
    await db.update_customer_fields(uid, expert_mode=payload.enabled)
    await push_event(_redis(request), "info", f"Режим эксперта {'вкл' if payload.enabled else 'выкл'} tg {uid}")
    return {"ok": True, "expert_mode": payload.enabled}


@router.post("/terms/accept")
async def accept_terms(uid: int = Depends(current_user)) -> dict:
    """Фиксация согласия с офертой и политикой (agreed_to_terms_at)."""
    await _customer_or_404(uid)
    now = int(time.time())
    await db.update_customer_fields(uid, agreed_to_terms_at=now)
    return {"ok": True, "agreed_to_terms_at": now}

# ---------------------------------------------------------------------------
# Email, аккаунт, рефералы, семья
# ---------------------------------------------------------------------------

@router.post("/email/link")
async def link_email(payload: EmailLinkRequest, request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Некорректный email")
    had_email = bool((customer.get("email") or "").strip())
    ok = await db.set_customer_email(uid, email)
    if not ok:
        raise HTTPException(status_code=409, detail="К аккаунту уже привязан другой email")
    bonus_applied = False
    expires_at = int(customer.get("expires_at") or 0)
    redis_client = _redis(request)
    if not had_email:
        bonus_key = f"email_bonus:{uid}"
        already = False
        if redis_client is not None:
            try:
                already = bool(await redis_client.get(bonus_key))
            except Exception:
                already = False
        if not already:
            expires_at = max(expires_at, int(time.time())) + 2 * 24 * 60 * 60
            await db.update_customer_fields(uid, expires_at=expires_at)
            if redis_client is not None:
                try:
                    await redis_client.setex(bonus_key, 365 * 24 * 60 * 60, "1")
                except Exception:
                    pass
            bonus_applied = True
    await push_event(redis_client, "info", f"Email привязан tg {uid}")
    return {"ok": True, "email": email, "expires_at": expires_at, "bonus_days": 2 if bonus_applied else 0}


@router.delete("/account")
async def delete_account(request: Request, uid: int = Depends(current_user)) -> dict:
    await _customer_or_404(uid)
    await db.delete_customer(uid)
    redis_client = _redis(request)
    if redis_client is not None:
        try:
            await redis_client.delete(f"devices:{uid}", f"device_warn:{uid}", f"pause_remaining:{uid}")
        except Exception:
            pass
    await push_event(redis_client, "warning", f"Аккаунт удалён tg {uid}")
    return {"ok": True, "deleted": True}


@router.get("/referrals")
async def referrals(request: Request, uid: int = Depends(current_user)) -> dict:
    """Реферальные ссылки: сайт (site_users.referral_code) и бот в Telegram."""
    customer = await _customer_or_404(uid)
    site_user = await db.get_site_user_by_telegram_id(uid)
    async with db.conn() as conn:
        row = await (await conn.execute(
            "SELECT COUNT(*) AS c FROM referrals WHERE referrer_id = ?", (uid,)
        )).fetchone()
    count = int(row["c"] or 0)
    site_count = 0
    code = str((site_user or {}).get("referral_code") or "")
    if site_user:
        try:
            site_count = await db.get_site_referrals_count(int(site_user["id"]))
        except Exception:
            site_count = 0
    site_base = (config.SITE_URL or _base_url(request)).rstrip("/")
    site_link = f"{site_base}/r/{code}" if code else ""
    bot_username = (config.TELEGRAM_BOT_USERNAME or "").strip().lstrip("@")
    bot_link = f"https://t.me/{bot_username}" if bot_username else ""
    return {
        "link": site_link,
        "site_link": site_link,
        "bot_link": bot_link,
        "count": count,
        "site_count": site_count,
        "reward_days": config.REFERRAL_REWARD_DAYS,
        "percent": int(customer.get("ref_percent") or 0),
    }


@router.get("/family")
async def family_list(request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    plan = await _plan_for(customer)
    links = await db.list_sub_tokens(uid)
    base = _base_url(request)
    for item in links:
        item["url"] = f"{base}/s/{item['token']}"
    return {
        "links": links,
        "limit": min(int(plan.get("max_devices") or 1), config.FAMILY_MAX_LINKS),
    }


@router.post("/family")
async def family_create(payload: FamilyCreateRequest, request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    plan = await _plan_for(customer)
    limit = min(int(plan.get("max_devices") or 1), config.FAMILY_MAX_LINKS)
    try:
        item = await db.create_sub_token(uid, payload.label, max_links=limit)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    item["url"] = f"{_base_url(request)}/s/{item['token']}"
    await push_event(_redis(request), "info", f"Семейная ссылка создана tg {uid}")
    return item


@router.delete("/family/{token_id}")
async def family_delete(token_id: int, request: Request, uid: int = Depends(current_user)) -> dict:
    removed = await db.delete_sub_token(uid, token_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Link not found")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Промокоды и публичное продление
# ---------------------------------------------------------------------------

@router.post("/promo/validate")
async def promo_validate(payload: PromoRequest) -> dict:
    promo = await db.get_promocode(payload.code)
    if not promo:
        raise HTTPException(status_code=404, detail="Промокод не найден")
    now = int(time.time())
    if int(promo.get("expires_at") or 0) and int(promo["expires_at"]) < now:
        raise HTTPException(status_code=410, detail="Промокод истёк")
    max_uses = int(promo.get("max_uses") or 0)
    if max_uses and int(promo.get("used_count") or 0) >= max_uses:
        raise HTTPException(status_code=410, detail="Промокод исчерпан")
    return {
        "code": promo["code"],
        "discount_percent": int(promo.get("discount_percent") or 0),
        "bonus_days": int(promo.get("bonus_days") or 0),
    }


@router.post("/public/extend-by-token")
async def extend_by_token(payload: PublicExtendRequest, request: Request) -> dict:
    """Продлить по токену после реально оплаченного платежа ЮKassa."""
    if not payload.payment_id:
        raise HTTPException(status_code=400, detail="payment_id required")
    customer = await db.get_customer_by_subscription_token(payload.token)
    if not customer:
        raise HTTPException(status_code=404, detail="Subscription not found")
    uid = int(customer["telegram_id"])

    from app.services import yookassa_service

    remote = await yookassa_service.fetch_payment(payload.payment_id)
    if not remote or remote.get("status") != "succeeded":
        raise HTTPException(status_code=402, detail="Payment not confirmed")
    metadata = remote.get("metadata") or {}
    if metadata.get("telegram_id") and int(metadata["telegram_id"]) != uid:
        raise HTTPException(status_code=403, detail="Payment belongs to another account")

    redis_client = _redis(request)
    key = f"extend:{payload.payment_id}"
    if redis_client is not None:
        try:
            if await redis_client.get(key):
                raise HTTPException(status_code=409, detail="Payment already applied")
            await redis_client.setex(key, 30 * 24 * 60 * 60, "1")
        except HTTPException:
            raise
        except Exception:
            pass

    plan_id = str(metadata.get("plan_id") or customer.get("plan_id") or "month")
    plan = await db.get_plan(plan_id) or {}
    days = int(plan.get("days") or payload.days)
    now = int(time.time())
    new_expires = max(int(customer.get("expires_at") or 0), now) + days * 24 * 60 * 60
    await db.update_customer_fields(uid, expires_at=new_expires, is_paused=False, paused_at=0)
    await push_event(redis_client, "info", f"Продление по токену tg {uid} на {days} дн.")
    return {"ok": True, "expires_at": new_expires, "days": days}


class PublicPayRequest(BaseModel):
    token: str
    months: int = Field(default=1, ge=1, le=12)


@router.post("/public/pay-by-token")
async def pay_by_token(payload: PublicPayRequest, request: Request) -> dict:
    """Создать платёж ЮKassa по токену подписки (для страницы /sos)."""
    customer = await db.get_customer_by_subscription_token(payload.token)
    if not customer:
        raise HTTPException(status_code=404, detail="Subscription not found")
    uid = int(customer["telegram_id"])

    redis_client = _redis(request)
    if redis_client is not None:
        ip = request.client.host if request.client else "?"
        rate_key = f"sos_pay:{ip}"
        try:
            count = int(await redis_client.incr(rate_key))
            if count == 1:
                await redis_client.expire(rate_key, 60)
            if count > 5:
                raise HTTPException(status_code=429, detail="Слишком много попыток, подождите минуту")
        except HTTPException:
            raise
        except Exception:
            pass

    from plans import PLANS_BY_ID

    base_plan = PLANS_BY_ID.get("month") or next(iter(PLANS_BY_ID.values()))
    monthly = float(base_plan.get("price") or 100)
    price = round(monthly * payload.months, 2)
    plan = {
        "id": f"sos{payload.months}m",
        "name": f"{payload.months} мес. (SOS)",
        "days": payload.months * 30,
        "price": price,
        "max_devices": int(base_plan.get("max_devices") or 1),
    }
    from app.services import yookassa_service

    base = (config.SITE_URL or _base_url(request)).rstrip("/")
    try:
        payment = await yookassa_service.create_payment(
            plan,
            uid,
            return_url=f"{base}/sos?token={payload.token}",
            receipt_email=(customer.get("email") or None),
        )
    except Exception as exc:
        log.warning("sos: payment create failed: %s", exc)
        raise HTTPException(status_code=502, detail="Платёжный шлюз недоступен") from exc
    try:
        await db.add_payment(uid, customer.get("username"), payment["id"], plan["id"], f"{price:.2f}")
    except Exception:
        pass
    return {"ok": True, "url": payment.get("url"), "price": price, "days": plan["days"]}


# ---------------------------------------------------------------------------
# Email OTP
# ---------------------------------------------------------------------------

OTP_MAX_ATTEMPTS = 5
OTP_ATTEMPT_WINDOW_SECONDS = 900


async def _otp_attempts(redis_client, email: str) -> int:
    try:
        raw = await redis_client.get(f"otp_try:{email}")
    except Exception:  # noqa: BLE001 — Redis не должен ломать проверку кода
        return 0
    if not raw:
        return 0
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


async def _note_otp_attempt(redis_client, email: str) -> None:
    key = f"otp_try:{email}"
    try:
        count = int(await redis_client.incr(key))
        if count == 1:
            await redis_client.expire(key, OTP_ATTEMPT_WINDOW_SECONDS)
    except Exception:  # noqa: BLE001
        pass

async def _send_otp_email(email: str, code: str) -> bool:
    if not config.SMTP_HOST:
        log.warning("SMTP не настроен — OTP для %s не отправлен", email)
        return False
    try:
        import aiosmtplib
        from email.message import EmailMessage
    except ImportError:
        log.warning("aiosmtplib не установлен — OTP не отправлен")
        return False
    message = EmailMessage()
    message["From"] = config.SMTP_FROM
    message["To"] = email
    message["Subject"] = "Код входа"
    message.set_content(f"Ваш код входа: {code}\nКод действует 10 минут.")
    try:
        await aiosmtplib.send(
            message,
            hostname=config.SMTP_HOST,
            port=config.SMTP_PORT,
            username=config.SMTP_USER or None,
            password=config.SMTP_PASSWORD or None,
            start_tls=config.SMTP_STARTTLS,
            timeout=20,
        )
        return True
    except Exception as exc:
        log.warning("OTP email send failed: %s", exc)
        return False


@router.post("/auth/email/otp/send")
async def otp_send(payload: OtpSendRequest, request: Request) -> dict:
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Некорректный email")
    redis_client = _redis(request)
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis is not available")
    rate_key = f"otp_rl:{email}"
    try:
        if await redis_client.get(rate_key):
            raise HTTPException(status_code=429, detail="Код уже отправлен, подождите минуту")
    except HTTPException:
        raise
    except Exception:
        pass
    code = f"{secrets.randbelow(1_000_000):06d}"
    try:
        await redis_client.setex(f"otp:{email}", 600, code)
        await redis_client.setex(rate_key, 60, "1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis error: {exc}") from exc
    sent = await _send_otp_email(email, code)
    result = {"ok": True, "sent": sent}
    if config.OTP_DEBUG and not sent:
        result["debug_code"] = code
    return result


@router.post("/auth/email/otp/verify")
async def otp_verify(payload: OtpVerifyRequest, request: Request) -> dict:
    email = payload.email.strip().lower()
    redis_client = _redis(request)
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis is not available")
    if await _otp_attempts(redis_client, email) >= OTP_MAX_ATTEMPTS:
        # Код сгорает: подбирать шесть цифр бесконечно нельзя.
        try:
            await redis_client.delete(f"otp:{email}")
        except Exception:
            pass
        raise HTTPException(
            status_code=429, detail="Слишком много попыток. Запросите новый код."
        )
    try:
        expected = await redis_client.get(f"otp:{email}")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis error: {exc}") from exc
    expected_code = expected.decode() if isinstance(expected, bytes) else expected
    if not expected_code or not secrets.compare_digest(str(expected_code), payload.code.strip()):
        await _note_otp_attempt(redis_client, email)
        raise HTTPException(status_code=401, detail="Неверный код")
    try:
        await redis_client.delete(f"otp:{email}")
        await redis_client.delete(f"otp_try:{email}")
    except Exception:
        pass
    site_user = await db.get_site_user_by_email(email)
    telegram_id = int((site_user or {}).get("telegram_id") or 0)
    if not telegram_id:
        raise HTTPException(status_code=409, detail="Привяжите Telegram в профиле, чтобы входить по email")
    return {"ok": True, "token": make_session(telegram_id, config.TELEGRAM_TOKEN), "user_id": telegram_id}


# ---------------------------------------------------------------------------
# Конструктор тарифа: срок 1–12 мес, устройства 1–10
# ---------------------------------------------------------------------------

class CustomPayRequest(BaseModel):
    months: int = Field(default=1, ge=1, le=12)
    devices: int = Field(default=1, ge=1, le=10)
    promo_code: str | None = None
    method: str = "yookassa"


@router.post("/pay/custom")
async def pay_custom(payload: CustomPayRequest, request: Request, uid: int = Depends(current_user)) -> dict:
    customer = await _customer_or_404(uid)
    from plans import DEVICE_ADDONS_BY_ID, PLANS_BY_ID

    base = PLANS_BY_ID.get("month") or next(iter(PLANS_BY_ID.values()))
    monthly = float(base.get("price") or 100)
    addon_price = 0.0
    if payload.devices > 1:
        candidates = [item for item in DEVICE_ADDONS_BY_ID.values() if int(item.get("max_devices") or 0) >= payload.devices]
        if candidates:
            addon = min(candidates, key=lambda item: int(item.get("max_devices") or 0))
            addon_price = float(addon.get("price") or 0)
    price = round(monthly * payload.months + addon_price, 2)
    plan = {
        "id": f"custom{payload.months}m{payload.devices}d",
        "name": f"{payload.months} мес · {payload.devices} устр.",
        "days": payload.months * 30,
        "price": price,
        "max_devices": payload.devices,
    }
    method = (payload.method or "yookassa").lower()
    if method == "crypto":
        from app.services import yookassa_service

        invoice = await yookassa_service.create_crypto_invoice(
            price, f"Подписка {plan['name']}", telegram_id=uid, plan_id=plan["id"]
        )
        if not invoice:
            raise HTTPException(status_code=503, detail="Крипто-шлюз не настроен")
        return {"ok": True, "method": "crypto", "price": price, **invoice}

    from app.services import yookassa_service

    payment = await yookassa_service.create_payment(
        plan,
        uid,
        promo_code=payload.promo_code,
        receipt_email=(customer.get("email") or None),
    )
    try:
        await db.add_payment(uid, customer.get("username"), payment["id"], plan["id"], f"{price:.2f}")
    except Exception:
        pass
    return {"ok": True, "method": "yookassa", "price": price, **payment}


class UpgradeDevicesRequest(BaseModel):
    devices: int = Field(default=2, ge=2, le=10)
    method: str = "yookassa"


@router.post("/subscription/upgrade-devices")
async def upgrade_devices(
    payload: UpgradeDevicesRequest,
    request: Request,
    uid: int = Depends(current_user),
) -> dict:
    """Апгрейд количества устройств: addon-план с days=0, срок не меняется."""
    customer = await _customer_or_404(uid)
    from plans import DEVICE_ADDONS_BY_ID

    current_plan = await _plan_for(customer)
    current_max = int(current_plan.get("max_devices") or 1)
    if payload.devices <= current_max:
        raise HTTPException(status_code=409, detail="На текущем тарифе уже не меньше устройств")

    candidates = [
        item for item in DEVICE_ADDONS_BY_ID.values()
        if int(item.get("max_devices") or 0) >= payload.devices
    ]
    if not candidates:
        raise HTTPException(status_code=422, detail="Максимум 10 устройств")
    addon = min(candidates, key=lambda item: int(item.get("max_devices") or 0))
    price = float(addon.get("price") or 0)
    plan = {
        "id": addon["id"],
        "name": f"{addon.get('name') or addon['id']}",
        "days": 0,
        "price": price,
        "max_devices": int(addon.get("max_devices") or payload.devices),
    }
    method = (payload.method or "yookassa").lower()
    if method == "crypto":
        from app.services import yookassa_service

        invoice = await yookassa_service.create_crypto_invoice(
            price, f"Апгрейд устройств {plan['name']}", telegram_id=uid, plan_id=plan["id"]
        )
        if not invoice:
            raise HTTPException(status_code=503, detail="Крипто-шлюз не настроен")
        return {"ok": True, "method": "crypto", "price": price, "plan": plan, **invoice}

    from app.services import yookassa_service

    payment = await yookassa_service.create_payment(
        plan,
        uid,
        receipt_email=(customer.get("email") or None),
    )
    try:
        await db.add_payment(uid, customer.get("username"), payment["id"], plan["id"], f"{price:.2f}")
    except Exception:
        pass
    await push_event(_redis(request), "info", f"Апгрейд устройств до {plan['max_devices']} tg {uid}")
    return {"ok": True, "method": "yookassa", "price": price, "plan": plan, **payment}


# ---------------------------------------------------------------------------
# Web Push: аварийная доставка конфигов
# ---------------------------------------------------------------------------

class PushSubscribeRequest(BaseModel):
    endpoint: str = Field(min_length=20, max_length=4096)
    p256dh: str = Field(min_length=16, max_length=512)
    auth: str = Field(min_length=8, max_length=128)


@router.get("/push/vapid-public-key")
async def push_vapid_key():
    public_key = config.VAPID_PUBLIC_KEY.strip()
    return {"enabled": bool(public_key and config.VAPID_PRIVATE_KEY.strip()), "public_key": public_key}


@router.post("/push/subscribe")
async def push_subscribe(payload: PushSubscribeRequest, uid: int = Depends(current_user)):
    endpoint = payload.endpoint.strip()
    if not endpoint.startswith("https://"):
        raise HTTPException(status_code=400, detail="Push endpoint must be HTTPS")
    try:
        await db.save_push_subscription(uid, endpoint, payload.p256dh.strip(), payload.auth.strip())
    except Exception as exc:
        log.warning("push subscribe failed: %s", exc)
        raise HTTPException(status_code=503, detail="Не удалось сохранить подписку") from exc
    return {"ok": True, "subscribed": True}


# ---------------------------------------------------------------------------
# Обратная связь Mini App
# ---------------------------------------------------------------------------

class FeedbackRequest(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


def _fmt_ts(ts: int) -> str:
    return time.strftime("%d.%m %H:%M UTC", time.gmtime(ts)) if ts else "—"


@router.post("/feedback")
async def submit_feedback(
    payload: FeedbackRequest,
    request: Request,
    uid: int = Depends(current_user),
) -> dict:
    """Оценка 1–5. Ниже 4 — админам уходит диагностическая карточка."""
    customer = await db.get_customer(uid) or {}
    plan = await _plan_for(customer) if customer else {}
    platform = detect_platform(request.headers.get("user-agent"))

    devices = 0
    limiter = getattr(request.app.state, "device_limiter", None)
    if limiter is not None:
        try:
            devices = await limiter.get_device_count(uid)
        except Exception:
            devices = 0

    redis_client = _redis(request)
    last_sub: dict = {}
    if redis_client is not None:
        try:
            raw = await redis_client.get(f"sub:last:{uid}")
            if raw:
                last_sub = json.loads(raw) if isinstance(raw, str) else json.loads(raw.decode("utf-8"))
        except Exception:
            last_sub = {}

    record = {
        "ts": int(time.time()),
        "telegram_id": uid,
        "rating": payload.rating,
        "comment": payload.comment.strip()[:1000],
        "platform": platform,
    }
    if redis_client is not None:
        try:
            pipe = redis_client.pipeline()
            pipe.lpush("feedback:recent", json.dumps(record, ensure_ascii=False))
            pipe.ltrim("feedback:recent", 0, 199)
            await pipe.execute()
        except Exception as exc:
            log.debug("feedback: redis недоступен: %s", exc)

    await push_event(
        redis_client,
        "info",
        f"Оценка Mini App {payload.rating}/5 от {uid}",
        rating=payload.rating,
        platform=platform,
    )

    if payload.rating < 4:
        notifier = getattr(request.app.state, "tg_notifier", None)
        if notifier is not None:
            plan_name = str(plan.get("name") or customer.get("plan_id") or "—")
            sub_ts = int(last_sub.get("ts") or 0)
            sub_platform = str(last_sub.get("platform") or "—")
            card = "\n".join([
                "<b>Низкая оценка Mini App</b>",
                f"Оценка: <b>{payload.rating}/5</b>",
                f"Пользователь: <code>{uid}</code>",
                f"Тариф: {html.escape(plan_name)}",
                f"Платформа: {html.escape(platform or '—')}",
                f"Устройств активно: {devices}",
                f"Последний запрос подписки: {_fmt_ts(sub_ts)} ({html.escape(sub_platform)})",
                f"Комментарий: {html.escape(payload.comment.strip() or '—')}",
            ])
            try:
                await notifier.send_message(card)
            except Exception as exc:
                log.warning("feedback: не удалось отправить карточку админам: %s", exc)

    return {"ok": True, "rating": payload.rating}
