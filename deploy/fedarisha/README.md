# Fedarisha S3 receiver (NL)

Приёмник для S3 Bypass: Xray-форк `Fedarisha/Xray-core-fedarisha` читает
сессии из бакета Timeweb Cloud и выпускает трафик в интернет. Входящих
TCP/UDP-портов нет — снаружи виден только HTTPS к S3.

## Что должно совпасть с ботом

| Приёмник | Бот (`.env`) |
|---|---|
| `storage.prefix` | `S3_PREFIX` (default `wdtt/`) |
| `clients[].id` | `S3_USER_ID` (default `main`) |
| `storage.bucket` | `S3_BUCKET` |
| `storage.accessKey` / `secretKey` | `S3_ACCESS_KEY` / `S3_SECRET_KEY` |
| `storage.endpoint` | `S3_ENDPOINT` |
| `storage.region` | `S3_REGION` |
| `storage.sessionsDir` | `S3_SESSIONS_DIR` (default `sessions`) |

Клиент пишет в `<prefix><user>/sessions/<id>/`; приёмник берёт первый
сегмент пути после корня как `clients[].id`.

## Установка

1. Собрать или скачать бинарник форка на ноде:

```bash
cd /opt
git clone --depth 1 --branch v26.9.9-1.0.1fed \
  https://github.com/Fedarisha/Xray-core-fedarisha.git
cd Xray-core-fedarisha
go build -trimpath -ldflags "-s -w" -o /usr/local/bin/xray-fedarisha ./main
```

Если Go на ноде нет — собрать на машине с Go 1.27 и скопировать бинарник
`/usr/local/bin/xray-fedarisha` (Linux amd64).

2. Каталог и конфиг:

```bash
install -d -m 700 /etc/xray-fedarisha
install -m 600 deploy/fedarisha/server.json.example /etc/xray-fedarisha/config.json
```

3. Заменить в `/etc/xray-fedarisha/config.json`:

- `REPLACE_BUCKET`, `REPLACE_ACCESS_KEY`, `REPLACE_SECRET_KEY`;
- при необходимости `prefix`, `clients[].id`, `sessionsDir`.

Ключи лежат только в этом файле (`chmod 600`), в логи не выводятся.

4. Systemd:

```bash
install -m 644 deploy/fedarisha/xray-fedarisha.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xray-fedarisha
systemctl status xray-fedarisha --no-pager
journalctl -u xray-fedarisha -f
```

В логе должно быть создание listener без ошибок S3 (`HeadBucket`/`AccessDenied`
означает неверные ключи, бакет или регион).

5. Проверка с клиента:

```bash
xray run -c client.json   # локальный SOCKS 127.0.0.1:19002
curl --socks5-hostname 127.0.0.1:19002 https://ifconfig.me
```

Ожидаемый IP — адрес NL-ноды (`78.17.16.23`), а не S3.

## Обслуживание

- Не открывать порты в firewall: маршрут работает целиком через S3.
- При ротации ключей обновить `/etc/xray-fedarisha/config.json` и
  `systemctl restart xray-fedarisha`.
- Добавление клиента: новый объект в `clients` с `id`, равным `S3_USER_ID`
  соответствующего бота, и перезапуск.
- `sessionsDir` можно менять только одновременно на приёмнике и клиентах.
- Старые объекты сессий в бакете удаляются жизненным циклом бакета; в конфиге
  Xray их очистки нет.
