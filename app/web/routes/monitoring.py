"""Health and Prometheus endpoints."""

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

import config
from app.bot.handlers import user as bot
from app.core.security import compare_secret

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "bot": bot.bot_username or "starting"}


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
