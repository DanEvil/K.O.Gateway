"""Состояние устройств из панели WDTT (единственный источник правды).

Панель хранит реальные привязки устройств в ``device_ids`` / ``devices_bound``.
Redis-лимитер считает UA+подсеть и для слотов не используется: один телефон
с разными User-Agent иначе занимает несколько «устройств».
"""
from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger(__name__)

# Панель WDTT требует явный числовой лимит и не даёт выставить его ниже
# числа уже привязанных устройств. Для профилей с флагом unlimited_devices
# передаём заведомо высокий предел, чтобы проверки панели не блокировали
# подключение новых устройств.
UNLIMITED_DEVICES = 9999


def has_unlimited_devices(customer: dict | None) -> bool:
    return bool(isinstance(customer, dict) and customer.get("unlimited_devices"))


def device_limit_for(customer: dict | None, fallback: int | None = 3) -> int:
    if has_unlimited_devices(customer):
        return UNLIMITED_DEVICES
    try:
        return int(fallback if fallback is not None else 3)
    except (TypeError, ValueError):
        return 3


def _non_empty_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            return [text]
        value = parsed
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def bound_device_count(info: dict | None) -> int:
    """Сколько устройств реально привязано в панели."""
    if not isinstance(info, dict):
        return 0
    bound = info.get("devices_bound")
    if bound is not None and bound != "":
        try:
            return max(0, int(bound))
        except (TypeError, ValueError):
            pass
    for key in ("device_ids", "device_bindings"):
        ids = _non_empty_ids(info.get(key))
        if ids:
            return len(ids)
    return 0


async def panel_user_info(customer: dict | None) -> dict:
    """Запись пользователя из панели WDTT; при недоступности — пустой dict."""
    if not isinstance(customer, dict):
        return {}
    password = str(customer.get("wdtt_password") or "").strip()
    if not password:
        return {}
    sid = customer.get("server_id")
    if not sid:
        try:
            from server_select import pick_least_loaded_server_id

            sid = await pick_least_loaded_server_id()
        except Exception:
            log.debug("panel_user_info: server lookup failed", exc_info=True)
            return {}
    if not sid:
        return {}
    client = None
    try:
        import bot

        client = await bot.get_client(int(sid))
        return await client.get_user_info(password) or {}
    except Exception:
        log.debug("panel_user_info: panel unavailable for tg %s", customer.get("telegram_id"), exc_info=True)
        return {}
    finally:
        close = getattr(client, "close", None)
        if close:
            try:
                await close()
            except Exception:
                pass


async def clear_panel_devices(customer: dict | None) -> bool:
    """Отвязать все устройства в панели (device_ids: ""), сохранив остальные поля."""
    if not isinstance(customer, dict):
        return False
    password = str(customer.get("wdtt_password") or "").strip()
    if not password:
        return False
    sid = customer.get("server_id")
    if not sid:
        try:
            from server_select import pick_least_loaded_server_id

            sid = await pick_least_loaded_server_id()
        except Exception:
            return False
    if not sid:
        return False
    client = None
    try:
        import bot

        client = await bot.get_client(int(sid))
        info = await client.get_user_info(password)
        if info is None:
            return False
        await client.update_user(
            old_password=password,
            expires_at=int(info.get("expires_at") or customer.get("expires_at") or 0),
            total_gb=int(info.get("total_gb") or 0),
            max_devices=int(info.get("max_devices") or 3),
            vk_hash=str(info.get("vk_hash") or ""),
            device_ids="",
        )
        return True
    except Exception:
        log.warning("clear_panel_devices: не удалось сбросить привязки tg %s", customer.get("telegram_id"), exc_info=True)
        return False
    finally:
        close = getattr(client, "close", None)
        if close:
            try:
                await close()
            except Exception:
                pass
