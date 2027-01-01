"""Единая точка входа: FastAPI (порт 8080) + фоновые воркеры APScheduler.

Текстовый чат-бот удалён: остались только Mini App/PWA-API, админ-API и
фоновые задачи (правила, health-check, бэкапы, Win-back).
"""

from __future__ import annotations

import base64
import html
import json
import logging
import mimetypes
import os

# Регистрируем MIME-типы для клиентских сборок, чтобы StaticFiles отдавал
# правильный Content-Type (и Android не отвергал APK как «недопустимый»).
mimetypes.add_type("application/vnd.android.package-archive", ".apk")
mimetypes.add_type("application/zip", ".zip")
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import redis.asyncio as redis
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

import bot
from app.core import config
from app.db.database import get_customer_by_subscription_token, init_db
from app.services import yookassa_service
from app.services.device_limiter import DeviceLimiter
from app.services.sub_generator import detect_platform
from app.services.subscription import ensure_customer_profiles
from app.services import vless_links
from app.services.tg_notifier import TelegramNotifier
from app.services.mrtt_supervisor import start_mrtt_supervisor, stop_mrtt_supervisor
from app.web.legacy_adapter import dispatch_aiohttp
from app.web.middlewares.anti_abuse import AntiAbuseMiddleware
from app.web.routes import api_admin, monitoring, pages
from app.web.routes import api_client
from app.web.routes import api_site
from app.web.routes import pairing
from app.web.routes import subscriptions as site_routes
from app.workers.backup_worker import BackupWorker
from app.workers.expiry_notifier import notify_expiring, weekly_report_job
from app.workers.gc_worker import gc_expired_keys
from app.workers.health_checker import HealthChecker
from app.workers.ruleset_updater import update_rulesets
from app.workers.winback_notifier import run_winback
from app.workers.autorenew_worker import run_autorenew

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "web" / "static"

