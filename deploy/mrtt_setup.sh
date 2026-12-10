#!/usr/bin/env bash
# mrtt_setup.sh — установка MRTT-сервера (github.com/ttrroyy/MRTT).
# Туннель через TURN-серверы звонков VK и MAX — для обхода белых списков
# мобильных операторов РФ.
#
# Безопасно запускать на живой ноде: скрипт не трогает Xray/nginx/hysteria.
#
# Использование:
#   MRTT_ENABLED=1 bash deploy/mrtt_setup.sh
#   MRTT_VERSION=stable MRTT_PORT=56000 MRTT_PASSWORD=<пароль> \
#     MRTT_ADMIN_TOKEN=<32-байт base64rawurl> bash deploy/mrtt_setup.sh
#
# После установки добавить в .env на боте:
#   MRTT_ENABLED=true
#   MRTT_LISTEN=0.0.0.0:56000
#   MRTT_PASSWORD=<тот же пароль>
#   MRTT_ADMIN_TOKEN=<тот же токен>
#   MRTT_CONFIG_DIR=/etc/mrtt
#
# Потом пересобрать бота: docker compose up -d --build
set -euo pipefail

log() { echo -e "\033[1;34m[+]\033[0m $*"; }
err() { echo -e "\033[1;31m[!]\033[0m $*" >&2; }

[ "$(id -u)" = "0" ] || { err "запускать от root"; exit 1; }
if [ "${MRTT_ENABLED:-1}" != "1" ]; then
  log "MRTT_ENABLED != 1 — установка пропущена"
  exit 0
fi

MRTT_PORT="${MRTT_PORT:-56000}"
MRTT_VERSION="${MRTT_VERSION:-stable}"
MRTT_BIN=/usr/local/bin/mrtt-server
MRTT_DIR=/etc/mrtt
MRTT_LOG_DIR=/var/log/mrtt
MRTT_TUN_ADDR="${MRTT_TUN_ADDR:-10.77.66.1/16}"
MRTT_TUN_IFACE="${MRTT_TUN_IFACE:-mrttraw0}"
MRTT_DNS="${MRTT_DNS:-8.8.8.8}"

# -------- архитектура и бинарник --------
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) MRTT_ASSET=mrtt-server-linux-amd64 ;;
  aarch64|arm64) MRTT_ASSET=mrtt-server-linux-arm64 ;;
  *) err "MRTT: нет сборки для $ARCH"; exit 1 ;;
esac

# Примечание: репозиторий ttrroyy/MRTT не публикует готовые бинарники в Releases
# на момент написания. Собираем из исходников через Go, если нет готового файла.
if [ ! -x "$MRTT_BIN" ]; then
  if command -v go >/dev/null 2>&1; then
    log "MRTT: собираю mrtt-server из исходников (Go)"
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    git clone --depth 1 --branch "$MRTT_VERSION" \
      https://github.com/ttrroyy/MRTT.git "$TMP/mrtt" \
      || { err "MRTT: не удалось клонировать репозиторий"; exit 1; }
    (cd "$TMP/mrtt/server" && go build -o "$MRTT_BIN" .) \
      || { err "MRTT: сборка не удалась"; exit 1; }
    chmod 0755 "$MRTT_BIN"
    log "MRTT: бинарник собран: $MRTT_BIN"
  else
    err "MRTT: бинарник не найден и Go не установлен. Установите Go или скопируйте mrtt-server в $MRTT_BIN"
    exit 1
  fi
else
  log "MRTT: бинарник уже установлен — обновление пропущено"
fi

# -------- директории --------
mkdir -p "$MRTT_DIR" "$MRTT_LOG_DIR"

# -------- TUN устройство --------
modprobe tun 2>/dev/null || true
mkdir -p /dev/net
[ -e /dev/net/tun ] || mknod /dev/net/tun c 10 200 2>/dev/null || true

# -------- системный тюнинг (UDP-буферы как в коде супервайзера) --------
cat >/etc/sysctl.d/99-mrtt.conf <<EOF
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.ipv4.ip_forward = 1
EOF
sysctl --system >/dev/null 2>&1 || true

