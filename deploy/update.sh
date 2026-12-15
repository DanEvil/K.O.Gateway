#!/usr/bin/env bash
# update.sh — обновление WDTT-Telegram-bot на сервере.
# Порядок: бэкап (.env + том с bot.db) → git → docker compose build → up -d (без -v) →
#          миграции Alembic → проверка /health.
# Запасной путь: venv + systemd-сервис (если Docker не найден).
# Переменные: BRANCH (ветка), REPO_URL (первая привязка/смена репозитория),
#             SERVICE (имя systemd-сервиса для fallback-режима, по умолчанию bot),
#             BOT_DATA_VOLUME (том с bot.db, по умолчанию wdtt-bot_bot-data),
#             BACKUP_DIR (куда класть архивы, по умолчанию ~/backups),
#             HEALTH_URL (проверка живости, по умолчанию https://sub.ko-gateway.ru/health).
# Новые входы (BS_ENTRY_ENABLED/RU_EXIT_ENABLED) принудительно остаются false
# до ручной проверки на SIM-карте (G8); включать их можно только вручную.
set -euo pipefail

log()  { echo -e "\e[1;34m[+] $*\e[0m"; }
warn() { echo -e "\e[1;33m[?] $*\e[0m"; }
err()  { echo -e "\e[1;31m[!] $*\e[0m" >&2; }

BRANCH="${BRANCH:-}"
REPO_URL="${REPO_URL:-}"
SERVICE="${SERVICE:-bot}"
VOLUME="${BOT_DATA_VOLUME:-wdtt-bot_bot-data}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
HEALTH_URL="${HEALTH_URL:-https://sub.ko-gateway.ru/health}"

# Новые входы не включаются обновлением: пока G8 не пройден, только false.
ensure_flag_false() {
    local key=$1
    [ -f .env ] || return 0
    if grep -qE "^[[:space:]]*${key}=" .env; then
        local current
        current=$(grep -E "^[[:space:]]*${key}=" .env | tail -n1 | cut -d= -f2- | tr -d '[:space:]')
        if [ "$current" != "false" ]; then
            sed -i -E "s|^[[:space:]]*${key}=.*|${key}=false|" .env
            warn "${key} был '${current}' — принудительно выключен до G8"
        fi
    else
        printf '%s=false\n' "$key" >> .env
        log "${key}=false добавлен в .env"
    fi
}

wait_health() {
    local attempts="${1:-30}" delay="${2:-2}"
    command -v curl >/dev/null 2>&1 || { warn "curl не установлен — проверка /health пропущена"; return 0; }
    local i
    for i in $(seq 1 "$attempts"); do
        if curl -fsS -m 5 "$HEALTH_URL" >/dev/null 2>&1; then
            log "Сервис отвечает: $HEALTH_URL"
            return 0
        fi
        sleep "$delay"
    done
    err "Сервис не ответил за $((attempts * delay)) с: $HEALTH_URL"
    return 1
}

command -v git >/dev/null 2>&1 || { err "git не установлен (apt install git)"; exit 1; }

cd "$(dirname "$(readlink -f "$0")")/.."
COMPOSE=(docker compose --project-directory "$PWD" --file deploy/docker-compose.yml)

STAMP=$(date +%F_%H%M)
BACKUP_RUN="$BACKUP_DIR/$STAMP"
mkdir -p "$BACKUP_RUN"

# ---------- 1. Бэкап до любых изменений ----------
if [ -f .env ]; then
    cp -a .env "$BACKUP_RUN/env.bak"
    log "Бэкап .env → $BACKUP_RUN/env.bak"
else
    warn ".env не найден — перед первым запуском заполните его по .env.example"
fi

if command -v docker >/dev/null 2>&1 && docker volume inspect "$VOLUME" >/dev/null 2>&1; then
    mkdir -p "$BACKUP_DIR"
    log "Бэкап тома $VOLUME → $BACKUP_RUN/bot-data.tar.gz"
    docker run --rm \
        -v "$VOLUME":/data:ro \
        -v "$BACKUP_RUN":/backup \
        alpine:3.20 sh -c "tar czf /backup/bot-data.tar.gz -C /data ."
    log "Архив тома: $(du -h "$BACKUP_RUN/bot-data.tar.gz" | cut -f1)"
    find "$BACKUP_DIR" -mindepth 2 -name 'bot-data.tar.gz' -mtime +14 -delete 2>/dev/null || true
else
    warn "Docker/том $VOLUME недоступны — архив тома пропущен (проверьте BOT_DATA_VOLUME)"
fi

# ---------- 2. Git ----------
if [ ! -d .git ]; then
    if [ -z "$REPO_URL" ]; then
        err "Папка не является git-репозиторием и REPO_URL не задан."
        err "Пример: REPO_URL=https://github.com/ВАШ_ЛОГИН/ВАШ_РЕПО.git ./update.sh"
        exit 1
    fi
    log "Инициализируем git-репозиторий и привязываем к $REPO_URL"
    git init -q
    git remote add origin "$REPO_URL"
