#!/usr/bin/env bash
# RU whitelisted entry: VLESS+Reality for phones, RU traffic direct,
# everything else through WireGuard to the NL exit.
#
# Two-phase bootstrap (each side needs the other's WireGuard public key):
#
#   1) On the RU VPS:
#        PHASE=init bash ru_entry_setup.sh
#      Prints RU_WG_PUBLIC_KEY, UUID, Reality public key, short id.
#
#   2) On the NL node:
#        RU_WG_PUBLIC_KEY=<...> RU_IP=<RU public IP> bash nl_wg_setup.sh
#      Prints NL_WG_PUBLIC_KEY and NL_WG_ENDPOINT.
#
#   3) Back on the RU VPS:
#        PHASE=finish NL_WG_PUBLIC_KEY=<...> NL_WG_ENDPOINT=<ip:port> \
#          SUB_DOMAIN=m.example.com bash ru_entry_setup.sh
#      Starts xray-bs + nginx and prints the bot .env block.
#
# Re-running PHASE=finish keeps the UUID/Reality/WireGuard keys. Set
# REGENERATE=1 only when you intentionally want new client credentials.
set -euo pipefail

PHASE="${PHASE:-init}"
STATE_DIR="/etc/bs-entry"
STATE_FILE="$STATE_DIR/state.env"
CONFIG="$STATE_DIR/xray.json"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

REALITY_DEST="${REALITY_DEST:-ya.ru:443}"
REALITY_SNI="${REALITY_SNI:-ya.ru}"
INBOUND_PORT="${INBOUND_PORT:-10443}"
SOCKS_PORT="${SOCKS_PORT:-10808}"
WG_ADDRESS="${WG_ADDRESS:-10.66.0.2/32}"
WG_MTU="${WG_MTU:-1420}"
NL_WG_ENDPOINT="${NL_WG_ENDPOINT:-78.17.16.23:51820}"
SUB_DOMAIN="${SUB_DOMAIN:-}"
CERT_EMAIL="${CERT_EMAIL:-}"
SKIP_CERT="${SKIP_CERT:-0}"
BOT_UPSTREAM_IP="${BOT_UPSTREAM_IP:-78.17.16.23}"
BOT_UPSTREAM_HOST="${BOT_UPSTREAM_HOST:-sub.ko-gateway.ru}"
PUBLIC_IP="${PUBLIC_IP:-}"
REGENERATE="${REGENERATE:-0}"

log() { echo "[bs-ru] $*"; }
die() { echo "[bs-ru] ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = "0" ] || die "run as root"
[ "$PHASE" = "init" ] || [ "$PHASE" = "finish" ] || die "PHASE must be init or finish"
[ -f "$SCRIPT_DIR/render_xray.py" ] || die "render_xray.py is missing next to this script"

install_packages() {
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y >/dev/null
  apt-get install -y curl ca-certificates openssl wireguard-tools \
    nginx libnginx-mod-stream certbot >/dev/null
}

install_xray() {
  if ! command -v xray >/dev/null 2>&1; then
    log "installing xray"
    bash -c "$(curl -fsSL https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install
  fi
  XRAY_BIN="$(command -v xray)"
  log "xray: $("$XRAY_BIN" version | head -1)"
}

detect_public_ip() {
  if [ -z "$PUBLIC_IP" ]; then
    PUBLIC_IP="$(curl -4 -fsS --max-time 8 https://ifconfig.me 2>/dev/null || true)"
  fi
  if [ -z "$PUBLIC_IP" ]; then
    PUBLIC_IP="$(curl -4 -fsS --max-time 8 https://api.ipify.org 2>/dev/null || true)"
  fi
  if [ -z "$PUBLIC_IP" ]; then
    PUBLIC_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')"
  fi
  [ -n "$PUBLIC_IP" ] || die "cannot detect the public IP; set PUBLIC_IP=<ip> and re-run"
}

init_state() {
  install -d -m 700 "$STATE_DIR"
  umask 077
  if [ -s "$STATE_FILE" ] && [ "$REGENERATE" != "1" ]; then
    # shellcheck disable=SC1090
    . "$STATE_FILE"
    log "reusing existing credentials from $STATE_FILE"
    return
  fi
  install_xray
  local key_out priv pub uuid sid wg_priv wg_pub
  uuid="$("$XRAY_BIN" uuid)"
  key_out="$("$XRAY_BIN" x25519)"
  priv="$(printf '%s\n' "$key_out" | awk -F': *' 'tolower($1) ~ /private/ {print $2; exit}')"
  pub="$(printf '%s\n' "$key_out" | awk -F': *' 'tolower($1) ~ /public|password/ {print $2; exit}')"
  [ -n "$priv" ] && [ -n "$pub" ] || die "cannot parse xray x25519 output"
  sid="$(openssl rand -hex 8)"
  wg_priv="$(wg genkey)"
  wg_pub="$(printf '%s' "$wg_priv" | wg pubkey)"

  cat > "$STATE_FILE" <<EOF
BS_UUID=$uuid
REALITY_PRIVATE_KEY=$priv
REALITY_PUBLIC_KEY=$pub
REALITY_SHORT_ID=$sid
RU_WG_PRIVATE_KEY=$wg_priv
RU_WG_PUBLIC_KEY=$wg_pub
EOF
  chmod 600 "$STATE_FILE"
}

load_state() {
  [ -f "$STATE_FILE" ] || die "state is missing; run PHASE=init first"
  # shellcheck disable=SC1090
  . "$STATE_FILE"
  [ -n "${BS_UUID:-}" ] && [ -n "${REALITY_PRIVATE_KEY:-}" ] || die "state is incomplete"
  [ -n "${RU_WG_PRIVATE_KEY:-}" ] || die "state has no WireGuard key"
}

render_config() {
  BS_UUID="$BS_UUID" \
  REALITY_PRIVATE_KEY="$REALITY_PRIVATE_KEY" \
  REALITY_SHORT_ID="$REALITY_SHORT_ID" \
  REALITY_DEST="$REALITY_DEST" \
  REALITY_SNI="$REALITY_SNI" \
  RU_WG_PRIVATE_KEY="$RU_WG_PRIVATE_KEY" \
  NL_WG_PUBLIC_KEY="$NL_WG_PUBLIC_KEY" \
  NL_WG_ENDPOINT="$NL_WG_ENDPOINT" \
  INBOUND_PORT="$INBOUND_PORT" \
  SOCKS_PORT="$SOCKS_PORT" \
  WG_ADDRESS="$WG_ADDRESS" \
  WG_MTU="$WG_MTU" \
  python3 "$SCRIPT_DIR/render_xray.py" > "$CONFIG"
  chmod 600 "$CONFIG"
  "$XRAY_BIN" run -test -c "$CONFIG" >/dev/null
}

write_xray_unit() {
  systemctl disable --now xray >/dev/null 2>&1 || true
  cat > /etc/systemd/system/xray-bs.service <<EOF
[Unit]
Description=Xray RU whitelisted entry (VLESS+Reality + WireGuard to NL)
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
  systemctl enable xray-bs >/dev/null 2>&1
  systemctl restart xray-bs
}

certificate_exists() {
  [ -n "$SUB_DOMAIN" ] && [ -f "/etc/letsencrypt/live/$SUB_DOMAIN/fullchain.pem" ]
}

obtain_certificate() {
  CERT_OK=0
  if [ -z "$SUB_DOMAIN" ] || [ "$SKIP_CERT" = "1" ]; then
    log "subscription TLS skipped (SUB_DOMAIN empty or SKIP_CERT=1)"
    return
  fi
  if certificate_exists; then
    CERT_OK=1
    log "reusing certificate for $SUB_DOMAIN"
    return
  fi
  local resolved
  resolved="$(getent ahostsv4 "$SUB_DOMAIN" 2>/dev/null | awk '{print $1; exit}')"
  if [ "$resolved" != "$PUBLIC_IP" ]; then
    log "WARN: $SUB_DOMAIN resolves to '${resolved:-nothing}', not $PUBLIC_IP"
    log "WARN: create an A record first; subscription will use HTTP for now"
    return
  fi
  log "requesting Let's Encrypt certificate for $SUB_DOMAIN"
  systemctl stop nginx >/dev/null 2>&1 || true
  if certbot certonly --standalone -d "$SUB_DOMAIN" --non-interactive \
      --agree-tos -m "${CERT_EMAIL:-admin@$SUB_DOMAIN}" \
      --preferred-challenges http; then
    CERT_OK=1
    install -d -m 755 /etc/letsencrypt/renewal-hooks/deploy
    cat > /etc/letsencrypt/renewal-hooks/deploy/bs-reload-nginx.sh <<'EOF'
#!/bin/sh
systemctl reload nginx 2>/dev/null || true
EOF
    chmod 755 /etc/letsencrypt/renewal-hooks/deploy/bs-reload-nginx.sh
  else
    log "WARN: certificate request failed; subscription will use HTTP"
  fi
}

proxy_locations() {
  cat <<EOF
    location ~ ^/(s|api|static|connect)/ {
        proxy_pass https://${BOT_UPSTREAM_IP};
        proxy_ssl_server_name on;
        proxy_ssl_name ${BOT_UPSTREAM_HOST};
        proxy_ssl_verify on;
        proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
        proxy_set_header Host ${BOT_UPSTREAM_HOST};
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_read_timeout 30s;
    }
    location = /health {
        proxy_pass https://${BOT_UPSTREAM_IP};
        proxy_ssl_server_name on;
        proxy_ssl_name ${BOT_UPSTREAM_HOST};
        proxy_ssl_verify on;
        proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
        proxy_set_header Host ${BOT_UPSTREAM_HOST};
    }
    location / {
        return 302 https://${BOT_UPSTREAM_HOST}/;
    }
EOF
}

write_nginx() {
  local stream_map sub_server
  if [ "$CERT_OK" = "1" ]; then
    stream_map="map \$ssl_preread_server_name \$bs_upstream {
        default 127.0.0.1:${INBOUND_PORT};
        ${SUB_DOMAIN} 127.0.0.1:8443;
    }"
    sub_server="server {
        listen 127.0.0.1:8443 ssl http2;
        server_name ${SUB_DOMAIN};
        ssl_certificate /etc/letsencrypt/live/${SUB_DOMAIN}/fullchain.pem;
        ssl_certificate_key /etc/letsencrypt/live/${SUB_DOMAIN}/privkey.pem;
$(proxy_locations)
    }"
  else
    stream_map="map \$ssl_preread_server_name \$bs_upstream {
        default 127.0.0.1:${INBOUND_PORT};
    }"
    sub_server=""
  fi

  cat > /etc/nginx/bs-stream.conf <<EOF
stream {
    ${stream_map}

    server {
        listen 443;
        proxy_pass \$bs_upstream;
        ssl_preread on;
    }
}
EOF

  rm -f /etc/nginx/sites-enabled/default
  {
    cat <<EOF
server {
    listen 80 default_server;
    server_name ${SUB_DOMAIN:-_};
$(proxy_locations)
}
EOF
    if [ -n "$sub_server" ]; then
      echo
      echo "$sub_server"
    fi
  } > /etc/nginx/conf.d/bs-sub.conf

  python3 - <<'PY'
from pathlib import Path

path = Path("/etc/nginx/nginx.conf")
text = path.read_text()
if "include /etc/nginx/bs-stream.conf;" not in text:
    if "http {" not in text:
        raise SystemExit("nginx.conf has no http block")
    text = text.replace(
        "http {",
        "include /etc/nginx/bs-stream.conf;\n\nhttp {",
        1,
    )
    path.write_text(text)
PY

  nginx -t
  systemctl enable nginx >/dev/null 2>&1
  systemctl restart nginx
}

tune_network() {
  cat > /etc/sysctl.d/99-bs-entry.conf <<'EOF'
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
net.core.rmem_max=16777216
net.core.wmem_max=16777216
net.ipv4.tcp_rmem=4096 87380 16777216
net.ipv4.tcp_wmem=4096 65536 16777216
EOF
  sysctl --system >/dev/null 2>&1 || true
  if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw allow 80/tcp >/dev/null || true
    ufw allow 443/tcp >/dev/null || true
  fi
}

