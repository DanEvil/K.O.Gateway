#!/bin/sh
# Ночной бэкап K.O. Gateway: консистентная копия SQLite, .env, конфигов
# Traefik и compose. Без него любая ошибка в миграции = потеря 49 клиентов.
#
# Установка (на сервере 2.56.120.156):
#   install -m 755 deploy/backup.sh /opt/wdtt-bot/deploy/backup.sh
#   mkdir -p /var/backups/ko
#   crontab -l | { cat; echo "17 4 * * * /opt/wdtt-bot/deploy/backup.sh >>/var/log/ko-backup.log 2>&1"; } | crontab -
#
# Переменные:
#   KO_BACKUP_DIR     — каталог бэкапов (по умолчанию /var/backups/ko)
#   KO_BACKUP_KEEP    — сколько дневных архивов держать (по умолчанию 14)
#   KO_BACKUP_REMOTE  — необязательный rclone-remote:путь для выгрузки наружу

set -eu

BACKUP_DIR="${KO_BACKUP_DIR:-/var/backups/ko}"
KEEP="${KO_BACKUP_KEEP:-14}"
STAMP=$(date +%Y%m%d-%H%M%S)
WORK="$BACKUP_DIR/$STAMP"
ARCHIVE="$BACKUP_DIR/ko-$STAMP.tar.gz"
COMPOSE_DIR="${KO_COMPOSE_DIR:-/opt/wdtt-bot}"

mkdir -p "$WORK"

# 1. SQLite: .backup внутри контейнера, а не cp на живой файл.
docker exec -i wdtt-bot python - <<'PY'
import sqlite3
src = sqlite3.connect("/app/data/bot.db")
dst = sqlite3.connect("/app/data/bot.backup.tmp")
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
PY
docker cp wdtt-bot:/app/data/bot.backup.tmp "$WORK/bot.db" >/dev/null
docker exec wdtt-bot rm -f /app/data/bot.backup.tmp

# 2. Проверка целостности дампа до упаковки.
python3 - "$WORK/bot.db" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
try:
    row = conn.execute("PRAGMA integrity_check").fetchone()
finally:
    conn.close()
if not row or row[0] != "ok":
    raise SystemExit("integrity_check failed: %r" % (row,))
print("integrity_check: ok")
PY

# 3. Секреты и конфиги.
if [ -f "$COMPOSE_DIR/.env" ]; then
    cp "$COMPOSE_DIR/.env" "$WORK/env"
    chmod 600 "$WORK/env"
fi
if [ -f "$COMPOSE_DIR/deploy/docker-compose.yml" ]; then
    cp "$COMPOSE_DIR/deploy/docker-compose.yml" "$WORK/docker-compose.yml"
fi
if [ -f /etc/traefik/dynamic.yml ]; then
    cp /etc/traefik/dynamic.yml "$WORK/traefik-dynamic.yml"
fi
if [ -d /usr/local/etc/xray ]; then
    tar -czf "$WORK/xray-config.tar.gz" -C /usr/local/etc xray 2>/dev/null || true
fi

# 4. Архив и ротация.
tar -czf "$ARCHIVE" -C "$WORK" .
rm -rf "$WORK"
chmod 600 "$ARCHIVE"
ls -1t "$BACKUP_DIR"/ko-*.tar.gz 2>/dev/null | tail -n "+$((KEEP + 1))" | xargs -r rm -f

# 5. Выгрузка наружу, если настроена.
if [ -n "${KO_BACKUP_REMOTE:-}" ] && command -v rclone >/dev/null 2>&1; then
    rclone copy "$ARCHIVE" "$KO_BACKUP_REMOTE" || echo "rclone failed: $ARCHIVE" >&2
fi

echo "$(date -Is) backup ok: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"
