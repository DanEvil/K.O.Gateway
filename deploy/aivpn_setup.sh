#!/usr/bin/env bash
# aivpn_setup.sh — установка AIVPN на уже работающей ноде.
#
# Безопасно запускать на живой ноде: скрипт не трогает Xray/nginx/hysteria,
# не перевыпускает NODE_UUID и не перезаписывает клиентскую БД.
#
# Использование:
#   AIVPN_ENABLED=1 bash deploy/aivpn_setup.sh
#   AIVPN_VERSION=v1.3.3 AIVPN_PORT=8443 bash deploy/aivpn_setup.sh
#
# После установки клиент выдаётся так (на ноде, от root):
#   aivpn-server --add-client tg<telegram_id> \
#     --key-file /etc/aivpn/server.key \
#     --clients-db /etc/aivpn/clients.json \
#     --server-ip <публичный-IP>:<AIVPN_PORT>
set -euo pipefail

log() { echo -e "\033[1;34m[+]\033[0m $*"; }
err() { echo -e "\033[1;31m[!]\033[0m $*" >&2; }

[ "$(id -u)" = "0" ] || { err "запускать от root"; exit 1; }
if [ "${AIVPN_ENABLED:-1}" != "1" ]; then
  log "AIVPN_ENABLED != 1 — установка пропущена"
  exit 0
fi

AIVPN_PORT="${AIVPN_PORT:-8443}"
AIVPN_VERSION="${AIVPN_VERSION:-latest}"
AIVPN_BASE_URL="${AIVPN_BASE_URL:-https://github.com/infosave2007/aivpn/releases/${AIVPN_VERSION}/download}"
AIVPN_BIN=/usr/local/bin/aivpn-server
AIVPN_DIR=/etc/aivpn
AIVPN_KEY="${AIVPN_DIR}/server.key"
AIVPN_DB="${AIVPN_DIR}/clients.json"
AIVPN_MASKS=/var/lib/aivpn/masks
AIVPN_LOG_DIR=/var/log/aivpn

ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) AIVPN_ASSET=aivpn-server-linux-x86_64 ;;
  aarch64|arm64) AIVPN_ASSET=aivpn-server-linux-aarch64 ;;
  *) err "AIVPN: нет сборки для $ARCH"; exit 1 ;;
esac

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$AIVPN_DIR" "$AIVPN_MASKS" "$AIVPN_LOG_DIR"

verify_asset() {
  local file="$1" sums="$2" name="$3" expected
  expected="$(awk -v n="$name" '$2 == n || $2 == "*" n {print $1}' "$sums" | head -n1)"
  if [ "${#expected}" -ne 64 ]; then
    err "AIVPN: в SHA256SUMS нет ${name}"
    return 1
  fi
  (cd "$(dirname "$file")" && printf '%s  %s\n' "$expected" "$(basename "$file")" | sha256sum -c - >/dev/null) \
    || { err "AIVPN: checksum не совпал для ${name}"; return 1; }
}

# ---------- бинарник ----------
if [ ! -x "$AIVPN_BIN" ]; then
  log "AIVPN: скачиваю ${AIVPN_ASSET} (${AIVPN_VERSION})"
  curl -fsSL --retry 3 --retry-delay 2 -o "$TMP/$AIVPN_ASSET" "$AIVPN_BASE_URL/$AIVPN_ASSET" \
    || { err "AIVPN: бинарник не скачался"; exit 1; }
  curl -fsSL --retry 3 --retry-delay 2 -o "$TMP/$AIVPN_ASSET.SHA256SUMS" "$AIVPN_BASE_URL/$AIVPN_ASSET.SHA256SUMS" \
    || { err "AIVPN: checksum бинарника не скачался"; exit 1; }
  verify_asset "$TMP/$AIVPN_ASSET" "$TMP/$AIVPN_ASSET.SHA256SUMS" "$AIVPN_ASSET" || exit 1
  install -m 0755 "$TMP/$AIVPN_ASSET" "$AIVPN_BIN"
else
  log "AIVPN: бинарник уже установлен — обновление пропущено"
fi

