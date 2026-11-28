# xray-front: VLESS+XHTTP+REALITY на IP фронта (SNI ya.ru)

На строгих операторах (T2) IP tun-сервера (78.17.16.23) в IP-блоке БС — TCP не проходит,
а IP фронта (2.56.120.156) проходит TCP, но режет по SNI. Поэтому REALITY+XHTTP поднят
на фронте: клиент идёт на 2.56.120.156:20443 с SNI ya.ru (whitelisted) — проходит везде.

Установка на 2.56.120.156:
  cp xray binary -> /usr/local/bin/xray-front
  config -> /etc/xray-front/config.json (reality-ключи как на tun, порт 20443, xhttp /xhttp)
  systemctl enable --now xray-front.service
  ufw allow 20443/tcp
В боте: VLESS_REALITY_XHTTP_HOST=2.56.120.156 (иначе берётся VLESS_SERVER).
