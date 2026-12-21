# Мобильный обход белых списков (БС)

Цель: на Android и iOS один быстрый профиль, который работает под жёсткими
белыми списками оператора, отдаёт российским сайтам российский IP, а
остальной трафик ведёт через NL с минимальной задержкой.

## Коротко

Под БС оператор режет трафик по IP назначения. Наши серверы в Нидерландах
(`78.17.16.23`) и Финляндии (`2.56.120.156`) в белый список не входят,
поэтому прямой профиль на NL-подписку под БС мёртв. Обходные каналы:
WDTT (нужен вход VK в приложении), AIVPN и S3 Bypass — они ходят через
чужие whitelisted-сервисы и медленнее прямой ноды.

Быстрый путь один: поставить **вход в белом списке** — российскую ноду в
Yandex Cloud (AS200350), которая принимает VLESS+Reality и разводит трафик:

```
Android / iOS (Happ, Shadowrocket)
        │  VLESS + Reality, TCP 443, SNI ya.ru     ← whitelisted RU IP
        ▼
RU entry (Yandex Cloud, Москва)
        ├─ RU-домены, GeoIP RU, RU-приложения ──────────────► direct (RU IP)
        └─ всё остальное ── WireGuard 51820/udp ──► NL exit 78.17.16.23 ──► интернет
```

Одна нода решает обе задачи: это и вход из белого списка, и российский
выход для банков/Госуслуг. Отдельный `4-ru-exit` больше не нужен, если
включён `BS_ENTRY_ENABLED`.

## Что где стоит

| Узел | Роль | Доступность под БС |
|---|---|---|
| `2.56.120.156` (FI) | бот, API, подписка, платежи | нет |
| `78.17.16.23` (NL) | выход в интернет, XHTTP, S3 Bypass | нет |
| RU entry (Yandex Cloud) | вход из белого списка + RU-выход | да, при whitelisted ASN |
| Yandex Serverless Container | резервный whitelisted-вход без VPS | да, домен `*.containers.yandexcloud.net` |

Пока RU-ноды нет, под БС работают только обходные каналы: AIVPN, S3 Bypass
и WDTT со входом VK. Прямая NL-подписка под БС не работает.

## Почему именно Yandex Cloud

Белый список — это список IP/ASN, а не доменов. Обычный российский хостинг
(HOSTKEY Москва, Selectel, timeweb) в список не входит. Yandex Cloud и его
домены `*.containers.yandexcloud.net` — входят; на этом же построен
`deploy/yc-xhttp-front`. Поэтому:

- **быстрый вариант:** VM в Yandex Cloud, `ru-central1-a`, 1 vCPU / 1 ГБ /
  10 ГБ, Ubuntu 24.04, публичный IP. VLESS Reality на 443, WireGuard до NL.
- **без VM:** Yandex Serverless Container как TLS-фронт к XHTTP на NL.
  Скорость ниже (лишний HTTP-хоп и лимиты контейнера), но не нужно
  арендовать сервер.

Если оператор не пропускает Yandex Cloud VM по IP, а контейнер проходит —
используйте контейнер. Проверка одна: с телефона под БС открыть
`https://<домен>/health`; должен вернуться `200`.

## Почему это быстро

- Клиент → RU entry: 10–40 мс в зависимости от региона и оператора.
- RU entry → NL: 20–40 мс по WireGuard (UDP, без двойного TLS).
- Итого 30–80 мс до NL-выхода; для банков и Госуслуг отвечает RU-нода
  напрямую, без второго хопа.
- Reality + Vision не делает TLS-in-TLS, WireGuard в ядре — минимум CPU.
- BBR + fq на обоих концах, MTU 1420, keepalive 25 с.
- 1 vCPU Yandex Cloud держит ориентировочно 100–300 Мбит/с на WireGuard;
  для мобильного профиля и 47 клиентов этого с запасом.

Чего не делаем: не заворачиваем весь трафик в обходные каналы (медленно), не
ставим RU-ноду вне белого списка (бесполезно), не используем Reality с
чужим SNI на заблокированном IP (IP всё равно режется).

## Android и iOS

| Платформа | Клиент | Что импортировать |
|---|---|---|
| Android | K.O. Gateway, v2rayNG, NekoBox | ссылку «Мобильный (БС)» или подписку с RU-домена |
| iOS | K.O. Gateway (WDTT), Shadowrocket | ту же ссылку/подписку; Shadowrocket удобен для ручного выбора |

Порядок:

