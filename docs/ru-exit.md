# RU exit (локация «Россия»)

> Если нода ставится как **вход из белых списков (БС)**, используйте
> `deploy/bs-entry/` и `docs/mobile-whitelist.md`: та же RU-нода принимает
> VLESS+Reality и выпускает RU-трафик напрямую, но ещё и льёт остальное в NL
> через WireGuard. Этот документ — про отдельный RU-выход без роли входа.

Отдельная нода с российским IP для российских сервисов (банки, Госуслуги,
Wildberries). Клиент подключается к ней напрямую, остальной трафик идёт
обычным маршрутом через основной узел.

```
клиент ──┬─ RU-домены (geosite-ru / geoip-ru / *.ru / RU-приложения) ──> RU-нода ──> сайт
         └─ всё остальное ─────────────────────────────────────────> основной узел
```

В подписке появляются:

- outbound `4-ru-exit` (VLESS+Reality) в ручной группе `reserve-manual`;
- отдельная ссылка `vless://...` с remark «Россия» для Happ/v2ray-клиентов.

В `auto-select` RU-нода не попадает: иначе urltest мог бы увести весь трафик
в РФ и сломать обход блокировок. Пока `RU_EXIT_ENABLED=false`, подписка
работает ровно как раньше (RU-домены идут `direct`).

## 1. Нода

Нужен VPS в РФ (Debian/Ubuntu, 1 vCPU / 1 ГБ достаточно для банков и
Госуслуг; видео через неё гонять не стоит). Открыть `tcp/443` в фаерволе
провайдера.

```bash
scp deploy/ru_exit_setup.sh root@<RU_IP>:/root/
ssh root@<RU_IP> 'bash /root/ru_exit_setup.sh'
```

Скрипт ставит Xray, генерирует Reality-ключи, поднимает `xray-ru.service` на
443 (SNI/dest `ya.ru`), включает BBR и печатает готовый блок для `.env`:

```
/root/ru-exit-bot.env
```

Повторный запуск без `REGENERATE=1` сохраняет UUID и ключи. Порт/SNI можно
переопределить: `PORT=8443 SNI=www.microsoft.com bash ru_exit_setup.sh`.

## 2. Бот

Добавить блок из `/root/ru-exit-bot.env` в `/opt/wdtt-bot/.env`:

```
RU_EXIT_ENABLED=true
RU_EXIT_HOST=<RU_IP>
RU_EXIT_PORT=443
RU_EXIT_UUID=<uuid>
RU_EXIT_PUBLIC_KEY=<pbk>
RU_EXIT_SHORT_ID=<sid>
RU_EXIT_SNI=ya.ru
RU_EXIT_FLOW=xtls-rprx-vision
RU_EXIT_REMARK=Россия
RU_EXIT_ROUTE=
```

`RU_EXIT_ROUTE=direct` — оставить российские домены напрямую, но позволить
выбрать «Россию» вручную. Пустое значение — RU-домены автоматически идут на
RU-ноду.

Перезапуск и сброс кэша подписок:

```bash
cd /opt/wdtt-bot/deploy
docker compose --project-directory /opt/wdtt-bot --file docker-compose.yml up -d --build
docker exec wdtt-redis redis-cli --scan --pattern 'sub:*' | xargs -r docker exec -i wdtt-redis redis-cli del
```

## 3. Проверка

```bash
# в podpiske есть outbound и маршрут
curl -s -A 'sing-box' 'https://sub.ko-gateway.ru/s/<token>' | python3 -m json.tool | \
  grep -E '4-ru-exit|geosite-ru' -A2

# в vless-списке есть ссылка на RU-IP
curl -s -A 'Happ' 'https://sub.ko-gateway.ru/s/<token>?format=vless' | base64 -d | grep '<RU_IP>'
```

С телефона подключить ссылку «Россия» и открыть `https://ipinfo.io/json` —
должен быть российский IP. Затем проверить банк/Госуслуги.

## 4. Откат

- `RU_EXIT_ENABLED=false` + перезапуск + очистка кэша — подписка возвращается
  к прежнему виду.
- `RU_EXIT_ROUTE=direct` — локация остаётся в списке, но авто-маршрут не
  меняется.

## Ограничения v1

- На RU-ноде один общий UUID (`RU_EXIT_UUID`), персональные UUID основного
  узла туда не синхронизируются. Трафик через RU-ноду не учитывается
  лимитами основного узла — она рассчитана на банки/Госуслуги, не на видео.
- Нода не входит в health-checker: если она упадёт, российские домены будут
  недоступны, остальной трафик продолжит работать. Для отказоустойчивости
  позже можно добавить вторую RU-ноду и selector.