elif [ -n "$REPO_URL" ]; then
    git remote set-url origin "$REPO_URL"
fi

git remote get-url origin >/dev/null 2>&1 || { err "Remote origin не настроен"; exit 1; }
git ls-remote --heads origin >/dev/null 2>&1 || { err "Не удалось обратиться к репозиторию"; exit 1; }

if [ -z "$BRANCH" ]; then
    if git ls-remote --heads origin main | grep -q .; then
        BRANCH="main"
    elif git ls-remote --heads origin master | grep -q .; then
        BRANCH="master"
    else
        err "В удалённом репозитории нет веток main/master. Укажите ветку: BRANCH=<имя> ./update.sh"
        exit 1
    fi
fi

# fetch + reset = жёсткий pull; локальные правки на сервере перекрываются origin.
log "Обновляем ветку $BRANCH из origin"
git fetch --prune origin
git reset --hard "origin/$BRANCH"
log "Обновлённый коммит: $(git log -1 --format='%h %s (%ci)')"

# .env и база не отслеживаются (.gitignore) — reset --hard их не трогает.

# ---------- 3. Docker ----------
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    if [ ! -f .env ]; then
        err ".env не найден — заполните его по .env.example и повторите."
        exit 1
    fi
    ensure_flag_false BS_ENTRY_ENABLED
    ensure_flag_false RU_EXIT_ENABLED

    log "Пересобираем образ"
    "${COMPOSE[@]}" build
    log "Запускаем контейнеры (без -v: тома с данными сохраняются)"
    mkdir -p "$PWD/downloads"
    "${COMPOSE[@]}" up -d
    # Bind-mount каталога downloads принадлежит root; контейнер работает под appuser.
    "${COMPOSE[@]}" exec -T --user root wdtt-bot \
        chown -R appuser:app /app/app/web/static/downloads \
        || warn "не удалось выставить владельца downloads — загрузка APK через админку может не работать"
    log "Применяем миграции Alembic"
    "${COMPOSE[@]}" exec -T wdtt-bot \
        python -m alembic upgrade head || warn "Alembic не применился — проверьте логи"
    "${COMPOSE[@]}" ps
    log "Проверяем здоровье сервиса"
    wait_health 60 2 || warn "health-check не прошёл — смотрите логи: docker compose logs -f wdtt-bot"
    log "Новые входы выключены: BS_ENTRY_ENABLED=false, RU_EXIT_ENABLED=false (до G8)"
    log "Логи: docker compose --project-directory \"$PWD\" --file deploy/docker-compose.yml logs -f wdtt-bot"
    log "=== Обновление завершено ==="
    exit 0
fi

# ---------- Fallback: venv + systemd ----------
warn "Docker не найден — обновляем в режиме venv + systemd."
ensure_flag_false BS_ENTRY_ENABLED
ensure_flag_false RU_EXIT_ENABLED

if [ -x ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
elif [ -x ".venv/Scripts/python.exe" ]; then
    PYTHON_BIN=".venv/Scripts/python.exe"
else
    PYTHON_BIN=""
    for ver in 3.13 3.12 3.11 3.10; do
        if command -v "python$ver" >/dev/null 2>&1; then
            PYTHON_BIN="python$ver"
            break
        fi
    done
    [ -n "$PYTHON_BIN" ] || {
        err "Python 3.10–3.13 не найден (aiogram 3 не работает на 3.14+)."
        exit 1
    }
    log "Создаём .venv на $PYTHON_BIN"
    "$PYTHON_BIN" -m venv .venv
    PYTHON_BIN=".venv/bin/python"
fi

log "Обновляем pip и зависимости"
"$PYTHON_BIN" -m pip install --quiet --upgrade pip
"$PYTHON_BIN" -m pip install --quiet --upgrade -r requirements.txt

log "Применяем миграции Alembic"
"$PYTHON_BIN" -m alembic upgrade head || warn "Alembic не применился — проверьте DATABASE_URL"

if command -v systemctl >/dev/null 2>&1 && \
   systemctl list-unit-files --type=service 2>/dev/null | grep -q "^${SERVICE}.service"; then
    log "Перезапускаем systemd-службу $SERVICE"
    sudo systemctl daemon-reload || true
    sudo systemctl restart "$SERVICE"
    sudo systemctl status "$SERVICE" --no-pager || true
    log "Проверяем здоровье сервиса"
    wait_health 15 2 || warn "health-check не прошёл — смотрите journalctl -u $SERVICE"
    log "Логи сервиса: journalctl -u $SERVICE -f"
else
    warn "Systemd-служба '$SERVICE' не найдена. Запустите бота вручную:"
    echo "  $PYTHON_BIN -m uvicorn app.main:app --host 0.0.0.0 --port 8080"
fi

log "=== Обновление завершено ==="