1. Установить клиент.
2. Импортировать подписку `https://<RU-домен>/s/<token>` (или вставить
   `vless://...` вручную).
3. Выбрать профиль «Мобильный (БС)».
4. Проверить: `ipinfo.io` для иностранного сайта показывает NL IP,
   банк/Госуслуги открываются и видят RU IP.

Подписка на RU-домене — это тот же `/s/{token}` бота, nginx на RU-ноде
проксирует `/s/`, `/api/`, `/static/`, `/connect/` на NL. Поэтому правила
`.srs` тоже грузятся с whitelisted-домена (`SUB_RULESET_BASE`).

## Развёртывание

Пошаговый runbook с командами и ожидаемым выводом:
[`deploy/bs-entry/README.md`](../deploy/bs-entry/README.md).

Кратко:

```bash
# 1. RU VPS (Yandex Cloud), root
PHASE=init bash ru_entry_setup.sh
# записать RU_WG_PUBLIC_KEY, BS_UUID, REALITY_PUBLIC_KEY, REALITY_SHORT_ID

# 2. NL (78.17.16.23), root
RU_WG_PUBLIC_KEY=<...> RU_IP=<RU IP> bash nl_wg_setup.sh
# записать NL_WG_PUBLIC_KEY и NL_WG_ENDPOINT

# 3. RU VPS, root
PHASE=finish NL_WG_PUBLIC_KEY=<...> NL_WG_ENDPOINT=<ip:51820> \
  SUB_DOMAIN=m.ko-gateway.ru bash ru_entry_setup.sh
```

DNS: `m.ko-gateway.ru` A → публичный IP RU-ноды. Сертификат Let's Encrypt
скрипт получает сам; если DNS ещё не готов, подписка останется на HTTP.

## Активация в боте

Скопировать `/root/bs-entry-bot.env` с RU-ноды в `/opt/wdtt-bot/.env`:

```
BS_ENTRY_ENABLED=true
BS_ENTRY_HOST=<RU IP>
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

Пересборка и сброс кэша:

```bash
cd /opt/wdtt-bot/deploy
docker compose --project-directory /opt/wdtt-bot --file docker-compose.yml up -d --build
docker exec wdtt-redis redis-cli --scan --pattern 'sub:*' | xargs -r docker exec -i wdtt-redis redis-cli del
```

Пока `BS_ENTRY_ENABLED=false`, подписка и маршруты для 47 клиентов не
меняются. Включение добавляет outbound `0-bs-entry` первым в `auto-select`
и переводит RU-домены на него; остальное может идти напрямую в NL, когда
БС не активен.

## Проверка

На RU-ноде:

```bash
systemctl status xray-bs nginx
curl -s --socks5-hostname 127.0.0.1:10808 https://ipinfo.io/json
# ожидаем NL IP 78.17.16.23 для иностранного сайта
curl -s --socks5-hostname 127.0.0.1:10808 https://api.ipify.org
```

В подписке:

```bash
curl -s -A 'sing-box 1.11' https://m.ko-gateway.ru/s/<token>?platform=android | \
  python3 -m json.tool | grep -E '0-bs-entry|geosite-ru' -A2
```

На телефоне:

- иностранный сайт → NL IP;
- `https://www.gosuslugi.ru` / банк → открывается, IP российский;
- скорость: `speed.cloudflare.com` (5–20 МБ), задержка: `ping` до RU-ноды.

## Откат

1. `BS_ENTRY_ENABLED=false` в `/opt/wdtt-bot/.env`, пересборка, очистка
   `sub:*` — подписка возвращается к прежнему виду.
2. На RU-ноде: `systemctl disable --now xray-bs nginx` (или удалить VM).
3. На NL: `systemctl disable --now wg-quick@bs-nl` и удалить
   `/etc/wireguard/bs-nl.conf`, если туннель больше не нужен.

Данные клиентов не трогаются: схема БД не меняется, `bot.db` остаётся на
месте, миграций нет.

## Ёмкость и 1000 пользователей

- Одна RU-нода 1 vCPU / 1 ГБ — ориентировочно 100–300 Мбит/с и несколько
  сотен мобильных сессий; для 1000 пользователей нужен пул из 3–5 входов
  в одном whitelisted ASN и общий NL-выход (или несколько выходов).
- UUID на PoC общий (`BS_ENTRY_UUID`). Для 1000 пользователей нужен
  per-user sync на RU-ноду (xray API + SSH) или отдельный auth-сервис.