smoke_test() {
  sleep 1
  local egress=""
  local attempt
  for attempt in 1 2 3; do
    egress="$(curl -4 -fsS --max-time 12 --socks5-hostname "127.0.0.1:${SOCKS_PORT}" \
      https://ipinfo.io/json 2>/dev/null \
      | python3 -c 'import sys,json; print(json.load(sys.stdin).get("ip",""))' 2>/dev/null || true)"
    [ -n "$egress" ] && break
    sleep 2
  done
  if [ -n "$egress" ]; then
    log "foreign egress via NL: $egress"
  else
    log "WARN: SOCKS smoke test failed; check the NL peer and udp/${NL_WG_ENDPOINT##*:}"
  fi
}

print_init() {
  detect_public_ip
  cat <<EOF

=== RU SIDE INITIALIZED ===
RU_IP=$PUBLIC_IP
RU_WG_PUBLIC_KEY=$RU_WG_PUBLIC_KEY
BS_UUID=$BS_UUID
REALITY_PUBLIC_KEY=$REALITY_PUBLIC_KEY
REALITY_SHORT_ID=$REALITY_SHORT_ID

Next on the NL node (78.17.16.23):
  RU_WG_PUBLIC_KEY=$RU_WG_PUBLIC_KEY RU_IP=$PUBLIC_IP bash nl_wg_setup.sh

Then back here:
  PHASE=finish NL_WG_PUBLIC_KEY=<NL public key> NL_WG_ENDPOINT=<NL ip:port> \\
    SUB_DOMAIN=<subscription domain> bash ru_entry_setup.sh
EOF
}

print_finish() {
  local sub_url
  if [ "$CERT_OK" = "1" ]; then
    sub_url="https://$SUB_DOMAIN"
  elif [ -n "$SUB_DOMAIN" ]; then
    sub_url="http://$SUB_DOMAIN"
  else
    sub_url="http://$PUBLIC_IP"
  fi
  cat > /root/bs-entry-bot.env <<EOF
BS_ENTRY_ENABLED=true
BS_ENTRY_HOST=$PUBLIC_IP
BS_ENTRY_PORT=443
BS_ENTRY_UUID=$BS_UUID
BS_ENTRY_PUBLIC_KEY=$REALITY_PUBLIC_KEY
BS_ENTRY_SHORT_ID=$REALITY_SHORT_ID
BS_ENTRY_SNI=$REALITY_SNI
BS_ENTRY_FLOW=xtls-rprx-vision
BS_ENTRY_REMARK=Мобильный (БС)
BS_ENTRY_SUB_URL=$sub_url
BS_ENTRY_SSH_HOST=$PUBLIC_IP
BS_ENTRY_SSH_PORT=22
BS_ENTRY_SSH_USER=root
# Заполните на боте: пароль root этой ноды.
BS_ENTRY_SSH_PASSWORD=
BS_ENTRY_API_SERVER=127.0.0.1:10085
BS_ENTRY_INBOUND_TAG=bs-in
BS_ENTRY_CLIENTS_FILE=/etc/xray-bs/clients.json
EOF
  chmod 600 /root/bs-entry-bot.env
  cat <<EOF

=== RU SIDE READY ===
Subscription base: $sub_url
Bot env written to /root/bs-entry-bot.env

Client link (Happ / Shadowrocket):
  vless://$BS_UUID@$PUBLIC_IP:443?encryption=none&type=tcp&security=reality&pbk=$REALITY_PUBLIC_KEY&sid=$REALITY_SHORT_ID&sni=$REALITY_SNI&fp=chrome&flow=xtls-rprx-vision#Mobile-BS

Copy the env block into /opt/wdtt-bot/.env, rebuild the bot, and flush sub:* keys.
EOF
}

main() {
  install_packages
  init_state
  load_state
  detect_public_ip

  if [ "$PHASE" = "init" ]; then
    print_init
    exit 0
  fi

  [ -n "${NL_WG_PUBLIC_KEY:-}" ] || die "NL_WG_PUBLIC_KEY is required for PHASE=finish"
  install_xray
  render_config
  write_xray_unit
  obtain_certificate
  write_nginx
  tune_network
  smoke_test
  systemctl is-active --quiet xray-bs || die "xray-bs is not running"
  systemctl is-active --quiet nginx || die "nginx is not running"
  print_finish
}

main