redis_client = redis.from_url(config.REDIS_URL, decode_responses=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Запуск/остановка фоновых воркеров (без aiogram polling)."""
    notifier = TelegramNotifier()
    device_limiter = DeviceLimiter(redis_client, notifier)
    health_checker = HealthChecker(redis_client, notifier)
    backup_worker = BackupWorker(redis_client, notifier)

    app.state.redis = redis_client
    app.state.tg_notifier = notifier
    app.state.device_limiter = device_limiter
    app.state.health_checker = health_checker
    app.state.backup_worker = backup_worker
    yookassa_service.configure_circuit_breaker(redis_client)

    await init_db()
    # Восстановление выдач: сбросить зависшие processing и повторить
    # оплаченные, но не выданные платежи после рестарта.
    try:
        from app.services.payment_fulfillment import recover_payments

        await recover_payments()
    except Exception as exc:  # noqa: BLE001
        log.warning("payment recovery при старте не удался: %s", exc)
    await health_checker.start()
    # MRTT-сервер (обход белых списков через TURN звонков VK/MAX).
    # Супервайзер с авторестартом: при падении процесса перезапускает с
    # экспоненциальной задержкой. Не падает при ошибке — остальные каналы
    # продолжают работать. Требует NET_ADMIN для TUN-интерфейса.
    try:
        app.state.mrtt_supervisor = await start_mrtt_supervisor(redis_client)
    except Exception as exc:  # noqa: BLE001
        log.warning("mrtt: супервайзер не запущен, канал пропущен: %s", exc)
        app.state.mrtt_supervisor = None

    async def _expiry_job() -> int:
        return await notify_expiring(notifier, redis_client)

    async def _winback_job() -> int:
        return await run_winback(notifier, redis_client)

    async def _autorenew_job() -> int:
        return await run_autorenew(notifier, redis_client)

    async def _weekly_job() -> int:
        return await weekly_report_job(notifier, redis_client)

    async def _ru_sync_job() -> list[dict]:
        from app.services.ru_node_sync import sync_all

        return await sync_all()

    async def _payment_recovery_job() -> dict:
        from app.services.payment_fulfillment import recover_payments

        return await recover_payments()

    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        update_rulesets,
        "interval",
        hours=24,
        id="ruleset_updater",
        replace_existing=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        health_checker.check_all_protocols,
        "interval",
        seconds=60,
        id="protocol_health",
        replace_existing=True,
    )
    scheduler.add_job(
        health_checker.check_sub_domains,
        "interval",
        minutes=5,
        id="sub_domain_rotation",
        replace_existing=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        backup_worker.create_backup,
        "interval",
        hours=12,
        id="encrypted_backup",
        replace_existing=True,
    )
    scheduler.add_job(
        _autorenew_job,
        "interval",
        hours=1,
        id="autorenew",
        replace_existing=True,
    )
    scheduler.add_job(
        _expiry_job,
        "interval",
        minutes=30,
        id="expiry_notifier",
        replace_existing=True,
    )
    scheduler.add_job(
        _winback_job,
        CronTrigger(hour=12, minute=0),
        id="winback",
        replace_existing=True,
    )
    # Недельная сводка: воскресенье 20:00 по Москве.
    scheduler.add_job(
        _weekly_job,
        CronTrigger(day_of_week="sun", hour=20, minute=0, timezone=ZoneInfo("Europe/Moscow")),
        id="weekly_admin_report",
        replace_existing=True,
    )
    scheduler.add_job(
        gc_expired_keys,
        CronTrigger(hour=3, minute=30),
        id="gc_expired_keys",
        replace_existing=True,
    )
    scheduler.add_job(
        _ru_sync_job,
        "interval",
        minutes=max(1, int(getattr(config, "RU_NODE_SYNC_INTERVAL_MIN", 10) or 10)),
        id="ru_node_sync",
        replace_existing=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _payment_recovery_job,
        "interval",
        minutes=10,
        id="payment_recovery",
        replace_existing=True,
    )
    scheduler.start()
    app.state.scheduler = scheduler
    log.info("background workers started")

    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        await health_checker.stop()
        await stop_mrtt_supervisor()
        await notifier.close()
        await redis_client.aclose()
        log.info("background workers stopped")


_DOCS_ENABLED = bool(getattr(config, "API_DOCS_ENABLED", False))
app = FastAPI(
    title="WDTT Mini-App",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)
app.add_middleware(AntiAbuseMiddleware, redis_client=redis_client)

app.include_router(api_admin.router)
app.include_router(api_client.router)
app.include_router(api_site.router)
app.include_router(pairing.router)
app.include_router(pages.router)
app.include_router(monitoring.router)

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


async def _index_response() -> HTMLResponse | FileResponse | PlainTextResponse:
    index = STATIC_DIR / "index.html"
    if not index.is_file():
        return PlainTextResponse("WDTT Mini-App")
    html = index.read_text(encoding="utf-8")
    if "window.__brand" not in html:
        brand_script = (
            "<script>window.__brand="
            + json.dumps(config.BRAND_NAME, ensure_ascii=False)
            + ";</script>\n"
        )
        html = html.replace("</head>", brand_script + "</head>", 1)
    return HTMLResponse(html)


@app.get("/", include_in_schema=False)
async def root():
    return await _index_response()



APP_VERSION = os.getenv("KOGATEWAY_APP_VERSION", "1.0.0")
ANDROID_APK_NAME = "KOGateway-arm64-v8a.apk"
DOWNLOADS_DIR = Path(__file__).resolve().parent / "web" / "static" / "downloads"


def _android_apk_info() -> tuple[str, str]:
    """Версия и размер текущего APK для страницы скачивания."""
    path = DOWNLOADS_DIR / ANDROID_APK_NAME
    try:
        size = path.stat().st_size
    except OSError:
        return APP_VERSION, "файл ещё не загружен администратором"
    mib = size / (1024 * 1024)
    return APP_VERSION, f"{mib:.1f} МиБ"


@app.get("/download", include_in_schema=False)
async def download_page():
    brand = html.escape(config.BRAND_NAME or "K.O. Gateway")
    version, size = _android_apk_info()
    page = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{brand} — скачать</title>
<style>
:root{{color-scheme:dark}}
body{{margin:0;background:#090D16;color:#e8eaf0;font-family:-apple-system,Segoe UI,Roboto,sans-serif;padding:24px;box-sizing:border-box}}
.card{{max-width:520px;margin:0 auto 16px;background:rgba(23,26,33,.72);backdrop-filter:blur(20px);border:1px solid rgba(255,255,255,.08);border-radius:20px;padding:20px}}
h1{{font-size:22px;margin:0 0 8px}} h3{{margin:0 0 8px}} p{{color:#9aa3b2;font-size:14px;line-height:1.5}}
.meta{{color:#8b8b95;font-size:12.5px;margin:0 0 4px}}
ol,ul{{color:#9aa3b2;font-size:14px;line-height:1.65;margin:10px 0 0;padding-left:20px}}
li{{margin-bottom:6px}}
a.btn{{display:block;text-align:center;padding:13px;border-radius:12px;background:#3b82f6;color:#fff;text-decoration:none;font-weight:600;margin-top:10px}}
a.secondary{{background:#232833;border:1px solid #323947}}
</style></head><body>
<div class="card"><h1>{brand}</h1><p>Прямое скачивание приложения и инструкции — без Telegram.</p>
<p class="meta">Версия {html.escape(version)} · ARM64 · {html.escape(size)}</p>
<a class="btn" href="/download/apk" download>📱 Скачать {brand} ({html.escape(size)})</a>
<a class="btn secondary" href="/instruction">Инструкции для Android / iPhone</a></div>
<div class="card"><h3>Что нового в {html.escape(version)}</h3>
<ul>
<li><b>Прорыв белых списков:</b> связка WDTT Plus и XHTTP сама переключается на резервный канал без обрыва связи.</li>
<li><b>Стабильность:</b> подписка сразу использует основной сервер без локального автовыбора.</li>
<li><b>Split Tunneling:</b> банки (Сбер, Т-Банк, Альфа, ВТБ), Госуслуги, Ozon, Wildberries и Яндекс работают напрямую.</li>
<li><b>Подключение в 1 клик:</b> импорт подписки из Telegram Mini App и браузера.</li>
<li><b>Экономия заряда и трафика:</b> оптимизирована фоновая работа RawlineCore, добавлена блокировка рекламы.</li>
</ul>
<h3>Как обновиться без потери настроек</h3>
<ol>
<li>Нажмите кнопку «Скачать K.O. Gateway (.apk)» ниже.</li>
<li>Откройте скачанный файл и подтвердите обновление поверх текущей версии.</li>
<li>Подписки и настройки сохранятся автоматически.</li>
</ol>
<p class="meta">Если ранее стояла тестовая сборка, удалите её перед установкой релиза.</p>
<a class="btn" href="/download/apk" download>📲 Скачать {brand} (.apk)</a></div>
<div class="card"><h3>Android — 4 шага установки</h3>
<ol>
<li>Скачайте APK и разрешите установку из этого источника.</li>
<li>Войдите в VK — это обязательно: «Лаборатория аккаунтов» → «Привязать аккаунт VK».</li>
<li>Откройте приложение и добавьте ссылку подписки из кабинета.</li>
<li>Нажмите «Подключить» — профили загрузятся автоматически.</li>
</ol></div>
<div class="card"><h3>iPhone</h3><p>K.O. Gateway для iOS на движке WDTT — основной клиент: откройте ссылку подключения из кабинета, приложение добавит подписку само. Перед подключением обязательно войдите в VK: <b>Settings → VK Account Auth → «Use VK account (cookie) auth» → «Log in to VK…»</b> — VK отключил анонимный вход в звонки, без этого WDTT не подключится.</p>
<a class="btn" href="/instruction">Инструкция для iPhone</a></div>
</body></html>"""
    return HTMLResponse(page)


@app.get("/miniapp", include_in_schema=False)
@app.get("/miniapp/", include_in_schema=False)
async def miniapp():
    return await _index_response()


# --- Умная подписка /s/{token} (sing-box, кэш 10 мин) ---
bot.redis_client = redis_client


def _subscription_headers(
    brand: str,
    expires_at: int,
    *,
    announce: str = "",
    site_url: str = "",
) -> dict[str, str]:
    # Subscription clients show this header as the profile name. It must be
    # plain UTF-8: a bare base64 string is displayed literally as a "key".
    headers = {
        "Profile-Title": brand or "K.O. Gateway",
        "Profile-Update-Interval": "6",
        "Subscription-Userinfo": f"upload=0; download=0; total=0; expire={int(expires_at or 0)}",
        "Cache-Control": "no-store",
    }
    if site_url:
        # The info card renders this as the "portal" button: one tap to the
        # site, where the subscription is renewed.
        headers["Profile-Web-Page-Url"] = site_url
    if announce:
        # HTTP headers are latin-1, so the Russian block travels as base64url
        # (the client's `base64:` form) and a bare value would arrive as mojibake.
        headers["Announce"] = "base64:" + base64.urlsafe_b64encode(
            announce.encode("utf-8")
        ).decode("ascii").rstrip("=")
    return headers


def _subscription_expiry_text(expires_at: int) -> str:
    """Subscription end date in Moscow time, empty when there is no expiry."""
    stamp = int(expires_at or 0)
    if stamp <= 0:
        return ""
    try:
        moment = datetime.fromtimestamp(stamp, ZoneInfo("Europe/Moscow"))
    except Exception:
        moment = datetime.fromtimestamp(stamp, timezone.utc)
    return moment.strftime("%d.%m.%Y")


def _subscription_announce(
    site_url: str,
    expires_at: int,
    devices_used: int,
    devices_max: int,
) -> str:
    """The "additional information" block of the subscription card.

    Three facts the customer needs without opening the site: where to renew,
    when the plan ends, and how many of the plan's devices are in use.
    """
    lines: list[str] = []
    site = (site_url or "").strip().rstrip("/")
    if site:
        lines.append(f"Продлить подписку: {site}")
    expires = _subscription_expiry_text(expires_at)
    if expires:
        lines.append(f"Подписка активна до {expires}")
    max_devices = max(0, int(devices_max or 0))
    if max_devices:
        used = max(0, min(int(devices_used or 0), 999))
        lines.append(f"Устройства: {used} из {max_devices}")
    return "\n".join(lines)


async def _subscription_device_counts(request: Request, customer: dict) -> tuple[int, int]:
    """(used, allowed) для инфоблока подписки.

    Занятые слоты — реальные привязки в панели WDTT. Скачивание подписки
    само по себе устройство не занимает, поэтому Redis-лимитер здесь не
    трогаем: иначе каждый UA/подсеть добавлял бы «устройство».
    """
    from app.services.panel_devices import (
        bound_device_count,
        has_unlimited_devices,
        panel_user_info,
    )

    if has_unlimited_devices(customer):
        return 0, 0

    plan_id = str(customer.get("plan_id") or "")
    max_devices = 3
    try:
        from plans import ALL_PLANS_BY_ID
        from app.db.database import get_plan

        plan = await get_plan(plan_id) or ALL_PLANS_BY_ID.get(plan_id) or {}
        max_devices = int(plan.get("max_devices") or max_devices)
    except Exception:
        log.debug("plan lookup failed for %s", plan_id, exc_info=True)

    info = await panel_user_info(customer)
    used = bound_device_count(info)
    return used, max_devices


def _wdtt_link_header(link: str) -> str:
    """`wdtt://` link as base64url without padding.

    HTTP headers are latin-1, and the panel fragment can be a Cyrillic node
    name, so the raw URI does not survive. The iOS extension decodes it back
    to the exact panel string before handing it to the Go engine.
    """
    return base64.urlsafe_b64encode(link.encode("utf-8")).decode("ascii").rstrip("=")


@app.get("/s/{token}", include_in_schema=False)
async def smart_subscription(token: str, request: Request):
    requested = (request.query_params.get("platform") or "").lower()
    platform = requested if requested in ("android", "ios", "windows") else detect_platform(
        request.headers.get("user-agent")
    )
    cache = getattr(bot, "redis_client", None)
    customer = await get_customer_by_subscription_token(token)
    if not customer:
        raise HTTPException(status_code=404, detail="Subscription not found")
    customer = await ensure_customer_profiles(customer)

    devices_used, devices_max = await _subscription_device_counts(request, customer)
    announce_text = _subscription_announce(
        config.SITE_URL, int(customer.get("expires_at") or 0), devices_used, devices_max
    )

    user_agent = request.headers.get("user-agent")
    if vless_links.wants_vless_links(user_agent, request.query_params.get("format")):
        uuid_value = await vless_links.ensure_user_uuid(int(customer.get("telegram_id") or 0))
        extra_links: list[str] = []
        if request.query_params.get("format") == "vless":
            socks_uri = vless_links.build_socks_uri()
            if socks_uri:
                extra_links.append(socks_uri)
        body = vless_links.build_subscription(uuid_value, extra_links=extra_links)
        if body:
            return PlainTextResponse(
                body,
                headers=_subscription_headers(
                    config.BRAND_NAME,
                    customer.get("expires_at", 0),
                    announce=announce_text,
                    site_url=config.SITE_URL,
                ),
            )

    from app.services.sub_generator import SubGenerator
    from app.services.geo_balancer import client_ip_from_request

    meta: dict = {}
    body = await SubGenerator(cache).generate(
        token,
        request.headers.get("user-agent"),
        customer,
        client_ip=client_ip_from_request(request),
        platform_override=platform,
        meta=meta,
    )
    headers = _subscription_headers(
        config.BRAND_NAME,
        customer.get("expires_at", 0),
        announce=announce_text,
        site_url=config.SITE_URL,
    )
    if platform == "android":
        # Приложения, которые не работают под VPN (банки, Ozon, WB, MAX,
        # Госуслуги), клиент выводит из туннеля: Happ/Incy per-app-proxy.
        from app.services import sub_generator as _sub_generator

        headers["per-app-proxy-mode"] = "bypass"
        headers["per-app-proxy-list"] = ",".join(
            _sub_generator.android_vpn_bypass_packages(config)
        )
    wdtt_link = str(meta.get("wdtt_link") or "").strip()
    if wdtt_link.startswith("wdtt://"):
        headers["X-WDTT-Link"] = _wdtt_link_header(wdtt_link)
    return Response(
        body,
        media_type="application/json",
        headers=headers,
    )


@app.get("/happ/{token}", include_in_schema=False)
async def happ_subscription(token: str, request: Request):
    """Happ: JSON-массив Xray-профилей (XDRIVE первым + включённые VLESS).

    Тот же токен customer, что у /s/{token}. Первый элемент — полный
    Xray-конфиг XDRIVE (VLESS + S3) без изменений; далее идут остальные
    включённые VLESS-профили с личным UUID и своими remarks. Секреты
    (ключи бакета) есть только в XDRIVE и не логируются/не отдаются
    заголовками.
    """
    customer = await get_customer_by_subscription_token(token)
    if not customer:
        raise HTTPException(status_code=404, detail="Subscription not found")
    customer = await ensure_customer_profiles(customer)
    personal_uuid = str(customer.get("vless_uuid") or "").strip()
    if not personal_uuid:
        try:
            personal_uuid = (
                await vless_links.ensure_user_uuid(int(customer.get("telegram_id") or 0))
                or ""
            ).strip()
        except Exception:  # noqa: BLE001 - DB/node hiccup must not break Happ
            log.warning("cannot resolve personal UUID for Happ subscription", exc_info=True)
    from app.services.happ_subscription import build_happ_subscription

    payload = build_happ_subscription(config, personal_uuid=personal_uuid)
    if not payload:
        raise HTTPException(status_code=503, detail="XDRIVE is not configured")

    devices_used, devices_max = await _subscription_device_counts(request, customer)
    announce_text = _subscription_announce(
        config.SITE_URL, int(customer.get("expires_at") or 0), devices_used, devices_max
    )
    headers = _subscription_headers(
        config.BRAND_NAME,
        customer.get("expires_at", 0),
        announce=announce_text,
        site_url=config.SITE_URL,
    )
    from app.services import sub_generator as _sub_generator

    # Android Happ also honors per-app-proxy headers: keep Ozon/WB/MAX/banks
    # out of the VPN interface instead of relying on the routing table alone.
    headers["per-app-proxy-mode"] = "bypass"
    headers["per-app-proxy-list"] = ",".join(
        _sub_generator.android_vpn_bypass_packages(config)
    )
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return Response(body, media_type="application/json", headers=headers)


@app.get("/vless-sub", include_in_schema=False)
async def vless_sub_legacy(request: Request):
    """Legacy base64 vless:// subscription: /vless-sub?u=<uuid>."""
    uuid_value = (
        request.query_params.get("u")
        or request.query_params.get("uuid")
        or config.VLESS_UUID
        or ""
    ).strip()
    body = vless_links.build_subscription(uuid_value) if uuid_value else ""
    if not body:
        raise HTTPException(status_code=404, detail="vless is not configured")
    return PlainTextResponse(
        body,
        headers={
            "Content-Disposition": "attachment; filename=sub.txt",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        },
    )


# --- Legacy aiohttp-сайт/подписки внутри единого FastAPI (порт 8080) ---
LEGACY_APP = site_routes.make_app()


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def legacy_dispatch(request: Request):
    return await dispatch_aiohttp(LEGACY_APP, request)
