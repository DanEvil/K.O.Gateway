# K.O. Gateway — текущее состояние

Дата: 08.12.2026. Сводка по локальным репозиториям, без данных продакшена.

## 1. Компоненты

| Компонент | Где | Роль |
|---|---|---|
| Бот + API | FI `2.56.120.156` | Python-сервис: заявки, платежи, веб-кабинет, генерация подписок, админка. SQLite в томе `wdtt-bot_bot-data`, Redis 7. |
| Подписка | бот, `/s/{token}` | Отдаёт sing-box JSON (Android/iOS/Windows) или base64-список VLESS (`format=vless`, Happ). Кэш Redis 600 с, заголовок `Profile-Update-Interval: 6`. |
| NL exit | `78.17.16.23` | Выход в интернет: VLESS Reality, XHTTP, OpenFlux, резервы. Под белыми списками напрямую недоступен. |
| RU entry | Yandex Cloud (план) | Вход из белого списка: VLESS Reality на 443, RU-домены напрямую, остальное через WireGuard в NL. Код и скрипты готовы, не развёрнуто. |
| YC Serverless Container | Yandex Cloud (план) | Резервный whitelisted-вход TLS→XHTTP на NL без VM. |
| Android-клиент | `KOGateway-Client` | K.O. Gateway 1.0.0, пакет `ru.kogateway.client`, release-подпись, sideload. |
| Windows-клиент | `KOGateway-Client/windows` | K.O. Gateway 1.0.0 (Rust + egui), транспорт AIVPN, Wintun, portable zip, ключ `aivpn://`. |
| iOS-клиент | `WDTT-Telegram-bot-main/ios_client` | XcodeGen + sing-box/Libbox, набор VLESS. Сборка требует macOS/Xcode и подписи. |

## 2. Как клиент получает конфиг

1. Клиент запрашивает `/s/{token}`.
2. Бот определяет платформу по User-Agent: `iPhone`/`iPad`/`iOS`/`Darwin`/`Happ` → iOS (проверяется первым), `Rawline`/`Android`/`OkHttp`/`KOGateway` → Android; `Windows` → Windows; иначе iOS.
3. Android получает sing-box JSON. Клиент раскладывает каждый outbound в отдельный профиль группы, группы `urltest`/`selector` отбрасывает и строит свои.
4. iOS получает JSON без нативных транспортов; WDTT идёт слотом `socks` на loopback, а сам ключ — заголовком `X-WDTT-Link`. Windows получает тот же JSON без нативных транспортов. `format=vless` отдаёт base64-список VLESS-ссылок для Happ/v2ray-клиентов.

Состав Android-подписки (по мере включённости):

- WDTT — нативный `wdttplus`, первым в `auto-select`;
- BS entry — VLESS Reality RU-ноды, первым в `auto-select` (флаг `BS_ENTRY_ENABLED`);
- VLESS Reality (основной NL), geo-нода, cloud gateway, VLESS XHTTP;
- Hysteria2;
- OpenFlux — нативный outbound `openflux` (для остальных клиентов — `openflux://v1/...`);
- AIVPN — нативный outbound `aivpn`, Base64URL JSON без padding; мёртвый ключ в подписку не попадает;
- RU exit `4-ru-exit` — только ручной выбор и RU-маршрут (флаг `RU_EXIT_ENABLED`), UUID у каждого клиента свой;
- резервы: VLESS WS, TrustTunnel, S3 Bypass, AmneziaWG, AnyTLS, DNSTT + `EXTRA_SINGBOX_OUTBOUNDS`;
- MRTT — нативный outbound `mrtt` (DTLS-SRTP через TURN звонков VK/MAX), добавляется супервайзером с авторестартом;
- маршрут: RU-домены/GeoIP RU/RU-приложения → RU-плечо или direct, реклама и BitTorrent режутся, остальное → `auto-select`.

## 3. Каналы и через что ходят

