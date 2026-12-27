"""Конфигурация приложения. Все значения берутся из переменных окружения / файла .env."""
import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
    """Validated process settings read from environment variables and ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    TELEGRAM_BOT_TOKEN: str = ""
    DB_PATH: str = "bot.db"
    DATABASE_URL: str = ""
    DB_ENCRYPTION_KEY: str = ""
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = Field(default=8080, ge=1, le=65535)
    BOT_USERNAME: str = os.getenv("TELEGRAM_BOT_USERNAME", "").strip()


settings = Settings()


def _as_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return TypeAdapter(bool).validate_python(raw)


def _as_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return TypeAdapter(int).validate_python(raw)


def _parse_admin_ids(raw: str) -> set[int]:
    result = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(TypeAdapter(int).validate_python(part))
    return result


def _parse_csv(raw: str) -> list[str]:
    return [part.strip().rstrip("/") for part in (raw or "").split(",") if part.strip()]

# Telegram
TELEGRAM_TOKEN = settings.TELEGRAM_BOT_TOKEN.strip()
TELEGRAM_BOT_USERNAME = settings.BOT_USERNAME
ADMIN_IDS = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))

# ЮKassa
YOOKASSA_SHOP_ID = os.getenv("YOOKASSA_SHOP_ID", "").strip()
YOOKASSA_SECRET_KEY = os.getenv("YOOKASSA_SECRET_KEY", "").strip()
RETURN_URL = os.getenv("RETURN_URL", "https://t.me/").strip()
# 54-ФЗ: приём чеков (нужны email/телефон покупателя и включённая онлайн-касса)
YOOKASSA_SEND_RECEIPT = _as_bool("YOOKASSA_SEND_RECEIPT", True)
YOOKASSA_VAT_CODE = _as_int("YOOKASSA_VAT_CODE", 1)

# Резервный крипто-шлюз (если карта/СБП недоступны)
CRYPTO_PROVIDER = os.getenv("CRYPTO_PROVIDER", "").strip().lower()  # cryptobot | heleket
CRYPTOBOT_TOKEN = os.getenv("CRYPTOBOT_TOKEN", "").strip()
HELEKET_MERCHANT_ID = os.getenv("HELEKET_MERCHANT_ID", "").strip()
HELEKET_API_KEY = os.getenv("HELEKET_API_KEY", "").strip()

# Anti-trial farming и режимы подписки
TRIAL_LOCK_DAYS = _as_int("TRIAL_LOCK_DAYS", 30)
PAUSE_MAX_DAYS = _as_int("PAUSE_MAX_DAYS", 14)
PAUSE_COOLDOWN_DAYS = _as_int("PAUSE_COOLDOWN_DAYS", 30)
PROMISE_PAYMENT_HOURS = _as_int("PROMISE_PAYMENT_HOURS", 2)

# RU-релей (каскадный VLESS Reality / Hysteria2)
DEFAULT_RELAY_HOST = os.getenv("DEFAULT_RELAY_HOST", "168.80.1.143").strip()
DEFAULT_RELAY_PORT = _as_int("DEFAULT_RELAY_PORT", 8000)
RELAY_HOST = os.getenv("RELAY_HOST", DEFAULT_RELAY_HOST).strip() or DEFAULT_RELAY_HOST
RELAY_PORT = _as_int("RELAY_PORT", DEFAULT_RELAY_PORT)

# Резервный движок AIVPN (второй эшелон, отдельный порт на ноде)
AIVPN_ENABLED = _as_bool("AIVPN_ENABLED", False)
AIVPN_PORT = _as_int("AIVPN_PORT", 8443)
AIVPN_RELAY_PORT = _as_int("AIVPN_RELAY_PORT", 8001)
# Маски, которые бэкенд кладёт в outbound `aivpn` для Android.
# `auto` — сервер выбирает сам; фиксированные маски дают запасной профиль,
# если DPI прижал конкретный шаблон. Список обязан совпадать с Aivpn.MASKS
# в RawlineCore.aar, иначе клиент отклонит профиль.
AIVPN_MASKS = os.getenv(
    "AIVPN_MASKS", "auto,webrtc_yandex_telemost_v1,telegram_calls_v1"
).strip()

# Email OTP (вход на сайте без Telegram)
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = _as_int("SMTP_PORT", 587)
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
SMTP_FROM = os.getenv("SMTP_FROM", "").strip() or SMTP_USER
SMTP_STARTTLS = _as_bool("SMTP_STARTTLS", True)
OTP_DEBUG = _as_bool("OTP_DEBUG", False)
FAMILY_MAX_LINKS = _as_int("FAMILY_MAX_LINKS", 10)

# WDTT панель
WDTT_BASE_URL = os.getenv("WDTT_BASE_URL", "https://127.0.0.1:2860/wdtt").strip()
WDTT_USERNAME = os.getenv("WDTT_USERNAME", "admin").strip()
WDTT_PASSWORD = os.getenv("WDTT_PASSWORD", "wdtt").strip()
WDTT_VERIFY_SSL = _as_bool("WDTT_VERIFY_SSL", False)
WDTT_VK_HASH = os.getenv("WDTT_VK_HASH", "").strip()
# Маска WDTT-трафика: "video" (RTP PT 96) или "audio" (PT 111). Обе стороны
# принимают любой PT, поэтому переключение безопасно.
WDTT_OBFS_MODE = os.getenv("WDTT_OBFS_MODE", "video").strip().lower()
# Потоки на клиента: реальный рычаг скорости (9 — группа по умолчанию, 108 — потолок).
WDTT_WORKERS = _as_int("WDTT_WORKERS", 18)
# Порт RAW_DIRECT на узле панели. 0 = вычислить как DTLS+3 (56000 → 56003).
WDTT_RAW_PORT = _as_int("WDTT_RAW_PORT", 0)

# Мульти-сервер: лимит пользователей на одну панель WDTT (inbound max_users)
SERVER_MAX_USERS = _as_int("SERVER_MAX_USERS", 100)
VK_HASHES_PER_USER = _as_int("VK_HASHES_PER_USER", 4)
# Слотов в одном VK-аккаунте пула. Слот тратится на каждый выпущенный хеш,
# то есть один клиент занимает VK_HASHES_PER_USER слотов (по умолчанию 4).
VK_TOKEN_MAX_USERS = _as_int("VK_TOKEN_MAX_USERS", VK_HASHES_PER_USER * 12)
SSH_CONNECT_TIMEOUT = _as_int("SSH_CONNECT_TIMEOUT", 30)
PANEL_INSTALL_TIMEOUT = _as_int("PANEL_INSTALL_TIMEOUT", 900)
PANEL_INSTALLER_URL = os.getenv(
    "PANEL_INSTALLER_URL",
    "https://raw.githubusercontent.com/ildarmaga/wdtt/main/deploy.sh",
).strip()

# Брендинг сайта / мини-аппа
BRAND_NAME = os.getenv("BRAND_NAME", "K.O. Gateway").strip()

# Ссылки на клиентские приложения
# Android = наш собственный клиент K.O. Gateway (RawlineCore), не сторонний APK.
# По умолчанию — файл, который отдаёт сам сайт; относительный путь достраивается
# SITE_URL в app_android_url().
APP_ANDROID_URL = os.getenv(
    "APP_ANDROID_URL",
    "/download/apk",
).strip()
# K.O. Gateway для iOS (собственный WDTT-движок). Пусто = сборка по приглашению.
APP_IOS_KOGATEWAY_URL = os.getenv("APP_IOS_KOGATEWAY_URL", "").strip()
# VK Turn Proxy — основной клиент iPhone: публичная TestFlight-ссылка.
# Приложение ставится через TestFlight, а сервер добавляется кнопкой wdtt://.
APP_IOS_VKTURN_URL = os.getenv(
    "APP_IOS_VKTURN_URL",
    "https://testflight.apple.com/join/ANm6cmDv",
).strip()
# Сам TestFlight из App Store: нужен один раз, до приглашения.
APP_IOS_TESTFLIGHT_URL = os.getenv(
    "APP_IOS_TESTFLIGHT_URL",
    "https://apps.apple.com/app/testflight/id899247664",
).strip()
APP_WINDOWS_URL = os.getenv(
    "APP_WINDOWS_URL",
    "https://github.com/ildarmaga/wdtt/releases/download/v1.5.76/pwdtt-client-windows-amd64.exe",
).strip()

# Бот
DB_PATH = settings.DB_PATH.strip()
GEOIP_DB_PATH = os.getenv("GEOIP_DB_PATH", "data/GeoLite2-City.mmdb").strip()
DATABASE_URL = settings.DATABASE_URL.strip()
DB_ENCRYPTION_KEY = settings.DB_ENCRYPTION_KEY.strip()
POLL_INTERVAL = _as_int("POLL_INTERVAL", 10)
APP_HOST = settings.APP_HOST.strip()
APP_PORT = settings.APP_PORT

# Логирование
LOG_FILE = os.getenv("LOG_FILE", "").strip()
LOG_MAX_BYTES = _as_int("LOG_MAX_BYTES", 10 * 1024 * 1024)
LOG_BACKUP_COUNT = _as_int("LOG_BACKUP_COUNT", 5)

# Мониторинг панели
PANEL_FAIL_ALERT_THRESHOLD = _as_int("PANEL_FAIL_ALERT_THRESHOLD", 3)
PANEL_CHECK_INTERVAL = _as_int("PANEL_CHECK_INTERVAL", 60)

# Метрики
METRICS_ENABLED = _as_bool("METRICS_ENABLED", True)
METRICS_TOKEN = os.getenv("METRICS_TOKEN", "").strip()

WEB_ENABLED = _as_bool("WEB_ENABLED", True)
WEBAPP_ENABLED = _as_bool("WEBAPP_ENABLED", True)
# /docs, /redoc, /openapi.json. В проде выключены: контракт API не должен
# быть публичным. Включать только на локальной машине для разработки.
API_DOCS_ENABLED = _as_bool("API_DOCS_ENABLED", False)
SITE_URL = os.getenv("SITE_URL", "").strip().rstrip("/")
WEB_COOKIE_SECURE = _as_bool("WEB_COOKIE_SECURE", True)
MINIAPP_URL = os.getenv("MINIAPP_URL", "").strip().rstrip("/")
USE_REDIS_STORAGE = _as_bool("USE_REDIS_STORAGE", False)

# Webhook ЮKassa
WEBHOOK_ENABLED = _as_bool("WEBHOOK_ENABLED", False)
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "/yookassa").strip()
WEBHOOK_SKIP_IP_CHECK = _as_bool("WEBHOOK_SKIP_IP_CHECK", False)

# Реферальная программа
REFERRAL_REWARD_DAYS = _as_int("REFERRAL_REWARD_DAYS", 3)
REFERRAL_REWARD_TRAFFIC_GB = _as_int("REFERRAL_REWARD_TRAFFIC_GB", 0)
REFERRAL_REWARD_MAX_DEVICES = _as_int("REFERRAL_REWARD_MAX_DEVICES", 1)

# ---------------------------------------------------------------------------
# Устройства / семейные слоты / резервные домены (Part 1)
# ---------------------------------------------------------------------------
# Жёсткий лимит устройств: при True лишние устройства получают заглушку.
STRICT_DEVICE_LIMIT = _as_bool("STRICT_DEVICE_LIMIT", False)

# Единый домен подписки (Subscription Proxy)
SUB_DOMAIN = os.getenv("SUB_DOMAIN", "").strip()
SUB_PATH = os.getenv("SUB_PATH", "/sub/").strip()
SUB_URLTEST_URL = os.getenv("SUB_URLTEST_URL", "").strip()

# Резервные домены подписок: SUB_DOMAINS=sub1.example.com,sub2.example.com
SUB_DOMAINS = _parse_csv(os.getenv("SUB_DOMAINS", ""))
# Рабочий домен (кэш в памяти; health-checker дублирует в Redis active_sub_domain)
ACTIVE_SUB_DOMAIN = SUB_DOMAINS[0] if SUB_DOMAINS else SUB_DOMAIN


def get_active_sub_domain() -> str:
    """Вернуть текущий активный домен подписки (без завершающего слэша)."""
    return ACTIVE_SUB_DOMAIN


def set_active_sub_domain(domain: str) -> None:
    """Запомнить активный домен подписки."""
    global ACTIVE_SUB_DOMAIN
    ACTIVE_SUB_DOMAIN = (domain or "").strip().rstrip("/")


# Redis
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0").strip()
REDIS_SUB_TTL = _as_int("REDIS_SUB_TTL", 86400 * 30)

# Бэкапы и Win-back
BACKUP_CHAT_ID = _as_int("BACKUP_CHAT_ID", 0)
WINBACK_DAYS = _as_int("WINBACK_DAYS", 3)
WINBACK_DISCOUNT = _as_int("WINBACK_DISCOUNT", 20)

# Web Push (аварийная доставка конфигов)
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_CLAIM_EMAIL = os.getenv("VAPID_CLAIM_EMAIL", "mailto:admin@yourdomain.ru").strip()
# Обратная совместимость: старые установки используют VAPID_SUBJECT.
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", VAPID_CLAIM_EMAIL).strip() or VAPID_CLAIM_EMAIL

# Затраты на рекламу по utm_source (JSON), например {"yandex": 5000, "telegram": 0}
UTM_COSTS = os.getenv("UTM_COSTS", "").strip()

# VLESS Configuration
VLESS_ENABLED = _as_bool("VLESS_ENABLED", True)
VLESS_SERVER = os.getenv("VLESS_SERVER", "").strip()
VLESS_PORT = _as_int("VLESS_PORT", 443)
VLESS_UUID = os.getenv("VLESS_UUID", "").strip()
VLESS_PROTOCOL = os.getenv("VLESS_PROTOCOL", "tcp").strip()
VLESS_TLS = _as_bool("VLESS_TLS", True)
VLESS_SECURITY = os.getenv("VLESS_SECURITY", "reality").strip()
VLESS_PATH = os.getenv("VLESS_PATH", "").strip()
VLESS_HOST = os.getenv("VLESS_HOST", "").strip()
VLESS_FINGERPRINT = os.getenv("VLESS_FINGERPRINT", "chrome").strip()
VLESS_ALPN = os.getenv("VLESS_ALPN", "h2,http/1.1").strip()
VLESS_REMARK = os.getenv("VLESS_REMARK", "K.O. Gateway").strip()
VLESS_PUBLIC_KEY = os.getenv("VLESS_PUBLIC_KEY", "").strip()
VLESS_SHORT_ID = os.getenv("VLESS_SHORT_ID", "").strip()
VLESS_SNI = os.getenv("VLESS_SNI", "ya.ru").strip()
VLESS_REALITY_XHTTP_PORT = _as_int("VLESS_REALITY_XHTTP_PORT", 20443)
VLESS_REALITY_XHTTP_HOST = os.getenv("VLESS_REALITY_XHTTP_HOST", "").strip() or os.getenv("VLESS_SERVER", "").strip()
VLESS_REALITY_XHTTP_PATH = os.getenv("VLESS_REALITY_XHTTP_PATH", "/xhttp").strip()
VLESS_FLOW = os.getenv("VLESS_FLOW", "xtls-rprx-vision").strip()

VLESS_PER_USER = _as_bool("VLESS_PER_USER", False)
VLESS_SSH_HOST = os.getenv("VLESS_SSH_HOST", "").strip()
VLESS_SSH_PORT = _as_int("VLESS_SSH_PORT", 22)
VLESS_SSH_USER = os.getenv("VLESS_SSH_USER", "root").strip()
VLESS_SSH_PASSWORD = os.getenv("VLESS_SSH_PASSWORD", "").strip()
VLESS_XRAY_BIN = os.getenv("VLESS_XRAY_BIN", "/usr/local/xray-vless/bin/xray").strip()
VLESS_API_SERVER = os.getenv("VLESS_API_SERVER", "127.0.0.1:62790").strip()
VLESS_INBOUND_TAG = os.getenv("VLESS_INBOUND_TAG", "vless-in").strip()
VLESS_INBOUND_PORT = _as_int("VLESS_INBOUND_PORT", 443)
VLESS_CLIENTS_FILE = os.getenv("VLESS_CLIENTS_FILE", "/etc/xray-vless/users.json").strip()

VLESS_XHTTP_ENABLED = _as_bool("VLESS_XHTTP_ENABLED", False)
VLESS_XHTTP_HOST = os.getenv("VLESS_XHTTP_HOST", "").strip()
VLESS_XHTTP_PORT = _as_int("VLESS_XHTTP_PORT", 443)
VLESS_XHTTP_PATH = os.getenv("VLESS_XHTTP_PATH", "/xhttp").strip()
VLESS_XHTTP_MODE = os.getenv("VLESS_XHTTP_MODE", "auto").strip()
VLESS_XHTTP_UPLINK_PLACEMENT = os.getenv("VLESS_XHTTP_UPLINK_PLACEMENT", "body").strip()
VLESS_XHTTP_CHUNK = _as_int("VLESS_XHTTP_CHUNK", 262144)
VLESS_XHTTP_SC_MAX = _as_int("VLESS_XHTTP_SC_MAX", 4194304)
VLESS_XHTTP_SC_MIN_MS = _as_int("VLESS_XHTTP_SC_MIN_MS", 0)
VLESS_XHTTP_INBOUND_TAG = os.getenv("VLESS_XHTTP_INBOUND_TAG", "vless-xhttp-in").strip()
VLESS_XHTTP_INBOUND_PORT = _as_int("VLESS_XHTTP_INBOUND_PORT", 20500)
VLESS_XHTTP_OF_INBOUND_TAG = os.getenv(
    "VLESS_XHTTP_OF_INBOUND_TAG", "vless-xhttp-of-in"
).strip()
VLESS_XHTTP_OF_INBOUND_PORT = _as_int("VLESS_XHTTP_OF_INBOUND_PORT", 20501)
VLESS_REALITY_XHTTP_INBOUND_TAG = os.getenv(
    "VLESS_REALITY_XHTTP_INBOUND_TAG", "vless-xhttp-reality-in"
).strip()
VLESS_XHTTP_REMARK = os.getenv("VLESS_XHTTP_REMARK", "K.O. Gateway").strip()


# ---------------------------------------------------------------------------
# MRTT — туннель через TURN-серверы звонков VK и MAX
# github.com/ttrroyy/MRTT — серверный бинарник mrtt-server (Go, pion/DTLS-SRTP)
# Клиент маскирует трафик под медиапоток звонка, для оператора это обычный звонок VK/MAX.
# ---------------------------------------------------------------------------
MRTT_ENABLED = _as_bool("MRTT_ENABLED", False)
MRTT_LISTEN = os.getenv("MRTT_LISTEN", "0.0.0.0:56000").strip()
MRTT_LISTEN_RAW = os.getenv("MRTT_LISTEN_RAW", "").strip()  # raw-IP без DTLS (только TUN)
MRTT_ADMIN_LISTEN = os.getenv("MRTT_ADMIN_LISTEN", "").strip()  # HTTPS admin API, пусто = выкл
MRTT_ADMIN_TOKEN = os.getenv("MRTT_ADMIN_TOKEN", "").strip()  # 32 байта base64rawurl
MRTT_ADMIN_CERT = os.getenv("MRTT_ADMIN_CERT", "").strip()
MRTT_ADMIN_KEY = os.getenv("MRTT_ADMIN_KEY", "").strip()
MRTT_PASSWORD = os.getenv("MRTT_PASSWORD", "").strip()  # пароль владельца
MRTT_PASSWORD_FILE = os.getenv("MRTT_PASSWORD_FILE", "").strip()
MRTT_CONFIG_DIR = os.getenv("MRTT_CONFIG_DIR", "/etc/mrtt").strip()
MRTT_DNS = os.getenv("MRTT_DNS", "8.8.8.8").strip()
MRTT_TUN_ADDR = os.getenv("MRTT_TUN_ADDR", "10.77.66.1/16").strip()
MRTT_TUN_IFACE = os.getenv("MRTT_TUN_IFACE", "mrttraw0").strip()
MRTT_NO_NAT = _as_bool("MRTT_NO_NAT", False)
MRTT_TURN_BINDINGS = os.getenv("MRTT_TURN_BINDINGS", "").strip()  # JSON реестр привязок TURN
MRTT_MAX_ACCOUNTS_DIR = os.getenv("MRTT_MAX_ACCOUNTS_DIR", "").strip()
MRTT_MAX_KEY_FILE = os.getenv("MRTT_MAX_KEY_FILE", "").strip()
MRTT_BIN = os.getenv("MRTT_BIN", "/usr/local/bin/mrtt-server").strip()
MRTT_LINK_PREFIX = os.getenv("MRTT_LINK_PREFIX", "mrtt://").strip()
MRTT_PUBLIC_HOST = os.getenv("MRTT_PUBLIC_HOST", "").strip()
# Удалённый mrtt-server на ноде (системный сервис): супервайзер не запускает
# локальный процесс, а проверяет TCP-порт admin/health на ноде и пишет статус.
MRTT_REMOTE_HOST = os.getenv("MRTT_REMOTE_HOST", "").strip()
MRTT_REMOTE_PORT = _as_int("MRTT_REMOTE_PORT", 56002)
MRTT_REMOTE_CHECK_INTERVAL = _as_int("MRTT_REMOTE_CHECK_INTERVAL", 30)
# JSON серверного TURN-доступа (pin/dns/dk) от mrtt-server -turn-bindings.
# Без него профиль MRTT не отдаётся: клиент без аккаунта VK/MAX не поднимется.
MRTT_SERVER_ACCESS = os.getenv("MRTT_SERVER_ACCESS", "").strip()
# True — отдавать профиль MRTT и без серверного доступа: клиент возьмёт
# привязанный на устройстве аккаунт VK/MAX.
MRTT_CLIENT_ACCOUNT = _as_bool("MRTT_CLIENT_ACCOUNT", False)
# Число параллельных TURN-воркеров MRTT в подписке (клиент Rawline: 1..100,
# дефолт клиента 9).
MRTT_WORKERS = _as_int("MRTT_WORKERS", 100)

# ---------------------------------------------------------------------------
# Mieru — прокси-протокол с шифрованием XChaCha20-Poly1305 (github.com/enfein/mieru).
# Сервер mita на узле, клиент Rawline Android понимает нативный outbound `mieru`.
# Stock sing-box такой тип не знает — outbound вырезается в _stock_outbound_text
# перед `sing-box check` (как mrtt/aivpn/s3bypass).
# ---------------------------------------------------------------------------
MIERU_ENABLED = _as_bool("MIERU_ENABLED", False)
MIERU_PUBLIC_HOST = os.getenv("MIERU_PUBLIC_HOST", "").strip()
MIERU_PORT = _as_int("MIERU_PORT", 29100)
# Дополнительные диапазоны портов через запятую: "29101-29105,29107-29108".
# Уходят в outbound как server_ports (Rawline ждёт диапазоны вида N-M).
MIERU_PORTS = os.getenv("MIERU_PORTS", "").strip()
MIERU_USERNAME = os.getenv("MIERU_USERNAME", "").strip()
MIERU_PASSWORD = os.getenv("MIERU_PASSWORD", "").strip()
MIERU_TRANSPORT = os.getenv("MIERU_TRANSPORT", "TCP").strip().upper() or "TCP"
# "" (дефолт клиента) или MULTIPLEXING_OFF/LOW/MIDDLE/HIGH/DEFAULT.
MIERU_MULTIPLEXING = os.getenv("MIERU_MULTIPLEXING", "").strip().upper()
# Base64 traffic pattern из `mita export traffic-pattern` (необязательно).
MIERU_TRAFFIC_PATTERN = os.getenv("MIERU_TRAFFIC_PATTERN", "").strip()

def validate() -> list[str]:
    """Возвращает список ошибок конфигурации (пустой, если всё в порядке)."""
    errors = []
VLESS_XHTTP_SUB_PATHS = os.getenv("VLESS_XHTTP_SUB_PATHS", "/xhttp:K.O. Gateway,/xhttp-of:K.O. Gateway (резерв)").strip()
VLESS_XHTTP_OF_UUID = os.getenv("VLESS_XHTTP_OF_UUID", "").strip()
OPENFLUX_INSTALL_URL = os.getenv("OPENFLUX_INSTALL_URL", "").strip()
# Облачный шлюз из белых списков (Yandex Cloud API Gateway / VK Cloud).
CLOUD_GATEWAY_HOST = os.getenv("CLOUD_GATEWAY_HOST", "").strip()
CLOUD_GATEWAY_IP = os.getenv("CLOUD_GATEWAY_IP", "").strip()

# Yandex Cloud Serverless: контейнер-ретранслятор Xray.
# Балансировщик Яндекса терминирует TLS на *.containers.yandexcloud.net,
# контейнер снимает VLESS XHTTP (packet-up) и уходит на NL Reality.
# Пустой YC_SERVERLESS_HOST выключает ветку — подписка работает как раньше.
# deploy/yc-serverless/ поднимает контейнер, health-checker его прогревает.
YC_SERVERLESS_HOST = (
    os.getenv("YC_SERVERLESS_HOST", "")
    .strip()
    .removeprefix("https://")
    .removeprefix("http://")
    .rstrip("/")
)
YC_SERVERLESS_PATH = os.getenv("YC_SERVERLESS_PATH", "/api/v1/stream").strip() or "/api/v1/stream"
YC_SERVERLESS_UUID = os.getenv("YC_SERVERLESS_UUID", "").strip()
YC_WARMUP_ENABLED = _as_bool("YC_WARMUP_ENABLED", True)

# Российский CDN (EdgeCenter/Gcore): WS-вход, который балансировщик CDN
# держит в белом списке оператора. Пустой CDN_HOST выключает маршрут.
# CDN_WS_PATH — путь WS-инбаунда на NL-ноде за CDN.
CDN_HOST = (
    os.getenv("CDN_HOST", "")
    .strip()
    .removeprefix("https://")
    .removeprefix("http://")
    .rstrip("/")
)
CDN_WS_PATH = os.getenv("CDN_WS_PATH", "/cdn-stream-v1").strip() or "/cdn-stream-v1"
# VLESS XHTTP через CDN (TurboFlare и т.п.): уникальный путь и параметры
# session/seq/padding должны совпадать у клиента и Xray-инбаунда на ноде.
# CDN_XHTTP_HOST задаёт домен XHTTP-маршрута отдельно от legacy CDN_HOST (WS);
# пустое значение использует CDN_HOST для обратной совместимости.
CDN_XHTTP_ENABLED = _as_bool("CDN_XHTTP_ENABLED", False)
CDN_XHTTP_HOST = (
    os.getenv("CDN_XHTTP_HOST", "")
    .strip()
    .removeprefix("https://")
    .removeprefix("http://")
    .rstrip("/")
)
CDN_XHTTP_PATH = os.getenv("CDN_XHTTP_PATH", "/cdn-xhttp-v1.json").strip() or "/cdn-xhttp-v1.json"
CDN_XHTTP_SESSION_KEY = os.getenv("CDN_XHTTP_SESSION_KEY", "sk").strip() or "sk"
CDN_XHTTP_SEQ_KEY = os.getenv("CDN_XHTTP_SEQ_KEY", "sq").strip() or "sq"
CDN_XHTTP_PAD_KEY = os.getenv("CDN_XHTTP_PAD_KEY", "pk").strip() or "pk"
CDN_XHTTP_PAD_HEADER = os.getenv("CDN_XHTTP_PAD_HEADER", "X-Client-Pad").strip() or "X-Client-Pad"
CDN_XHTTP_COOKIE = os.getenv("CDN_XHTTP_COOKIE", "").strip()
CDN_XHTTP_MAX_CONCURRENCY = (
    os.getenv("CDN_XHTTP_MAX_CONCURRENCY", "8-16").strip() or "8-16"
)

# S3 Bypass (Xray-fedarisha): клиент складывает сессии в объектное хранилище
# Timeweb Cloud, приёмник на NL-ноде вычитывает бакет. Android-клиент
# (KOGateway/Rawline) понимает нативный outbound `s3bypass`; iOS получает
# отдельный Xray-движок в PacketTunnel и ходит в него через loopback SOCKS.
# Стандартный sing-box таких типов не знает, поэтому outbound снимается
# перед `sing-box check` в sub_generator._stock_outbound_text.
S3_BYPASS_ENABLED = _as_bool("S3_BYPASS_ENABLED", False)
S3_ENDPOINT = os.getenv("S3_ENDPOINT", "").strip().rstrip("/")
S3_BUCKET = os.getenv("S3_BUCKET", "").strip()
S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY", "").strip()
S3_SECRET_KEY = os.getenv("S3_SECRET_KEY", "").strip()
S3_REGION = os.getenv("S3_REGION", "ru-1").strip() or "ru-1"
# Корень бакета и сегмент клиента: объекты лежат в
# <S3_PREFIX><S3_USER_ID>/sessions/<id>/. На приёмнике storage.prefix должен
# совпадать с S3_PREFIX, а clients[].id — с S3_USER_ID.
S3_PREFIX = os.getenv("S3_PREFIX", "wdtt/").strip()
S3_USER_ID = os.getenv("S3_USER_ID", "main").strip() or "main"
S3_SESSIONS_DIR = os.getenv("S3_SESSIONS_DIR", "sessions").strip() or "sessions"
S3_POLL_INTERVAL_MS = _as_int("S3_POLL_INTERVAL_MS", 150)
# Локальный SOCKS-порт Xray-движка в iOS PacketTunnel (outbound 0-s3-bypass).
S3_IOS_SOCKS_PORT = _as_int("S3_IOS_SOCKS_PORT", 19002)

# XDRIVE / s3-boost: полный клиентский Xray-конфиг (JSON или base64 JSON).
# Android получает из него outbound 0-xdrive (xrayvless), Happ — JSON-массив
# на /happ/{token}. Пустое значение — слот выключен. Секреты только в .env.
S3BOOST_XRAY_JSON = os.getenv("S3BOOST_XRAY_JSON", "").strip()

# Статические IP для hosts-резолвера: домен подписки и произвольные пары JSON.
SUBSCRIPTION_HOST_IP = os.getenv("SUBSCRIPTION_HOST_IP", "").strip()
DNS_STATIC_HOSTS = os.getenv("DNS_STATIC_HOSTS", "").strip()
VLESS_SUB_URL = os.getenv("VLESS_SUB_URL", "").strip()
# База для .srs-правил в подписке. Нужна, когда клиент загружает подписку с
# whitelisted-домена (RU-вход или Yandex Container), а основной SUB_DOMAIN
# оператором заблокирован. Пусто = активный SUB_DOMAIN.
SUB_RULESET_BASE = os.getenv("SUB_RULESET_BASE", "").strip()

EXTRA_SINGBOX_OUTBOUNDS = os.getenv("EXTRA_SINGBOX_OUTBOUNDS", "").strip()

# Дополнительные Android-пакеты, которые приложение выводит из туннеля помимо
# встроенного списка (банки, Ozon, WB, MAX, Госуслуги). Через запятую.
ANDROID_VPN_BYPASS = os.getenv("ANDROID_VPN_BYPASS", "").strip()

# RU-выход: отдельная нода с российским IP. Клиенты получают локацию
# «Россия», российские домены уходят через неё, остальное — обычным маршрутом.
# Пока RU_EXIT_ENABLED выключен, поведение подписки не меняется.
RU_EXIT_ENABLED = _as_bool("RU_EXIT_ENABLED", False)
RU_EXIT_HOST = os.getenv("RU_EXIT_HOST", "").strip()
RU_EXIT_PORT = _as_int("RU_EXIT_PORT", 443)
RU_EXIT_UUID = os.getenv("RU_EXIT_UUID", "").strip()
RU_EXIT_PUBLIC_KEY = os.getenv("RU_EXIT_PUBLIC_KEY", "").strip()
RU_EXIT_SHORT_ID = os.getenv("RU_EXIT_SHORT_ID", "").strip()
RU_EXIT_SNI = os.getenv("RU_EXIT_SNI", "ya.ru").strip()
RU_EXIT_FLOW = os.getenv("RU_EXIT_FLOW", "xtls-rprx-vision").strip()
RU_EXIT_REMARK = os.getenv("RU_EXIT_REMARK", "Россия").strip()
# Куда отправлять российские домены: 4-ru-exit (по умолчанию при включении)
# или direct, если нужен только ручной выбор локации без авто-маршрута.
RU_EXIT_ROUTE = os.getenv("RU_EXIT_ROUTE", "").strip()

# --- Мобильный вход из белых списков (БС) ---
# Отдельная нода с российским IP внутри белого списка оператора. Клиент
# подключается к ней по VLESS+Reality; она отправляет RU-домены напрямую
# (банки/Госуслуги видят RU-IP), а остальное — в NL через WireGuard.
# Пока BS_ENTRY_ENABLED=false, подписка работает как раньше.
BS_ENTRY_ENABLED = _as_bool("BS_ENTRY_ENABLED", False)
BS_ENTRY_HOST = os.getenv("BS_ENTRY_HOST", "").strip()
BS_ENTRY_PORT = _as_int("BS_ENTRY_PORT", 443)
BS_ENTRY_UUID = os.getenv("BS_ENTRY_UUID", "").strip()
BS_ENTRY_PUBLIC_KEY = os.getenv("BS_ENTRY_PUBLIC_KEY", "").strip()
BS_ENTRY_SHORT_ID = os.getenv("BS_ENTRY_SHORT_ID", "").strip()
BS_ENTRY_SNI = os.getenv("BS_ENTRY_SNI", "ya.ru").strip()
BS_ENTRY_FLOW = os.getenv("BS_ENTRY_FLOW", "xtls-rprx-vision").strip()
BS_ENTRY_REMARK = os.getenv("BS_ENTRY_REMARK", "Мобильный (БС)").strip()
# Публичный URL подписки на этой же ноде, например https://m.ko-gateway.ru.
# Пусто — подписка остаётся на основном SUB_DOMAIN.
BS_ENTRY_SUB_URL = os.getenv("BS_ENTRY_SUB_URL", "").strip()

# --- Per-user UUID sync для RU entry / RU exit ---
# Воркер держит на нодах список личных UUID активных клиентов. Пока
# BS_ENTRY_SSH_HOST / RU_EXIT_SSH_HOST пусты, нода работает с общим UUID из
# BS_ENTRY_UUID / RU_EXIT_UUID, а подписка отдаёт его как раньше.
RU_NODE_SYNC_ENABLED = _as_bool("RU_NODE_SYNC_ENABLED", True)
RU_NODE_SYNC_INTERVAL_MIN = _as_int("RU_NODE_SYNC_INTERVAL_MIN", 10)

BS_ENTRY_SSH_HOST = os.getenv("BS_ENTRY_SSH_HOST", "").strip()
BS_ENTRY_SSH_PORT = _as_int("BS_ENTRY_SSH_PORT", 22)
BS_ENTRY_SSH_USER = os.getenv("BS_ENTRY_SSH_USER", "root").strip()
BS_ENTRY_SSH_PASSWORD = os.getenv("BS_ENTRY_SSH_PASSWORD", "").strip()
BS_ENTRY_XRAY_BIN = os.getenv("BS_ENTRY_XRAY_BIN", "/usr/local/bin/xray").strip()
BS_ENTRY_API_SERVER = os.getenv("BS_ENTRY_API_SERVER", "127.0.0.1:10085").strip()
BS_ENTRY_INBOUND_TAG = os.getenv("BS_ENTRY_INBOUND_TAG", "bs-in").strip()
BS_ENTRY_INBOUND_PORT = _as_int("BS_ENTRY_INBOUND_PORT", 10443)
BS_ENTRY_CLIENTS_FILE = os.getenv(
    "BS_ENTRY_CLIENTS_FILE", "/etc/xray-bs/clients.json"
).strip()

RU_EXIT_SSH_HOST = os.getenv("RU_EXIT_SSH_HOST", "").strip()
RU_EXIT_SSH_PORT = _as_int("RU_EXIT_SSH_PORT", 22)
RU_EXIT_SSH_USER = os.getenv("RU_EXIT_SSH_USER", "root").strip()
RU_EXIT_SSH_PASSWORD = os.getenv("RU_EXIT_SSH_PASSWORD", "").strip()
RU_EXIT_XRAY_BIN = os.getenv("RU_EXIT_XRAY_BIN", "/usr/local/bin/xray").strip()
RU_EXIT_API_SERVER = os.getenv("RU_EXIT_API_SERVER", "127.0.0.1:10086").strip()
RU_EXIT_INBOUND_TAG = os.getenv("RU_EXIT_INBOUND_TAG", "ru-in").strip()
RU_EXIT_INBOUND_PORT = _as_int("RU_EXIT_INBOUND_PORT", 443)
RU_EXIT_CLIENTS_FILE = os.getenv(
    "RU_EXIT_CLIENTS_FILE", "/etc/xray-ru/clients.json"
).strip()


def get_mobile_sub_base() -> str:
    """База подписки для мобильных клиентов из белых списков."""
    if BS_ENTRY_ENABLED and BS_ENTRY_SUB_URL:
        return BS_ENTRY_SUB_URL.rstrip("/")
    return ""


def app_android_url() -> str:
    """Абсолютная ссылка на APK K.O. Gateway.

    Относительный путь (по умолчанию) достраивается SITE_URL, чтобы одну и ту
    же ссылку можно было отдать и сайту, и боту, и Mini App.
    """
    url = (APP_ANDROID_URL or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        base = (SITE_URL or "").strip().rstrip("/")
        return base + url if base else url
    if url.startswith("static/"):
        base = (SITE_URL or "").strip().rstrip("/")
        return f"{base}/{url}" if base else "/" + url
    return url

# Hysteria2 — второй эшелон auto-select (UDP + Port Hopping + salamander).
HYSTERIA2_ENABLED = _as_bool("HYSTERIA2_ENABLED", False)
HYSTERIA2_SERVER = os.getenv("HYSTERIA2_SERVER", "").strip() or RELAY_HOST
HYSTERIA2_PORT = _as_int("HYSTERIA2_PORT", RELAY_PORT)
HYSTERIA2_PASSWORD = os.getenv("HYSTERIA2_PASSWORD", "").strip()
HYSTERIA2_SNI = os.getenv("HYSTERIA2_SNI", "").strip()
HYSTERIA2_OBFS = os.getenv("HYSTERIA2_OBFS", "salamander").strip()
HYSTERIA2_OBFS_PASSWORD = os.getenv("HYSTERIA2_OBFS_PASSWORD", "").strip()
HYSTERIA2_INSECURE = _as_bool("HYSTERIA2_INSECURE", False)
HYSTERIA2_UP_MBPS = _as_int("HYSTERIA2_UP_MBPS", 100)
HYSTERIA2_DOWN_MBPS = _as_int("HYSTERIA2_DOWN_MBPS", 100)

RAWLINE_APK_FILE_ID = os.getenv("RAWLINE_APK_FILE_ID", "").strip()


# ---------------------------------------------------------------------------
# Headless-мосты обхода белых списков (WB Stream, Телемост, VK Call)
# Серверные консольные мосты с репозитория silenceremember/whitelist-bypass-certbuild
# Туннелируют трафик через звонки, выглядя для оператора как обычная видеосвязь.
# ---------------------------------------------------------------------------
WB_BRIDGE_ENABLED = _as_bool("WB_BRIDGE_ENABLED", True)
WB_BRIDGE_LINK = os.getenv("WB_BRIDGE_LINK", "").strip()
TELEMOST_BRIDGE_ENABLED = _as_bool("TELEMOST_BRIDGE_ENABLED", True)
TELEMOST_BRIDGE_LINK = os.getenv("TELEMOST_BRIDGE_LINK", "").strip()
VK_BRIDGE_LINK = os.getenv("VK_BRIDGE_LINK", "").strip()

# Зарубежный сервер с развёрнутыми мостами (78.17.16.23 — NL exit нода)
BRIDGE_NODE_HOST = os.getenv("BRIDGE_NODE_HOST", "").strip()
BRIDGE_NODE_PORT = _as_int("BRIDGE_NODE_PORT", 22)
BRIDGE_NODE_USER = os.getenv("BRIDGE_NODE_USER", "root").strip()
BRIDGE_NODE_PASSWORD = os.getenv("BRIDGE_NODE_PASSWORD", "").strip()
BRIDGE_NODE_KEY = os.getenv("BRIDGE_NODE_KEY", "").strip()
BRIDGE_LINKS_FILE = os.getenv(
    "BRIDGE_LINKS_FILE", "/var/run/whitelist-bypass/active_links.txt"
).strip()
BRIDGE_LINKS_TTL = _as_int("BRIDGE_LINKS_TTL", 300)  # 5 минут кэш в Redis
BRIDGE_SYSTEMD_SERVICES = os.getenv(
    "BRIDGE_SYSTEMD_SERVICES", "wbstream-bridge,telemost-bridge,vk-bridge"
).strip()


def validate() -> list[str]:
    """Возвращает список ошибок конфигурации (пустой, если всё в порядке)."""
    errors = []
    if not TELEGRAM_TOKEN:
        errors.append("TELEGRAM_BOT_TOKEN не задан")
    if not YOOKASSA_SHOP_ID:
        errors.append("YOOKASSA_SHOP_ID не задан")
    if not YOOKASSA_SECRET_KEY:
        errors.append("YOOKASSA_SECRET_KEY не задан")
    if not ADMIN_IDS:
        errors.append("ADMIN_IDS пуст — укажите ваш Telegram ID")
    if not DB_ENCRYPTION_KEY:
        errors.append("DB_ENCRYPTION_KEY не задан — сгенерируйте ключ Fernet и сохраните его")
    else:
        try:
            from app.core.security import DataEncryptor

            DataEncryptor(DB_ENCRYPTION_KEY)
        except (ValueError, TypeError):
            errors.append("DB_ENCRYPTION_KEY некорректен — требуется ключ Fernet")

    # MRTT: при включённом канале требуются бинарник, публичный хост и пароль.
    if MRTT_ENABLED:
        if not MRTT_REMOTE_HOST:
            if not MRTT_BIN:
                errors.append("MRTT_ENABLED=true, но MRTT_BIN не задан")
            elif not Path(MRTT_BIN).is_file():
                errors.append(f"MRTT бинарник не найден: {MRTT_BIN}")
        elif not (1 <= MRTT_REMOTE_PORT <= 65535):
            errors.append("MRTT_REMOTE_PORT должен быть в диапазоне 1..65535")
        if not MRTT_PUBLIC_HOST:
            errors.append("MRTT_ENABLED=true, но MRTT_PUBLIC_HOST не задан")
        if not MRTT_PASSWORD:
            errors.append("MRTT_ENABLED=true, но MRTT_PASSWORD не задан")

    # Mieru: при включённом канале нужны публичный хост, порт, транспорт и логин/пароль.
    if MIERU_ENABLED:
        if not MIERU_PUBLIC_HOST:
            errors.append("MIERU_ENABLED=true, но MIERU_PUBLIC_HOST не задан")
        if not (1 <= MIERU_PORT <= 65535):
            errors.append("MIERU_PORT должен быть в диапазоне 1..65535")
        if MIERU_TRANSPORT not in ("TCP", "UDP"):
            errors.append("MIERU_TRANSPORT должен быть TCP или UDP")
        if not MIERU_USERNAME:
            errors.append("MIERU_ENABLED=true, но MIERU_USERNAME не задан")
        if not MIERU_PASSWORD:
            errors.append("MIERU_ENABLED=true, но MIERU_PASSWORD не задан")

    return errors
