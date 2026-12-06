"""Лёгкий сервис сервисных уведомлений Telegram (без aiogram).

Класс работает напрямую через Bot API (httpx.AsyncClient) и используется
только для служебных сообщений: алерты админам, предупреждения о лимите
устройств, Win-back напоминания и зашифрованные бэкапы.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable

import httpx

from app.core import config

log = logging.getLogger(__name__)


def _as_chat_list(value: int | str | Iterable[int | str] | None) -> list[int | str]:
    if value is None:
        return []
    if isinstance(value, (int, str)):
        return [value]
    return [item for item in value if item is not None and str(item).strip()]


class TelegramNotifier:
    """Минималистичный клиент Bot API для сервисных уведомлений."""

    def __init__(
        self,
        token: str | None = None,
        admin_ids: Iterable[int] | None = None,
        backup_chat_id: int | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = (token if token is not None else (config.TELEGRAM_TOKEN or config.settings.TELEGRAM_BOT_TOKEN)).strip()
        self._admin_ids = sorted(admin_ids if admin_ids is not None else config.ADMIN_IDS)
        self._backup_chat_id = backup_chat_id if backup_chat_id is not None else config.BACKUP_CHAT_ID
        base_url = f"https://api.telegram.org/bot{self._token}" if self._token else "https://api.telegram.org"
        self._client = httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(timeout))

    @property
    def enabled(self) -> bool:
        return bool(self._token)

    async def _call(self, method: str, data: dict | None = None, files: dict | None = None) -> bool:
        if not self.enabled:
            log.debug("TelegramNotifier: TELEGRAM_BOT_TOKEN не задан, пропускаю %s", method)
            return False
        try:
            response = await self._client.post(f"/{method}", data=data, files=files)
        except httpx.HTTPError as exc:
            log.warning("Telegram API %s network error: %s", method, exc)
            return False
        if response.status_code >= 300:
            log.warning("Telegram API %s HTTP %s: %s", method, response.status_code, response.text[:300])
            return False
        try:
            payload = response.json()
        except ValueError:
            return True
        if not payload.get("ok", False):
            log.warning("Telegram API %s error: %s", method, payload.get("description"))
            return False
        return True

    async def send_message(
        self,
        text: str,
        chat_id: int | str | Iterable[int | str] | None = None,
        *,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> bool:
        """Отправить сообщение одному чату, списку чатов или всем админам."""
        targets = _as_chat_list(chat_id) or list(self._admin_ids)
        if not targets:
            log.debug("TelegramNotifier: нет получателей для сообщения")
            return False
        delivered = False
        for target in targets:
            delivered = await self._call(
                "sendMessage",
                data={
                    "chat_id": target,
                    "text": text,
                    "parse_mode": parse_mode,
                    "disable_web_page_preview": str(disable_web_page_preview).lower(),
                },
            ) or delivered
        return delivered

    async def send_document(
        self,
        document_path: str | Path,
        chat_id: int | str | Iterable[int | str] | None = None,
        *,
        caption: str | None = None,
    ) -> bool:
        """Отправить файл (например, зашифрованный бэкап) в чат или админам."""
        path = Path(document_path)
        if not path.is_file():
            log.warning("TelegramNotifier: файл не найден: %s", path)
            return False
        targets = _as_chat_list(chat_id)
        if not targets and self._backup_chat_id:
            targets = [self._backup_chat_id]
        if not targets:
            targets = list(self._admin_ids)
        if not targets:
            return False
        delivered = False
        for target in targets:
            try:
                with path.open("rb") as handle:
                    delivered = await self._call(
                        "sendDocument",
                        data={"chat_id": target, "caption": caption or ""},
                        files={"document": (path.name, handle, "application/octet-stream")},
                    ) or delivered
            except OSError as exc:
                log.warning("TelegramNotifier: не удалось прочитать %s: %s", path, exc)
        return delivered

    # ---------- готовые сценарии ----------

    async def send_alert(self, text: str, *, chat_id: int | str | Iterable[int | str] | None = None) -> bool:
        return await self.send_message(f"⚠️ {text}", chat_id)

    async def send_device_limit_warning(self, user_id: int, max_devices: int) -> bool:
        return await self.send_message(
            f"⚠️ <b>Превышен лимит устройств</b> (макс. {max_devices}).\n"
            "Сбросьте доступ со всех устройств в Mini App, чтобы освободить слоты.",
            chat_id=user_id,
        )

    async def send_payment_reminder(
        self,
        user_id: int,
        amount: float | str | None = None,
        currency: str = "₽",
        *,
        discount_percent: int | None = None,
    ) -> bool:
        lines = ["💳 <b>Подписка закончилась</b>", "Продлите доступ, чтобы не потерять соединение."]
        if amount not in (None, ""):
            lines.append(f"Сумма: {amount} {currency}")
        if discount_percent:
            lines.append(f"🎁 Скидка на возвращение: <b>{discount_percent}%</b>")
        return await self.send_message("\n".join(lines), chat_id=user_id)

    async def send_backup_alert(self, backup_info: str) -> bool:
        return await self.send_message(
            f"🔐 <b>Зашифрованный бэкап готов</b>\n{backup_info}",
            chat_id=self._backup_chat_id or None,
        )

    async def close(self) -> None:
        await self._client.aclose()