| Канал | Транспорт | Обычная сеть | Белый список |
|---|---|---|---|
| VLESS Reality | TCP 443, SNI `ya.ru`, Vision | работает | NL-IP режется |
| VLESS XHTTP | TLS/XHTTP на NL | работает | напрямую нет; через YC-контейнер да |
| Hysteria2 | UDP на NL | если включён | режется |
| WDTT | VK TURN-релей → NL | работает, нужен VK-хэш | негарантированно, зависит от релея/оператора |
| MRTT | DTLS-SRTP через TURN звонков VK/MAX | — | выглядит как звонок VK/MAX, под БС |
| OpenFlux | Yandex Docs (`openflux`/`openfluxkey`) | работает | проходит, но медленно |
| S3/TrustTunnel/AmneziaWG/AnyTLS/DNSTT | серверные резервы | если настроены | по-разному, не основной путь |
| BS entry | VLESS Reality RU → WireGuard → NL | — | да (Yandex Cloud ASN), не развёрнуто |
| RU exit | VLESS Reality RU | — | да, не развёрнуто |

## 4. Клиент Android

- Нативные транспорты в `RawlineCore.aar`: qWDTT, WDTT Plus, CSQTT (+compat), MRTT, OpenFlux/OpenFlux Key, SSTP, AIVPN + S3 Bypass (Xray-fedarisha), DNS-движки (dnstt, VayDNS, Slipstream, MasterDNS, CottenDNS, Soar), secure SOCKS.
- Не входят в этот билд: qWDTT 1.4.5, FreeTurn, olcRTC — их профили скрываются из списка по типу (проверка `libfreeturn.so`/`libolcrtc.so`/маркера 1.4.5 в `nativeLibraryDir`); в CI с полным набором транспортов остаются видимыми.
- Импорт: URL подписки, `wdtt://` (colon и base64-JSON), `openflux://v1/...`, остальные схемы Rawline; deep link `kogateway://` плюс внутренний `rawline://`; `install-config?url=&name=` (браузер и Telegram Mini App) обрабатывается как подписка; `kogateway://import?url=...` принимает и подписку, и одиночный ключ (`aivpn://`, `openflux://`).
- Подпись: env `KEYSTORE_FILE`/`KEYSTORE_PASSWORD`/`KEY_ALIAS`/`KEY_PASSWORD` (в CI workflow передаёт их из `ANDROID_KEYSTORE_*`) или `keystore.properties` в корне; без ключа — debug-подпись. Сертификат текущего релиза SHA-256 `39:9D:FF:E5:76:78:1E:0A:DE:8D:AA:D5:D1:F1:09:1D:15:99:EC:0E:41:3F:DE:C2:82:A0:80:F8:FB:32:13:A7`.
- Артефакты (release, minify/shrink выключены): `dist/KOGateway-arm64-v8a.apk` 134,6 MiB (141 119 317 байт), `-PrawlineAbis` по умолчанию только `arm64-v8a`, universal и другие ABI не собираются; в CI с полным набором нативных транспортов APK ~148 МБ.
- Гейты: G1–G6 автоматические пройдены; G7 (установка/трафик на телефоне) и G8 (российская SIM, белый список) — вручную, не выполнены.

## 5. iOS

- `ios_client` — sing-box/Libbox, покрывает VLESS Reality/XHTTP-набор.
- Рекомендации: основное приложение **Happ** (App Store), резерв при жёстких белых списках — **OpenFlux** (TestFlight). Оба получают подписку `/s/{token}`.
- WDTT для iOS живёт в **K.O. Gateway для iOS** (этот же `ios_client`): Go-движок `ios_client/wdtt` (raw-режим поверх VK TURN + userspace netstack) собирается в `WdttCore.xcframework` и запускается внутри Network Extension.
- В iOS-профиле WDTT не `wdttplus`, а `socks`-outbound `1-wdtt` → `127.0.0.1:19001`: Libbox не знает тип `wdttplus`, а собственный движок слушает loopback и отвечает CONNECT/UDP ASSOCIATE. Без движка слот вырезается (`wdttEnabled=false` или нет ключа).
- Ключ `wdtt://` приходит в заголовке `X-WDTT-Link` (base64url без padding) ответа `/s/{token}` и в `wdtt_uri` у `/api/v1/me` / Mini App `/api/me?platform=ios`.
- Happ и OpenFlux WDTT не понимают — это отдельный канал только для приложения K.O. Gateway.
- Нужны macOS, Xcode 15.4+, Go 1.25+, Apple-подпись; TestFlight или direct signing. На Windows iOS-движок не собрать и не проверить.

## 6. Состояние кода и деплоя

