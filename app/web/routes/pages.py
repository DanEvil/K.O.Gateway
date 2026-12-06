"""Публичные лёгкие страницы (аварийная оплата)."""

from __future__ import annotations

import html
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

log = logging.getLogger(__name__)

router = APIRouter(tags=["pages"])

SOS_PATH = Path(__file__).resolve().parent.parent / "static" / "sos.html"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
MAX_SOS_BYTES = 15 * 1024


@router.get("/sos", include_in_schema=False)
async def sos_page(token: str = Query(default="", max_length=128)) -> HTMLResponse:
    """Самодостаточная страница <15 КБ: оплата по токену и APK, без CDN."""
    template = SOS_PATH.read_text(encoding="utf-8")
    safe_token = token if _TOKEN_RE.fullmatch(token or "") else ""
    body = template.replace("__TOKEN__", html.escape(safe_token, quote=True))
    if len(body.encode("utf-8")) > MAX_SOS_BYTES:
        log.error("sos: страница превысила %s байт", MAX_SOS_BYTES)
    return HTMLResponse(
        body,
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )
