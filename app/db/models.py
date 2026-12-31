"""Database record shapes and SQLAlchemy models."""

from datetime import datetime
from typing import Any, NotRequired, TypedDict

from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON, TypeDecorator

from app.core.security import DataEncryptor
from config import DB_ENCRYPTION_KEY


class Base(DeclarativeBase):
    pass


class EncryptedString(TypeDecorator[str]):
    """Encrypt string values when SQLAlchemy binds or reads a column.

    Старые открытые пароли читаются как есть (DataEncryptor.decrypt возвращает
    cipher_text при InvalidToken) — данные до перешифровки не теряются.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect) -> str | None:
        return DataEncryptor(DB_ENCRYPTION_KEY).encrypt(value)

    def process_result_value(self, value: str | None, dialect) -> str | None:
        return DataEncryptor(DB_ENCRYPTION_KEY).decrypt(value)


class ServerModel(Base):
    __tablename__ = "servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    base_url: Mapped[str] = mapped_column(String, nullable=False)
    username: Mapped[str] = mapped_column(String, nullable=False)
    password: Mapped[str] = mapped_column(EncryptedString(), nullable=False)
    verify_ssl: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    ssh_host: Mapped[str | None] = mapped_column(String)
    ssh_port: Mapped[int | None] = mapped_column(Integer)
    ssh_user: Mapped[str | None] = mapped_column(String)
    ssh_password: Mapped[str | None] = mapped_column(EncryptedString())

    # RU-релей и нагрузка
    relay_host: Mapped[str] = mapped_column(String, nullable=False, default="168.80.1.143")
    relay_port: Mapped[int] = mapped_column(Integer, nullable=False, default=8000)
    bandwidth_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_vip_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Транспорты
    reality_sni: Mapped[str | None] = mapped_column(String)
    reality_pbk: Mapped[str | None] = mapped_column(String)
    reality_sid: Mapped[str | None] = mapped_column(String)
    xhttp_path: Mapped[str | None] = mapped_column(String)
    ws_path: Mapped[str | None] = mapped_column(String)
    cdn_host: Mapped[str | None] = mapped_column(String)
    hysteria2_port: Mapped[int | None] = mapped_column(Integer)
    hysteria2_obfs: Mapped[str | None] = mapped_column(String)
    warp_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    openflux_config: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    trusttunnel_port: Mapped[int | None] = mapped_column(Integer)
    s3_bypass_config: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    amneziawg_config: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    anytls_port: Mapped[int | None] = mapped_column(Integer)
    dnstt_domain: Mapped[str | None] = mapped_column(String)
    dnstt_pubkey: Mapped[str | None] = mapped_column(String)
    # Облачный шлюз из белых списков (Yandex Cloud API Gateway / VK Cloud).
    cloud_gateway_host: Mapped[str | None] = mapped_column(String)
    # Гео-балансировка: страна и координаты ноды.
    country_code: Mapped[str | None] = mapped_column(String)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    # Резервный движок AIVPN (второй эшелон доступа)
    aivpn_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    aivpn_port: Mapped[int] = mapped_column(Integer, nullable=False, default=8443)
    aivpn_relay_port: Mapped[int] = mapped_column(Integer, nullable=False, default=8001)

    # Аренда VPS: срок оплаты, месячная стоимость и флаги напоминаний.
    paid_until: Mapped[datetime | None] = mapped_column(DateTime)
    monthly_cost_rub: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    rent_notified_5d: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rent_notified_1d: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Customer(TypedDict):
    telegram_id: int
    username: NotRequired[str | None]
    wdtt_password: NotRequired[str | None]
    expires_at: int
    plan_id: NotRequired[str | None]
    server_id: NotRequired[int | None]
    sub_id: NotRequired[str | None]
    sub_token: NotRequired[str | None]
    vless_profile: NotRequired[str | None]
    openflux_profile: NotRequired[str | None]
    # Режимы и аналитика
    is_vip: NotRequired[bool]
    is_paused: NotRequired[bool]
    paused_at: NotRequired[int]
    last_promise_at: NotRequired[int]
    custom_direct_domains: NotRequired[list[str]]
    low_data_mode: NotRequired[bool]
    expert_mode: NotRequired[bool]
    aivpn_uri: NotRequired[str | None]
    utm_source: NotRequired[str | None]
    ref_percent: NotRequired[int]
    yookassa_payment_method_id: NotRequired[str | None]
    unlimited_devices: NotRequired[bool | int]


class Payment(TypedDict):
    id: int
    telegram_id: int
    payment_id: str
    plan_id: str
    amount: str
    status: str
    created_at: int
    paid_at: NotRequired[int | None]


class SubToken(Base):
    __tablename__ = "sub_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    token: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String, nullable=False, default="")
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)


class PushSubscription(Base):
    """Web Push подписка устройства для аварийной доставки конфигов."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(Text, nullable=False)
    auth: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class VKToken(Base):
    """VK-аккаунт пула: cookies либо access_token для создания звонков.

    ``access_token`` хранится через EncryptedString (Fernet). ``assigned_users``
    — сколько VK-звонков выдано через этот аккаунт; ``cooldown_until`` —
    карантин после ошибки VK (флуд-контроль, капча, невалидная сессия).
    """

    __tablename__ = "vk_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    access_token: Mapped[str] = mapped_column(EncryptedString(), nullable=False)
    auth_kind: Mapped[str] = mapped_column(Text, nullable=False, default="cookies")
    assigned_users: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_users: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)


class Promocode(Base):
    """Промокод: скидка процентом и/или бонусные дни."""

    __tablename__ = "promocodes"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    discount_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bonus_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 0 = без лимита
    used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
