# K.O. Gateway — Telegram Mini App + PWA

Продажа VPN-подписок через **Telegram Mini App** и автономный **PWA-сайт** на одном
FastAPI-сервере (порт 8080). Текстового чат-бота (`aiogram`) больше нет: Telegram
используется только для `initData`, сервисных уведомлений и алертов админам.

## Возможности

- **Mini App / PWA**: 4 вкладки — Главная, Тарифы, Бонусы и Семья, Помощь; установка
  на домашний экран, Dark Bento + Glassmorphism (`#090D16`, карточки 20px, blur 14px),
  тактильный отклик Telegram, кнопка «🔔 Экстренные уведомления» с подсказкой для iOS Safari.
- **Умная подписка `/s/{token}`**: sing-box-конфиг под Android (Rawline), iOS
  (Happ/sing-box) и Windows (Hiddify, `mixed-in` + `set_system_proxy`),
  `auto-select` (urltest) + `reserve-manual` (selector), кэш 10 минут.
- **Windows без установки**: `connect.ps1` скачивает ядро, подставляет конфиг и
  поднимает локальный прокси `127.0.0.1:2080`; реестр системного прокси
  сохраняется и восстанавливается по `Ctrl+C`. Готовая команда — `windows_ps_command`
  в `/api/v1/me`.
- **Протоколы**: VLESS Reality, Hysteria2, VLESS XHTTP/HTTP, WS, OpenFlux,
  TrustTunnel, S3 Bypass, AmneziaWG, AnyTLS, MRTT/FreeTurn, DNSTT.
- **Маршрутизация РФ**: `.ru/.рф/.su`, Ozon, Wildberries, Госуслуги, Сбербанк и
  пользовательские домены — напрямую; DNS `local`; внешний DNS — DoH `1.1.1.1`;
  реклама и торренты блокируются; IPv6 закрыт; TLS Fragment + h2mux/padding.
- **Гео-балансировка**: ближайшая к IP клиента нода (`GeoLite2-City.mmdb`, формула гаверсинусов + загрузка канала) ставится первой в `auto-select`.
- **0-RTT и маскировка**: WS Early Data 2 КБ, randomized uTLS-отпечаток, локальный dnsmasq-кэш (10 000 записей, min-TTL 300 с) на нодах.
- **DNS-блоклист**: реклама отсекается NXDOMAIN на устройстве; hosts-сервер держит IP Telegram/подписки/облачного шлюза при подмене DNS.
- **Аварийный Web Push**: PWA подписывается на FCM/APNs, админка рассылает резервный домен/ключ; Service Worker кэширует конфиг и показывает уведомление.
- **Биллинг**: ЮKassa (СБП/карта, чеки 54-ФЗ, автопродление по `payment_method_id`),
  крипто-резерв CryptoBot/Heleket, промокоды, пауза, обещанный платёж, Win-back.
- **Безопасность**: Fernet-шифрование чувствительных полей, Redis circuit breaker,
  anti-abuse на перебор токенов, лимит устройств по `x-hwid`/UA+подсеть,
  Anti-Trial Farming, OTP-вход по email.
- **Админка**: 10 протоколов + релей, health-check и перепроверка, загрузка APK/EXE/ZIP,
  выручка/конверсия/Android-iOS-Windows/UTM-ROI, промокоды, компенсации,
  авто-деплой ноды с прогресс-баром (`provision-status/{task_id}`).
- **Воркеры**: зеркало `.srs`, ротация доменов, health-check 60 с, GC ключей >7 дней,
  зашифрованные бэкапы каждые 12 ч, напоминания 24 ч/2 ч, Win-back через 3 дня,
  автопродление раз в час.

## Структура

```
app/
  core/        config, security, logger, circuit_breaker, events
  db/          database, models, migrations/, repositories/
  services/    node_manager, node_provisioner, yookassa_service,
               subscription, sub_generator, device_limiter, tg_notifier
  web/         routes/, middlewares/, static/ (PWA, downloads, rulesets)
  workers/     health_checker, ruleset_updater, backup_worker, gc_worker,
               expiry_notifier, winback_notifier, autorenew_worker
  main.py
deploy/        Dockerfile, docker-compose.yml, nginx.conf, update.sh, node_setup.sh, aivpn_setup.sh
legacy_archive/  старые Android/iOS/панель — в образ не попадает
tests/         pytest
```

## Быстрый старт (Docker)

```bash
git clone https://github.com/DanEvil/WDTT-Telegram-bot.git
cd WDTT-Telegram-bot
cp .env.example .env
nano .env                 # TELEGRAM_BOT_TOKEN, ADMIN_IDS, YOOKASSA_*, DB_ENCRYPTION_KEY
chmod 600 .env
docker compose --project-directory . --file deploy/docker-compose.yml up -d --build
```

Сервис слушает только `127.0.0.1:8080`; наружу — через nginx из `deploy/nginx.conf`.
База и `.srs` живут в docker-томах `bot-data` и `rulesets-data`.

Обновление:

```bash
./deploy/update.sh    # бэкап bot.db -> git pull -> build -> alembic upgrade head -> restart
```

## Ключевые переменные `.env`

