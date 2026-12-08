# RU whitelisted entry — deployment runbook

One Russian VPS inside the carrier whitelist accepts VLESS+Reality from
phones, sends Russian destinations out directly (banks and Gosuslugi see a
RU IP), and tunnels everything else to the NL exit over WireGuard.

```
phone (Happ / Shadowrocket)
   │ VLESS+Reality, tcp/443, SNI ya.ru
   ▼
RU entry (Yandex Cloud, Moscow)     ← whitelisted AS200350 IP
   ├─ geosite:ru / geoip:ru / *.ru ─────────────► direct (RU IP)
   └─ everything else ── udp/51820 ──► NL 78.17.16.23 ──► internet
```

Files:

| File | Runs on | Purpose |
|---|---|---|
| `ru_entry_setup.sh` | RU VPS | Xray Reality, WireGuard client, nginx subscription proxy, BBR |
| `nl_wg_setup.sh` | NL node | WireGuard peer, NAT, port 51820 |
| `render_xray.py` | RU VPS | renders `/etc/bs-entry/xray.json` from env |
| `verify.py` | local clone | gates G1–G5 |

Requirements on the RU VPS: Ubuntu 22.04/24.04, root, public IPv4, a
whitelisted ASN (Yandex Cloud `ru-central1-a/b/d`). Minimum 1 vCPU / 1 GB /
10 GB. Open tcp/80, tcp/443, udp/51820 (egress only for 51820).

## 1. RU VPS: init

```bash
scp deploy/bs-entry/ru_entry_setup.sh deploy/bs-entry/render_xray.py root@<RU_IP>:/root/
ssh root@<RU_IP>
PHASE=init bash /root/ru_entry_setup.sh
```

Expected output:

```
=== RU SIDE INITIALIZED ===
RU_IP=<RU_IP>
RU_WG_PUBLIC_KEY=<base64>
BS_UUID=<uuid>
REALITY_PUBLIC_KEY=<base64>
REALITY_SHORT_ID=<hex>
```

The script installs xray, generates the UUID, Reality x25519 keypair, short
id and the WireGuard keypair, and stores them in `/etc/bs-entry/state.env`
(mode 600). Re-running `PHASE=init` reuses the file; `REGENERATE=1` makes new
credentials.

## 2. NL node: WireGuard peer

The NL node is `78.17.16.23` (`sub.ko-gateway.ru`, HOSTKEY B.V.). It is only
reachable from the bot server, so hop through it:

```bash
ssh root@2.56.120.156
ssh root@78.17.16.23
```

On the NL node:

```bash
RU_WG_PUBLIC_KEY=<from step 1> RU_IP=<RU_IP> bash /root/nl_wg_setup.sh
```

Copy the script first (`scp` to the bot server, then `scp` to NL). Expected:

```
=== NL SIDE READY ===
NL_WG_PUBLIC_KEY=<base64>
NL_WG_ENDPOINT=78.17.16.23:51820
```

What it does: installs `wireguard-tools`, creates `bs-nl` with address
`10.66.0.1/24`, listens on udp/51820, adds the RU peer `10.66.0.2/32`, turns
on forwarding and MASQUERADE, and applies BBR + fq. Re-running is safe.

If `ufw` is active and `RU_IP` was not passed, open udp/51820 manually.

## 3. RU VPS: finish

```bash
PHASE=finish \
  NL_WG_PUBLIC_KEY=<from step 2> \
  NL_WG_ENDPOINT=78.17.16.23:51820 \
  SUB_DOMAIN=m.ko-gateway.ru \
  CERT_EMAIL=admin@ko-gateway.ru \
  bash /root/ru_entry_setup.sh
```

This step:

- renders `/etc/bs-entry/xray.json` (Reality inbound on 10443, SOCKS smoke
  test on 127.0.0.1:10808, WireGuard outbound `wg-nl`);
- runs `xray run -test -c` before starting `xray-bs.service`;
- configures nginx stream: tcp/443 SNI-sniffing sends `SUB_DOMAIN` TLS to the
  local subscription server and everything else to the Reality inbound;
- requests a Let's Encrypt certificate if `SUB_DOMAIN` already resolves to
  the RU IP (otherwise the subscription stays on HTTP);
- proxies `/s/`, `/api/`, `/static/`, `/connect/`, `/health` to the bot on
  the NL node;
- applies BBR/fq and a 16 MB socket buffer;
- runs a SOCKS smoke test and prints `/root/bs-entry-bot.env`.

Expected tail:

```
instance is active: wg-nl egress via NL: 78.17.16.23
=== RU SIDE READY ===
Subscription base: https://m.ko-gateway.ru
Bot env written to /root/bs-entry-bot.env
```

If the smoke test warns, check in this order:

1. `wg show` on both sides — handshake must appear.
2. NL `ufw status` — udp/51820 open for the RU IP.
3. `journalctl -u xray-bs -n 50`.
4. `curl --socks5-hostname 127.0.0.1:10808 https://ipinfo.io/json`.

## 4. DNS

Create `m.ko-gateway.ru` → RU public IP **before** step 3 to get TLS in one
pass. If it was created later, re-run step 3 (it is idempotent) or run:

```bash
certbot certonly --standalone -d m.ko-gateway.ru
systemctl reload nginx
```

## 5. Activate in the bot

Copy `/root/bs-entry-bot.env` from the RU node into `/opt/wdtt-bot/.env` on
the bot server. Add the ruleset base manually:

