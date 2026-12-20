#!/usr/bin/env bash
# mieru_setup.sh — установка сервера mita (github.com/enfein/mieru) на ноду.
# Mieru — прокси с шифрованием XChaCha20-Poly1305; Rawline Android понимает
# нативный outbound `mieru`, бот отдаёт его только Android-профилям.
#
# Скрипт не трогает Xray/nginx/mrtt, идемпотентен: повторный запуск сохраняет
# логин/пароль из /etc/mita/kogateway.credentials, если они не переданы явно.
#
# Использование:
#   bash deploy/mieru_setup.sh
#   MIERU_VERSION=3.41.0 MIERU_PORT=29100 MIERU_TRANSPORT=TCP \
#     MIERU_PUBLIC_HOST=78.17.16.23 bash deploy/mieru_setup.sh
#   # диапазон портов одной командой:
#   MIERU_PORT_RANGE=29100-29110 MIERU_PORTS=29100-29110 bash deploy/mieru_setup.sh
#
# После установки добавить в .env бота на основном сервере:
#   MIERU_ENABLED=true
#   MIERU_PUBLIC_HOST=<публичный IP ноды>
#   MIERU_PORT=29100
#   MIERU_PORTS=            (или диапазон, например 29100-29110)
#   MIERU_USERNAME=<логин>
#   MIERU_PASSWORD=<пароль>
#   MIERU_TRANSPORT=TCP
set -euo pipefail

log() { echo -e "\033[1;34m[+]\033[0m $*"; }
warn() { echo -e "\033[1;33m[?]\033[0m $*"; }
err() { echo -e "\033[1;31m[!]\033[0m $*" >&2; }

[ "$(id -u)" = "0" ] || { err "запускать от root"; exit 1; }

MIERU_VERSION="${MIERU_VERSION:-3.41.0}"
MIERU_PORT="${MIERU_PORT:-29100}"
MIERU_PORT_RANGE="${MIERU_PORT_RANGE:-}"
MIERU_TRANSPORT="$(printf '%s' "${MIERU_TRANSPORT:-TCP}" | tr '[:lower:]' '[:upper:]')"
MIERU_DIR=/etc/mita
MIERU_CRED_FILE="$MIERU_DIR/kogateway.credentials"
MIERU_CONFIG_FILE="$MIERU_DIR/kogateway-server.json"

case "$MIERU_TRANSPORT" in
  TCP|UDP) ;;
  *) err "MIERU_TRANSPORT должен быть TCP или UDP (сейчас: $MIERU_TRANSPORT)"; exit 1 ;;
esac

if [ -n "$MIERU_PORT_RANGE" ]; then
  if ! [[ "$MIERU_PORT_RANGE" =~ ^([0-9]+)-([0-9]+)$ ]]; then
    err "MIERU_PORT_RANGE должен быть вида N-M (сейчас: $MIERU_PORT_RANGE)"; exit 1
  fi
  MIERU_PORT="${BASH_REMATCH[1]}"
  RANGE_END="${BASH_REMATCH[2]}"
  if [ "$MIERU_PORT" -lt 1025 ] || [ "$RANGE_END" -gt 65535 ] || [ "$MIERU_PORT" -gt "$RANGE_END" ]; then
    err "MIERU_PORT_RANGE вне 1025..65535 или начало больше конца"
    exit 1
  fi
else
  if [ "$MIERU_PORT" -lt 1025 ] || [ "$MIERU_PORT" -gt 65535 ]; then
    err "MIERU_PORT должен быть в диапазоне 1025..65535"
    exit 1
  fi
fi

if command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  err "нужен python3 для сборки JSON-конфига mita"
  exit 1
fi

# -------- архитектура --------
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) DEB_ARCH=amd64 ;;
  aarch64|arm64) DEB_ARCH=arm64 ;;
  *) err "Mieru: нет deb-пакета для $ARCH"; exit 1 ;;
esac

# -------- пакет mita --------
if command -v mita >/dev/null 2>&1 && mita version 2>/dev/null | grep -q "$MIERU_VERSION"; then
  log "mita $MIERU_VERSION уже установлен"
else
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  DEB="mita_${MIERU_VERSION}_${DEB_ARCH}.deb"
  URL="https://github.com/enfein/mieru/releases/download/v${MIERU_VERSION}/${DEB}"
  log "скачиваю $URL"
  curl -fsSL --retry 3 --retry-delay 2 -o "$TMP/$DEB" "$URL"
  dpkg -i "$TMP/$DEB"
  rm -rf "$TMP"
  trap - EXIT
  command -v mita >/dev/null 2>&1 || { err "mita не появился в PATH после установки"; exit 1; }
  log "mita установлен: $(mita version 2>&1 | head -1)"
fi

# -------- учётные данные --------
MIERU_USERNAME="${MIERU_USERNAME:-}"
MIERU_PASSWORD="${MIERU_PASSWORD:-}"
if [ -z "$MIERU_USERNAME" ] || [ -z "$MIERU_PASSWORD" ]; then
  if [ -s "$MIERU_CRED_FILE" ]; then
    [ -n "$MIERU_USERNAME" ] || MIERU_USERNAME="$(grep '^MIERU_USERNAME=' "$MIERU_CRED_FILE" | head -1 | cut -d= -f2-)"
    [ -n "$MIERU_PASSWORD" ] || MIERU_PASSWORD="$(grep '^MIERU_PASSWORD=' "$MIERU_CRED_FILE" | head -1 | cut -d= -f2-)"
  fi
fi
if [ -z "$MIERU_USERNAME" ]; then
  MIERU_USERNAME="kogateway"
