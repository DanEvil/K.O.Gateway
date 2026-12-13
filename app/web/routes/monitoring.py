"""Health, status page and Prometheus endpoints (без зависимости от aiogram)."""

import html
import logging
import os
import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from app.core import config
from app.core.security import compare_secret
from app.db.database import conn as db_conn

router = APIRouter()
log = logging.getLogger(__name__)

STARTED_AT = time.time()


def _uptime_text(seconds: int) -> str:
    days, rest = divmod(max(0, seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} д {hours} ч"
    if hours:
        return f"{hours} ч {minutes} мин"
    return f"{minutes} мин"


def _client_version() -> tuple[str, int]:
    """Версия APK из downloads/version.json; пусто, если файла нет."""
    try:
        from app.web.routes import api_miniapp

        manifest = api_miniapp._version_manifest()
        version = str(manifest.get("latest_version") or "").strip()
        build = int(manifest.get("apk_version_code") or 0)
        return version, build
    except Exception as exc:  # noqa: BLE001 — статус не должен падать из-за манифеста
        log.warning("status: version manifest unavailable: %s", exc)
        return "", 0


@router.get("/health")
async def health() -> JSONResponse:
    """Живость процесса и доступ к БД: 200 — ok, 503 — база недоступна."""
    payload: dict[str, str] = {"status": "ok", "brand": config.BRAND_NAME, "database": "ok"}
    status_code = 200
    try:
        async with db_conn() as connection:
            await connection.execute("SELECT 1")
    except Exception as exc:  # noqa: BLE001 — health всегда отвечает
        log.warning("health: database check failed: %s", exc)
        payload = {"status": "degraded", "brand": config.BRAND_NAME, "database": "error"}
        status_code = 503
    return JSONResponse(content=payload, status_code=status_code)


@router.get("/status", response_class=HTMLResponse, include_in_schema=False)
async def status_page() -> HTMLResponse:
    """Публичная страница состояния: снимает половину обращений «а у вас работает?»."""
    db_ok = True
    db_note = "отвечает"
    try:
        async with db_conn() as connection:
            await connection.execute("SELECT 1")
    except Exception as exc:  # noqa: BLE001
        db_ok = False
        db_note = "недоступна"
        log.warning("status page: database check failed: %s", exc)

    version, build = _client_version()
    sub_domain = (config.get_active_sub_domain() or "").strip() if hasattr(config, "get_active_sub_domain") else ""
    site = (config.SITE_URL or "").strip().rstrip("/")
    uptime = _uptime_text(int(time.time() - STARTED_AT))
    rows = [
        ("Сервис", "работает", db_ok),
        ("База данных", db_note, db_ok),
        ("Клиент", f"{html.escape(version)} (build {build})" if version else "не опубликован", bool(version)),
        ("Домен подписки", html.escape(sub_domain) if sub_domain else "—", bool(sub_domain)),
        ("Сайт", html.escape(site) if site else "—", bool(site)),
        ("Аптайм процесса", uptime, True),
    ]
    body = "".join(
        f"<tr><td>{html.escape(name)}</td>"
        f"<td class=\"{'ok' if ok else 'bad'}\">{value}</td></tr>"
        for name, value, ok in rows
    )
    page = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#090D16">
<title>K.O. Gateway — статус</title>
<style>
:root{{color-scheme:dark}}
body{{margin:0;padding:28px 18px;background:#090D16;color:#f5f5f7;
font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif}}
h1{{font-size:20px;margin:0 0 6px}}
p.sub{{margin:0 0 18px;color:#8b8b95;font-size:13px}}
table{{width:100%;max-width:560px;border-collapse:collapse;background:rgba(255,255,255,.04);
border:1px solid rgba(255,255,255,.07);border-radius:14px;overflow:hidden}}
td{{padding:12px 14px;border-bottom:1px solid rgba(255,255,255,.05);font-size:14px}}
tr:last-child td{{border-bottom:0}}
td:first-child{{color:#8b8b95;width:45%}}
.ok{{color:#4ade80}} .bad{{color:#ff7a84}}
a{{color:#ff7a84}}
</style></head><body>
<h1>K.O. Gateway — статус</h1>
<p class="sub">Обновляется при каждом открытии страницы. Информация о сбоях — в боте.</p>
<table>{body}</table>
<p class="sub" style="margin-top:16px">Проверка API: <a href="/health">/health</a></p>
</body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


if config.METRICS_ENABLED:
    @router.get("/metrics", response_class=PlainTextResponse)
    async def metrics(request: Request) -> PlainTextResponse:
        from metrics import render

        remote = request.client.host if request.client else ""
        authorization = request.headers.get("Authorization", "")
        if config.METRICS_TOKEN:
            allowed = compare_secret(f"Bearer {config.METRICS_TOKEN}", authorization)
        else:
            allowed = remote in {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}
        if not allowed:
            return PlainTextResponse("forbidden\n", status_code=403)
        return PlainTextResponse(render(), media_type="text/plain; version=0.0.4")
