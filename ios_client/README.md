# RawlineIOS

Нативный клиент Rawline для iOS 16+: SwiftUI-приложение плюс Packet Tunnel
расширение на `Libbox.xcframework` (sing-box v1.12.8).

## Что умеет

- Подписка по ссылке `https://<домен>/s/<token>`, которую бот выдаёт командой.
- Заголовки запроса: `User-Agent: RawlineIOS/1.0 (iPhone; iOS)` и `x-hwid`
  (стабильный идентификатор устройства из Keychain) — сервер считает устройства
  и выдаёт умный конфиг под iOS.
- Разбор `Subscription-Userinfo` (`upload`, `download`, `total`, `expire`) и
  `Profile-Title` для экрана «Осталось дней» и «Трафик».
- WDTT: ключ `wdtt://` из заголовка `X-WDTT-Link`; Go-движок `WdttCore.xcframework`
  поднимается в расширении и слушает SOCKS5 `127.0.0.1:19001` — профиль
  отправляет туда `socks`-outbound `1-wdtt`.
- S3 Bypass: конфиг Xray из заголовка `X-S3-Config`; движок `S3Core.xcframework`
  (Xray-core с протоколом `fedarisha`) слушает SOCKS5 `127.0.0.1:19002` —
  профиль отправляет туда `socks`-outbound `0-s3-bypass`. Так маршрут
  работает на iOS, хотя Libbox не знает тип `s3bypass`.
- Кэш сырого конфига в App Group `group.ru.yourdomain.rawline`.
- Два режима маршрутизации: «РФ» (правила `direct` из конфига) и «Мир»
  (правила `direct` вырезаются, финал — `auto-select`).
- Запуск/остановка туннеля через `NETunnelProviderManager`, горячая перезагрузка
  конфига через `handleAppMessage`.
- Диплинк `rawline://add?url=<subscription>` и `rawline://import/<url>`.

## Структура

```
ios_client/
├── project.yml                     # XcodeGen: два таргета, App Group, entitlements
├── Sources/
│   ├── App/                        # SwiftUI-приложение
│   │   ├── ContentView.swift       # Dark Bento UI #090D16
│   │   ├── SubscriptionManager.swift
│   │   ├── RawlineApp.swift
│   │   ├── Info.plist
│   │   ├── RawlineIOS.entitlements
│   │   └── Assets.xcassets
│   ├── PacketTunnel/               # Network Extension
│   │   ├── PacketTunnelProvider.swift
│   │   ├── S3Engine.swift          # Xray + fedarisha → SOCKS 19002
│   │   ├── TunnelPlatformInterface.swift
│   │   ├── RunBlocking.swift
│   │   ├── Info.plist
│   │   └── PacketTunnel.entitlements
│   └── Shared/                     # общий код обоих таргетов
│       ├── AppConfig.swift
│       ├── KeychainStore.swift
│       └── Theme.swift
├── scripts/
│   ├── build_libbox.sh             # сборка Libbox.xcframework
│   ├── build_wdtt.sh               # сборка WdttCore.xcframework (Go + gomobile)
│   ├── build_s3core.sh             # сборка S3Core.xcframework (Xray + fedarisha)
│   ├── configure_signing.py        # bundle id, App Group, профили
│   └── make_app_icon.py            # генерация AppIcon-1024.png
├── wdtt/                           # Go-движок WDTT (gomobile, не входит в приложение напрямую)
│   ├── engine.go                   # core.Start, netstack, мост, SOCKS5
│   ├── link.go                     # парсер wdtt:// (colon и base64 JSON)
│   └── socks.go                    # CONNECT + UDP ASSOCIATE
└── s3/                             # Go-обёртка Xray для S3 Bypass (gomobile)
    ├── engine.go                   # Start/Stop + serial.LoadJSONConfig
    └── go.mod                      # replace на Fedarisha/Xray-core-fedarisha
```

## Локальная сборка

Нужны macOS, Xcode 15.4, Go 1.27+ и XcodeGen.

```bash
brew install xcodegen
bash ios_client/scripts/build_libbox.sh      # соберёт Libbox.xcframework (5–15 мин)
bash ios_client/scripts/build_wdtt.sh        # соберёт WdttCore.xcframework
bash ios_client/scripts/build_s3core.sh      # соберёт S3Core.xcframework
cd ios_client
xcodegen generate
open RawlineIOS.xcodeproj
```

