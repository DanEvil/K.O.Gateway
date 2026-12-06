#!/usr/bin/env bash
# node_setup.sh — подготовка нового VPS под VPN-ноду.
# Использование:
#   RELAY_HOST=168.80.1.143 bash node_setup.sh
# Переменные:
#   DOMAIN          — реальный сайт для self-steal на 443 (по умолчанию example.com)
#   XRAY_VERSION    — ставить xray-core (по умолчанию latest)
#   SING_BOX_VERSION— версия sing-box (для валидации/резерва)
#   WARP=1          — поднять WARP-клиент (warp-clean outbound)
set -euo pipefail

log() { echo -e "\033[1;34m[+]\033[0m $*"; }
err() { echo -e "\033[1;31m[!]\033[0m $*" >&2; }

[ "$(id -u)" = "0" ] || { err "запускать от root"; exit 1; }

DOMAIN="${DOMAIN:-example.com}"
RELAY_HOST="${RELAY_HOST:-168.80.1.143}"
RELAY_PORT="${RELAY_PORT:-8000}"
WARP="${WARP:-0}"

export DEBIAN_FRONTEND=noninteractive

log "пакеты"
apt-get update -y
apt-get install -y --no-install-recommends \
  curl ca-certificates tar unzip jq ufw nftables iptables iproute2 \
  openssl nginx dnsmasq dnsutils

log "BBR + UDP-буферы 16 МБ"
cat >/etc/sysctl.d/99-vpn-tuning.conf <<EOF
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.ipv4.tcp_rmem = 4096 87380 16777216
net.ipv4.tcp_wmem = 4096 65536 16777216
net.ipv4.tcp_mtu_probing = 1
net.ipv4.tcp_fastopen = 3
net.ipv4.ip_forward = 1
EOF
sysctl --system >/dev/null

log "DNS-кэш dnsmasq (127.0.0.1:53, 10000 записей)"
mkdir -p /etc/dnsmasq.d
cat >/etc/dnsmasq.d/ko-cache.conf <<EOF
listen-address=127.0.0.1
bind-interfaces
port=53
cache-size=10000
min-cache-ttl=300
no-resolv
server=77.88.8.8
server=8.8.8.8
EOF
systemctl enable dnsmasq >/dev/null 2>&1 || true
systemctl restart dnsmasq || err "dnsmasq не запустился"
if ! dig +short +time=2 +tries=1 example.com @127.0.0.1 | grep -q .; then
  err "dnsmasq не отвечает на 127.0.0.1:53"
fi
# Системный резолвер ноды -> локальный кэш (с бэкапом и проверкой).
if [ -f /etc/resolv.conf ] || [ -L /etc/resolv.conf ]; then
  cp -L /etc/resolv.conf /etc/resolv.conf.ko-bak 2>/dev/null || true
  rm -f /etc/resolv.conf
  printf 'nameserver 127.0.0.1\noptions timeout:2 attempts:2\n' >/etc/resolv.conf
  if ! getent hosts example.com >/dev/null 2>&1; then
    err "резолвер 127.0.0.1 не работает — возвращаю прежний resolv.conf"
    if [ -f /etc/resolv.conf.ko-bak ]; then cp /etc/resolv.conf.ko-bak /etc/resolv.conf; fi
  fi
fi

log "egress-фильтр от абузов"
nft add table inet vpn_egress 2>/dev/null || true
nft flush table inet vpn_egress 2>/dev/null || true
nft 'add chain inet vpn_egress out { type filter hook output priority 0; policy accept; }'
# Локальный DNS/OpenFlux не фильтруем.
nft add rule inet vpn_egress out oif lo accept
# SMTP и приватные сети — запрет
nft add rule inet vpn_egress out tcp dport '{ 25, 465, 587 }' reject
nft add rule inet vpn_egress out ip daddr '{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16 }' reject
# Торрент-порты (типовые) — запрет исходящих
nft add rule inet vpn_egress out tcp dport '{ 6881-6999, 51413 }' reject
nft add rule inet vpn_egress out udp dport '{ 6881-6999, 51413 }' reject
# Разрешаем релей и апдейты
nft add rule inet vpn_egress out ip daddr "${RELAY_HOST}" tcp dport "${RELAY_PORT}" accept

log "Docker"
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker

log "Xray-core"
if ! command -v xray >/dev/null 2>&1; then
  bash -c "$(curl -fsSL https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install
fi

log "sing-box"
SING_BOX_VERSION="${SING_BOX_VERSION:-1.14.7}"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) SB_ARCH=amd64 ;;
  aarch64|arm64) SB_ARCH=arm64 ;;
  *) err "неизвестная архитектура $ARCH"; exit 1 ;;
esac
if ! command -v sing-box >/dev/null 2>&1; then
  curl -fsSL "https://github.com/SagerNet/sing-box/releases/download/v${SING_BOX_VERSION}/sing-box-${SING_BOX_VERSION}-linux-${SB_ARCH}.tar.gz" \
    | tar -xz -C /tmp
  install -m 0755 "/tmp/sing-box-${SING_BOX_VERSION}-linux-${SB_ARCH}/sing-box" /usr/local/bin/sing-box
  rm -rf /tmp/sing-box*
fi

log "OpenFlux"
if [ -n "${OPENFLUX_INSTALL_URL:-}" ] && ! command -v openflux >/dev/null 2>&1; then
  curl -fsSL "${OPENFLUX_INSTALL_URL}" | bash || err "OpenFlux install failed (продолжаем)"
fi