- Бот: правки BS entry, RU exit, WDTT/OpenFlux/AIVPN в подписке, per-user UUID на RU-ноде, вынос AIVPN-провижининга из горячего пути, семафор `sing-box check`, прунинг нативных типов для валидации, тест на 100 клиентов, автообновление Android, короткие реферальные ссылки, платформенная маршрутизация Android/iOS — **не закоммичены**, на прод не выкатывались. Полный прогон: 292 passed, 2 skipped.
- Клиент: все правки и release-APK — **не закоммичены** (ветка `dev`), ничего не пушилось.
- `deploy/update.sh`: порядок — бэкап `.env` и тома `wdtt-bot_bot-data` в `~/backups/<дата_время>/` (архивы старше 14 дней удаляются) → `git fetch` + `reset --hard origin/<branch>` → `docker compose build` → `up -d` без `-v` → `alembic upgrade head` → `curl -fsS http://127.0.0.1:8080/health` с ретраями; `BS_ENTRY_ENABLED` и `RU_EXIT_ENABLED` принудительно ставит в `false` до G8.
- `GET /health` проверяет БД (`SELECT 1`): 200 `{"status":"ok","database":"ok"}` или 503 `{"status":"degraded","database":"error"}`; этим же пользуются Docker `HEALTHCHECK` и `update.sh`.
- Флаги `BS_ENTRY_ENABLED` и `RU_EXIT_ENABLED` по умолчанию `false`; пока их не включить, подписка работает по-старому.
- Данные клиентов не трогались: SQLite и том `wdtt-bot_bot-data` на месте.

## 7. Готово