`Libbox.xcframework` не хранится в репозитории: CI собирает его из
`SagerNet/sing-box` тега `v1.12.8` тем же скриптом. `S3Core.xcframework`
собирается из форка `Fedarisha/Xray-core-fedarisha` (тег `v26.9.9-1.0.1fed`,
закреплён pseudo-version в `ios_client/s3/go.mod`).

## Подпись

В `project.yml` стоят плейсхолдеры `ru.yourdomain.rawline` и
`group.ru.yourdomain.rawline`. Перед подписанной сборкой их нужно заменить на
свои:

1. Bundle ID приложения и расширения (`<app>.PacketTunnel`).
2. App Group — один и тот же в `project.yml`, обоих `.entitlements` и в
   `Info.plist` (`AppGroupIdentifier`).
3. В Apple Developer для App ID включить App Groups и Network Extensions
   (`packet-tunnel-provider`).
4. Профили: отдельный для приложения и отдельный для расширения.

`ios_client/scripts/configure_signing.py` делает всё это из переменных
окружения — им пользуется workflow подписанной сборки.

## GitHub Actions

### `build-ios.yml` — неподписанная сборка

Собирает Libbox, генерирует проект, архивирует с `CODE_SIGNING_ALLOWED=NO` и
кладёт `RawlineIOS-unsigned.ipa` в артефакты. Подходит для проверки компиляции
и для дальнейшей ручной подписи (AltStore, Sideloadly).

### `build-ios-signed.yml` — TestFlight

Запускается вручную, environment `ios-release`. Секреты:

| Секрет | Что это |
| --- | --- |
| `DEVELOPMENT_TEAM` | Team ID (10 символов) |
| `APP_BUNDLE_ID` | Bundle ID приложения |
| `EXT_BUNDLE_ID` | Bundle ID расширения |
| `APP_GROUP_ID` | App Group, например `group.ru.example.rawline` |
| `APP_PROFILE_NAME` | Имя профиля приложения в портале |
| `EXT_PROFILE_NAME` | Имя профиля расширения |
| `BUILD_CERTIFICATE_BASE64` | `.p12` в base64 |
| `P12_PASSWORD` | Пароль `.p12` |
| `KEYCHAIN_PASSWORD` | Любой пароль временного keychain |
| `APP_PROFILE_BASE64` | `.mobileprovision` приложения в base64 |
| `EXT_PROFILE_BASE64` | `.mobileprovision` расширения в base64 |
| `ASC_KEY_ID` | App Store Connect API Key ID |
| `ASC_ISSUER_ID` | App Store Connect Issuer ID |
| `ASC_KEY_BASE64` | `AuthKey_<id>.p8` в base64 |

## Как приложение получает конфиг

1. Пользователь вставляет ссылку из бота (кнопка «Добавить ссылку подписки»).
2. `SubscriptionManager.refresh()` делает GET с `x-hwid` и UA клиента.
3. Тело ответа сохраняется в App Group как есть, из заголовков берутся срок,
   трафик, `X-WDTT-Link` и `X-S3-Config` (base64url JSON Xray-конфига для
   S3-движка).
4. При старте туннеля `PacketTunnelProvider` читает конфиг из
   `protocolConfiguration.providerConfiguration["configContent"]`, применяет
   выбранный режим маршрутизации и поднимает `LibboxBoxService`.
5. Смена режима или обновление подписки отправляет расширению
   `{"reload": true, "configContent": "..."}` — сервис перезапускается без
   пересоздания VPN-профиля.

## Диагностика

- Туннель не стартует: проверьте, что у расширения есть entitlement
  `packet-tunnel-provider`, профиль подписан с этим правом, а App Group
  совпадает у приложения и расширения.
- `LibboxNewService` возвращает nil: смотрите консоль устройства, фильтр
  `[Rawline]`; чаще всего это несовпадение версии Libbox и структуры конфига.
- Пустые дни/трафик: сервер не отдал `Subscription-Userinfo` — проверьте, что
  ссылка открывается с `x-hwid` и не заблокирована лимитом устройств (403).
