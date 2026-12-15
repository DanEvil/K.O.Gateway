#!/bin/sh
# Сторож K.O. Gateway: проверяет бота, базу через /health, место на диске и
# срок сертификата. Алерт уходит в Telegram только после двух провалов подряд,
# чтобы короткий рестарт контейнера не будил оператора.
#
# Установка (на сервере 2.56.120.156):
#   install -m 755 deploy/watchdog.sh /opt/wdtt-bot/deploy/watchdog.sh
#   mkdir -p /var/lib/ko-watchdog && install -m 600 /dev/null /var/lib/ko-watchdog/state
#   crontab -l | { cat; echo "*/5 * * * * /opt/wdtt-bot/deploy/watchdog.sh >>/var/log/ko-watchdog.log 2>&1"; } | crontab -
#
# Переменные (можно вынести в /etc/wdtt/watchdog.env и подключить через
# `set -a; . /etc/wdtt/watchdog.env; set +a` в cron-строке):
#   KO_TG_TOKEN   — токен бота для алертов
#   KO_TG_CHAT    — chat_id оператора
#   KO_HEALTH_URL — по умолчанию https://sub.ko-gateway.ru/health
#   KO_SITE_HOST  — домен для проверки сертификата (например, sub.ko-gateway.ru)
#
# Health проверяется через traefik по домену, а не по 127.0.0.1:8080:
# uvicorn слушает только docker-мост (APP_BIND_ADDR), loopback закрыт.

set -eu

HEALTH_URL="${KO_HEALTH_URL:-https://sub.ko-gateway.ru/health}"
SITE_HOST="${KO_SITE_HOST:-sub.ko-gateway.ru}"
STATE_DIR="${KO_STATE_DIR:-/var/lib/ko-watchdog}"
STATE_FILE="$STATE_DIR/state"
DISK_MIN_MB="${KO_DISK_MIN_MB:-1024}"
CERT_MIN_DAYS="${KO_CERT_MIN_DAYS:-10}"

mkdir -p "$STATE_DIR"
problems=""

add_problem() {
    problems="${problems}${problems:+, }$1"
}

# 1. Контейнер бота
if ! docker ps --format '{{.Names}} {{.Status}}' 2>/dev/null | grep -q '^wdtt-bot .*Up'; then
    add_problem "контейнер wdtt-bot не запущен"
fi

# 2. HTTP-здоровье (база внутри)
if ! curl -fsS --max-time 8 "$HEALTH_URL" >/dev/null 2>&1; then
    add_problem "health не отвечает: $HEALTH_URL"
fi

# 3. Место на диске (корень)
free_mb=$(df -Pm / | awk 'NR==2 {print $4}')
if [ -n "$free_mb" ] && [ "$free_mb" -lt "$DISK_MIN_MB" ]; then
    add_problem "мало места: ${free_mb} МБ свободно"
fi

# 4. Сертификат сайта
if command -v openssl >/dev/null 2>&1; then
    end_date=$(echo | openssl s_client -servername "$SITE_HOST" -connect "$SITE_HOST:443" 2>/dev/null \
        | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2 || true)
    if [ -n "$end_date" ]; then
        end_ts=$(date -d "$end_date" +%s 2>/dev/null || date -j -f "%b %d %T %Y %Z" "$end_date" +%s 2>/dev/null || echo 0)
        now_ts=$(date +%s)
        if [ "$end_ts" -gt 0 ]; then
            days_left=$(( (end_ts - now_ts) / 86400 ))
            if [ "$days_left" -lt "$CERT_MIN_DAYS" ]; then
                add_problem "сертификат $SITE_HOST истекает через ${days_left} дн."
            fi
        fi
    else
        add_problem "не удалось прочитать сертификат $SITE_HOST"
    fi
fi

notify() {
    message="$1"
    if [ -n "${KO_TG_TOKEN:-}" ] && [ -n "${KO_TG_CHAT:-}" ]; then
        curl -fsS --max-time 10 \
            "https://api.telegram.org/bot${KO_TG_TOKEN}/sendMessage" \
            -d "chat_id=${KO_TG_CHAT}" \
            --data-urlencode "text=${message}" >/dev/null 2>&1 || true
    fi
}

if [ -n "$problems" ]; then
    fails=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
    case "$fails" in *[!0-9]*|"") fails=0 ;; esac
    fails=$((fails + 1))
    echo "$fails" > "$STATE_FILE"
    echo "$(date -Is) FAIL($fails): $problems"
    if [ "$fails" -ge 2 ]; then
        notify "K.O. Gateway: $problems"
    fi
    exit 1
fi

prev=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
case "$prev" in *[!0-9]*|"") prev=0 ;; esac
if [ "$prev" -ge 2 ]; then
    notify "K.O. Gateway снова в норме."
fi
echo 0 > "$STATE_FILE"
echo "$(date -Is) OK"
