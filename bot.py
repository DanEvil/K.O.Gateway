"""Совместимый слой для старого кода, который ещё импортирует ``bot``.

aiogram и текстовый чат-бот удалены. Здесь остаются только те помощники,
которые не зависят от Telegram-апдейтов: клиент панели WDTT.
Выдача доступа/платежи переносятся в веб-пайплайн (см. app/services).
"""

from __future__ import annotations

import config
from app.db.database import get_server
from app.services.node_manager import WdttClient

bot_username = config.settings.BOT_USERNAME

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


async def grant_access(*_args, **_kwargs):
    raise RuntimeError(
        "Legacy bot grant_access removed: выдача доступа выполняется через веб-пайплайн"
    )