```
BS_ENTRY_ENABLED=true
BS_ENTRY_HOST=<RU_IP>
BS_ENTRY_PORT=443
BS_ENTRY_UUID=<uuid>
BS_ENTRY_PUBLIC_KEY=<pbk>
BS_ENTRY_SHORT_ID=<sid>
BS_ENTRY_SNI=ya.ru
BS_ENTRY_FLOW=xtls-rprx-vision
BS_ENTRY_REMARK=Мобильный (БС)
BS_ENTRY_SUB_URL=https://m.ko-gateway.ru
SUB_RULESET_BASE=https://m.ko-gateway.ru
```

Restart and flush the subscription cache:

```bash
cd /opt/wdtt-bot/deploy
docker compose --project-directory /opt/wdtt-bot --file docker-compose.yml up -d --build
docker exec wdtt-redis redis-cli --scan --pattern 'sub:*' \
  | xargs -r docker exec -i wdtt-redis redis-cli del
```

Keep the Docker volume `wdtt-bot_bot-data` untouched; only `up -d --build`
and the redis key flush are needed.

## 5a. Per-user UUID sync

The shared `BS_ENTRY_UUID` / `RU_EXIT_UUID` is a bootstrap client only. Once
SSH access is configured, the bot gives every active customer a personal UUID
(`customers.vless_uuid`) and keeps the node client list in sync:

```
BS_ENTRY_SSH_HOST=<RU_IP>
BS_ENTRY_SSH_PORT=22
BS_ENTRY_SSH_USER=root
BS_ENTRY_SSH_PASSWORD=<root password>
BS_ENTRY_API_SERVER=127.0.0.1:10085
BS_ENTRY_INBOUND_TAG=bs-in
BS_ENTRY_CLIENTS_FILE=/etc/xray-bs/clients.json
RU_NODE_SYNC_ENABLED=true
RU_NODE_SYNC_INTERVAL_MIN=10
```

The worker (`app/services/ru_node_sync.py`) applies changes through the local
Xray API over SSH (`xray api adu/rmu`), so active sessions are not dropped and
the daemon is not restarted. It removes the bootstrap client (`bs-entry`) and
every expired or paused customer. The node API listens on loopback only; the
client list is mirrored to `clients.json` and restored on the next sync pass
after a reboot (bot start or the 10 min interval). The same block applies to
the RU exit node with `RU_EXIT_*` names and API port `10086`.

While `BS_ENTRY_ENABLED=false` the bot output is byte-identical to before:
no `0-bs-entry` outbound, RU domains on `direct`, no mobile link.

## 6. Phone test

Android: Happ → add subscription `https://m.ko-gateway.ru/s/<token>` → pick
«Мобильный (БС)». v2rayNG and NekoBox accept the same link.
iOS: Happ or Shadowrocket → same subscription URL → same profile.

Checks under the carrier whitelist:

| Check | Expected |
|---|---|
| `https://ipinfo.io/json` | `78.17.16.23` (NL) |
| `https://www.gosuslugi.ru` | opens, RU IP |
| bank app | opens, RU IP |
| `ping <RU_IP>` | matches the carrier RTT, usually 10–40 ms |
| `speed.cloudflare.com` | 5–20 MB test completes |

The subscription itself is served from `m.ko-gateway.ru`, which is the
whitelisted RU node, so the phone can always refresh it under БС.

## 7. Rollback

1. `BS_ENTRY_ENABLED=false` in `/opt/wdtt-bot/.env`, rebuild, flush `sub:*`.
2. RU node: `systemctl disable --now xray-bs nginx` (or destroy the VM).
3. NL node: `systemctl disable --now wg-quick@bs-nl`, remove
   `/etc/wireguard/bs-nl.conf` if the tunnel is retired.

No database changes, no migrations, no customer data touched.

## 8. No-VM fallback

If a Yandex Cloud VM is not possible, deploy `deploy/yc-xhttp-front` (needs
`yc` CLI and a cloud account). It terminates TLS on
`https://<id>.containers.yandexcloud.net`, proxies XHTTP to
`78.17.16.23:20500/20501`, and serves `/s/`, `/api/`, `/static/`,
`/connect/` from the bot. Then set:

```
VLESS_XHTTP_ENABLED=true
VLESS_XHTTP_HOST=<id>.containers.yandexcloud.net
VLESS_XHTTP_PORT=443
VLESS_XHTTP_PATH=/xhttp
VLESS_XHTTP_OF_PATH=/xhttp-of
SUB_RULESET_BASE=https://<id>.containers.yandexcloud.net
```

Slower than the VM (extra HTTP hop, container limits), but passes БС with
no Russian server.

## 9. Capacity

One 1 vCPU / 1 GB entry carries roughly 100–300 Mbit/s of WireGuard traffic
and several hundred mobile sessions. For 1000 users: 3–5 entries in the same
whitelisted ASN plus a shared NL exit (or several exits), and per-user UUID
sync to the entries (xray API over SSH) instead of the PoC shared UUID.

## Verification gates

```bash
python deploy/bs-entry/verify.py --bot
python deploy/bs-entry/verify.py --config
python deploy/bs-entry/verify.py --docs
python deploy/bs-entry/verify.py --tests
bash -n deploy/bs-entry/ru_entry_setup.sh
bash -n deploy/bs-entry/nl_wg_setup.sh
```

G6 (real phone under the carrier whitelist) requires the RU VPS; it cannot
run from the local clone.
