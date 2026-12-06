"""Redis circuit breaker для внешних API (ноды, платёжный шлюз).

5 таймаутов подряд размыкают цепь на 2 минуты: пока цепь открыта, вызовы
падают сразу с CircuitOpenError, не нагружая упавший сервис.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, TypeVar

import redis.asyncio as redis

log = logging.getLogger(__name__)

T = TypeVar("T")


class CircuitOpenError(RuntimeError):
    """Цепь разомкнута: внешний сервис временно не вызываем."""


class CircuitBreaker:
    def __init__(
        self,
        redis_client: redis.Redis,
        name: str,
        *,
        failure_threshold: int = 5,
        open_seconds: int = 120,
        timeout_seconds: float = 30.0,
        failure_ttl: int = 600,
    ) -> None:
        self.redis = redis_client
        self.name = name
        self.failure_threshold = failure_threshold
        self.open_seconds = open_seconds
        self.timeout_seconds = timeout_seconds
        self.failure_ttl = failure_ttl

    @property
    def _open_key(self) -> str:
        return f"cb:open:{self.name}"

    @property
    def _fail_key(self) -> str:
        return f"cb:fail:{self.name}"

    async def is_open(self) -> bool:
        try:
            return bool(await self.redis.exists(self._open_key))
        except redis.RedisError as exc:
            log.warning("circuit %s: redis unavailable (%s), пропускаю", self.name, exc)
            return False

    async def record_success(self) -> None:
        try:
            await self.redis.delete(self._fail_key)
        except redis.RedisError:
            pass

    async def record_failure(self) -> int:
        try:
            pipe = self.redis.pipeline()
            pipe.incr(self._fail_key)
            pipe.expire(self._fail_key, self.failure_ttl)
            results = await pipe.execute()
            failures = int(results[0] or 0)
        except redis.RedisError as exc:
            log.warning("circuit %s: redis unavailable on failure (%s)", self.name, exc)
            return 0
        if failures >= self.failure_threshold:
            try:
                await self.redis.setex(self._open_key, self.open_seconds, str(int(time.time())))
                await self.redis.delete(self._fail_key)
            except redis.RedisError:
                pass
            log.warning(
                "circuit %s OPEN на %ss после %s сбоев", self.name, self.open_seconds, failures
            )
        return failures

    async def call(self, func: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        """Вызвать функцию; таймаут = сбой, открытая цепь = CircuitOpenError."""
        if await self.is_open():
            raise CircuitOpenError(f"{self.name}: circuit is open")
        try:
            result = await asyncio.wait_for(func(*args, **kwargs), timeout=self.timeout_seconds)
        except asyncio.TimeoutError:
            await self.record_failure()
            raise
        except Exception:
            # Не таймаут: ошибка самого запроса, цепь не размыкаем.
            raise
        await self.record_success()
        return result


_breakers: dict[tuple[int, str], CircuitBreaker] = {}


def get_breaker(
    redis_client: redis.Redis,
    name: str,
    **kwargs: Any,
) -> CircuitBreaker:
    key = (id(redis_client), name)
    breaker = _breakers.get(key)
    if breaker is None:
        breaker = CircuitBreaker(redis_client, name, **kwargs)
        _breakers[key] = breaker
    return breaker