fi
if [ -z "$MIERU_PASSWORD" ]; then
  log "генерирую пароль Mieru"
  MIERU_PASSWORD="$(openssl rand -hex 16)"
fi
umask 077
printf 'MIERU_USERNAME=%s\nMIERU_PASSWORD=%s\n' "$MIERU_USERNAME" "$MIERU_PASSWORD" >"$MIERU_CRED_FILE"
chmod 600 "$MIERU_CRED_FILE"
umask 022

# -------- конфиг mita --------
MIERU_PORT="$MIERU_PORT" MIERU_PORT_RANGE="$MIERU_PORT_RANGE" \
MIERU_TRANSPORT="$MIERU_TRANSPORT" MIERU_USERNAME="$MIERU_USERNAME" \
MIERU_PASSWORD="$MIERU_PASSWORD" "$PY" - "$MIERU_CONFIG_FILE" <<'PY'
import json
import os
import sys

binding = {"protocol": os.environ["MIERU_TRANSPORT"]}
port_range = os.environ.get("MIERU_PORT_RANGE", "").strip()
if port_range:
    binding["portRange"] = port_range
else:
    binding["port"] = int(os.environ["MIERU_PORT"])

config = {
    "portBindings": [binding],
    "users": [
        {
            "name": os.environ["MIERU_USERNAME"],
            "password": os.environ["MIERU_PASSWORD"],
        }
    ],
    "loggingLevel": "INFO",
    "mtu": 1400,
    "dns": {"dualStack": "PREFER_IPv4"},
}
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    json.dump(config, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY
chmod 600 "$MIERU_CONFIG_FILE"

# -------- применение и запуск --------
log "применяю конфиг mita"
mita replace config "$MIERU_CONFIG_FILE"
mita stop >/dev/null 2>&1 || true
sleep 1
mita start

sleep 2
systemctl is-active --quiet mita || {
  err "сервис mita не активен"
  journalctl -u mita -n 40 --no-pager >&2 || true
  exit 1
}

STATUS="$(mita status 2>&1 || true)"
if ! printf '%s' "$STATUS" | grep -q 'RUNNING'; then
  err "mita не в состоянии RUNNING: $STATUS"
  journalctl -u mita -n 40 --no-pager >&2 || true
  exit 1
fi

# -------- проверка прослушивания --------
SS_FLAG=lnu
[ "$MIERU_TRANSPORT" = "TCP" ] && SS_FLAG=lnt
if ! ss -H -l$SS_FLAG "sport = :${MIERU_PORT}" 2>/dev/null | grep -q .; then
  err "порт ${MIERU_PORT}/${MIERU_TRANSPORT} не слушается"
  ss -lntup | grep mita >&2 || true
  journalctl -u mita -n 40 --no-pager >&2 || true
  exit 1
fi

# -------- firewall --------
if command -v ufw >/dev/null 2>&1; then
  PROTO_LOWER="$(printf '%s' "$MIERU_TRANSPORT" | tr '[:upper:]' '[:lower:]')"
  if [ -n "$MIERU_PORT_RANGE" ]; then
    ufw allow "${MIERU_PORT}:${RANGE_END}/${PROTO_LOWER}" >/dev/null || warn "ufw: правило для диапазона не добавлено"
  else
    ufw allow "${MIERU_PORT}/${PROTO_LOWER}" >/dev/null || warn "ufw: правило не добавлено"
  fi
fi

# -------- синхронизация времени (ключи Mieru зависят от времени) --------
SYNCED="$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo unknown)"
if [ "$SYNCED" != "yes" ]; then
  mkdir -p /etc/systemd/timesyncd.conf.d
  cat >/etc/systemd/timesyncd.conf.d/99-mieru.conf <<'EOF'
[Time]
NTP=time.cloudflare.com pool.ntp.org time.google.com
EOF
  systemctl restart systemd-timesyncd >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 2
    SYNCED="$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo unknown)"
    [ "$SYNCED" = "yes" ] && break
  done
fi
if [ "$SYNCED" != "yes" ]; then
  warn "NTP ещё не синхронизирован (NTPSynchronized=$SYNCED) — проверьте systemd-timesyncd/chrony"
else
  log "время синхронизировано по NTP"
fi

# -------- публичный адрес --------
if [ -z "${MIERU_PUBLIC_HOST:-}" ]; then
  MIERU_PUBLIC_HOST="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1; i<=NF; i++) if ($i == "src") {print $(i+1); exit}}')"
fi
if [ -z "${MIERU_PUBLIC_HOST:-}" ]; then
  MIERU_PUBLIC_HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi
if [ -z "${MIERU_PUBLIC_HOST:-}" ]; then
  err "не удалось определить MIERU_PUBLIC_HOST — задайте явно"
  exit 1
fi

log "Mieru готов: ${MIERU_PUBLIC_HOST}:${MIERU_PORT}/${MIERU_TRANSPORT}"
log "Добавить в .env бота на основном сервере:"
log "  MIERU_ENABLED=true"
log "  MIERU_PUBLIC_HOST=${MIERU_PUBLIC_HOST}"
log "  MIERU_PORT=${MIERU_PORT}"
if [ -n "$MIERU_PORT_RANGE" ]; then
  log "  MIERU_PORTS=${MIERU_PORT_RANGE}"
else
  log "  MIERU_PORTS="
fi
log "  MIERU_USERNAME=${MIERU_USERNAME}"
log "  MIERU_PASSWORD=${MIERU_PASSWORD}"
log "  MIERU_TRANSPORT=${MIERU_TRANSPORT}"
