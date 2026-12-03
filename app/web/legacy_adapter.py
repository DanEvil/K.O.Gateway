"""Dispatch legacy aiohttp routes inside the unified FastAPI server."""

import asyncio
import logging
from unittest.mock import Mock

from aiohttp import web
from aiohttp.streams import StreamReader
from aiohttp.test_utils import make_mocked_request
from fastapi import Request
from starlette.responses import Response

log = logging.getLogger(__name__)


class _Protocol:
    def __init__(self) -> None:
        self._reading_paused = False

    def pause_reading(self) -> None:
        self._reading_paused = True

    def resume_reading(self, **kwargs) -> None:
        self._reading_paused = False


async def dispatch_aiohttp(
    app: web.Application,
    request: Request,
    *,
    path: str | None = None,
) -> Response:
    request_path = path or request.url.path
    if request.url.query:
        request_path = f"{request_path}?{request.url.query}"
    body = await request.body()
    if len(body) > 1024 * 1024:
        return Response("request body too large", status_code=413)

    reader = StreamReader(_Protocol(), limit=1024 * 1024, loop=asyncio.get_running_loop())
    if body:
        reader.feed_data(body)
    reader.feed_eof()
    transport = Mock()
    client = request.client
    peername = (client.host, client.port) if client else None
    transport.get_extra_info = lambda name: peername if name == "peername" else None
    legacy_request = make_mocked_request(
        request.method,
        request_path,
        headers=dict(request.headers),
        payload=reader,
        app=app,
        transport=transport,
    )
    match_info = await app.router.resolve(legacy_request)
    legacy_request._match_info = match_info

    try:
        legacy_response = await match_info.handler(legacy_request)
    except web.HTTPException as exc:
        legacy_response = exc
    except Exception:
        log.exception("Legacy route failed: %s %s", request.method, request_path)
        return Response("Internal Server Error", status_code=500)

    headers = dict(legacy_response.headers)
    headers.pop("Set-Cookie", None)
    headers.pop("set-cookie", None)
    response = Response(
        content=legacy_response.body or b"",
        status_code=legacy_response.status,
        headers=headers,
        media_type=None,
    )
    for cookie in legacy_response.cookies.values():
        response.raw_headers.append(
            (b"set-cookie", cookie.output(header="").strip().encode("latin-1"))
        )
    return response
