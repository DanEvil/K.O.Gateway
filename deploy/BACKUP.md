# Бэкапы K.O. Gateway

Что копируется ночью (`deploy/backup.sh`, cron 17:04):

- `bot.db` — консистентный дамп SQLite через `.backup` внутри контейнера плюс `PRAGMA integrity_check`;
- `.env` — токены, ключи VLESS, пароли сервисов;
- `deploy/docker-compose.yml`;
- `/etc/traefik/dynamic.yml` — роутеры `kosub`, `kosub_ws`;
- `/usr/local/etc/xray` — если каталог есть на хосте.

Архивы лежат в `/var/backups/ko/ko-YYYYmmdd-HHMMSS.tar.gz`, права `600`, хранятся 14 дней. Если задан `KO_BACKUP_REMOTE` и установлен `rclone`, архив уезжает наружу.

## Восстановление

```sh
# 1. Развернуть каталог
mkdir -p /opt/wdtt-bot && cd /opt/wdtt-bot
tar -xzf /var/backups/ko/ko-20260101-040017.tar.gz -C /tmp/restore

# 2. Вернуть секреты и конфиги
install -m 600 /tmp/restore/env /opt/wdtt-bot/.env
install -m 644 /tmp/restore/docker-compose.yml /opt/wdtt-bot/deploy/docker-compose.yml
install -m 600 /tmp/restore/traefik-dynamic.yml /etc/traefik/dynamic.yml

# 3. Проверить дамп до подмены живой базы
python3 - <<'PY'
import sqlite3
conn = sqlite3.connect("/tmp/restore/bot.db")
print(conn.execute("PRAGMA integrity_check").fetchone())
print(conn.execute("SELECT COUNT(*) FROM customers").fetchone())
PY

# 4. Поднять контейнер и залить базу
cd /opt/wdtt-bot && docker compose -f deploy/docker-compose.yml up -d
docker cp /tmp/restore/bot.db wdtt-bot:/app/data/bot.db
docker restart wdtt-bot

# 5. Проверить health и версию
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/api/v1/client/version | head -c 200
```

Проверка восстановления целиком делается один раз на копии: поднять compose на тестовом хосте, залить архив, открыть `/status` и `/admin`.

## Права

`backup.sh` и `watchdog.sh` — `755`, каталог `/var/backups/ko` — `700`, `.env` всегда `600`.
