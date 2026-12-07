"""Совместимый слой для старого кода, который ещё импортирует ``bot``.

aiogram и текстовый чат-бот удалены. Здесь остаются только те помощники,
которые не зависят от Telegram-апдейтов: клиент панели WDTT.
Выдача доступа/платежи переносятся в веб-пайплайн (см. app/services).
"""

from __future__ import annotations

import config
from app.db.database import get_server
from app.services import vless_server
from app.services import vless_links
from app.services.node_manager import WdttClient

bot_username = config.settings.BOT_USERNAME


# ---------------------------------------------------------------------------
# VLESS helpers (legacy call sites in api_v1/site keep importing them here)
# ---------------------------------------------------------------------------


async def _ensure_vless_user(telegram_id: int) -> str | None:
    return await vless_links.ensure_user_uuid(int(telegram_id))


def _build_vless_url(remark: str | None = None, vless_uuid: str | None = None) -> str | None:
    return vless_links.build_reality_link(vless_uuid=vless_uuid, remark=remark)


def _build_vless_xhttp_url(
    remark: str | None = None,
    vless_uuid: str | None = None,
    path: str | None = None,
) -> str | None:
    return vless_links.build_xhttp_link(vless_uuid=vless_uuid, remark=remark, path=path)


def _build_vless_reality_xhttp_url(
    remark: str | None = None, vless_uuid: str | None = None
) -> str | None:
    return vless_links.build_reality_xhttp_link(vless_uuid=vless_uuid, remark=remark)


def get_vless_only_links() -> dict[str, str | None]:
    return {"vless": vless_links.build_reality_link()}

# Redis-клиент выставляется из app.main (для /s/{token} и фоновых задач).
redis_client = None


async def get_client(server_id: int | None) -> WdttClient:
    """Вернуть клиент панели WDTT по id сервера из БД."""
    if not server_id:
        raise RuntimeError("server_id is required")
    server = await get_server(int(server_id))
    if not server:
        raise RuntimeError(f"WDTT server {server_id} not found")
    breaker = None
    cache = globals().get("redis_client")
    if cache is not None:
        from app.core.circuit_breaker import get_breaker

        breaker = get_breaker(cache, f"wdtt:{server_id}")
    return WdttClient(
        base_url=server["base_url"],
        username=server["username"],
        password=server["password"],
        verify_ssl=bool(server.get("verify_ssl")),
        breaker=breaker,
    )


async def links_json(client, password: str, sub_id: str | None = None) -> dict[str, str]:
    """Ссылки платформ для пользователя (обёртка над панелью WDTT)."""
    if client is None or not password:
        return {}
    try:
        links = await client.platform_links(password)
    except Exception:
        links = {}
    if not links:
        link = await client.find_link(password)
        if link:
            links["universal"] = link
    return links


from app.services.payment_fulfillment import fulfill_payment  # noqa: E402,F401


# ---------------------------------------------------------------------------
# VK-хеши (звонки): выдача и добивка до VK_HASHES_PER_USER
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402
import logging  # noqa: E402

_log = logging.getLogger(__name__)

# Панель хранит cookies только одного VK-профиля (vk_cookies, id=1). Смена
# cookies и создание вызова обязаны быть атомарными: иначе параллельная выдача
# перетрёт cookies, и хеш будет выдан не тому VK-аккаунту, который посчитан.
_vk_cookies_lock = asyncio.Lock()
_vk_no_accounts_notified = False


async def _notify_admin(text: str) -> None:
    """Служебное сообщение админам через TelegramNotifier (best-effort)."""
    try:
        from app.services.tg_notifier import TelegramNotifier

        notifier = TelegramNotifier()
        try:
            await notifier.send_message(text)
        finally:
            await notifier.close()
    except Exception:
        _log.warning("admin notify failed", exc_info=True)


async def _notify_no_vk_accounts_once() -> None:
    """Один раз за процесс сообщает админу, что VK-аккаунты не заданы."""
    global _vk_no_accounts_notified
    if _vk_no_accounts_notified:
        return
    _vk_no_accounts_notified = True
    await _notify_admin(
        "⚠️ VK-аккаунты не заданы — VK-хеши (звонки) клиентам не создаются. "
        "Добавьте профиль VK-аккаунта с cookies."
    )


async def _pick_vk_account(server_id: int | None) -> dict | None:
    """VK-аккаунт с наименьшим числом выданных хешей (по серверу, при равенстве — всего)."""
    from app.db.database import list_vk_accounts, vk_issued_counts

    accounts = await list_vk_accounts()
    if not accounts:
        return None
    counts_srv = await vk_issued_counts(server_id) if server_id else {}
    counts_all = await vk_issued_counts(None)
    return min(
        accounts,
        key=lambda a: (counts_srv.get(a["id"], 0), counts_all.get(a["id"], 0), a["id"]),
    )


