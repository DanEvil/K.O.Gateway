"""Health and Prometheus endpoints (без зависимости от aiogram)."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core import config
from app.core.security import compare_secret
from app.db.database import conn as db_conn

router = APIRouter()
log = logging.getLogger(__name__)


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
