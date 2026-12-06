"""Сервис Web Push для аварийной доставки конфигов."""

import asyncio
import json
import logging
import time

import pywebpush

from app.core import config
from app.db import database as db

log = logging.getLogger(__name__)


class PushService:
    """Рассылка конфигов через FCM/APNs с управлением ограничениями."""

    def __init__(self, max_concurrent: int = 20):
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._lock = asyncio.Lock()

    @property
    def _enabled(self) -> bool:
        return bool(config.VAPID_PUBLIC_KEY.strip() and config.VAPID_PRIVATE_KEY.strip())

    @property
    def _claim_email(self) -> str:
        return config.VAPID_CLAIM_EMAIL or config.VAPID_SUBJECT

    async def broadcast_emergency_config(
        self,
        domain: str | None,
        key: str | None,
        message: str | None = None,
    ) -> dict:
        """
        Массовая рассылка аварийного конфига.
        Возвращает: {sent, failed, removed, total}
        """
        if not self._enabled:
            raise RuntimeError("VAPID keys not configured")

        if not domain and not key:
            raise ValueError("domain or key required")

        subscriptions = await db.list_push_subscriptions()
        if not subscriptions:
            return {"sent": 0, "failed": 0, "removed": 0, "total": 0}

        base_url = domain.rstrip("/") if domain else ""
        body = message or "🛡 Доступно экстренное обновление связи. Нажмите для применения"
        sent = 0
        failed = 0
        removed = 0

        async def _send(row: dict) -> None:
            nonlocal sent, failed, removed
            token = (row.get("sub_token") or "").strip()
            config_url = f"{base_url}/s/{token}" if token and base_url else ""
            apply_url = f"{base_url}/connect/{token}" if token and base_url else (base_url + "/sos" if base_url else "/sos")
            data = {
                "type": "emergency",
                "title": "Rawline",
                "body": body,
                "config_url": config_url,
                "config": key or "",
                "domain": domain or "",
                "apply_url": apply_url,
                "ts": int(time.time()),
            }
            sub_info = {
                "endpoint": row["endpoint"],
                "keys": {"p256dh": row["p256dh"], "auth": row["auth"]},
            }
            try:
                async with self._semaphore:
                    await asyncio.to_thread(
                        pywebpush.webpush,
                        subscription_info=sub_info,
                        data=json.dumps(data, ensure_ascii=False),
                        vapid_private_key=config.VAPID_PRIVATE_KEY,
                        vapid_claims={"sub": self._claim_email},
                        ttl=86400,
                        timeout=10,
                    )
                sent += 1
            except pywebpush.WebPushException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", 0)
                if status in (404, 410):
                    await db.delete_push_subscription(row["endpoint"])
                    async with self._lock:
                        removed += 1
                log.warning("push failed for %s: %s", row["endpoint"][:80], exc)
                failed += 1
            except Exception as exc:
                log.warning("push error for %s: %s", row["endpoint"][:80], exc)
                failed += 1

        await asyncio.gather(*(_send(row) for row in subscriptions))
        return {
            "sent": sent,
            "failed": failed,
            "removed": removed,
            "total": len(subscriptions),
        }
