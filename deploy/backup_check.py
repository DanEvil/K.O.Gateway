#!/usr/bin/env python3
"""Проверка контракта бэкапа: скрипт, ротация, восстановление описано.

Запуск: python deploy/backup_check.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fail(message: str) -> int:
    print(f"backup gate: FAIL — {message}")
    return 1


def main() -> int:
    script_path = ROOT / "deploy" / "backup.sh"
    doc_path = ROOT / "deploy" / "BACKUP.md"
    if not script_path.exists():
        return fail("deploy/backup.sh отсутствует")
    script = script_path.read_text(encoding="utf-8")

    required = [
        (script.startswith("#!/bin/sh"), "shebang /bin/sh"),
        ("src.backup(dst)" in script, "консистентный SQLite .backup"),
        ("PRAGMA integrity_check" in script, "проверка целостности"),
        ('cp "$COMPOSE_DIR/.env"' in script, "копия .env"),
        ("traefik-dynamic.yml" in script, "копия конфига Traefik"),
        ("KO_BACKUP_KEEP" in script, "ротация архивов"),
        ("rclone copy" in script, "выгрузка наружу"),
        ('chmod 600 "$ARCHIVE"' in script, "права 600 на архив"),
    ]
    for ok, label in required:
        if not ok:
            return fail(f"нет: {label}")

    if not doc_path.exists():
        return fail("deploy/BACKUP.md отсутствует")
    doc = doc_path.read_text(encoding="utf-8")
    for needle in ("Восстановление", "bot.db", "docker cp", "integrity_check"):
        if needle not in doc:
            return fail(f"в BACKUP.md нет «{needle}»")

    print("backup gate passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
