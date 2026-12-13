# K.O. Gateway для Windows (Rust)

Настольный клиент на Rust + `egui`: тянет подписку с панели, поднимает sing-box,
включает системный прокси или TUN. Подключается по ссылке или по QR с телефона —
как Android TV.

## Что внутри

| Файл | Назначение |
|---|---|
| `src/main.rs` | окно, состояние, кнопки, QR-привязка |
| `src/net.rs` | подписка `?platform=windows`, `/api/v1/pair/*`, загрузка ядра |
| `src/profile.rs` | профиль sing-box: TUN или mixed + системный прокси |
| `src/core.rs` | запуск и остановка `sing-box.exe`, лог в `core.log` |
| `src/proxy.rs` | системный прокси Windows через реестр + `InternetSetOption` |
| `src/util.rs` | настройки, автозапуск, проверка прав, пути |

Данные лежат в `%LOCALAPPDATA%\KOGateway`: `settings.json`, `config.json`,
`core\sing-box.exe`, `core.log`, `cache.db`.

## Сборка

```powershell
cd windows_client
.\build.ps1            # сам подхватит vcvars64 и сложит dist\KOGateway.exe
```

Либо вручную из «Developer PowerShell for VS»:

```powershell
cargo build --release
```

Бинарник: `windows_client\target\release\KOGateway.exe` (имя пакета —
`kogateway-windows`, артефакт — `KOGateway.exe` из `[[bin]]`).

Нужен Rust stable (1.80+), MSVC Build Tools **с компонентом Windows SDK**
(без него `link.exe` не находит `kernel32.lib`). `build.ps1` подмешивает
окружение `vcvars64.bat` автоматически. Ядро sing-box клиент скачивает
сам с официальных релизов SagerNet при первом подключении.

## Режимы

- **Системный прокси** — без администратора: `mixed` на `127.0.0.1:2080`,
  реестр `HKCU\...\Internet Settings`, чистится при отключении.
- **TUN** — весь трафик, нужен запуск от администратора; клиент сам предложит
  перезапуск с UAC.

## Привязка по QR

1. На ПК: «Подключить по QR с телефона» — клиент вызывает
   `POST /api/v1/pair/start` и рисует код.
2. На телефоне: K.O. Gateway → «QR-код» → сканировать.
3. Телефон отдаёт свою подписку через `POST /api/v1/pair/grant`, клиент
   получает `urls.windows` и сразу подключается.

Та же страница есть в браузере: `https://sub.ko-gateway.ru/pair`.

## Выпуск

Тег `windows-vX.Y.Z` собирает `.exe` в GitHub Actions
(`.github/workflows/windows-client.yml`) и прикладывает к релизу.
