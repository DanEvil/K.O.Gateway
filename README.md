# WDTT Telegram-бот продажи подписок

Telegram-бот, который продаёт подписки на VPN-панель [WDTT](https://github.com/ildarmaga/wdtt).
Клиент оплачивает тариф через **ЮKassa**, бот автоматически создаёт/продлевает пользователя
в панели и выдаёт ссылки для подключения iOS/Android.

> Бот управляет панелью через её REST API (логин/пароль админа из `.env`) — сам код панели не нужен.

## Возможности

- **Постоянное reply-меню** (`is_persistent`): кнопки всегда свёрнуты в плашку снизу и не пропадают.
- **Автоочистка чата**: при переходе в другой пункт меню (или `/start`) бот удаляет всю старую переписку, включая нажатую кнопку; клавиатура остаётся на месте.
- **Покупка тарифов**: список тарифов из БД (CRUD в админке) или `PLANS_JSON` в `.env`.
- **Пробный период**: один раз на пользователя (по умолчанию 3 дня, 5 ГБ, 1 устройство — настраивается).
- **Реферальная программа**: ссылка `https://t.me/<bot>?start=ref_<tg_id>`, +3 дня подписки после первой оплаты приглашённого.
- **Подарочные подписки** (админ): любая длительность по Telegram ID, дни суммируются, клиент получает уведомление.
- **Несколько серверов WDTT**: панель с наименьшей загрузкой выбирается автоматически; серверы добавляются из админки.
- **Платформенные ссылки**: для iOS и Android берутся со страницы подписки панели; при недоступности — откат на универсальную `wdtt://`.
- **Публичная подписка `/sub/{token}`**: учитывает платформу клиента; для VLESS TLS/TCP выдаёт JSON sing-box, а при другой конфигурации сохраняет выдачу ссылок панели.
- **vk_hash автоматически**: если `WDTT_VK_HASH` не задан, бот создаёт VK-вызов через панель (`POST /panel/api/vk/call/create`); пустые значения и плейсхолдер `VK_HASH` отбрасываются.
- **Инструкция в боте**: только Android (CSQTT / WDTT APK) и iOS (TestFlight) — с кликабельными ссылками и тремя пошаговыми скриншотами с подписями.
- **Оплата ЮKassa** (REST API v3, `capture=true`): webhook (рекомендуется) или опрос платежей по интервалу.
- **Админ-панель**: статистика, клиенты, продление/отзыв/подарок, серверы, тарифы.

## Меню бота

| Кнопка | Для кого | Описание |
|---|---|---|
| 🎁 Пробный период | клиент | бесплатный пробник (один раз) |
| 🛒 Купить | клиент | выбор тарифа → ссылка на оплату ЮKassa |
| 👤 Моя подписка | клиент | срок, трафик, устройства, ссылки `wdtt://` |
| 👥 Рефералы | клиент | реферальная ссылка и число приглашённых |
| 📖 Инструкция | клиент | подключение Android/iOS + скриншоты |
| ❓ Помощь | клиент | краткая справка |
| ⚙️ Админка | админ | переход в админ-клавиатуру |
| 📊 Статистика | админ | клиенты, серверы, платежи, выручка |
| 👥 Клиенты | админ | список активных (до 100) |
| ⛔ Отозвать | админ | отзыв подписки по Telegram ID |
| ➕ Продлить | админ | продление: «ID дней» |
| 🎁 Подарить | админ | подарочная подписка: ID, затем дни |
| 🖥 Серверы | админ | список серверов WDTT и их загрузка |
| ➕ Добавить сервер | админ | 4 шага: имя, URL, логин, пароль |
| 🗑 Удалить сервер | админ | удаление сервера по ID |
| 🗂 Тарифы | админ | список тарифов |
| ➕ Добавить тариф | админ | 6 шагов: ID, название, дни, цена, ГБ, устройства |
| ✏️ Изменить тариф | админ | правка дней/цены/трафика/устройств |
| 🗑 Удалить тариф | админ | удаление тарифа по ID |
| 🏠 Главное меню | админ | выход в клиентское меню |

## Установка (Linux VPS, Docker)

```bash
git clone https://github.com/DanEvil/WDTT-Telegram-bot.git
cd WDTT-Telegram-bot
cp .env.example .env
nano .env
chmod 600 .env
./deploy/deploy.sh
```

Проверка состояния:

```bash
docker compose --file deploy/docker-compose.yml logs -f wdtt-bot
```

## Ручная установка (Docker)

```bash
git clone https://github.com/DanEvil/WDTT-Telegram-bot.git && cd WDTT-Telegram-bot
cp .env.example .env
nano .env                 # токен бота, админ ID, ЮKassa, WDTT-панель
chmod 600 .env
docker compose --project-directory . --file deploy/docker-compose.yml up -d --build
```

| Действие | Команда |
|---|---|
| логи | `docker compose --file deploy/docker-compose.yml logs -f wdtt-bot` |
| перезапуск | `docker compose --file deploy/docker-compose.yml restart` |
| остановить | `docker compose --file deploy/docker-compose.yml down` |
| обновить | `./deploy/update.sh` |

Особенности обвязки:

- SQLite-база живёт в docker-томе (`wdtt-bot_bot-data:/app/data/bot.db`);
- сессии сайта хранятся в этой же SQLite-базе, переживают перезапуск и общие для экземпляров, использующих один файл БД;
- сайт, Mini App, webhook, healthcheck и метрики обслуживает один FastAPI-процесс на порту 8080;
- Docker использует bridge-сеть; на хост проброшен только `127.0.0.1:8080:8080`, остальные сервисы доступны лишь внутри сети;
- текущая SQLite-схема обновляется аддитивно; данные `customers`, `expires_at` и `payments` не удаляются;
- контейнер работает от непривилегированного пользователя;
- `.env` не коммитится и содержит секреты — держите сервер под доступом.

## Переменные окружения

| Переменная | Описание |
|---|---|
| `TELEGRAM_BOT_TOKEN` | токен бота от @BotFather |
| `ADMIN_IDS` | Telegram ID админов через запятую (узнать: @userinfobot) |
| `YOOKASSA_SHOP_ID` | shopId ЮKassa |
| `YOOKASSA_SECRET_KEY` | ключ ЮKassa (`test_...` / `live_...`) |
| `RETURN_URL` | ссылка на бота (`https://t.me/YourBot`) |
| `WDTT_BASE_URL` | URL панели WDTT, например `https://1.2.3.4:2860/wdtt` |
| `WDTT_USERNAME` / `WDTT_PASSWORD` | учётка админа панели |
| `WDTT_VERIFY_SSL` | `false`, если самоподписанный сертификат |
| `WDTT_VK_HASH` | опционально: фиксированный vk_hash; иначе бот запрашивает VK-вызов сам |
| `VLESS_ENABLED` | включает VLESS-профили |
| `VLESS_SERVER` / `VLESS_PORT` | адрес и порт принадлежащего оператору VLESS-узла |
| `VLESS_UUID` | UUID клиента, если `VLESS_PER_USER=false` |
| `VLESS_SECURITY` / `VLESS_PROTOCOL` / `VLESS_TLS` | sing-box-профиль `/sub/{token}` генерируется только для `tls` + `tcp` при `VLESS_TLS=true`; другие режимы оставляют выдачу ссылок панели |
| `VLESS_PER_USER` | `true` — персональный UUID создаётся при первом запросе подписки, если VLESS API/SSH настроен |
| `PLANS_JSON` | опционально: JSON со списком тарифов (иначе дефолт из `plans.py`) |
| `TRIAL_DAYS` / `TRIAL_TRAFFIC_GB` / `TRIAL_MAX_DEVICES` | параметры пробного периода (3 / 5 / 1) |
| `REFERRAL_REWARD_*` | дневная/трафик/устройства награды рефереру |
| `WEBHOOK_ENABLED` | `true` — принимать webhook ЮKassa |
| `WEBHOOK_PATH` | маршрут webhook ЮKassa (`/yookassa`) на общем сервере |
| `WEBHOOK_SKIP_IP_CHECK` | `true` — отключить IP-whitelist ЮKassa (только локальная разработка!) |
| `APP_HOST` / `APP_PORT` | FastAPI bind address and port (defaults `0.0.0.0:8080`) |
| `POLL_INTERVAL` | интервал опроса платежей в секундах (пока webhook выключен) |
| `DB_PATH` | путь к SQLite (в Docker — `/app/data/bot.db`) |
| `DATABASE_URL` | async URL PostgreSQL (`postgresql+asyncpg://...`) или SQLite; пустое значение использует `DB_PATH` |
| `DB_ENCRYPTION_KEY` | обязательный ключ Fernet для паролей панелей/SSH; сгенерируйте через `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` и сохраните резервную копию |
| `LOG_FILE` | путь к файлу логов (пусто = только stdout); ротация `LOG_MAX_BYTES`/`LOG_BACKUP_COUNT` |
| `METRICS_ENABLED` | `true` — включить эндпоинт `/metrics` в формате Prometheus на порту приложения |
| `METRICS_TOKEN` | если задан — `/metrics` требует `Authorization: Bearer <токен>`; без токена метрики отдаются только с localhost |
| `PANEL_CHECK_INTERVAL` | интервал проверки доступности панелей, сек (60) |
| `PANEL_FAIL_ALERT_THRESHOLD` | сколько неудач подряд → алерт админам (3) |
| `SUB_DOMAIN` / `SUB_PATH` | единый домен подписки (Subscription Proxy через nginx+Lua+Redis) |
| `REDIS_URL` / `REDIS_SUB_TTL` | Redis для маппинга sub_id → панель; текст подписки кешируется 600 секунд |
| `USE_REDIS_STORAGE` | `true` — FSM в Redis (multi-instance), иначе MemoryStorage |
| `WEBAPP_ENABLED` | `true` — включить Telegram Mini App |
| `WEBAPP_ENABLED` | `true` — включить Telegram Mini App |
| `MINIAPP_URL` | публичный HTTPS-URL приложения (напр. `https://app.yourdomain.com`) — без него бот покажет обычное меню |
| `SITE_URL` | публичный HTTPS-адрес сайта; проксируйте его на `127.0.0.1:8080` |
| `WEB_COOKIE_SECURE` | `true` — cookie сайта доступны только через HTTPS (по умолчанию); для локальной разработки по HTTP задайте `false` |

Тарифы по умолчанию (100 ₽ / 30 дн, 300 ₽ / 90 дн, 600 ₽ / 180 дн, 1200 ₽ / 365 дн; трафик безлимит, до 3 устройств) задаются в `plans.py` и редактируются из админки.

Перед обновлением схемы или шифрованием сделайте резервную копию `bot.db`. Для существующей установки:

```bash
alembic upgrade head
python -m scripts.encrypt_server_passwords
```

Для SQLite поле `DATABASE_URL` можно оставить пустым. `DB_ENCRYPTION_KEY` должен быть установлен до запуска и оставаться неизменным; потеря ключа лишит доступа к сохранённым паролям панелей.

Если используется внешний nginx/Lua subscription proxy, обновите его Redis lookup для маппинга `sub_id` на `submap:{sub_id}`. Ключ `sub:{token}` теперь зарезервирован для кэша готового текста подписки; без обновления внешнего proxy его маршрутизация может перестать работать.

Публичный `/sub/{token}` определяет Android/iOS по `User-Agent`; платформу также можно задать параметром `?platform=android` или `?platform=ios`. Для явно настроенного VLESS TLS/TCP-узла endpoint возвращает sing-box JSON, отдельно кэширует профили по платформе на 600 секунд и передаёт `Profile-Title`, `Profile-Update-Interval` и `Subscription-Userinfo`. При других настройках остаётся выдача существующей платформенной ссылки панели. Персональный VLESS UUID создаётся при первом запросе, если включён `VLESS_PER_USER`; sing-box-генератор намеренно ограничен обычным TLS/TCP и не формирует Reality, OpenFlux или альтернативные туннели.

## Настройка ЮKassa

1. В личном кабинете возьмите `shopId` и **секретный ключ** рабочего магазина (для тестов — тестовые).
2. Рекомендуемый режим — **webhook**: добавьте URL `https://<ваш-домен>/yookassa`
   (событие `payment.succeeded`) и включите `WEBHOOK_ENABLED=true`. Nginx/Caddy
   проксирует запрос на `127.0.0.1:8080`.
3. Без webhook бот сам опрашивает статусы каждые `POLL_INTERVAL` секунд — ничего дополнительно включать не нужно.

## Настройка панели WDTT

1. Панель должна отвечать по `WDTT_BASE_URL` (обычно `https://IP:2860/wdtt`).
2. Проверьте лимит inbound (`max_users`) — это максимум активных пользователей для этого сервера.
3. Внутренний адрес панели не меняйте без необходимости; при изменении обновите `WDTT_BASE_URL`.
4. Самоподписанный сертификат → `WDTT_VERIFY_SSL=false`.

## Telegram Mini App (веб-приложение внутри Telegram)

Вместо чата с кнопками пользователи открывают полноценное приложение (тёмная тема Telegram).
Публичный сайт (`SITE_URL`) и Mini App (`MINIAPP_URL`) работают через один FastAPI-порт
`8080`. Направьте оба домена на `127.0.0.1:8080`; приложение различает Mini App по
домену из `MINIAPP_URL`. Для доступа по одному домену Mini App также доступен по пути
`/miniapp/`. Сайт показывает страницу с тарифами и входом; Mini App использует Telegram
WebApp `initData`.

1. **BotFather** → `/mybots` → ваш бот → **Menu Button** → **Configure menu button** → выберите **Web App** и укажите `MINIAPP_URL` (или оставьте кнопку в `/start` — бот отправит «🚀 Открыть приложение»).
2. В `.env`:
   ```env
   WEBAPP_ENABLED=true
   MINIAPP_URL=https://app.yourdomain.com
   ```
3. **nginx/caddy** проксирует `https://app.yourdomain.com` → `127.0.0.1:8080` (HTTPS обязателен, Telegram не открывает http).
4. Оплата — ЮKassa с переходом на страницу подтверждения платежа.
5. Auth в приложении — валидация `initData` (HMAC-SHA256 по токену бота), сессия 7 дней.

Вход на сайт по email/паролю и вход через Telegram работают независимо. После явной
привязки Telegram к аккаунту сайта сайт и Mini App используют общий профиль подписки.
Если у обоих аккаунтов уже есть отдельные подписки, платежи или пробный период,
привязка останавливается без переноса данных — аккаунты должен проверить администратор.

API для фронтенда: `POST /api/auth`, `GET /api/me`, `GET /api/plans`, `POST /api/trial`, `POST /api/pay/yookassa`, `GET /api/referrals`, `POST /api/check_payment`.

## Мобильные приложения (Android / iOS)

Исходники прежних нативных оболочек перемещены в `legacy_archive/Android/` и
`legacy_archive/IOS/` и не входят в Docker-образ.
Обе открывают сайт `https://auth.ko-gateway.ru` (вход через Telegram, профиль,
ссылки подключения, оплата, рефералы, админ-панель) и перехватывают ссылки
`wdtt://` / `qwdtt://` — открывают внешний клиент WDTT или копируют ссылку в буфер.

| Папка | Стек | Универсальность | Сборка |
|---|---|---|---|
| `legacy_archive/Android/` | Kotlin, AGP 8.7.3, WebView | archived source | `gradle assembleRelease` (JDK 17 + Android SDK) |
| `legacy_archive/IOS/` | Swift / UIKit + WKWebView | archived source | Xcode 15+ на macOS → Product → Archive (.ipa) |

Подробности — в `legacy_archive/Android/README.md` и `legacy_archive/IOS/README.md`.

## Структура проекта

```
app/main.py             # FastAPI-приложение, lifespan для Telegram и APScheduler
app/core/               # Pydantic settings, безопасность, logging
app/db/                 # SQLite schema/access, migrations and repository exports
app/services/           # WDTT, YooKassa, subscription and link services
app/bot/handlers/       # Telegram user/admin handlers
app/web/routes/         # Mini App, website, webhooks and monitoring
app/web/static/         # фронтенд сайта и Mini App
app/workers/            # workers scheduled by APScheduler
deploy/                 # Dockerfile, Compose, nginx and deployment scripts
legacy_archive/         # archived clients and unrelated deployment utilities
metrics.py              # метрики Prometheus (счётчики, gauge, гистограммы)
plans.py                # тарифы (дефолт или PLANS_JSON)
smoke_test.py           # smoke-тесты без доступа к реальным API
```

БД: `bot.db` (в Docker — `/app/data/bot.db` в томе `wdtt-bot_bot-data`). Инициализация
сохраняет существующие записи и добавляет недостающие столбцы/индексы; таблица `payments`
и сроки `customers.expires_at` не пересоздаются. Пароли подключения к панели хранятся в БД —
берегите доступ к серверу.

## Обновление

```bash
# Linux (VPS), в каталоге работающего бота:
./deploy/update.sh   # обновление и перезапуск Docker Compose
```

Если каталог был скопирован вручную, укажите `REPO_URL`.

## Запуск без Docker

```bash
python -m venv .venv
source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

## Тесты

```bash
pip install -r requirements.txt
python smoke_test.py   # ALL SMOKE TESTS PASSED
```

Проверяются: SQLite, конфиг/тарифы, парсер ссылок `wdtt://` и платформенные ссылки, vk_hash, FSM-поток покупок, webhook-эндпоинт ЮKassa — всё на заглушках, без реальных API и сети.

## Лицензия

Код бота предоставляется «как есть» для собственного использования. Панель WDTT распространяется под GNU GPL v3.
