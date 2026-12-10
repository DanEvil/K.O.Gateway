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

log "ядро: BBR + UDP-буферы 32 МБ"
cat >/etc/sysctl.d/99-vpn-tuning.conf <<EOF
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr
net.core.rmem_max = 33554432
net.core.wmem_max = 33554432
net.ipv4.tcp_rmem = 4096 87380 33554432
net.ipv4.tcp_wmem = 4096 65536 33554432
net.ipv4.tcp_mtu_probing = 1
net.ipv4.tcp_fastopen = 3
net.ipv4.ip_forward = 1
EOF
sysctl --system >/dev/null 2>&1 || true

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
# Внутренняя сеть AIVPN (10.0.0.0/24): ответы сервера уходят в TUN, их не режем.
nft add rule inet vpn_egress out ip daddr 10.0.0.0/24 accept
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

log "Self-steal: сертификат, nginx 8444, Xray Reality 443 + fallback"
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
    listen 127.0.0.1:8444 ssl http2;
    server_name ${DOMAIN};
    ssl_certificate     /etc/ssl/vpn/${DOMAIN}.crt;
    ssl_certificate_key /etc/ssl/vpn/${DOMAIN}.key;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    # Буферы больших заголовков (Yandex CDN, облачные шлюзы).
    client_header_buffer_size 16k;
    large_client_header_buffers 8 64k;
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
  "policy": {
    "levels": {
      "0": {
        "handshake": 4,
        "connIdle": 120,
        "uplinkOnly": 2,
        "downlinkOnly": 5
      }
    }
  },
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
        "dest": "127.0.0.1:8444",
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
    url: https://127.0.0.1:8444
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

log "AIVPN (резервный движок, UDP ${AIVPN_PORT:-8443})"
if [ "${AIVPN_ENABLED:-0}" = "1" ]; then
  # Отдельный скрипт: его же можно безопасно запускать на живой ноде,
  # не перегенерируя NODE_UUID и не трогая Xray/nginx.
  AIVPN_SCRIPT="$(cd "$(dirname "$0")" && pwd)/aivpn_setup.sh"
  if [ -f "$AIVPN_SCRIPT" ]; then
    AIVPN_ENABLED=1 AIVPN_PORT="${AIVPN_PORT:-8443}" bash "$AIVPN_SCRIPT" \
      || err "AIVPN не установился (продолжаем)"
  else
    err "AIVPN: рядом нет aivpn_setup.sh — пропускаем"
  fi
fi

log "Watchdog: 443 + nginx 127.0.0.1:8444 + docker (каждые 30 секунд)"
cat >/usr/local/bin/vpn-watchdog.sh <<'WATCHDOG'
#!/usr/bin/env bash
# vpn-watchdog.sh — сторож ноды: слушает ли 443, жив ли локальный nginx
# на 127.0.0.1:8444, не упали ли docker-контейнеры с restart=always/unless-stopped.
set -uo pipefail

TAG="vpn-watchdog"
log() { logger -t "$TAG" "$*" 2>/dev/null || true; }

# 1. Порт 443: xray (TCP) и/или hysteria2 (UDP).
if ! ss -H -lntu 2>/dev/null | awk '{print $5}' | grep -qE '(^|:)443$'; then
  log "port 443 is not listening -> restart xray + hysteria-server"
  systemctl restart xray >/dev/null 2>&1 || log "xray restart failed"
  systemctl restart hysteria-server >/dev/null 2>&1 || log "hysteria restart failed"
fi

# 2. Self-steal / fallback: nginx на 127.0.0.1:8444.
if ! curl -ksSf --max-time 5 -o /dev/null https://127.0.0.1:8444/; then
  log "nginx 127.0.0.1:8444 is not answering -> restart nginx"
  if nginx -t >/dev/null 2>&1; then
    systemctl restart nginx >/dev/null 2>&1 || log "nginx restart failed"
  else
    log "nginx config test failed, restart skipped"
  fi
fi

# 3. Docker: поднять контейнеры с политикой always/unless-stopped, ушедшие в exited.
if command -v docker >/dev/null 2>&1; then
  while read -r cid; do
    [ -n "$cid" ] || continue
    policy="$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$cid" 2>/dev/null || echo none)"
    case "$policy" in
      always|unless-stopped)
        name="$(docker inspect -f '{{.Name}}' "$cid" 2>/dev/null || echo "$cid")"
        log "container ${name} is down (policy=${policy}) -> restart"
        docker restart "$cid" >/dev/null 2>&1 || log "docker restart failed: ${name}"
        ;;
    esac
  done < <(docker ps -a --filter "status=exited" --format '{{.ID}}' 2>/dev/null)
fi
WATCHDOG
chmod 0755 /usr/local/bin/vpn-watchdog.sh

cat >/etc/systemd/system/vpn-watchdog.service <<'UNIT'
[Unit]
Description=VPN node watchdog (443, nginx 8444, docker)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/vpn-watchdog.sh
Nice=10
IOSchedulingClass=idle
UNIT

cat >/etc/systemd/system/vpn-watchdog.timer <<'UNIT'
[Unit]
Description=Run vpn-watchdog every 30 seconds

[Timer]
OnBootSec=45s
OnUnitActiveSec=30s
AccuracySec=1s
Unit=vpn-watchdog.service

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now vpn-watchdog.timer >/dev/null 2>&1 || err "vpn-watchdog.timer не включился"
systemctl start vpn-watchdog.service >/dev/null 2>&1 || true

log "Итоговые параметры ноды (сохраните в админке):"
cat /root/vpn-node.env

PROVISION_RESULT_JSON="$(jq -n \
  --arg uuid "${NODE_UUID}" \
  --arg pbk "${REALITY_PUBLIC_KEY}" \
  --arg sid "${REALITY_SHORT_ID}" \
  --arg hy "${HYSTERIA_PASSWORD}" \
  --arg hyobfs "${HYSTERIA_OBFS_PASSWORD}" \
  --arg domain "${DOMAIN}" \
  --arg relay_host "${RELAY_HOST}" \
  --arg relay_port "${RELAY_PORT}" \
  --arg aivpn_port "${AIVPN_PORT:-8443}" \
  --arg aivpn_relay_port "${AIVPN_RELAY_PORT:-8001}" \
  '{uuid:$uuid, reality_pbk:$pbk, reality_sid:$sid, reality_sni:$domain,
    hysteria2_password:$hy, hysteria2_obfs:$hyobfs, relay_host:$relay_host,
    relay_port:($relay_port|tonumber), aivpn_port:($aivpn_port|tonumber),
    aivpn_relay_port:($aivpn_relay_port|tonumber)}')"
echo "PROVISION_RESULT_JSON=${PROVISION_RESULT_JSON}"

log "Firewall"
ufw allow 22/tcp || true
ufw allow 443/tcp || true
ufw allow 443/udp || true
ufw allow "${RELAY_PORT}/tcp" || true
if [ "${AIVPN_ENABLED:-0}" = "1" ]; then
  ufw allow "${AIVPN_PORT:-8443}/udp" || true
  # Форвардинг клиентов AIVPN (внутренняя сеть 10.0.0.0/24 -> интернет).
  ufw route allow from 10.0.0.0/24 || true
fi
ufw --force enable || true

log "готово: ${DOMAIN}, relay ${RELAY_HOST}:${RELAY_PORT}"
