#!/usr/bin/env bash
# NL side of the mobile whitelist entry: WireGuard peer + NAT for the RU entry.
#
# Run on the NL exit node (78.17.16.23) as root:
#   RU_WG_PUBLIC_KEY=<from ru_entry_setup.sh> RU_IP=<RU VPS public IP> \
#     bash nl_wg_setup.sh
#
# Re-running is safe: the keypair and service are reused, and wg-quick
# removes the old iptables rules before adding the new ones.
set -euo pipefail

WG_IFACE="${WG_IFACE:-bs-nl}"
WG_PORT="${WG_PORT:-51820}"
WG_NET="${WG_NET:-10.66.0.0/24}"
RU_WG_IP="${RU_WG_IP:-10.66.0.2}"
NL_WG_IP="${NL_WG_IP:-10.66.0.1}"
RU_IP="${RU_IP:-}"
RU_WG_PUBLIC_KEY="${RU_WG_PUBLIC_KEY:-}"
NL_PUBLIC_IP="${NL_PUBLIC_IP:-}"

log() { echo "[bs-nl] $*"; }
die() { echo "[bs-nl] ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = "0" ] || die "run as root"
[ -n "$RU_WG_PUBLIC_KEY" ] || die "RU_WG_PUBLIC_KEY is required (printed by ru_entry_setup.sh PHASE=init)"
[ "${#WG_IFACE}" -le 15 ] || die "WG_IFACE must be <= 15 characters"

if ! command -v wg >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y >/dev/null
  apt-get install -y wireguard-tools iptables curl >/dev/null
fi

install -d -m 700 /etc/wireguard
KEY_FILE="/etc/wireguard/${WG_IFACE}.key"
PUB_FILE="/etc/wireguard/${WG_IFACE}.pub"
if [ ! -s "$KEY_FILE" ]; then
  umask 077
  wg genkey > "$KEY_FILE"
fi
wg pubkey < "$KEY_FILE" > "$PUB_FILE"
chmod 600 "$KEY_FILE"
chmod 644 "$PUB_FILE"
NL_WG_PUBLIC_KEY="$(cat "$PUB_FILE")"
WG_PRIVATE_KEY="$(cat "$KEY_FILE")"

WAN="$(ip -4 route show default | awk '{print $5; exit}')"
[ -n "$WAN" ] || die "cannot detect the default network interface"

CONF="/etc/wireguard/${WG_IFACE}.conf"
cat > "$CONF" <<EOF
[Interface]
Address = ${NL_WG_IP}/24
ListenPort = ${WG_PORT}
PrivateKey = ${WG_PRIVATE_KEY}
PostUp = sysctl -w net.ipv4.ip_forward=1; iptables -A FORWARD -i %i -j ACCEPT; iptables -A FORWARD -o %i -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT; iptables -t nat -A POSTROUTING -s ${WG_NET} -o ${WAN} -j MASQUERADE
PostDown = iptables -D FORWARD -i %i -j ACCEPT; iptables -D FORWARD -o %i -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT; iptables -t nat -D POSTROUTING -s ${WG_NET} -o ${WAN} -j MASQUERADE

[Peer]
PublicKey = ${RU_WG_PUBLIC_KEY}
AllowedIPs = ${RU_WG_IP}/32
EOF
chmod 600 "$CONF"

cat > /etc/sysctl.d/99-bs-wg.conf <<'EOF'
net.ipv4.ip_forward=1
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
EOF
sysctl --system >/dev/null 2>&1 || true

systemctl enable "wg-quick@${WG_IFACE}" >/dev/null 2>&1
systemctl restart "wg-quick@${WG_IFACE}"
systemctl is-active --quiet "wg-quick@${WG_IFACE}" || die "wg-quick@${WG_IFACE} failed to start"

if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  if [ -n "$RU_IP" ]; then
    ufw allow from "$RU_IP" to any port "$WG_PORT" proto udp >/dev/null || true
  else
    log "RU_IP not set; open udp/${WG_PORT} for the RU entry manually"
  fi
fi

if [ -z "$NL_PUBLIC_IP" ]; then
  NL_PUBLIC_IP="$(curl -4 -fsS --max-time 8 https://ifconfig.me 2>/dev/null || true)"
fi
if [ -z "$NL_PUBLIC_IP" ]; then
  NL_PUBLIC_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')"
fi

log "interface $WG_IFACE is active"
wg show "$WG_IFACE" || true
cat <<EOF

=== NL SIDE READY ===
NL_WG_PUBLIC_KEY=$NL_WG_PUBLIC_KEY
NL_WG_ENDPOINT=${NL_PUBLIC_IP}:${WG_PORT}

Next: on the RU VPS run
  PHASE=finish NL_WG_PUBLIC_KEY=$NL_WG_PUBLIC_KEY NL_WG_ENDPOINT=${NL_PUBLIC_IP}:${WG_PORT} \\
    SUB_DOMAIN=<subscription domain> bash ru_entry_setup.sh
EOF