async def _create_vk_hash_rotated(client, server_id: int, pwd: str) -> str | None:
    """Создаёт один VK-вызов через наименее загруженный VK-профиль.

    Перед вызовом загружает cookies этого профиля в панель (POST vk/cookies)
    и фиксирует выданный хеш в vk_issued. None при сбое.
    """
    from app.db.database import record_vk_issued

    account = await _pick_vk_account(server_id)
    if not account:
        return None
    try:
        async with _vk_cookies_lock:
            await client.set_vk_cookies(account["cookies"])
            vk_hash = await client.create_vk_call(pwd)
        for piece in client._clean_hash_pieces(vk_hash):
            await record_vk_issued(server_id, account["id"], pwd, piece)
        return vk_hash
    except Exception as e:
        _log.warning(
            "VK-вызов через аккаунт #%s (%s) не удался: %s",
            account["id"], account.get("label"), e,
        )
        return None


async def _ensure_vk_hash(client, pwd: str, server_id: int | None = None,
                          target: int | None = None) -> None:
    """Гарантирует до VK_HASHES_PER_USER (по умолчанию 4) vk_hash у пользователя.

    - если задан WDTT_VK_HASH — ничего не делает (общий хеш задаётся при создании);
    - добивает недостающие хеши до target, каждый — с наименее загруженного
      VK-аккаунта (ротация cookies в панели + запись в vk_issued);
    - панель сама ограничивает максимум в 4 звонка на профиль (vkhash.Max).

    Сбой не прерывает выдачу — в ссылках останется плейсхолдер VK_HASH.
    """
    if config.WDTT_VK_HASH:
        return
    target = target or config.VK_HASHES_PER_USER
    try:
        info = await client.get_user_info(pwd) or {}
        existing = client._clean_hash_pieces(str(info.get("vk_hash") or ""))
        missing = max(0, target - len(existing))
        if missing <= 0:
            return
        from app.db.database import list_vk_accounts

        if not await list_vk_accounts():
            await _notify_no_vk_accounts_once()

        new_hashes: list[str] = []
        for _ in range(missing):
            h = await _create_vk_hash_rotated(client, server_id or 0, pwd)
            if not h:
                break
            new_hashes.extend(client._clean_hash_pieces(h))
        if not new_hashes:
            _log.warning("VK-хеши для %s не созданы (нет рабочих VK-аккаунтов?)", pwd[:2])
            return
        info2 = await client.get_user_info(pwd) or {}
        merged_pieces = client._clean_hash_pieces(str(info2.get("vk_hash") or ""))
        if not merged_pieces:
            merged_pieces = existing + new_hashes
        merged = ",".join(merged_pieces[:target])
        await client.update_user(old_password=pwd, password="",
                                 expires_at=int(info.get("expires_at") or 0),
                                 total_gb=int(info.get("total_gb") or 0),
                                 max_devices=int(info.get("max_devices") or 1),
                                 vk_hash=merged)
    except Exception as e:
        _log.warning("VK-хеши для %s не созданы (%s) — hash останется плейсхолдером", pwd[:2], e)


async def backfill_vk_hashes(max_users: int = 200) -> dict:
    """Добивает VK-хеши до 4 всем активным клиентам, у кого их меньше."""
    from app.db.database import get_active_customers

    stats = {"checked": 0, "topped": 0, "failed": 0}
    if config.WDTT_VK_HASH:
        return stats
    customers = await get_active_customers()
    for c in customers[:max_users]:
        pwd = c.get("wdtt_password")
        if not pwd:
            continue
        server_id = c.get("server_id")
        if server_id is None:
            from server_select import pick_least_loaded_server_id

            server_id = await pick_least_loaded_server_id()
        if server_id is None:
            continue
        stats["checked"] += 1
        try:
            client = await get_client(server_id)
            info = await client.get_user_info(pwd) or {}
            existing = client._clean_hash_pieces(str(info.get("vk_hash") or ""))
            if len(existing) >= config.VK_HASHES_PER_USER:
                continue
            await _ensure_vk_hash(client, pwd, server_id=server_id)
            info2 = await client.get_user_info(pwd) or {}
            now_count = len(client._clean_hash_pieces(str(info2.get("vk_hash") or "")))
            if now_count > len(existing):
                stats["topped"] += 1
        except Exception as e:
            stats["failed"] += 1
            _log.warning("backfill: tg %s — ошибка: %s", c.get("telegram_id"), e)
    _log.info("backfill_vk_hashes завершён: %s", stats)
    return stats


async def grant_access(*_args, **_kwargs):
    raise RuntimeError(
        "Legacy bot grant_access removed: выдача доступа выполняется через веб-пайплайн"
    )