| Переменная | Назначение |
|---|---|
| `TELEGRAM_BOT_TOKEN` | проверка `initData` Mini App и сервисные уведомления |
| `ADMIN_IDS` | Telegram ID админов через запятую |
| `DB_ENCRYPTION_KEY` | Fernet-ключ шифрования БД |
| `DB_PATH` / `DATABASE_URL` | SQLite (по умолчанию) или PostgreSQL |
| `REDIS_URL` | Redis для кэша, лимитов и circuit breaker |
| `YOOKASSA_SHOP_ID`, `YOOKASSA_SECRET_KEY` | приём платежей |
| `YOOKASSA_SEND_RECEIPT`, `YOOKASSA_VAT_CODE` | чеки 54-ФЗ |
| `SUB_DOMAIN`, `SUB_DOMAINS` | домен подписки и резервные домены |
| `VLESS_*` | Reality/XHTTP/WS-параметры |
| `HYSTERIA2_*` | Hysteria2 (UDP, salamander) |
| `CLOUD_GATEWAY_HOST` | облачный шлюз Yandex/VK Cloud для XHTTP в белых списках |
| `GEOIP_DB_PATH` | локальная `GeoLite2-City.mmdb` для гео-балансировки |
| `SUBSCRIPTION_HOST_IP`, `CLOUD_GATEWAY_IP`, `DNS_STATIC_HOSTS` | статические IP для hosts-резолвера |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | Web Push для аварийной доставки конфигов |
| `EXTRA_SINGBOX_OUTBOUNDS` | JSON-массив резервных outbound'ов |
| `STRICT_DEVICE_LIMIT` | блокировать устройства сверх лимита |
| `BACKUP_CHAT_ID` | получатель зашифрованных бэкапов |
| `SMTP_*`, `OTP_DEBUG` | вход по email |
| `UTM_COSTS` | JSON затрат по `utm_source` для ROI |

Полный список — в `.env.example`.

VAPID-ключи для Web Push генерируются командой `python -m py_vapid --applicationServerKey`; публичный ключ отдаётся клиенту, приватный хранится только в `.env`.

## Основные маршруты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/miniapp/` | Mini App/PWA |
| GET | `/s/{token}` | умная подписка sing-box |
| GET | `/connect/{token}` | редирект в Rawline/sing-box |
| GET | `/download` | APK и инструкции |
| GET | `/sos` | лёгкая аварийная оплата по токену (<15 КБ) |
| GET | `/terms`, `/privacy` | оферта и политика конфиденциальности |
| GET | `/static/downloads/connect.ps1` | PowerShell-клиент с активным доменом |
| GET | `/api/v1/status` | статус клиента и сети |
| POST | `/api/v1/{pause,resume,promise,repair,devices/reset}` | режимы подписки |
| POST | `/api/v1/settings/{low-data,expert,custom-direct}` | экономный режим, режим эксперта, свои сайты |
| POST | `/api/v1/terms/accept` | фиксация согласия (`agreed_to_terms_at`) |
| POST | `/api/v1/subscription/upgrade-devices` | докупка устройств (addon, срок не меняется) |
| GET/POST | `/api/v1/family` | семейные ссылки |
| POST | `/api/v1/auth/email/otp/{send,verify}` | вход по email |
| POST | `/api/v1/public/extend-by-token` | продление по токену |
| GET | `/api/v1/admin/stats` | выручка, конверсия, платформы, UTM/ROI |
| GET | `/api/v1/admin/protocols-health` | матрица 10 протоколов + релей |
| POST | `/api/v1/admin/protocols/{toggle,recheck}` | управление протоколами |
| POST | `/api/v1/admin/upload-apk` | загрузка Rawline.apk |
| POST | `/api/v1/admin/nodes/provision` | авто-деплой ноды по SSH (`async_mode` → `task_id`) |
| GET | `/api/v1/admin/nodes/provision-status/{task_id}` | прогресс деплоя ноды |
| GET | `/api/v1/push/vapid-public-key` | публичный VAPID-ключ для PWA |
| POST | `/api/v1/push/subscribe` | подписка устройства на Web Push |
| POST | `/api/v1/admin/push-emergency-config` | аварийная рассылка домена/ключа |

## Тесты

```bash
python -m pytest -v
```

Покрыты: шифрование и миграции, генерация конфигов Android/iOS/Windows и `sing-box check`,
лимитер устройств и семейные слоты, Anti-Trial/Anti-Abuse, пауза, обещанный платёж,
промокоды, OTP, идемпотентность вебхука ЮKassa, PWA, `/sos`, `/terms`, `/privacy`,
PowerShell-клиент, апгрейд устройств и прогресс авто-деплоя нод.

`sing-box check` выполняется только если бинарник `sing-box` есть в `PATH`
(в Docker он ставится в `deploy/Dockerfile`).

## Безопасность

- Секреты не хранятся в репозитории: `.env`, `*.db`, `*.apk`, ключи и логи исключены
  из git и Docker-контекста.
- `.env` держите с правами `600`; `DB_ENCRYPTION_KEY` не меняйте после первого запуска.
- `/metrics` закрыт в nginx; на маршрутах `/s/`, `/connect/`, `/api/v1/auth/`
  access-логи отключены, чтобы токены не попадали в логи.
- Миграции Alembic аддитивные: `customers`, `expires_at`, платежи и рефералы
  не удаляются и не обнуляются.