# ---------- маски ----------
if [ -z "$(find "$AIVPN_MASKS" -maxdepth 1 -name '*.json' -print -quit 2>/dev/null)" ]; then
  log "AIVPN: скачиваю маски"
  curl -fsSL --retry 3 --retry-delay 2 -o "$TMP/masks.tar.gz" "$AIVPN_BASE_URL/masks.tar.gz" \
    || { err "AIVPN: masks.tar.gz не скачался"; exit 1; }
  curl -fsSL --retry 3 --retry-delay 2 -o "$TMP/masks.tar.gz.SHA256SUMS" "$AIVPN_BASE_URL/masks.tar.gz.SHA256SUMS" \
    || { err "AIVPN: checksum масок не скачался"; exit 1; }
  verify_asset "$TMP/masks.tar.gz" "$TMP/masks.tar.gz.SHA256SUMS" "masks.tar.gz" || exit 1
  mkdir -p "$TMP/unpacked"
  tar -xzf "$TMP/masks.tar.gz" -C "$TMP/unpacked" --no-same-owner --no-same-permissions \
    || { err "AIVPN: masks.tar.gz не распаковался"; exit 1; }
  # Апстрим кладёт json-файлы плоско; на всякий случай разворачиваем вложенность.
  find "$TMP/unpacked" -maxdepth 3 -type f -name '*.json' -exec cp -n {} "$AIVPN_MASKS/" \;
  if [ -z "$(find "$AIVPN_MASKS" -maxdepth 1 -name '*.json' -print -quit)" ]; then
    err "AIVPN: в архиве не нашлось ни одной маски"; exit 1
  fi
else
  log "AIVPN: маски уже на месте — пропускаю"
fi

# ---------- ключ ----------
if [ ! -s "$AIVPN_KEY" ]; then
  log "AIVPN: создаю постоянный ключ сервера"
  umask 077
  openssl rand 32 >"$AIVPN_KEY"
fi
chmod 600 "$AIVPN_KEY"

# ---------- TUN ----------
modprobe tun 2>/dev/null || true
mkdir -p /dev/net
[ -e /dev/net/tun ] || mknod /dev/net/tun c 10 200 2>/dev/null || true

# ---------- systemd ----------
cat >/etc/systemd/system/aivpn-server.service <<UNIT
[Unit]
Description=AIVPN server (UDP fallback transport)
Documentation=https://github.com/infosave2007/aivpn
After=network-online.target
Wants=network-online.target
ConditionPathExists=${AIVPN_BIN}
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
ExecStart=${AIVPN_BIN} --listen 0.0.0.0:${AIVPN_PORT} --key-file ${AIVPN_KEY} --clients-db ${AIVPN_DB} --mask-dir ${AIVPN_MASKS} --audit-log ${AIVPN_LOG_DIR}/audit.log
Restart=always
RestartSec=3
TimeoutStopSec=10
LimitNOFILE=65536
Environment=RUST_LOG=info
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
DeviceAllow=/dev/net/tun rw
NoNewPrivileges=true
ProtectSystem=full
ReadWritePaths=${AIVPN_DIR} /var/lib/aivpn /run ${AIVPN_LOG_DIR}

[Install]
WantedBy=multi-user.target
UNIT

# ---------- firewall ----------
if command -v ufw >/dev/null 2>&1; then
  ufw allow "${AIVPN_PORT}/udp" || true
  # Клиенты AIVPN выходят в интернет из 10.0.0.0/24 через форвардинг.
  ufw route allow from 10.0.0.0/24 || true
fi
# Выходной фильтр ноды режет приватные сети; ответы сервера в TUN — исключение.
if nft list table inet vpn_egress >/dev/null 2>&1; then
  if ! nft list chain inet vpn_egress out 2>/dev/null | grep -q '10.0.0.0/24 accept'; then
    nft insert rule inet vpn_egress out ip daddr 10.0.0.0/24 accept || true
  fi
fi

# ---------- запуск ----------
systemctl daemon-reload
systemctl enable aivpn-server >/dev/null 2>&1 || true
systemctl restart aivpn-server || { err "AIVPN: сервис не запустился"; journalctl -u aivpn-server -n 30 --no-pager >&2 || true; exit 1; }

sleep 2
if ! systemctl is-active --quiet aivpn-server; then
  err "AIVPN: сервис не активен"
  journalctl -u aivpn-server -n 30 --no-pager >&2 || true
  exit 1
fi
if ! ss -H -lun "sport = :${AIVPN_PORT}" 2>/dev/null | grep -q .; then
  err "AIVPN: UDP ${AIVPN_PORT} не слушается"
  journalctl -u aivpn-server -n 30 --no-pager >&2 || true
  exit 1
fi

log "AIVPN готов: UDP/${AIVPN_PORT}, ключ ${AIVPN_KEY}, БД ${AIVPN_DB}"
log "Выдать клиента: aivpn-server --add-client tg<id> --key-file ${AIVPN_KEY} --clients-db ${AIVPN_DB} --server-ip <публичный-IP>:${AIVPN_PORT}"
