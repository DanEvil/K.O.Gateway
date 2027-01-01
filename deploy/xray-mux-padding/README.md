# Xray VLESS mux downlink padding (CDN XHTTP)

Патч для Xray-core `v26.11.9` (`common/mux`): после каждого burst записи
в mux-даунлинк сервер через `keepAlivePaddingDelay` (25 ms) отправляет
один KeepAlive-фрейм с `OptionData` (8192 байта, payload нулевой).
Стоковый Xray-клиент отбрасывает payload такого фрейма, поэтому данные
VLESS-потока не искажаются, а буферизующий CDN-край получает достаточно
байт, чтобы отдать хвост чанка без ожидания idle-таймаута.

Патч также разрешает TCP-цели внутри mux для XHTTP/MASQUE-inbound:
стоковый Xray принудительно ставит `AllowedNetwork_UDP`, из-за чего
TCP-стримы в mux поверх XHTTP отклоняются.

## Сборка

```bash
bash deploy/xray-mux-padding/build.sh ./xray-pad
```

## Установка на ноду

```bash
B=/usr/local/xray-vless/bin
cp -p "$B/xray" "$B/xray.bak-$(date -u +%Y%m%d%H%M%S)"
install -m 0755 ./xray-pad "$B/xray"
XRAY_LOCATION_ASSET="$B" "$B/xray" run -test -c /etc/xray-vless/config.json
systemctl restart xray-vless
```

Клиентский `mux` включается в профиле CDN XHTTP (`mux.enabled=true`,
`concurrency=8`) в `app/services/sub_generator.py`; Happ-профиль
`K.O. Gateway · CDN XHTTP` пересобирается из того же outbound.
