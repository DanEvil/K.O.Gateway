"""Unified FastAPI application and process lifecycle."""

import asyncio
import base64
import logging
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

import config
from app.bot.handlers import user as bot
from app.web.legacy_adapter import dispatch_aiohttp
from app.web.routes import api_miniapp, subscriptions, webhooks
from app.web.routes.monitoring import router as monitoring_router
from app.db.database import get_customer_by_subscription_token
from app.services.sub_generator import (
    build_singbox_profile,
    build_smart_subscription,
    resolve_subscription_platform,
)
from app.services.subscription import ensure_customer_profiles, get_cached_subscription_text

log = logging.getLogger(__name__)
_scheduler: AsyncIOScheduler | None = None
_polling_task: asyncio.Task | None = None
_site_routes = subscriptions.make_app()
_miniapp_routes = api_miniapp.make_webapp()
_webhook_routes = webhooks.make_webhook_app(
    config.WEBHOOK_PATH,
    bot.on_webhook_payment,
    check_ip=not config.WEBHOOK_SKIP_IP_CHECK,
)


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _legacy_app_for(request: Request):
    path = request.url.path
    if config.WEBHOOK_ENABLED and path == config.WEBHOOK_PATH:
        return _webhook_routes, path

    host = request.headers.get("host", "").split(":", 1)[0].lower()
    if path == "/miniapp" or path.startswith("/miniapp/"):
        rewritten = path[len("/miniapp"):] or "/"
        return _miniapp_routes, rewritten
    if host and host == _host(config.MINIAPP_URL):
        return _miniapp_routes, path
    return _site_routes, path


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler, _polling_task
    _scheduler = AsyncIOScheduler()
    dispatcher = await bot.initialize_bot(_scheduler)
    bot.schedule_background_jobs(_scheduler)
    _scheduler.start()
    _polling_task = asyncio.create_task(dispatcher.start_polling(bot.bot), name="telegram-polling")
    log.info("FastAPI backend started on %s:%s", config.APP_HOST, config.APP_PORT)
    try:
        yield
    finally:
        if _scheduler and _scheduler.running:
            _scheduler.shutdown(wait=False)
        if _polling_task:
            _polling_task.cancel()
            await asyncio.gather(_polling_task, return_exceptions=True)
        await bot.shutdown_bot()
        _scheduler = None
        _polling_task = None


app = FastAPI(title="WDTT Telegram Bot", lifespan=lifespan)
app.include_router(monitoring_router)
app.mount("/static", StaticFiles(directory=api_miniapp.STATIC_DIR), name="static")
app.mount(
    "/miniapp/static",
    StaticFiles(directory=api_miniapp.STATIC_DIR),
    name="miniapp-static",
)


