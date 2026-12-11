#!/usr/bin/env bash
# install_whitelist_bridges.sh — установка headless-мостов обхода белых списков
# на зарубежную ноду (78.17.16.23 — NL exit).
#
# Мосты туннелируют трафик через звонки Яндекс.Телемост, WB Stream и VK Call,
# выглядя для оператора как обычная видеосвязь из белого списка.
#
# Использование:
#   BRIDGE_NODE_HOST=78.17.16.23 BRIDGE_NODE_USER=root \
#     BRIDGE_NODE_PASSWORD=<ssh-pass> bash deploy/install_whitelist_bridges.sh
#
# Переменные:
#   BRIDGE_REPO          — репозиторий с мостами (по умолчанию silenceremember/whitelist-bypass-certbuild)
#   BRIDGE_BRANCH        — ветка (по умолчанию main)
#   BRIDGE_INSTALL_DIR   — директория установки (по умолчанию /opt/whitelist-bypass)
#   BRIDGE_LINKS_FILE    — файл со ссылками комнат (по умолчанию /var/run/whitelist-bypass/active_links.txt)
set -euo pipefail

log() { echo -e "\033[1;34m[+]\033[0m $*"; }
err() { echo -e "\033[1;31m[!]\033[0m $*" >&2; }

[ "$(id -u)" = "0" ] || { err "запускать от root"; exit 1; }

BRIDGE_REPO="${BRIDGE_REPO:-https://github.com/silenceremember/whitelist-bypass-certbuild.git}"
BRIDGE_BRANCH="${BRIDGE_BRANCH:-main}"
BRIDGE_INSTALL_DIR="${BRIDGE_INSTALL_DIR:-/opt/whitelist-bypass}"
BRIDGE_LINKS_FILE="${BRIDGE_LINKS_FILE:-/var/run/whitelist-bypass/active_links.txt}"
BRIDGE_SYSTEMD_SERVICES="${BRIDGE_SYSTEMD_SERVICES:-wbstream-bridge telemost-bridge vk-bridge}"

export DEBIAN_FRONTEND=noninteractive

log "обновление пакетов и установка зависимостей"
apt-get update -y
apt-get install -y --no-install-recommends \
  curl ca-certificates tar git build-essential gcc cargo rustc \
  openssl libssl-dev pkg-config systemd

log "создание директорий"
mkdir -p "$BRIDGE_INSTALL_DIR"
mkdir -p "$(dirname "$BRIDGE_LINKS_FILE")"
touch "$BRIDGE_LINKS_FILE"
chmod 644 "$BRIDGE_LINKS_FILE"

log "клонирование репозитория мостов"
if [ ! -d "$BRIDGE_INSTALL_DIR/.git" ]; then
  git clone --depth 1 --branch "$BRIDGE_BRANCH" "$BRIDGE_REPO" "$BRIDGE_INSTALL_DIR" \
    || { err "не удалось клонировать $BRIDGE_REPO"; exit 1; }
else
  git -C "$BRIDGE_INSTALL_DIR" fetch --depth 1 origin "$BRIDGE_BRANCH"
  git -C "$BRIDGE_INSTALL_DIR" checkout -f "$BRIDGE_BRANCH"
  git -C "$BRIDGE_INSTALL_DIR" pull --depth 1 origin "$BRIDGE_BRANCH" || true
fi

log "сборка headless-бинарников"
cd "$BRIDGE_INSTALL_DIR"
if [ -f ./build-headless.sh ]; then
  chmod +x ./build-headless.sh
  ./build-headless.sh \
    || err "build-headless.sh завершился с ошибкой (продолжаем)"
else
  err "build-headless.sh не найден в репозитории (продолжаем)"
fi

# Проверяем Presence бинарников
for bin in headless-telemost-creator headless-wbstream-creator headless-vk-creator; do
  if [ ! -x "$BRIDGE_INSTALL_DIR/$bin" ]; then
    err "бинарник $bin не найден после сборки"
  else
    log "бинарник $bin готов"
  fi