- OpenFlux в подписке — нативный outbound `openflux` (fallback `openfluxkey`), а не SOCKS-заглушка.
- AIVPN: канонический формат `aivpn://` + Base64URL JSON без padding; старый VLESS-style ключ и мёртвые ключи отбрасываются.
- RU entry: per-user UUID в `customers.vless_uuid`, синхронизация через Xray API (order remove → add → запись зеркала), loopback `dokodemo-door` API-inbound.
- Release-подпись Android: `keystore.properties` → env → CI, фолбэк только без ключа; ключи и APK в `.gitignore`.
- Android release: `arm64-v8a` только, `minifyEnabled=false` (JNI-транспорты не вырезаются), подписанный `KOGateway-arm64-v8a.apk` 141 119 317 байт, SHA-256 `ec13452414936b9f038255f26731e14aefbf0d5eeec0c406ea183873e2ecf51b`; workflow `build-android-release.yml` проверяет подпись, пишет `downloads/version.json` и атомарно выгружает APK на `2.56.120.156`.
- Deep link для подписки: K.O. Gateway / Rawline — `rawline://addsub/<base64(url#name)>` (base64 процент-кодируется, чтобы `/`, `+`, `=` не ломали URI). Happ iOS схемы `happ://addsub` и `happ://add` не знает — отвечает «Неизвестное действие DeepLink»; для Happ используем `happ://crypt5/<...>` из официального API `crypto.happ.su` (имя профиля клиент берёт из заголовка `profile-title`). `kogateway://import?url=...` подписку не добавляет и в ссылках больше не используется.
- `/connect/{token}` на Android автоматически открывает `rawline://addsub/...`, на iPhone — `happ://crypt5/...`; рядом кнопки «Открыть K.O. Gateway», «Добавить в Happ», «Скачать (.apk)», копирование ссылки; значения экранированы. Crypt-ссылка кешируется в процессе на 6 часов, при недоступности API остаётся копирование.
- `/download` отдаёт `KOGateway-arm64-v8a.apk` с версией, размером и инструкцией в 3 шага; `/api/v1/admin/upload-apk` принимает target `kogateway` (загрузка APK из браузера), файл лежит в bind-mount `./downloads` и переживает пересборку; nginx отдаёт файл напрямую без буферизации и с кэшем на сутки.
- `GET /api/v1/client/version?platform=android&build=<versionCode>` — автообновление: версия, минимальный поддерживаемый build, `update_available`/`force_update`, ссылки на APK и страницу, размер, SHA-256 (кэш по `st_mtime` и размеру файла) и release notes; номер релиза и `apk_version_code` читаются из `downloads/version.json` без перезапуска (CI кладёт файл рядом с APK), фолбэк — `KOGATEWAY_APP_VERSION`/`KOGATEWAY_APP_BUILD`/`KOGATEWAY_MIN_SUPPORTED_BUILD` в `.env`.
- Android-клиент на старте главного экрана раз в процесс спрашивает этот эндпоинт (host из `KOGATEWAY_API_BASE` или из URL подписки), показывает общий диалог обновления с заголовком и списком изменений; «Обновить» скачивает APK через проверенный установщик, «Позже» скрывается при `force_update`.
- `GET /r/{ref_code}` — короткая реферальная ссылка: ставит cookie `ref_code` на 30 дней и ведёт на PWA-регистрацию `/register`; `?to=miniapp` при заданном `MINIAPP_URL` ведёт в Mini App с `ref_code` в query.
- Быстрые настройки Android: `KOGatewayTileService` в шторке включает и выключает VPN без открытия приложения; долгое нажатие открывает настройки плитки.
- Автозапуск Android: `BootReceiver` на `BOOT_COMPLETED`/`LOCKED_BOOT_COMPLETED` поднимает туннель после перезагрузки, если включён «Автоматическое подключение» и профиль был активен; переключатель сразу меняет состояние компонента.
- `deploy/node_setup.sh`: в конфиг Xray добавлен `policy.levels.0` — `handshake 4`, `connIdle 120`, `uplinkOnly 2`, `downlinkOnly 5`; зависшие мобильные сессии освобождают слоты `limitIp` за 2 минуты. Self-steal nginx переехал на `127.0.0.1:8444` (Xray `dest` и masquerade Hysteria2 обновлены). AIVPN ставится отдельным `deploy/aivpn_setup.sh` из релиза `infosave2007/aivpn`: бинарник + маски + systemd, слушает `AIVPN_PORT/udp` (по умолчанию `8443`), `ufw` открывает UDP и route для `10.0.0.0/24`, egress-фильтр пропускает ответы в TUN. Скрипт можно запускать на живой ноде: он не трогает Xray/nginx и не перевыпускает `NODE_UUID`. `AIVPN_RELAY_PORT` — legacy-поле, движком не используется.
- Еженедельный отчёт админам: воскресенье 20:00 МСК, `weekly_admin_report` в APScheduler; выручка, аренда нод, чистая прибыль, регистрации (Telegram/сайт), конверсия триалов и сводка health-checker из Redis.
- Mini App: в карточке Android — прямая ссылка на APK и шторка AIVPN с импортом в клиент и копированием ключа; на iOS шторка не показывается. `/api/v1/me` отдаёт `aivpn_uri` только для Android/Windows.
- Платформенная маршрутизация: Android — K.O. Gateway (`APP_ANDROID_URL=/static/downloads/KOGateway-arm64-v8a.apk`) + AIVPN; iOS — K.O. Gateway (WDTT) основной, Happ и OpenFlux резервные. `APP_IOS_KOGATEWAY_URL` задаёт ссылку на iOS-сборку, пусто = кнопка скрыта.
- `/connect/{token}` для iOS больше не редиректит в Happ автоматически: показывает Happ, OpenFlux и кнопку WDTT; `GET /connect/{token}/links` отдаёт `wdtt_ios`, `wdtt_android`, `openflux`, `apk`, `ios_kogateway`.
- iOS WDTT: `ios_client/wdtt` (Go, gomobile `WdttCore.xcframework`), `build_wdtt.sh`, `project.yml`, запуск/остановка в `PacketTunnelProvider`, ключ из `X-WDTT-Link`, переключатель в приложении; CI `macos-15` использует Go 1.25.x и собирает оба xcframework.
- WDTT-маска: `WDTT_OBFS_MODE` (`video` по умолчанию → RTP PT 96, `audio` → PT 111) и `WDTT_WORKERS` (9…108 — реальный рычаг скорости; на проде выставлено 18). Обе стороны принимают любой PT, поэтому переключение безопасно. Android получает `qwdtt://config?…&mode=raw&obfs=video&workers=N` (query-форма — единственная, которую `Qwdtt.parseFromLink` в APK читает для `obfs`/`workers`; colon-форма `wdtt://` их не несёт). iOS получает `wdtt://<base64-JSON {ip,dtls,raw,pass,hash,obfs,workers}>`; `ios_client/wdtt/link.go` разбирает `obfs`/`workers`, `engine.go` больше не хардкодит `audio`. В профиль Android outbound не внедряется — ключ отдаётся `/connect/{token}` и `/connect/{token}/links` для импорта; в APK `qwdtt://` не зарегистрирован как схема, поэтому открыть его тапом нельзя. С 12.12.2026 нативный `wdttplus` (тег `0-wdtt`) едет прямо в теле Android-подписки первым слотом `auto-select`; iOS получает `socks 1-wdtt → 127.0.0.1:19001`. Ключ по-прежнему дублируется в `/connect/{token}` и `/connect/{token}/links` для ручного импорта, а `X-WDTT-Link` остаётся для расширения. Пул VK: `VK_TOKEN_MAX_USERS` (по умолчанию `VK_HASHES_PER_USER × 12` = 48) — ёмкость аккаунта в хеш-слотах, клиент занимает 4; повторная загрузка cookies с тем же label только растит лимит (`MAX(...)`). Для панели cookies нужны целиком: `remixsid` с `.vk.ru` и `p` с `.login.vk.ru` — без `p` `POST login.vk.com/?act=web_token` отвечает `unauthorized`, и панель помечает cookies просроченными.
- Недоступные транспорты (qWDTT 1.4.5, FreeTurn, olcRTC) скрываются из списка по типу, если их `.so` нет в текущей сборке; в релизном CI с полным набором транспортов профили остаются видимыми.
- Windows-клиент: отдельный Rust-workspace `KOGateway-Client/windows` (ветка AIVPN, MIT): GUI на egui, полный туннель через Wintun, трей, split по приложениям, русский по умолчанию. Сборка `scripts/build-windows.ps1` → `dist/KOGateway-Windows.zip` (exe + wintun.dll + лицензии); ключ `aivpn://` вставляется в разделе «Ключи подключения». На боте архив лежит как `/static/downloads/KOGateway-Windows.zip`, admin target `aivpn`.
  - Собрано 08.12.2026: `KOGateway-Windows.zip` 20 254 693 байт (19,3 МиБ), SHA-256 `df3da1000bbd48d951c0dcb90ee7db199f005075d9a26e67283af814bd6d378e`, exe 56 912 777 байт, версия 1.0.0. `cargo test` — 83 passed, `KOGateway.exe --version` из распакованного архива — exit 0. Сборка шла из ASCII-зеркала `C:\kogateway-build-windows`; для MinGW добавлен алиас `x86_64-w64-mingw32-windres.exe` (в тулчейне был только `windres.exe`). Готовый архив скопирован в `./downloads` и `app/web/static/downloads`.
