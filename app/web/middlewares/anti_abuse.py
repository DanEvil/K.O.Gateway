"""Защита от перебора sub_token/connect-ссылок.

Логика: если с одного IP за 60 секунд пришло больше 10 ответов 404 на
/s/* или /connect/*, IP банится в Redis на 24 часа (403 Forbidden).
"""

from __future__ import annotations

import logging
import time

import redis.asyncio as redis
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

log = logging.getLogger(__name__)

PROTECTED_PREFIXES = ("/s/", "/connect/")
WINDOW_SECONDS = 60
MAX_404_PER_WINDOW = 10
BAN_TTL_SECONDS = 24 * 60 * 60


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    if request.client and request.client.host:
        return request.client.host
    return None


class AntiAbuseMiddleware(BaseHTTPMiddleware):
    """Redis-based brute-force guard для путей подписок."""

    def __init__(self, app, redis_client: redis.Redis | None = None) -> None:
        super().__init__(app)
        self.redis = redis_client

    async def dispatch(self, request: Request, call_next):
        if self.redis is None:
            return await call_next(request)

        path = request.url.path
        if not path.startswith(PROTECTED_PREFIXES):
            return await call_next(request)

        ip = _client_ip(request)
        if not ip:
            return await call_next(request)

        ban_key = f"banned_ip:{ip}"
        try:
            if await self.redis.exists(ban_key):
                return Response("Forbidden", status_code=403, media_type="text/plain")
        except redis.RedisError as exc:
            log.warning("anti_abuse: Redis unavailable on ban check: %s", exc)
            return await call_next(request)

        response = await call_next(request)

        if response.status_code != 404:
            return response

        now = time.time()
        window_key = f"abuse:404:{ip}"
        member = f"{now:.6f}"
        try:
            pipe = self.redis.pipeline()
            pipe.zadd(window_key, {member: now})
            pipe.zremrangebyscore(window_key, 0, now - WINDOW_SECONDS)
            pipe.zcount(window_key, now - WINDOW_SECONDS, now)
            pipe.expire(window_key, WINDOW_SECONDS * 2)
            results = await pipe.execute()
            count = int(results[2] or 0)
            if count > MAX_404_PER_WINDOW:
                await self.redis.setex(ban_key, BAN_TTL_SECONDS, "1")
                log.warning("anti_abuse: banned %s for 24h (%s 404s/%ss)", ip, count, WINDOW_SECONDS)
                return Response("Forbidden", status_code=403, media_type="text/plain")
        except redis.RedisError as exc:
            log.warning("anti_abuse: Redis unavailable on counter: %s", exc)

        return response