done

log "создание systemd-сервисов для мостов"
for svc in $BRIDGE_SYSTEMD_SERVICES; do
  case "$svc" in
    wbstream-bridge)
      BIN="headless-wbstream-creator"
      DESC="WB Stream headless bridge"
      ;;
    telemost-bridge)
      BIN="headless-telemost-creator"
      DESC="Яндекс.Телемост headless bridge"
      ;;
    vk-bridge)
      BIN="headless-vk-creator"
      DESC="VK Call headless bridge"
      ;;
    *)
      err "неизвестный сервис $svc, пропускаю"
      continue
      ;;
  esac

  if [ ! -x "$BRIDGE_INSTALL_DIR/$BIN" ]; then
    err "бинарник $BIN не найден, сервис $svc не будет создан"
    continue
  fi

  cat >"/etc/systemd/system/$svc.service" <<UNIT
[Unit]
Description=$DESC
Documentation=https://github.com/silenceremember/whitelist-bypass-certbuild
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
WorkingDirectory=$BRIDGE_INSTALL_DIR
ExecStart=$BRIDGE_INSTALL_DIR/$BIN \
  --resources moderate \
  --write-file $BRIDGE_LINKS_FILE \
  --room \${${svc^^}_ROOM:-} \
  --tm-link \${${svc^^}_TM_LINK:-}
Restart=always
RestartSec=10
TimeoutStopSec=15
LimitNOFILE=65535
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=full
ReadWritePaths=$BRIDGE_INSTALL_DIR $(dirname "$BRIDGE_LINKS_FILE")

[Install]
WantedBy=multi-user.target
UNIT

  log "сервис $svc создан (/etc/systemd/system/$svc.service)"
done

systemctl daemon-reload

for svc in $BRIDGE_SYSTEMD_SERVICES; do
  case "$svc" in
    wbstream-bridge) BIN="headless-wbstream-creator" ;;
    telemost-bridge) BIN="headless-telemost-creator" ;;
    vk-bridge) BIN="headless-vk-creator" ;;
    *) continue ;;
  esac
  if [ -x "$BRIDGE_INSTALL_DIR/$BIN" ]; then
    systemctl enable "$svc" >/dev/null 2>&1 || true
    systemctl restart "$svc" >/dev/null 2>&1 || {
      err "сервис $svc не запустился, смотрите: journalctl -u $svc -n 30"
    }
    sleep 1
    if systemctl is-active --quiet "$svc"; then
      log "сервис $svc активен"
    else
      err "сервис $svc не активен после запуска"
    fi
  fi
done

log "firewall: открываем порты мостов (если ufw)"
if command -v ufw >/dev/null 2>&1; then
  ufw allow 22/tcp || true
  # Мосты могут использовать произвольные порты — открываем диапазон 30000-30100
  ufw allow 30000:30100/tcp || true
  ufw allow 30000:30100/udp || true
fi

log "готово: мосты установлены в $BRIDGE_INSTALL_DIR"
log "ссылки комнат: $BRIDGE_LINKS_FILE"
log ""
log "Переменные для .env на управляющем сервере:"
log "  BRIDGE_NODE_HOST=<IP ноды>"
log "  BRIDGE_NODE_PORT=22"
log "  BRIDGE_NODE_USER=root"
log "  BRIDGE_NODE_PASSWORD=<ssh пароль или ключ>"
log "  BRIDGE_LINKS_FILE=$BRIDGE_LINKS_FILE"
log "  WB_BRIDGE_ENABLED=true"
log "  WB_BRIDGE_LINK=wbstream://<ссылка из active_links.txt>"
log "  TELEMOST_BRIDGE_ENABLED=true"
log "  TELEMOST_BRIDGE_LINK=https://yandex.ru/.../<ссылка комнаты>"
log "  VK_BRIDGE_LINK=https://vk.com/.../<ссылка звонка>"