- `update.sh` архивирует `.env` и том перед выкаткой, проверяет `/health` и держит новые входы выключенными.

## 8. Ограничения

- iOS WDTT-движок собирается только на macOS/Xcode + gomobile и не проверен на устройстве в этой сессии; Happ/OpenFlux этот канал не понимают.
- BS entry и RU exit не развёрнуты на инфраструктуре; YC-контейнер — план.
- FreeTurn/olcRTC/qWDTT 1.4.5 отсутствуют в локальной slim-сборке; профили скрываются, релизный CI собирает полный набор транспортов.
- G7/G8 не подтверждены на реальном устройстве и SIM.
- `CarrierProcessTest` (8 тестов) проверяет POSIX-права и на Windows падает; в CI (ubuntu-latest) проходит.

## 9. Быстрые проверки

```bash
# Android-подписка: WDTT на месте
curl -s -A 'KOGateway/1.0 (Android)' https://<bot>/s/<token> | \
  python -m json.tool | grep -E 'wdttplus|openflux|aivpn|auto-select' -A3

# VLESS-список для Happ/iOS
curl -s -A 'Happ' https://<bot>/s/<token>?format=vless | base64 -d

# iOS WDTT: заголовок с ключом и loopback-socks в профиле
curl -sI -A 'RawlineIOS/1.0 (iPhone; iOS)' https://<bot>/s/<token> | grep -i x-wdtt-link
curl -s -A 'RawlineIOS/1.0 (iPhone; iOS)' https://<bot>/s/<token> | grep -E '1-wdtt|127.0.0.1' -A3

# iOS WDTT-движок: тесты и сборка под iOS (только macOS)
cd ios_client/wdtt && go test ./... && GOOS=ios GOARCH=arm64 CGO_ENABLED=0 go build ./...

# Под БС: health whitelisted-домена
curl -s https://<RU-домен>/health

# Бэкап тома на FI перед выкаткой
docker run --rm -v wdtt-bot_bot-data:/data:ro -v "$PWD/backups":/backup \
  alpine:3.20 sh -c 'tar czf /backup/bot-data-manual.tar.gz -C /data .'
```