- NL-узел 1 vCPU / 1.9 ГБ с 83% диска уже тесен; при росте — второй выход
  и балансировка на клиенте/сервере.

## Резерв без VM (Yandex Serverless Container)

`deploy/yc-serverless` поднимает в Yandex Cloud Xray-контейнер, который
терминирует TLS на `https://<id>.containers.yandexcloud.net`, принимает
VLESS XHTTP `packet-up` и уходит на NL Reality `78.17.16.23:443`. Бот ставит
этот выход первым в `auto-select` (тег `0-yc-serverless`), а health-checker
каждые 4 минуты прогревает контейнер, чтобы клиент не ловил холодный старт.

```bash
cd deploy/yc-serverless
export YC_SERVERLESS_UUID=<uuid-клиента>
export NL_UUID=<NODE_UUID с ноды>
export NL_PUBLIC_KEY=<REALITY_PUBLIC_KEY>
export NL_SHORT_ID=<REALITY_SHORT_ID>
export NL_SNI=<DOMAIN>
./deploy_yc.sh
```

Скрипт печатает домен контейнера; в `.env` на боте:

```
YC_SERVERLESS_HOST=<id>.containers.yandexcloud.net
YC_SERVERLESS_PATH=/api/v1/stream
YC_SERVERLESS_UUID=<uuid-клиента>
YC_WARMUP_ENABLED=true
```

Пустой `YC_SERVERLESS_HOST` выключает ветку. Подробности, проверка подписки и
ограничения — в `deploy/yc-serverless/README.md`.

## S3 Bypass (протокол fedarisha)

Резервный маршрут без собственного TCP-входа: Xray-клиент складывает поток в
бакет Timeweb Cloud, приёмник на NL-ноде читает бакет и выходит в интернет.
Для оператора это HTTPS к `s3.twcstorage.ru`, то есть обычный российский
объектный сервис; своего порта на NL у маршрута нет.

Как устроено:

- `fedarisha`-сессии живут в `<S3_PREFIX><S3_USER_ID>/sessions/<id>/`;
  на приёмнике `storage.prefix = S3_PREFIX`, а `clients[].id = S3_USER_ID`.
- Android (KOGateway/Rawline) получает нативный outbound `s3bypass` с
  `storage` и `tuning` — его читает RawlineCore.
- iOS не умеет `s3bypass`: PacketTunnel поднимает `S3Core.xcframework`
  (Xray-core fedarisha) с SOCKS-инбаундом `127.0.0.1:19002`, а профиль
  отправляет туда обычный `socks`-outbound `0-s3-bypass`. Параметры едут
  заголовком `X-S3-Config` (base64url JSON).
- Полный `X-S3-Config` теперь отдаётся на `/s/{token}` всем платформам
  (Android, Windows, iOS), если собран S3-конфиг; не-iOS клиенты его
  игнорируют, а iOS/PacketTunnel использует для запуска S3-движка.
- Stock-клиенты маршрут не видят; перед `sing-box check` outbound
  вырезается по `type`.

`.env` на боте:

```
S3_BYPASS_ENABLED=true
S3_ENDPOINT=https://s3.twcstorage.ru
S3_BUCKET=<bucket>
S3_ACCESS_KEY=<key>
S3_SECRET_KEY=<secret>
S3_REGION=ru-1
S3_PREFIX=wdtt/
S3_USER_ID=main
S3_SESSIONS_DIR=sessions
S3_POLL_INTERVAL_MS=150
S3_IOS_SOCKS_PORT=19002
```

Приёмник — Xray из ветки Fedarisha с inbound-протоколом `fedarisha`
(`clients: [{id: "<S3_USER_ID>"}]`, `storage.prefix = S3_PREFIX`).
Готовый конфиг и systemd-юнит: `deploy/fedarisha/` (`server.json.example`,
`xray-fedarisha.service`, пошаговая установка в `README.md`).
Health-checker проверяет доступность `S3_ENDPOINT:443` и снимает маршрут
после трёх сбоев, как у остальных протоколов.

## Что нужно от оператора

- Аккаунт Yandex Cloud с биллингом **или** готовый VPS в whitelisted ASN
  (IP + root-пароль).
- DNS-запись `m.ko-gateway.ru` → IP RU-ноды (для HTTPS-подписки).
- Телефон под БС для финального теста Android/iOS.

Без этого код и скрипты готовы, но финальный gate G6 (end-to-end на
телефоне) остаётся открытым.
