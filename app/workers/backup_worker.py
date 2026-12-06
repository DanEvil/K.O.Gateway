"""Зашифрованные бэкапы БД (Win-back — в winback_notifier)."""

from __future__ import annotations

import asyncio
import base64
import logging
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

import redis.asyncio as redis

from app.core import config
from app.core.security import DataEncryptor
from app.services.tg_notifier import TelegramNotifier

log = logging.getLogger(__name__)


class BackupWorker:
    def __init__(self, redis_client: redis.Redis, tg_notifier: TelegramNotifier) -> None:
        self.redis = redis_client
        self.tg_notifier = tg_notifier
        try:
            self.encryptor: DataEncryptor | None = DataEncryptor(config.DB_ENCRYPTION_KEY)
        except (ValueError, TypeError) as exc:
            log.warning("BackupWorker: encryption disabled (%s)", exc)
            self.encryptor = None

    # ---------- backup ----------

    def _dump_sqlite(self, db_path: Path) -> str:
        connection = sqlite3.connect(str(db_path))
        try:
            return "\n".join(connection.iterdump())
        finally:
            connection.close()

    async def create_backup(self) -> bool:
        """Дамп БД -> zip -> шифрование -> BACKUP_CHAT_ID."""
        db_path = Path(config.DB_PATH)
        if not db_path.is_absolute():
            db_path = Path(__file__).resolve().parents[2] / db_path
        if not db_path.is_file():
            log.warning("BackupWorker: БД не найдена: %s", db_path)
            return False
        if self.encryptor is None:
            log.warning("BackupWorker: нет DB_ENCRYPTION_KEY, бэкап пропущен")
            return False

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                enc_path = await asyncio.to_thread(self._pack_backup, db_path, Path(tmpdir))
                if enc_path is None:
                    return False
                stamp = enc_path.name.replace("backup_", "").replace(".zip.enc", "")
                sent = await self.tg_notifier.send_document(
                    enc_path,
                    config.BACKUP_CHAT_ID or None,
                    caption=f"Encrypted DB backup {stamp}",
                )
                if sent:
                    log.info("BackupWorker: бэкап отправлен (%s)", enc_path.name)
                else:
                    log.warning("BackupWorker: отправка бэкапа не удалась")
                return bool(sent)
        except Exception as exc:
            log.exception("BackupWorker: backup failed: %s", exc)
            return False

    def _pack_backup(self, db_path: Path, workdir: Path) -> Path | None:
        """Синхронная часть (zip + шифрование) — выполняется в отдельном потоке."""
        assert self.encryptor is not None
        sql_dump = self._dump_sqlite(db_path)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        zip_path = workdir / f"backup_{stamp}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("bot.sql", sql_dump)
        encoded = base64.b64encode(zip_path.read_bytes()).decode("ascii")
        encrypted = self.encryptor.encrypt(encoded)
        if not encrypted:
            log.error("BackupWorker: шифрование вернуло пустой результат")
            return None
        enc_path = workdir / f"backup_{stamp}.zip.enc"
        enc_path.write_text(encrypted, encoding="ascii")
        return enc_path

