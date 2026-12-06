"""Трекер устройств по подписке (Redis Sorted Set, окно 24 часа)."""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Mapping

import redis.asyncio as redis

from app.core import config
from app.services.tg_notifier import TelegramNotifier

log = logging.getLogger(__name__)

DEVICE_WINDOW_SECONDS = 24 * 60 * 60
WARN_COOLDOWN_SECONDS = 12 * 60 * 60


def _ip_subnet(ip: str | None) -> str:
    """IPv4 -> /24, IPv6 -> /64 (первый 4 группы)."""
    if not ip:
        return ""
    ip = ip.strip()
    if ":" in ip:  # IPv6
        groups = ip.split(":")
        return ":".join(groups[:4])
    parts = ip.split(".")
    if len(parts) == 4:
        return ".".join(parts[:3])
    return ip


class DeviceLimiter:
    """Считает уникальные устройства пользователя за последние 24 часа."""

    def __init__(
        self,
        redis_client: redis.Redis,
        tg_notifier: TelegramNotifier | None = None,
        *,
        strict: bool | None = None,
    ) -> None:
        self.redis = redis_client
        self.tg_notifier = tg_notifier
        self.strict = bool(config.STRICT_DEVICE_LIMIT) if strict is None else bool(strict)

    # ---------- идентификация ----------

    async def get_device_id(
        self,
        uid: int,
        headers: Mapping[str, str],
        client_ip: str | None,
    ) -> str:
        """x-hwid приоритетно, иначе SHA256(User-Agent + IP-подсеть)."""
        lower = {str(key).lower(): value for key, value in (headers or {}).items()}
        hwid = (lower.get("x-hwid") or "").strip()
        if hwid:
            return hwid
        user_agent = (lower.get("user-agent") or "").strip()
        raw = f"{user_agent}|{_ip_subnet(client_ip)}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    # ---------- учёт ----------

    async def touch_device(self, uid: int, device_id: str) -> int:
        """Отметить устройство и вернуть количество уникальных за 24ч."""
        now = time.time()
        key = f"devices:{uid}"
        pipe = self.redis.pipeline()
        pipe.zadd(key, {device_id: now})
        pipe.zremrangebyscore(key, 0, now - DEVICE_WINDOW_SECONDS)
        pipe.zcard(key)
        pipe.expire(key, DEVICE_WINDOW_SECONDS)
        results = await pipe.execute()
        return int(results[2] or 0)

    # обратная совместимость со старым именем
    async def incr_device(self, uid: int, device_id: str) -> int:
        return await self.touch_device(uid, device_id)

    async def get_device_count(self, uid: int) -> int:
        return int(await self.redis.zcard(f"devices:{uid}") or 0)

    async def is_limit_exceeded(self, uid: int, user_max_devices: int) -> bool:
        return await self.get_device_count(uid) > int(user_max_devices)

    async def reset_devices(self, uid: int) -> None:
        """Сбросить все устройства и антиспам-ключ предупреждения."""
        await self.redis.delete(f"devices:{uid}", f"device_warn:{uid}")

    # ---------- предупреждения ----------

    async def maybe_warn(self, uid: int, user_max_devices: int) -> bool:
        """Отправить предупреждение не чаще одного раза в 12 часов."""
        if self.tg_notifier is None:
            return False
        warn_key = f"device_warn:{uid}"
        if await self.redis.get(warn_key):
            return False
        sent = await self.tg_notifier.send_device_limit_warning(uid, int(user_max_devices))
        await self.redis.setex(warn_key, WARN_COOLDOWN_SECONDS, "1")
        return bool(sent)

    # ---------- единая точка проверки ----------

    async def check(
        self,
        uid: int,
        user_max_devices: int,
        headers: Mapping[str, str],
        client_ip: str | None,
    ) -> dict:
        """Учесть запрос и сказать, можно ли отдавать рабочие конфиги."""
        device_id = await self.get_device_id(uid, headers, client_ip)
        count = await self.touch_device(uid, device_id)
        exceeded = count > int(user_max_devices)
        if exceeded:
            await self.maybe_warn(uid, user_max_devices)
        return {
            "device_id": device_id,
            "count": count,
            "max_devices": int(user_max_devices),
            "exceeded": exceeded,
            "allowed": (not exceeded) or (not self.strict),
        }
