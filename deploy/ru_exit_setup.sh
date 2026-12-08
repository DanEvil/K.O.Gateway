#!/bin/bash
# RU exit node: VLESS + Reality on a fresh Debian/Ubuntu VPS.
#
# The bot gives clients a separate "Russia" location and routes RU domains
# through this node, so banks/Gosuslugi see a Russian IP even when the client
# is abroad. The node only needs a public inbound + freedom outbound.
#
# Usage (as root on the RU VPS):
#   bash ru_exit_setup.sh
# Optional env:
#   PORT=443 SNI=ya.ru DEST=ya.ru:443 HOST=<public ip> REGENERATE=1
#
# Re-running without REGENERATE=1 keeps the existing UUID/keys.
set -euo pipefail

PORT="${PORT:-443}"
SNI="${SNI:-ya.ru}"
DEST="${DEST:-${SNI}:443}"
API_PORT="${API_PORT:-10086}"
REGENERATE="${REGENERATE:-0}"
STATE_DIR=/etc/xray-ru
PARAMS="$STATE_DIR/params.env"
CONFIG="$STATE_DIR/config.json"

log() { echo "[ru-exit] $*"; }
die() { echo "[ru-exit] ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = "0" ] || die "run as root"

# --- packages ---------------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
if ! command -v curl >/dev/null 2>&1; then
  apt-get update -y >/dev/null && apt-get install -y curl ca-certificates openssl >/dev/null
fi

# --- xray -------------------------------------------------------------------
if ! command -v xray >/dev/null 2>&1; then
  log "installing xray"
  bash -c "$(curl -fsSL https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install
fi
XRAY_BIN="$(command -v xray)"
log "xray: $($XRAY_BIN version | head -1)"

mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"

# --- params (reuse unless asked to regenerate) ------------------------------
if [ -f "$PARAMS" ] && [ "$REGENERATE" != "1" ]; then
  # shellcheck disable=SC1090
  . "$PARAMS"
  log "reusing existing params from $PARAMS"
else
  UUID="$($XRAY_BIN uuid 2>/dev/null || cat /proc/sys/kernel/random/uuid)"
  KEY_OUT="$($XRAY_BIN x25519)"
  PRIV="$(printf '%s\n' "$KEY_OUT" | awk -F': *' 'tolower($1) ~ /private/ {print $2; exit}')"
  PUB="$(printf '%s\n' "$KEY_OUT" | awk -F': *' 'tolower($1) ~ /public|password/ {print $2; exit}')"
  [ -n "$PRIV" ] && [ -n "$PUB" ] || die "cannot parse xray x25519 output"
  SID="$(openssl rand -hex 8)"
  {
    echo "UUID=$UUID"
    echo "PRIV=$PRIV"
    echo "PUB=$PUB"
    echo "SID=$SID"
    echo "PORT=$PORT"
    echo "SNI=$SNI"
    echo "DEST=$DEST"
  } > "$PARAMS"
  chmod 600 "$PARAMS"
fi

# --- config -----------------------------------------------------------------
cat > "$CONFIG" <<EOF
{
  "log": {"loglevel": "warning"},
  "api": {"tag": "api", "services": ["HandlerService"]},
  "inbounds": [
    {
      "tag": "ru-in",
      "listen": "0.0.0.0",
      "port": $PORT,
      "protocol": "vless",
      "settings": {
        "clients": [
          {"id": "$UUID", "flow": "xtls-rprx-vision", "email": "ru-exit"}
        ],
        "decryption": "none"
      },
      "streamSettings": {
        "network": "tcp",
        "security": "reality",
        "realitySettings": {
          "show": false,
          "dest": "$DEST",
          "xver": 0,
          "serverNames": ["$SNI"],
          "privateKey": "$PRIV",
          "shortIds": ["$SID"]
        }
      },
      "sniffing": {"enabled": true, "destOverride": ["http", "tls", "quic"]}
    },
    {
      "tag": "api",
      "listen": "127.0.0.1",
      "port": $API_PORT,
      "protocol": "dokodemo-door",
      "settings": {"address": "127.0.0.1"}
    }
  ],
  "outbounds": [{"protocol": "freedom", "tag": "direct"}],
  "routing": {
    "rules": [
      {"type": "field", "inboundTag": ["api"], "outboundTag": "api"}
    ]
  }
}
EOF
chmod 600 "$CONFIG"

"$XRAY_BIN" run -test -c "$CONFIG" >/dev/null || die "config test failed"

# The installer's default unit points at /usr/local/etc/xray/config.json.
# This node has its own config and unit, so keep the default one out of the way.
systemctl disable --now xray >/dev/null 2>&1 || true

cat > /etc/systemd/system/xray-ru.service <<EOF
[Unit]
Description=Xray RU exit (VLESS+Reality)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=$XRAY_BIN run -c $CONFIG
Restart=always
RestartSec=3
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable xray-ru >/dev/null 2>&1
systemctl restart xray-ru

# --- network tuning ---------------------------------------------------------
cat > /etc/sysctl.d/99-ru-exit.conf <<EOF
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
EOF
sysctl --system >/dev/null 2>&1 || true

if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow "$PORT"/tcp >/dev/null || true
fi

# --- report -----------------------------------------------------------------
sleep 1
systemctl is-active --quiet xray-ru || { journalctl -u xray-ru -n 30 --no-pager; die "service failed"; }

HOST="${HOST:-$(curl -4 -fsS --max-time 8 https://ifconfig.me 2>/dev/null || true)}"
if [ -z "$HOST" ]; then
  HOST="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')"
fi

cat > /root/ru-exit-bot.env <<EOF
RU_EXIT_ENABLED=true
RU_EXIT_HOST=$HOST
RU_EXIT_PORT=$PORT
RU_EXIT_UUID=$UUID
RU_EXIT_PUBLIC_KEY=$PUB
RU_EXIT_SHORT_ID=$SID
RU_EXIT_SNI=$SNI
RU_EXIT_FLOW=xtls-rprx-vision
RU_EXIT_REMARK=Россия
RU_EXIT_SSH_HOST=$HOST
RU_EXIT_SSH_PORT=22
RU_EXIT_SSH_USER=root
# Заполните на боте: пароль root этой ноды.
RU_EXIT_SSH_PASSWORD=
RU_EXIT_API_SERVER=127.0.0.1:$API_PORT
RU_EXIT_INBOUND_TAG=ru-in
RU_EXIT_CLIENTS_FILE=/etc/xray-ru/clients.json
EOF

LINK="vless://$UUID@$HOST:$PORT?encryption=none&type=tcp&security=reality&pbk=$PUB&sid=$SID&sni=$SNI&fp=chrome&flow=xtls-rprx-vision#RU"
echo
log "ready: $HOST:$PORT (SNI $SNI, dest $DEST)"
log "bot env written to /root/ru-exit-bot.env:"
cat /root/ru-exit-bot.env
echo
log "test link:"
echo "$LINK"
echo
log "open tcp/$PORT in the provider firewall/security group if it has one"