# -------- пароль владельца --------
MRTT_PASSWORD_FILE="$MRTT_DIR/password"
if [ -z "${MRTT_PASSWORD:-}" ]; then
  if [ -s "$MRTT_PASSWORD_FILE" ]; then
    MRTT_PASSWORD="$(cat "$MRTT_PASSWORD_FILE")"
  else
    log "MRTT: генерирую пароль владельца"
    MRTT_PASSWORD="$(openssl rand -hex 16)"
    umask 077
    printf '%s' "$MRTT_PASSWORD" >"$MRTT_PASSWORD_FILE"
    chmod 600 "$MRTT_PASSWORD_FILE"
  fi
else
  umask 077
  printf '%s' "$MRTT_PASSWORD" >"$MRTT_PASSWORD_FILE"
  chmod 600 "$MRTT_PASSWORD_FILE"
fi

# -------- admin-токен --------
MRTT_ADMIN_TOKEN_FILE="$MRTT_DIR/admin.token"
if [ -n "${MRTT_ADMIN_TOKEN:-}" ]; then
  printf '%s' "$MRTT_ADMIN_TOKEN" >"$MRTT_ADMIN_TOKEN_FILE"
  chmod 600 "$MRTT_ADMIN_TOKEN_FILE"
elif [ ! -s "$MRTT_ADMIN_TOKEN_FILE" ]; then
  log "MRTT: генерирую admin-токен (32 байта base64rawurl)"
  MRTT_ADMIN_TOKEN="$(openssl rand -base64 32 | tr -d '=+/' | cut -c1-32)"
  printf '%s' "$MRTT_ADMIN_TOKEN" >"$MRTT_ADMIN_TOKEN_FILE"
  chmod 600 "$MRTT_ADMIN_TOKEN_FILE"
  log "MRTT: admin-токен записан в $MRTT_ADMIN_TOKEN_FILE"
fi

# -------- systemd --------
cat >/etc/systemd/system/mrtt-server.service <<UNIT
[Unit]
Description=MRTT server (TURN tunnel for VK/MAX calls)
Documentation=https://github.com/ttrroyy/MRTT
After=network-online.target
Wants=network-online.target
ConditionPathExists=${MRTT_BIN}
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
ExecStart=${MRTT_BIN} \
  -listen 0.0.0.0:${MRTT_PORT} \
  -config-dir ${MRTT_DIR} \
  -dns ${MRTT_DNS} \
  -tun-addr ${MRTT_TUN_ADDR} \
  -iface ${MRTT_TUN_IFACE} \
  -password-file ${MRTT_PASSWORD_FILE} \
  -admin-token-file ${MRTT_ADMIN_TOKEN_FILE} \
  -no-web
Restart=always
RestartSec=3
TimeoutStopSec=10
LimitNOFILE=65536
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
DeviceAllow=/dev/net/tun rw
ProtectSystem=full
ReadWritePaths=${MRTT_DIR} ${MRTT_LOG_DIR} /run

[Install]
WantedBy=multi-user.target
UNIT

# -------- firewall --------
if command -v ufw >/dev/null 2>&1; then
  ufw allow "${MRTT_PORT}/udp" || true
fi

# -------- запуск --------
systemctl daemon-reload
systemctl enable mrtt-server >/dev/null 2>&1 || true
systemctl restart mrtt-server || { err "MRTT: сервис не запустился"; journalctl -u mrtt-server -n 30 --no-pager >&2 || true; exit 1; }

sleep 2
if ! systemctl is-active --quiet mrtt-server; then
  err "MRTT: сервис не активен"
  journalctl -u mrtt-server -n 30 --no-pager >&2 || true
  exit 1
fi
if ! ss -H -lun "sport = :${MRTT_PORT}" 2>/dev/null | grep -q .; then
  err "MRTT: UDP ${MRTT_PORT} не слушается"
  journalctl -u mrtt-server -n 30 --no-pager >&2 || true
  exit 1
fi

log "MRTT готов: UDP/${MRTT_PORT}, пароль в $MRTT_PASSWORD_FILE"
log "MRTT admin-токен: $(cat "$MRTT_ADMIN_TOKEN_FILE")"
log "Добавить в .env бота:"
log "  MRTT_ENABLED=true"
log "  MRTT_LISTEN=0.0.0.0:${MRTT_PORT}"
log "  MRTT_PASSWORD=$(cat "$MRTT_PASSWORD_FILE")"
log "  MRTT_ADMIN_TOKEN=$(cat "$MRTT_ADMIN_TOKEN_FILE")"
log "  MRTT_CONFIG_DIR=$MRTT_DIR"