log "Hysteria2"
if ! command -v hysteria >/dev/null 2>&1; then
  bash -c "$(curl -fsSL https://get.hy2.sh/)"
fi

log "Self-steal: сертификат, nginx 8443, Xray Reality 443 + fallback"
mkdir -p /etc/ssl/vpn /var/www/selfsteal /usr/local/etc/xray /etc/hysteria
if [ ! -f "/etc/ssl/vpn/${DOMAIN}.crt" ]; then
  openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
    -days 3650 -subj "/CN=${DOMAIN}" \
    -keyout "/etc/ssl/vpn/${DOMAIN}.key" -out "/etc/ssl/vpn/${DOMAIN}.crt" >/dev/null 2>&1
fi
if [ ! -f /var/www/selfsteal/index.html ]; then
  cat >/var/www/selfsteal/index.html <<EOF
<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>${DOMAIN}</title></head><body><h1>${DOMAIN}</h1></body></html>
EOF
fi
cat >/etc/nginx/sites-available/selfsteal <<EOF
server {
    listen 127.0.0.1:8443 ssl http2;
    server_name ${DOMAIN};
    ssl_certificate     /etc/ssl/vpn/${DOMAIN}.crt;
    ssl_certificate_key /etc/ssl/vpn/${DOMAIN}.key;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    root /var/www/selfsteal;
    location / { try_files \$uri \$uri/ /index.html; }
}
EOF
ln -sf /etc/nginx/sites-available/selfsteal /etc/nginx/sites-enabled/selfsteal
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx || true

if [ ! -f /root/vpn-node.env ]; then
  NODE_UUID="$(xray uuid)"
  KEYS="$(xray x25519)"
  PRIVATE_KEY="$(echo "$KEYS" | awk '/[Pp]rivate/{print $NF; exit}')"
  PUBLIC_KEY="$(echo "$KEYS" | awk '/[Pp]ublic/{print $NF; exit}')"
  SHORT_ID="$(openssl rand -hex 8)"
  HY_PASSWORD="$(openssl rand -hex 16)"
  HY_OBFS_PASSWORD="$(openssl rand -hex 16)"
  cat >/root/vpn-node.env <<EOF
NODE_UUID=${NODE_UUID}
REALITY_PRIVATE_KEY=${PRIVATE_KEY}
REALITY_PUBLIC_KEY=${PUBLIC_KEY}
REALITY_SHORT_ID=${SHORT_ID}
HYSTERIA_PASSWORD=${HY_PASSWORD}
HYSTERIA_OBFS_PASSWORD=${HY_OBFS_PASSWORD}
DOMAIN=${DOMAIN}
EOF
  chmod 600 /root/vpn-node.env
fi
. /root/vpn-node.env

cat >/usr/local/etc/xray/config.json <<EOF
{
  "log": {"loglevel": "warning"},
  "dns": {"servers": ["127.0.0.1"], "queryStrategy": "UseIP"},
  "inbounds": [{
    "listen": "0.0.0.0",
    "port": 443,
    "protocol": "vless",
    "settings": {
      "clients": [{"id": "${NODE_UUID}", "flow": "xtls-rprx-vision"}],
      "decryption": "none"
    },
    "streamSettings": {
      "network": "tcp",
      "security": "reality",
      "realitySettings": {
        "show": false,
        "dest": "127.0.0.1:8443",
        "xver": 1,
        "serverNames": ["${DOMAIN}"],
        "privateKey": "${REALITY_PRIVATE_KEY}",
        "shortIds": ["${REALITY_SHORT_ID}"]
      }
    },
    "sniffing": {"enabled": true, "destOverride": ["http", "tls", "quic"]}
  }],
  "outbounds": [{"protocol": "freedom", "tag": "direct"}]
}
EOF
systemctl enable xray >/dev/null 2>&1 || true
systemctl restart xray

cat >/etc/hysteria/config.yaml <<EOF
listen: :443
auth:
  type: password
  password: ${HYSTERIA_PASSWORD}
obfs:
  type: salamander
  salamander:
    password: ${HYSTERIA_OBFS_PASSWORD}
tls:
  cert: /etc/ssl/vpn/${DOMAIN}.crt
  key: /etc/ssl/vpn/${DOMAIN}.key
masquerade:
  type: proxy
  proxy:
    url: https://127.0.0.1:8443
    insecure: true
EOF
systemctl enable hysteria-server >/dev/null 2>&1 || true
systemctl restart hysteria-server || true

log "WARP (proxy mode, 127.0.0.1:40000)"
if [ "$WARP" = "1" ]; then
  if ! command -v warp-cli >/dev/null 2>&1; then
    curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg \
      | gpg --dearmor -o /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
    echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $(. /etc/os-release; echo "$VERSION_CODENAME") main" \
      >/etc/apt/sources.list.d/cloudflare-client.list
    apt-get update -y && apt-get install -y cloudflare-warp
  fi
  warp-cli --accept-tos registration new || true
  warp-cli --accept-tos mode proxy || true
  warp-cli --accept-tos proxy port 40000 || true
  warp-cli --accept-tos connect || true
fi

log "Итоговые параметры ноды (сохраните в админке):"
cat /root/vpn-node.env

log "Firewall"
ufw allow 22/tcp || true
ufw allow 443/tcp || true
ufw allow 443/udp || true
ufw allow "${RELAY_PORT}/tcp" || true
ufw --force enable || true

log "готово: ${DOMAIN}, relay ${RELAY_HOST}:${RELAY_PORT}"