async def subscription_text(
    token: str,
    request: Request,
    platform: str | None = None,
) -> PlainTextResponse:
    try:
        client_platform = resolve_subscription_platform(
            request.headers.get("user-agent", ""),
            platform,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    customer = await get_customer_by_subscription_token(token)
    if not customer:
        raise HTTPException(status_code=404, detail="Subscription not found")
    expires_at = int(customer.get("expires_at") or 0)
    if expires_at <= int(time.time()):
        raise HTTPException(status_code=410, detail="Subscription expired")

    # Ленивый провижининг: первый запрос подписки заводит профили VLESS/OpenFlux
    # старым клиентам (с тем же expires_at; срок и платежи не трогаем).
    try:
        customer = await ensure_customer_profiles(customer)
    except Exception:
        log.warning("lazy provisioning failed for subscription token", exc_info=True)

    singbox_ready = (
        config.VLESS_ENABLED
        and config.VLESS_SERVER
        and config.VLESS_UUID
        and config.VLESS_SECURITY.strip().lower() in ("tls", "reality")
    )

    async def load_subscription() -> str:
        if singbox_ready:
            client_uuid = config.VLESS_UUID
            if config.VLESS_PER_USER:
                panel_password = customer.get("wdtt_password")
                if not panel_password:
                    raise HTTPException(status_code=503, detail="VLESS profile is unavailable")
                client_uuid = await bot._customer_vless_uuid(panel_password) or client_uuid
            if "happ" in request.headers.get("user-agent", "").lower():
                # Happ — Xray-клиент: sing-box JSON не понимает, нужна base64-подписка из vless:// ссылок
                links = _legacy_vless_links(client_uuid)
                if links:
                    return base64.b64encode("\n".join(links).encode("utf-8")).decode("ascii")
            try:
                if config.VLESS_SECURITY.strip().lower() == "reality" or config.VLESS_XHTTP_ENABLED:
                    # Умная подписка: urltest + split-tunneling под платформу
                    return build_smart_subscription(client_platform, config.BRAND_NAME)
                return build_singbox_profile(
                    platform=client_platform,
                    server=config.VLESS_SERVER,
                    port=config.VLESS_PORT,
                    client_uuid=client_uuid or "",
                    profile_name=config.BRAND_NAME,
                )
            except ValueError as exc:
                raise HTTPException(status_code=503, detail="VLESS profile is not configured") from exc

        panel_password = customer.get("wdtt_password")
        if not panel_password:
            raise HTTPException(status_code=503, detail="Subscription is temporarily unavailable")
        client = await bot.get_client(customer.get("server_id"))
        links = await client.platform_links(panel_password)
        link = links.get(client_platform)
        if not link:
            link = await client.find_link(panel_password)
        if not link:
            raise HTTPException(status_code=503, detail="Subscription is temporarily unavailable")
        return link

    text = await get_cached_subscription_text(
        bot.redis_client,
        token,
        load_subscription,
        platform=client_platform,
    )
    title = base64.b64encode(config.BRAND_NAME.encode("utf-8")).decode("ascii")
    headers = {
        "Cache-Control": "no-store",
        "Profile-Title": title,
        "Profile-Update-Interval": "6",
        "Subscription-Userinfo": f"upload=0; download=0; total=0; expire={expires_at}",
    }
    media_type = "application/json" if singbox_ready else "text/plain"
    return PlainTextResponse(text, media_type=media_type, headers=headers)


subscription_prefix = config.SUB_PATH.rstrip("/")
subscription_path = f"{subscription_prefix}/{{token}}" if subscription_prefix else "/sub/{token}"
app.add_api_route(
    subscription_path,
    subscription_text,
    methods=["GET"],
    response_class=PlainTextResponse,
)
# Шаг 3: единый эндпоинт умной подписки /s/{token} (платформа по User-Agent / ?platform=)
app.add_api_route(
    "/s/{token}",
    subscription_text,
    methods=["GET"],
    response_class=PlainTextResponse,
)


def _legacy_vless_links(u: str) -> list[str]:
    """Список vless:// ссылок для legacy-подписок (Happ, /vless-sub): XHTTP-пути + Reality+XHTTP + Reality."""
    links: list[str] = []
    for pair in config.VLESS_XHTTP_SUB_PATHS.split(","):
        pair = pair.strip()
        if not pair:
            continue
        path, _, remark = pair.partition(":")
        link_uuid = u
        if path.strip() == "/xhttp-of" and config.VLESS_XHTTP_OF_UUID:
            link_uuid = config.VLESS_XHTTP_OF_UUID
        url = bot._build_vless_xhttp_url(remark=remark.strip() or None, vless_uuid=link_uuid or None, path=path.strip() or None)
        if url:
            links.append(url)
    reality_xhttp = bot._build_vless_reality_xhttp_url(remark="K.O. Gateway (Reality+XHTTP, все операторы)", vless_uuid=u or None)
    reality = bot._build_vless_url(remark="Reality", vless_uuid=u or None)
    if reality_xhttp:
        links.append(reality_xhttp)
    if reality:
        links.append(reality)
    return links


async def vless_sub_legacy(request: Request) -> Response:
    """GET /vless-sub?u=<uuid> — legacy base64-подписка vless:// (совместимость со старыми клиентами).

    Без параметра u используется общий VLESS_UUID. Серверы: все path:remark из
    VLESS_XHTTP_SUB_PATHS + Reality+XHTTP (если настроен) + VLESS Reality (если включен).
    """
    u = (request.query_params.get("u") or request.query_params.get("uuid") or config.VLESS_UUID or "").strip()
    links = _legacy_vless_links(u)
    if not links:
        raise HTTPException(status_code=404, detail="vless не настроен")
    payload = base64.b64encode("\n".join(links).encode("utf-8")).decode("ascii")
    return PlainTextResponse(
        payload,
        headers={
            "Content-Disposition": "attachment; filename=sub.txt",
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        },
    )


app.add_api_route("/vless-sub", vless_sub_legacy, methods=["GET"])


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-cache, must-revalidate")
    return response


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
)
async def legacy_routes(request: Request, path: str) -> Response:
    legacy_app, route_path = _legacy_app_for(request)
    return await dispatch_aiohttp(legacy_app, request, path=route_path)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    log.exception("Unhandled HTTP error for %s %s", request.method, request.url.path)
    return JSONResponse(
        {"error": "Internal server error"},
        status_code=500,
    )
