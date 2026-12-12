"""Пул VK-аккаунтов для WDTT: балансировка, карантин, кэш релеев.

Зачем: панель WDTT создаёт VK-звонок (``vk_hash``) только через живой
VK-аккаунт. Один аккаунт выдерживает ограниченное число звонков и ловит
флуд-контроль при перегрузке, поэтому бот распределяет вызовы по пулу
``vk_tokens``: наименее загруженный аккаунт первым, ошибка VK отправляет
аккаунт в карантин на 30 минут, следующий звонок уходит на резерв.

Кэш релея (``wdtt:relay:{token_id}``) хранит параметры последнего рабочего
подключения 2 часа — подписка пересобирается каждые 10 минут, и незачем
каждый раз заново расшифровывать секрет/дёргать VK API.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Awaitable, Callable

from app.db import database as db_repo

log = logging.getLogger(__name__)

RELAY_CACHE_TTL = 2 * 60 * 60
COOLDOWN_SECONDS = db_repo.VK_TOKEN_COOLDOWN_SECONDS
ALERT_THROTTLE_SECONDS = 30 * 60


def relay_cache_key(token_id: int) -> str:
    return f"wdtt:relay:{int(token_id)}"


def alert_cache_key(token_id: int) -> str:
    return f"wdtt:token-alert:{int(token_id)}"


def vk_error_code(message: str) -> int | None:
    """Вытащить ``error_code`` из ответа VK API в тексте ошибки панели."""
    match = re.search(r'"?error_code"?\s*[:=]\s*(\d+)', str(message or ""))
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


class WDTTTokenManager:
    """Асинхронный менеджер пула VK-токенов.

    Параметры:
    * ``redis_client`` — любой клиент с async get/set/delete (может быть None);
    * ``notifier`` — объект с ``send_message(text)`` (TelegramNotifier);
    * ``cooldown_seconds`` — пауза токена после ошибки VK.
    """

    def __init__(
        self,
        redis_client: Any = None,
        notifier: Any = None,
        cooldown_seconds: int = COOLDOWN_SECONDS,
    ) -> None:
        self.redis = redis_client
        self.notifier = notifier
        self.cooldown_seconds = int(cooldown_seconds)

    # ---------- чтение пула ----------

    async def list_tokens(self, active_only: bool = False) -> list[dict]:
        return await db_repo.list_vk_tokens(active_only=active_only)

    async def add_tokens(self, items: list[dict], default_max_users: int | None = None) -> list[dict]:
        saved = await db_repo.add_vk_tokens(items, default_max_users=default_max_users)
        for token in saved:
            await self.invalidate(token["id"])
        return saved

    async def reset(self, token_id: int) -> None:
        await db_repo.reset_vk_token(token_id)
        await self.invalidate(token_id)
        log.info("VK-токен #%s выведен из карантина", token_id)

    async def remove(self, token_id: int) -> None:
        await db_repo.deactivate_vk_token(token_id)
        await self.invalidate(token_id)
        log.info("VK-токен #%s снят с выдачи", token_id)

    async def capacity(self) -> dict:
        return await db_repo.vk_token_capacity()

    async def has_available(self) -> bool:
        """Есть ли токен со свободным слотом прямо сейчас (без резервирования)."""
        capacity = await self.capacity()
        return capacity["ready"] > 0 and capacity["assigned"] < capacity["capacity"]

    # ---------- балансировка ----------

    async def acquire(self, exclude_ids: tuple[int, ...] = ()) -> dict | None:
        """Занять слот у наименее загруженного токена или None."""
        token = await db_repo.acquire_vk_token(exclude_ids=exclude_ids)
        if token:
            await self.cache_relay(token)
        return token

    async def release(self, token_id: int) -> None:
        await db_repo.release_vk_token(token_id)

    async def report_error(
        self,
        token_id: int,
        message: str,
        *,
        notify: bool = True,
    ) -> None:
        """Ошибка VK: +1 к error_count, карантин и алерт админам.

        ``error_code`` 5/7 — сессия разлогинилась: аккаунт выводится из пула
        до замены токена, клиенты сразу уходят на следующий здоровый аккаунт.
        """
        code = vk_error_code(message)
        if code in db_repo.VK_REAUTH_CODES:
            token = await db_repo.get_vk_token(token_id)
            await db_repo.mark_vk_token_reauth(token_id, code, message)
            await self.release(token_id)
            await self.invalidate(token_id)
            log.warning(
                "VK-аккаунт #%s разлогинился (error_code: %s), нужен новый токен",
                token_id, code,
            )
            if notify and await self._alert_once(token_id):
                name = str((token or {}).get("label") or f"#{token_id}")
                await self._notify_admins(
                    f"⚠️ Аккаунт VK «{name}» разлогинился (error_code: {code}). "
                    "Обновите токен в панели VK Creator"
                )
            return
        await db_repo.quarantine_vk_token(
            token_id, message, cooldown_seconds=self.cooldown_seconds
        )
        await self.invalidate(token_id)
        log.warning("VK-токен #%s в карантине %s c: %s", token_id, self.cooldown_seconds, message)
        if notify and await self._alert_once(token_id):
            await self._notify_admins(
                f"⚠️ VK-аккаунт #{token_id} отправлен в карантин на "
                f"{self.cooldown_seconds // 60} мин: {message[:300]}"
            )

    async def _notify_admins(self, text: str) -> None:
        if self.notifier is None:
            return
        try:
            await self.notifier.send_message(text)
        except Exception:
            log.warning("VK pool: алерт админам не отправлен", exc_info=True)

    async def _alert_once(self, token_id: int) -> bool:
        """True, если алерт по токену можно отправить (не чаще раза в 30 мин)."""
        if self.redis is None:
            return True
        try:
            created = await self.redis.set(
                alert_cache_key(token_id), "1", ex=ALERT_THROTTLE_SECONDS, nx=True
            )
            return bool(created)
        except Exception:
            return True

    # ---------- кэш релеев (Redis, 2 часа) ----------

    async def cache_relay(self, token: dict, ttl: int = RELAY_CACHE_TTL) -> None:
        """Положить параметры релея в Redis под ``wdtt:relay:{token_id}``."""
        if self.redis is None or not token:
            return
        payload = {
            "token_id": int(token["id"]),
            "label": str(token.get("label") or ""),
            "auth_kind": str(token.get("auth_kind") or "cookies"),
            "credential": str(token.get("access_token") or ""),
            "cached_at": int(time.time()),
        }
        try:
            await self.redis.set(
                relay_cache_key(token["id"]),
                json.dumps(payload, ensure_ascii=False),
                ex=max(60, int(ttl)),
            )
        except Exception:
            log.debug("VK pool: кэш релея #%s не записан", token.get("id"), exc_info=True)

    async def get_cached_relay(self, token_id: int) -> dict | None:
        if self.redis is None:
            return None
        try:
            raw = await self.redis.get(relay_cache_key(token_id))
        except Exception:
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except (TypeError, ValueError):
            return None

    async def invalidate(self, token_id: int) -> None:
        if self.redis is None:
            return
        try:
            await self.redis.delete(relay_cache_key(token_id))
        except Exception:
            log.debug("VK pool: кэш релея #%s не удалён", token_id, exc_info=True)

    # ---------- создание vk_hash через панель ----------

    async def issue_vk_hash(
        self,
        client: Any,
        password: str,
        *,
        server_id: int = 0,
        attempts: int = 3,
        cookies_lock: Any = None,
        recorder: Callable[[int, int, str, str], Awaitable[None]] | None = None,
        excluded: tuple[int, ...] = (),
    ) -> str | None:
        """Создать один vk_hash, перебирая токены пула при ошибках.

        Токены ``auth_kind='token'`` панель принять не может (ей нужны cookies),
        поэтому такие записи пропускаются без карантина: они предназначены для
        прямого VK API. Возвращает выданный хеш или None, если пул пуст/упал.
        """
        record = recorder or db_repo.record_vk_issued
        skip = set(int(x) for x in excluded)
        for _ in range(max(1, int(attempts))):
            token = await self.acquire(exclude_ids=tuple(skip))
            if not token:
                return None
            token_id = int(token["id"])
            if str(token.get("auth_kind") or "cookies") != "cookies":
                skip.add(token_id)
                await self.release(token_id)
                continue
            try:
                if cookies_lock is not None:
                    async with cookies_lock:
                        await client.set_vk_cookies(str(token.get("access_token") or ""))
                        vk_hash = await client.create_vk_call(password)
                else:
                    await client.set_vk_cookies(str(token.get("access_token") or ""))
                    vk_hash = await client.create_vk_call(password)
                for piece in client._clean_hash_pieces(vk_hash):
                    await record(int(server_id or 0), token_id, password, piece)
                await self.cache_relay(token)
                return str(vk_hash)
            except Exception as exc:
                skip.add(token_id)
                await self.release(token_id)
                await self.report_error(token_id, str(exc))
                log.warning(
                    "VK-вызов через токен #%s (%s) не удался, пробуем резерв: %s",
                    token_id, token.get("label") or "", exc,
                )
        return None


def get_token_manager(redis_client: Any = None, notifier: Any = None) -> WDTTTokenManager:
    """Менеджер с алертами через TelegramNotifier, если notifier не передан."""
    if notifier is None:
        try:
            from app.services.tg_notifier import TelegramNotifier

            notifier = TelegramNotifier()
        except Exception:
            notifier = None
    return WDTTTokenManager(redis_client=redis_client, notifier=notifier)
