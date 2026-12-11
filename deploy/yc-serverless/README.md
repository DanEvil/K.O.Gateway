# Yandex Serverless: быстрый вход из белых списков

TLS-фронт без аренды RU VPS: клиент видит домен
`<id>.containers.yandexcloud.net`, Yandex терминирует TLS, внутри контейнера
Xray принимает VLESS XHTTP `packet-up` и уходит на NL Reality `78.17.16.23:444`.

```
клиент ──TLS/H2──> *.containers.yandexcloud.net (YC, AS200350)
                        │  VLESS XHTTP packet-up, :8080
                        └──> 78.17.16.23:444 VLESS Reality + vision
```

Подписка бота ставит этот outbound первым в `auto-select` (тег
`0-yc-serverless`), поэтому при живом контейнере трафик идёт через него,
а при выключенных `YC_SERVERLESS_*` — по старой цепочке.

## 1. Что нужно

- Аккаунт Yandex Cloud с активным биллингом и созданным каталогом.
- `yc` CLI, авторизованный (`yc init`), профиль с нужным каталогом.
- Сервисный аккаунт с ролью `container-registry.images.puller`
  (по умолчанию скрипт ищет `default-sa`; другой — через `SA_ID`).
- Доступ к NL-ноде `78.17.16.23` (root), чтобы снять Reality-параметры.

## 2. Параметры

Клиентский UUID (он же в ссылке `vless://` и в подписке):

```bash
python3 -c 'import uuid; print(uuid.uuid4())'
```

Reality-параметры NL-ноды лежат в `/etc/xray-vless/config.json` (инбаунд
`vless-in`), готовые значения — в `/root/vless-params.txt`:

```bash
ssh root@78.17.16.23 'cat /root/vless-params.txt'
```

- `NL_UUID` = `VLESS_UUID`
- `NL_PUBLIC_KEY` = `VLESS_PUBLIC_KEY`
- `NL_SHORT_ID` = `VLESS_SHORT_ID`
- `NL_SNI` = `VLESS_SNI` (по умолчанию в контейнере `ya.ru`)

`NL_HOST` по умолчанию `78.17.16.23`, `NL_PORT` — `444` (Reality TCP инбаунда
`vless-in`, не 443).

## 3. Деплой контейнера

```bash
cd deploy/yc-serverless

export YC_SERVERLESS_UUID='<uuid-клиента>'
export NL_UUID='<uuid NL-инбаунда>'
export NL_PUBLIC_KEY='<pbk NL>'
export NL_SHORT_ID='<sid NL>'      # можно пусто
export NL_HOST='78.17.16.23'      # по умолчанию
export NL_PORT='444'              # Reality TCP инбаунда vless-in
export NL_SNI='ya.ru'             # VLESS_SNI с ноды, если отличается

./deploy_yc.sh
```

Скрипт создаёт registry `ko-front` (если нет), собирает образ в облаке,
создаёт контейнер `ko-yc-serverless`, выкатывает ревизию с
`--concurrency 16 --execution-timeout 300s` и открывает публичный доступ.
В конце печатает:

```
YC_SERVERLESS_HOST=<id>.containers.yandexcloud.net
YC_SERVERLESS_PATH=/api/v1/stream
YC_SERVERLESS_UUID=<uuid-клиента>
```

Варианты: `NAME`, `REGISTRY_NAME`, `TAG`, `SA_ID`, `YC_SERVERLESS_PATH`,
`NL_SNI`.

> SNI попадает в `realitySettings.serverName` через `envsubst`; значение
> должно совпадать с `serverNames` на NL-ноде, иначе Reality не поднимется.

## 4. Подключение к боту

В `.env` на `2.56.120.156`:

```dotenv
YC_SERVERLESS_HOST=<id>.containers.yandexcloud.net
YC_SERVERLESS_PATH=/api/v1/stream
YC_SERVERLESS_UUID=<uuid-клиента>
YC_WARMUP_ENABLED=true
```

```bash
docker compose --project-directory . --file deploy/docker-compose.yml up -d wdtt-bot
```

Пустой `YC_SERVERLESS_HOST` полностью выключает ветку — подписка работает
как раньше.

## 5. Проверка

Контейнер поднят и доступен без IAM-токена:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://<host>/
```

Ожидается любой HTTP-ответ (404 от Xray — норма); главное, что TLS и
балансировщик отвечают, а не `403`/таймаут.

Подписка содержит первым выход:

```bash
curl -s -A 'KOGateway/1.0 (Android)' https://<bot>/s/<token> | \
  python3 -m json.tool | grep -A6 '"0-yc-serverless"'
```

В Happ-списке ссылка `YC_WhiteList_Fast` идёт первой:

```bash
curl -s -A 'Happ' https://<bot>/s/<token>?format=vless | base64 -d | head -1
```

## 6. Прогрев от холодного старта

`HealthChecker.warm_yc_container()` в `app/workers/health_checker.py`
раз в 4 минуты делает GET `https://<host>/` с таймаутом 10 с. Это не даёт
контейнеру уйти в сон (idle timeout YC ~15 минут), поэтому первый клиент
не ловит холодный старт 10–20 с. Управление: `YC_WARMUP_ENABLED`.

Первый запрос после долгого простоя всё равно может быть медленным —
прогрев стартует при запуске бота.

## 7. Ограничения и стоимость

- YC балансировщик работает по HTTP/1.1 и HTTP/2; фрагментация TLS и
  multiplex в этом профиле отключены — они ломают H2.
- Reality заканчивается на NL-ноде, контейнер — только TLS-фронт.
- Один инстанс контейнера держит `--concurrency 16`; при росте трафика YC
  добавляет инстансы, каждый со своим Xray.
- Публичный доступ открыт всем, кто знает домен: авторизация — UUID в
  VLESS. Меняйте `YC_SERVERLESS_UUID` при утечке и перекатывайте ревизию,
  затем обновите `.env`.
- Тарификация: vCPU/память за время жизни инстанса + запросы. Прогрев
  каждые 4 минуты держит один инстанс постоянно — это дешевле, чем
  холодные старты у клиентов, но считать бюджет нужно с учётом простоя.
